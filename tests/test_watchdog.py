"""Offline CLI contracts. The same fixture drives watchdog_specs/trace.py."""

from contextlib import redirect_stdout
import importlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import uuid

from test_dispatch import usage, NOW

if sys.platform != "linux":
    raise unittest.SkipTest("Local watchdog requires Linux flock and /etc/machine-id")

wd = importlib.import_module("skills.paseo-engineering.scripts.watchdog")

P, Q, C = [str(uuid.UUID(int=i)) for i in (1, 2, 3)]
LABEL = "paseo.parent-agent-id"
SERVER = "paseo.parent-server-id"

FAKE = """
import json, sys
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
with (root/'calls').open('a') as out:
    print(args[0], file=out)
if args == ['usage', '--json']:
    print((root/'quota').read_text())
    sys.exit()
assert args[-3:] == ['--json','--home',str(root/'.paseo')]
data = json.loads((root/'rows').read_bytes())
if args[0]=='ls':
    assert args[1:3] == ['--global','--background']
    if '--all' in args and (root/'archived').exists():
        data['archived'] = json.loads((root/'archived').read_text())
    print(json.dumps(list(data.values())))
elif args[0]=='inspect':
    r = data[args[1]]
    provider,model = r['provider'].split('/',1)
    print(json.dumps(dict(Provider=provider, Model=model, Id=r.get('alias',r['id']), Status=r.get('actual',r['status']),
        UpdatedAt=r['updatedAt'], ParentAgentId=r['labels'].get('paseo.parent-agent-id'),
        Archived=r.get('archived',False), PendingPermissions=r.get('pending',[]))))
else:
    assert args[0]=='send' and args[3:-3]==['--behavior','queue','--no-wait']
    ledger=json.loads((root/'.local/state/paseo-watchdog/ledger.json').read_bytes())
    assert any(job['parent']==args[1] and e['delivery']=='unknown' and e['id'] in args[2]
               for t,job in ledger['rounds'].items() if t in args[2] for e in job.get('events',{}).values())
    if (root/'unknown').exists():
        sys.exit(1)
    print(json.dumps(dict(agentId=args[1],status='queued')))
"""


def row(agent):
    return dict(id=agent, workspaceId='ws-' + agent, labels={}, archivedAt=None,
                updatedAt="2030-01-01T00:00:00Z", status="idle", lastUserMessageAt=None,
                provider="codex/gpt-6.3-astra", name="PRIVATE")


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / ".paseo"
        self.home.mkdir()
        (self.home / "server-id").write_text("local")
        self.db = sqlite3.connect(self.home / "paseo.db")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE timeline_scopes(id INTEGER PRIMARY KEY, agent_id TEXT,
                subagent_id TEXT, epoch TEXT, next_seq INTEGER, min_seq INTEGER);
            CREATE TABLE timeline_rows(scope_id INTEGER, seq_start INTEGER, turn_id TEXT);
        """)
        self.db.execute("INSERT INTO timeline_scopes VALUES(1, ?, NULL, 'epoch', 1, 1)", (C,))
        self.db.commit()
        for name in ("agy", "paseo"):
            path = self.root / name
            path.write_text(f"#!{sys.executable} -B\n" + FAKE)
            path.chmod(0o700)
        self.rows = {i: row(i) for i in (P, Q, C)}
        self.rows[C].update(labels={LABEL: P, SERVER: "local"}, status="running")
        self.now = int(NOW.timestamp())
        self.write()
        self.quota(.2)
        env = patch.dict(os.environ, dict(HOME=tmp.name, PATH=tmp.name), clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.actor(P)
        clock = patch.object(wd.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        # Only record watchdog retries. subprocess.wait also calls time.sleep.
        self.sleep = Mock()
        local_clock = patch.object(wd.local, "time", Mock(wraps=wd.time, sleep=self.sleep))
        local_clock.start()
        self.addCleanup(local_clock.stop)

    def write(self):
        (self.root / "rows").write_text(json.dumps(self.rows))

    def quota(self, fraction):
        doc = usage()
        for group in doc["command"]["data"]["groups"]:
            group["buckets"][0]["remaining_fraction"] = fraction
        (self.root / "quota").write_text(json.dumps(doc))

    def actor(self, agent):
        os.environ.update(PASEO_AGENT_ID=agent, PASEO_WORKSPACE_ID="ws-" + agent)

    def timeline(self, turn):
        with self.db:
            self.db.execute("INSERT INTO timeline_rows SELECT id,next_seq,? FROM timeline_scopes",
                            (turn,))
            self.db.execute("UPDATE timeline_scopes SET next_seq=next_seq+1")

    def sub(self, value="first", **extra):
        items = [dict(id=value, callerAgentId=P, childAgentId=C, **extra)] if value else []
        (self.home / "finish-subscriptions.json").write_text(json.dumps(items))

    def run_cli(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as out:
            result = wd.main(list(args))
        self.assertEqual(result, code, out.getvalue())
        self.assertNotIn("PRIVATE", out.getvalue())
        return json.loads(out.getvalue())

    def start(self, route="codex", notify=True):
        self.ticket = self.run_cli("reserve", route, *(["--notify"] if notify else []))["round"]
        self.sub()
        self.timeline("private-first-turn")
        self.run_cli("register", self.ticket, C)

    def state(self):
        return json.loads((wd.local.directory() / "ledger.json").read_bytes())

    def job(self):
        return self.state()["rounds"][self.ticket]

    def calls(self, action):
        return (self.root / "calls").read_text().splitlines().count(action)

    def tick(self, delta=60, notify=True, code=0):
        self.now += delta
        self.write()
        return self.run_cli("once", *(["--notify"] if notify else []), code=code)


class WatchTests(Fixture):
    def test_private_ledger_paths(self):
        outside = self.root / "outside"
        outside.mkdir()
        link = self.root / ".local"
        link.symlink_to(outside, target_is_directory=True)
        self.run_cli("status", code=1)
        self.assertEqual(list(outside.iterdir()), [])
        link.unlink()
        root = wd.local.directory()
        for name in ("transaction", "ledger.json"):
            link = root / name
            link.symlink_to(outside / name)
            self.run_cli("status", code=1)
            self.assertTrue(link.is_symlink())
            self.assertFalse((outside / name).exists())
            link.unlink()
        self.run_cli("status")
        path = root / "ledger.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.chmod(0o400)
        self.run_cli("status")
        self.assertEqual(path.stat().st_mode & 0o777, 0o400)
        before = path.read_bytes()
        with patch.object(os, "replace", side_effect=OSError):
            self.run_cli("status", code=1)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual({p.name for p in root.iterdir()}, {"transaction", "ledger.json"})

    def test_concurrent_projects(self):
        script = Path(wd.__file__).resolve()
        # Run the real argument parser and flock in independent interpreters.
        runner = f"import runpy,time; time.time=lambda:{self.now}; runpy.run_path({str(script)!r},run_name='__main__')"
        jobs = []
        for owner, route in ((P, "agy/gpt"), (Q, "agy/gpt")):
            self.actor(owner)
            jobs.append(subprocess.Popen([sys.executable, "-B", "-c", runner, "reserve", route],
                                         stdout=subprocess.PIPE,
                                         env=dict(os.environ, PYTHONPATH=str(script.parent))))
        replies = [json.loads(j.communicate(timeout=10)[0]) for j in jobs]
        self.assertEqual(sum("round" in r for r in replies), 1)
        self.assertEqual(sum(r.get("blocked") == "queue" for r in replies), 1)
        self.run_cli("reserve", "agy/gemini")
        self.assertEqual(self.calls("usage"), 1)
        self.now += 61
        self.run_cli("reserve", "agy/gpt", code=1)
        self.assertEqual(self.calls("usage"), 2)

    def test_cooldown_and_native(self):
        self.quota(0)
        self.run_cli("reserve", "agy/gpt", code=1)
        self.quota(.9)
        self.now += 120
        self.run_cli("reserve", "agy/gemini", code=1)
        self.run_cli("reserve", "codex")
        self.assertEqual(self.calls("usage"), 1)
        self.now += 3600
        self.run_cli("reserve", "agy/gpt", code=1)  # expired input fails closed
        self.assertEqual(self.calls("usage"), 2)

    def test_old_duplicate_foreign(self):
        self.sub()
        ticket = self.run_cli("reserve", "codex")["round"]
        self.run_cli("register", ticket, C, code=1)
        self.sub("second", serverId="foreign")
        self.run_cli("register", ticket, C, code=1)
        self.sub("second")
        self.rows[C]["labels"][SERVER] = "remote"
        self.write()
        self.run_cli("register", ticket, C, code=1)
        self.rows[C]["labels"][SERVER] = "local"
        self.write()
        self.run_cli("register", ticket, C)
        self.run_cli("register", ticket, C, code=1)
        self.actor(Q)
        self.run_cli("ack", ticket, code=1)
        self.sub("third")
        self.tick(1900)
        self.assertEqual(self.calls("send"), 0)
        self.assertTrue(self.state()["rounds"][ticket]["obsolete"])

    def test_singleton_remote_instance(self):
        self.start()
        with wd.local.lock("singleton"):
            self.tick(code=1)
        with patch.dict(os.environ, PASEO_HOST="remote"):
            self.tick(code=1)
        (self.home / "server-id").write_text("changed")
        self.tick(code=1)

    def test_retry_clock_leaves_subprocess_polling_alone(self):
        self.assertIsNot(wd.time.sleep, self.sleep)
        self.assertEqual(wd.local.time.time(), self.now)
        with subprocess.Popen([sys.executable, "-B", "-c", "import time\ntime.sleep(0.02)"]) as child:
            self.assertEqual(child.wait(timeout=5), 0)
        self.sleep.assert_not_called()

    def test_consecutive_and_read_failures(self):
        self.start()
        child = self.rows.pop(C)
        self.tick()
        self.tick(1)
        self.assertEqual(self.job()["misses"], 1)
        self.now += 60
        (self.root / "rows").write_text("invalid")
        self.run_cli("once", code=1)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
        self.assertEqual(self.job()["misses"], 1)
        self.rows[C] = child
        self.tick()
        self.assertEqual(self.job()["misses"], 0)
        del self.rows[C]
        for _ in range(3):
            self.tick()
        self.assertEqual(self.job()["status"], "lost")
        self.assertEqual(self.calls("send"), 1)
        self.assertEqual(self.calls("ls"), 11)
        event = self.job()["events"]["lost"]["id"]
        self.run_cli("consume", self.ticket, event)
        self.run_cli("consume", self.ticket, event, code=1)

    def test_initializing_permission_long_background(self):
        self.rows[C]["status"] = "initializing"
        self.write()
        self.start()
        self.tick(120)
        self.assertEqual(self.job()["status"], "starting")
        self.tick(notify=False)
        self.assertEqual(self.job()["status"], "startup")
        self.rows[C].update(status="running", pending=[{}])
        self.tick(900, False)
        self.assertEqual(self.job()["status"], "permission")
        self.rows[C].update(pending=[])
        self.write()
        self.actor(C)
        self.run_cli("progress", self.ticket, "1", "--long")
        self.run_cli("progress", self.ticket, "1", code=1)
        self.tick(2000)
        self.assertEqual(self.job()["status"], "active")
        self.rows[C].update(status="idle", backgroundWork=dict(count=1))
        self.tick()
        self.assertEqual(self.job()["status"], "active")
        self.tick(5000, False)
        self.assertEqual(self.job()["status"], "deadline")
        self.assertEqual(self.calls("send"), 0)

    def test_unknown_no_retry(self):
        self.start()
        (self.root / "unknown").touch()
        self.rows[C]["updatedAt"] = "new"
        self.tick(900)
        self.assertEqual(self.job()["events"]["quiet"]["delivery"], "local")
        self.assertEqual(self.calls("send"), 0)
        self.tick(900)
        self.assertEqual(self.job()["events"]["stalled"]["delivery"], "unknown")
        self.tick()
        self.assertEqual(self.job()["status"], "stalled")
        self.assertEqual(self.calls("send"), 1)
        self.assertEqual(self.calls("usage"), 0)

    def test_crash_between_claim_and_result(self):
        self.start()
        with patch.object(wd.local, "send", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.tick(1800)
        self.assertEqual(self.job()["events"]["stalled"]["delivery"], "unknown")
        self.tick()
        self.assertEqual(self.calls("send"), 0)

    def test_receipt_before_grace(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.sub(None)
        self.tick()
        self.assertEqual(self.job()["status"], "grace")
        self.run_cli("ack", self.ticket)
        self.tick(600)
        self.assertEqual(self.calls("send"), 0)

    def test_recheck_and_consume(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.sub(None)
        self.tick()
        for field, value in (("pending", [{}]), ("alias", Q), ("actual", "running"),
                             ("archived", True), ("archivedAt", "then")):
            self.rows[P][field] = value
            self.tick(120)
            del self.rows[P][field]
        self.tick()  # absent archive field remains unverified
        self.rows[P]["archivedAt"] = None
        self.assertEqual(self.calls("send"), 0)
        self.tick()
        self.tick()
        self.assertEqual(self.calls("send"), 1)
        event = self.job()["events"]["finished"]["id"]
        self.run_cli("consume", self.ticket, "fake", code=1)
        self.actor(Q)
        self.run_cli("consume", self.ticket, event, code=1)
        self.actor(P)
        self.run_cli("consume", self.ticket, event)
        self.run_cli("consume", self.ticket, event, code=1)
        self.run_cli("release", self.ticket, "--confirmed-stopped")
        self.run_cli("consume", self.ticket, event, code=1)

    def test_missing_archived_or_unverified(self):
        self.start()
        archived = self.rows.pop(C)
        archived['archivedAt'] = 'previous'
        (self.root / 'archived').write_text(json.dumps(archived))
        for _ in range(3):
            self.tick()
        self.assertEqual(self.job()['problem'], 'missing-unverified')
        self.sub(None)
        self.tick()
        self.assertEqual(self.calls("send"), 0)

    def test_ack_running_and_no_broadcast(self):
        self.start(notify=False)
        self.run_cli("ack", self.ticket, code=1)
        self.tick(1800)
        self.assertEqual(self.job()["status"], "stalled")
        self.assertEqual(self.calls("send"), 0)

    def test_provider_identity(self):
        ticket = self.run_cli("reserve", "agy/gpt")["round"]
        self.sub()
        self.run_cli("register", ticket, C, code=1)
        self.rows[C]["provider"] = "antigravity/gemini-4-carbon"
        self.write()
        self.run_cli("register", ticket, C, code=1)
        self.rows[C]["provider"] = "antigravity/gpt-6.3-astra"
        self.write()
        self.run_cli("register", ticket, C)
        self.rows[C]["provider"] = "codex/gpt-6.3-astra"
        self.tick(1800)
        self.assertEqual(self.state()["rounds"][ticket]["problem"], "provider")

    def test_accept_role_free_routes_and_refuse_pool_or_syntax_mismatch(self):
        for route, pool, provider in (
            ("agy/gemini", "gemini", "antigravity/gemini-4-carbon"),
            ("agy/claude", "3p", "antigravity/claude-opus-5-5"),
            ("agy/gpt", "3p", "antigravity/gpt-6.3-astra"),
            ("agy/3p", "3p", "antigravity/claude-opus-5-5"),
            ("agy/3p", "3p", "antigravity/gpt-6.3-astra"),
            ("claude", "native", "claude/claude-opus-4-8[1m]"),
            ("deepseek", "native", "deepseek/deepseek-flash"),
            ("gemini", "native", "gemini/auto"),
            ("non-agy", "native", "openrouter/anthropic/claude-3.7-sonnet"),
        ):
            with self.subTest(valid=(route, pool, provider)):
                wd.local.provider(dict(route=route, pool=pool), dict(provider=provider))
        for route, pool, provider in (
            ("agy/gemini", "3p", "antigravity/gemini-4-carbon"),
            ("agy/claude", "gemini", "antigravity/claude-opus-5-5"),
            ("agy/gpt", "3p", "antigravity/claude-opus-5-5"),
            ("agy/claude", "3p", "antigravity/gpt-6.3-astra"),
            ("non-agy", "native", "acp/gemini-3.8-flash"),
            ("non-agy", "native", "constructor/evil"),
            ("codex", "native", "codex/-x"),
        ):
            with self.subTest(invalid=(route, pool, provider)), self.assertRaises(wd.local.Refused):
                wd.local.provider(dict(route=route, pool=pool), dict(provider=provider))


    def test_claim_serializes_ack(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.sub(None)
        self.tick()
        original = wd.local.send
        waiting = []

        def race(*args):
            with self.assertRaises(BlockingIOError):
                with wd.local.lock("transaction", blocking=False):
                    self.fail("receipt lock released before enqueue")
            waiting.append(subprocess.Popen(
                [sys.executable, "-B", wd.__file__, "ack", self.ticket], stdout=subprocess.PIPE))
            return original(*args)

        with patch.object(wd.local, "send", race):
            self.tick(120)
        child, = waiting
        self.assertTrue(json.loads(child.communicate(timeout=8)[0])["ack"])
        self.tick()
        self.assertTrue(self.job()["ack"])
        self.assertEqual(self.calls("send"), 1)

    def test_turn_change_before_consume(self):
        self.start()
        self.tick(1800)
        event = self.job()["events"]["stalled"]["id"]
        self.sub("replacement")
        self.run_cli("consume", self.ticket, event, code=1)
        self.assertNotIn("consumed", self.job()["events"]["stalled"])

    def test_essential_and_release(self):
        self.quota(.1)
        self.run_cli("reserve", "agy/gpt", code=1)
        ticket = self.run_cli("reserve", "agy/gpt", "--essential")["round"]
        self.now += 18000
        self.actor(Q)
        self.run_cli("release", ticket, "--confirmed-stopped", code=1)
        self.assertIn(ticket, self.state()["rounds"])
        self.actor(P)
        self.run_cli("release", ticket, "--confirmed-stopped")
        self.assertNotIn(ticket, self.state()["rounds"])

    def test_subscription_disappears_before_running_list_settles(self):
        self.start()
        self.sub(None)
        self.tick()
        self.assertFalse(self.job().get("obsolete"))
        self.assertIn("problem", self.job())
        self.rows[C]["status"] = "idle"
        self.tick()
        self.tick(120)
        self.assertEqual(self.calls("send"), 1)
        self.run_cli("ack", self.ticket)

    def test_restart_missed_both_completions(self):
        self.start()
        self.sub(None)
        self.timeline("private-new-turn")
        self.rows[C]["status"] = "idle"
        self.tick(3600)
        self.tick(120)
        self.assertEqual(self.calls("send"), 0)
        self.assertTrue(self.job()["obsolete"])
        self.run_cli("ack", self.ticket, code=1)
        self.assertNotIn("private-", json.dumps(self.state()))

    def test_ack_rejection_pins_replacement(self):
        self.start()
        self.sub("replacement")
        self.run_cli("ack", self.ticket, code=1)
        self.assertTrue(self.job()["obsolete"])
        self.sub(None)
        self.rows[C]["status"] = "idle"
        self.write()
        self.run_cli("ack", self.ticket, code=1)

    def test_consume_rejection_pins_replacement(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.sub(None)
        self.tick()
        self.tick(120)
        event = self.job()["events"]["finished"]["id"]
        self.sub("replacement")
        self.run_cli("consume", self.ticket, event, code=1)
        self.sub(None)
        self.run_cli("consume", self.ticket, event, code=1)
        self.assertTrue(self.job()["obsolete"])

    def test_followup_late_metadata_and_missing_proof(self):
        self.timeline("prior")
        self.ticket = self.run_cli("reserve", "codex", "--notify")["round"]
        self.sub("followup")
        self.run_cli("register", self.ticket, C)
        self.tick()
        self.sub(None)
        self.rows[C]["status"] = "idle"
        self.tick()
        self.run_cli("ack", self.ticket, code=1)
        self.timeline("followup")
        self.tick()
        self.run_cli("ack", self.ticket)

    def test_unknown_schema_without_live_subscription(self):
        self.db.execute("DROP TABLE timeline_rows")
        self.start_without_timeline()
        self.sub(None)
        self.rows[C]["status"] = "idle"
        self.tick()
        self.tick(300)
        self.assertEqual(self.calls("send"), 0)
        self.run_cli("ack", self.ticket, code=1)

    def start_without_timeline(self):
        self.ticket = self.run_cli("reserve", "codex", "--notify")["round"]
        self.sub()
        self.run_cli("register", self.ticket, C)

    def test_presence_resets_misses_before_proof(self):
        self.start()
        child = self.rows.pop(C)
        self.tick()
        self.tick()
        self.rows[C] = child
        self.sub(None)
        self.tick()
        self.assertEqual(self.job()["misses"], 0)
        self.sub()
        del self.rows[C]
        self.tick()
        self.assertEqual(self.job()["misses"], 1)
        (self.root / 'archived').write_text(json.dumps(child))
        self.tick()
        self.tick()
        self.assertEqual(self.job()["misses"], 0)
        (self.root / 'archived').unlink()
        self.tick()
        self.assertEqual(self.calls("send"), 0)

    def test_fresh_owner_before_send_and_consume(self):
        self.start()
        original = wd.local.snapshot

        def changing(*args, **kw):
            rows = original(*args, **kw)
            self.rows[P]["backgroundWork"] = {"count": 1}
            self.write()
            return rows

        with patch.object(wd.local, "snapshot", changing):
            self.tick(1800)
        self.assertEqual(self.calls("send"), 0)
        self.rows[P].pop("backgroundWork")
        self.tick()
        event = self.job()["events"]["stalled"]["id"]
        with patch.object(wd.local, "snapshot", changing):
            self.run_cli("consume", self.ticket, event, code=1)
        self.assertNotIn("consumed", self.job()["events"]["stalled"])

    def test_error_background_deadline_and_long_permission(self):
        self.start()
        self.actor(C)
        self.run_cli("progress", self.ticket, "1", "--long")
        self.rows[C]["pending"] = [{}]
        self.tick(300, False)
        self.assertEqual(self.job()["status"], "permission")
        for status in ("error", "closed"):
            self.rows[C].update(status=status, pending=[], backgroundWork={"count": 1})
            self.tick(7200, False)
            self.assertEqual(self.job()["status"], "deadline")

    def test_quota_survives_subscription_read_failure(self):
        doc = usage()
        doc["command"]["data"]["groups"][0]["buckets"][0]["remaining_fraction"] = 0
        (self.root / "quota").write_text(json.dumps(doc))
        (self.home / "finish-subscriptions.json").write_text("invalid")
        self.run_cli("reserve", "agy/gemini", code=1)
        self.sub(None)
        self.quota(.9)
        self.now += 120
        self.assertEqual(self.run_cli("reserve", "agy/gpt", code=1)["blocked"], "cooldown")
        self.assertEqual(self.calls("usage"), 1)
        self.assertFalse(self.state()["rounds"])

    def test_workspace_changed_during_send_check(self):
        self.start()
        original = wd.local.snapshot

        def moving(*args, **kw):
            rows = original(*args, **kw)
            self.rows[P]["workspaceId"] = "other"
            self.write()
            return rows

        with patch.object(wd.local, "snapshot", moving):
            self.tick(1800)
        self.assertEqual(self.calls("send"), 0)

    def test_changed_turn_rejected_even_after_compaction(self):
        self.start()
        with self.db:
            self.db.execute("DELETE FROM timeline_rows")
            self.db.execute("UPDATE timeline_scopes SET min_seq=next_seq")
        self.timeline("replacement")
        self.rows[C]["status"] = "idle"
        self.sub(None)
        self.write()
        self.run_cli("ack", self.ticket, code=1)
        self.assertTrue(self.job()["obsolete"])

    def test_first_observation_after_two_turns(self):
        self.start_without_timeline()
        self.timeline("A")
        self.timeline("B")
        self.sub(None)
        self.rows[C]["status"] = "idle"
        self.tick()
        self.assertTrue(self.job()["obsolete"])
        self.assertEqual(self.calls("send"), 0)

    def test_new_child_with_late_rows_and_nested_scope(self):
        child = self.rows.pop(C)
        self.write()
        self.db.execute("DELETE FROM timeline_scopes")
        self.db.commit()
        self.ticket = self.run_cli("reserve", "codex")["round"]
        self.rows[C] = child
        self.write()
        self.sub()
        self.run_cli("register", self.ticket, C)
        with self.db:
            self.db.execute("INSERT INTO timeline_scopes VALUES(1, ?, NULL, 'new', 2, 1)", (C,))
            self.db.execute("INSERT INTO timeline_scopes VALUES(2, ?, 'nested', 'other', 2, 1)", (C,))
            self.db.execute("INSERT INTO timeline_rows VALUES(1, 1, 'child'), (2, 1, 'nested')")
        self.tick()
        self.sub(None)
        self.rows[C].update(status="idle", updatedAt="new-stamp")
        self.tick()
        self.run_cli("ack", self.ticket)

    def test_missing_requires_successful_subscription_and_confirmation(self):
        self.start()
        del self.rows[C]
        (self.home / "finish-subscriptions.json").write_text("invalid")
        for _ in range(3):
            self.tick()
        self.assertEqual(self.job()["misses"], 0)
        self.assertNotIn("lost", self.job()["events"])
        self.sub()
        self.tick()
        self.tick()
        with patch.object(wd.local, "inspect", side_effect=wd.local.Refused("infrastructure")):
            self.tick()
        self.assertEqual(self.job()["misses"], 2)
        self.assertNotIn("lost", self.job()["events"])
        self.tick()
        self.assertEqual(self.calls("send"), 1)

    def test_newer_list_overrides_initial_missing_in_same_cycle(self):
        self.start()
        second = str(uuid.UUID(int=4))
        other = row(second)
        other.update(labels={LABEL: P, SERVER: "local"}, status="running")
        ticket = self.run_cli("reserve", "codex")["round"]
        subs = self.home / "finish-subscriptions.json"
        subs.write_text(json.dumps(json.loads(subs.read_text()) + [
            dict(id="second", callerAgentId=P, childAgentId=second)]))
        self.rows[second] = other
        self.write()
        self.run_cli("register", ticket, second)
        del self.rows[second]
        self.tick()
        original = wd.local.snapshot

        def reappears(*args, **kw):
            rows = original(*args, **kw)
            self.rows[second] = other
            self.write()
            return rows

        with patch.object(wd.local, "snapshot", reappears):
            self.tick(1800)
        self.assertEqual(self.calls("send"), 1)
        self.assertEqual(self.state()["rounds"][ticket]["misses"], 0)
        del self.rows[second]
        self.tick()
        self.assertEqual(self.state()["rounds"][ticket]["misses"], 1)

    def test_ack_before_timeline_suppresses_later_reminder(self):
        self.start_without_timeline()
        self.sub(None)
        self.run_cli("ack", self.ticket, code=1)
        self.assertFalse(self.job().get("pending_ack"))
        self.rows[C]["status"] = "idle"
        self.write()
        self.actor(Q)
        self.run_cli("ack", self.ticket, code=1)
        self.assertFalse(self.job().get("pending_ack"))
        self.actor(P)
        self.assertEqual(self.run_cli("ack", self.ticket, code=1)["blocked"], "turn-unverified")
        self.assertFalse(self.job()["ack"])
        self.timeline("first")
        self.tick()
        self.tick(180)
        self.assertEqual(self.calls("send"), 0)
        self.assertTrue(self.job().get("pending_ack") or self.job()["ack"])

    def test_finished_event_rejects_changed_terminal_before_timeline(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.sub(None)
        self.tick()
        self.tick(120)
        event = self.job()["events"]["finished"]["id"]
        original = wd.local.snapshot

        def later_terminal(*args, **kw):
            rows = original(*args, **kw)
            self.rows[C]["updatedAt"] = "second-terminal"
            self.write()
            return rows

        with patch.object(wd.local, "snapshot", later_terminal):
            self.run_cli("consume", self.ticket, event, code=1)
        self.run_cli("ack", self.ticket, code=1)
        self.assertFalse(self.job()["ack"])
        self.assertNotIn("consumed", self.job()["events"]["finished"])

    def grace(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.sub(None)
        self.tick()
        self.assertEqual(self.job()["status"], "grace")
        self.assertFalse(self.job()["events"])
        return self.job()["idle_stamp"]

    def test_grace_rejects_changed_status_on_ack(self):
        self.grace()
        self.rows[C]["status"] = "error"
        self.write()
        self.run_cli("ack", self.ticket, code=1)
        self.assertTrue(self.job()["obsolete"])

    def test_grace_rejects_new_idle_on_ack(self):
        self.grace()
        self.rows[C]["updatedAt"] = "later-idle"
        self.write()
        self.run_cli("ack", self.ticket, code=1)
        self.assertTrue(self.job()["obsolete"])

    def test_grace_running_cannot_erase_terminal(self):
        stamp = self.grace()
        self.sub()
        self.rows[C]["status"] = "running"
        self.tick()
        self.assertEqual(self.job()["idle_stamp"], stamp)
        self.assertTrue(self.job()["obsolete"])
        self.rows[C]["status"] = "idle"
        self.write()
        self.run_cli("ack", self.ticket, code=1)

    def test_missing_after_grace_preserves_terminal(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.tick()
        stamp = self.job()["idle_stamp"]
        child = self.rows.pop(C)
        for count in (1, 2, 3):
            self.tick()
            self.assertEqual(self.job()["misses"], count)
        event = self.job()["events"]["lost"]
        self.assertEqual(event["delivery"], "queued")
        self.run_cli("ack", self.ticket, code=1)
        self.run_cli("consume", self.ticket, event["id"])
        self.assertFalse(self.job()["ack"])
        self.assertEqual(self.job()["idle_stamp"], stamp)
        self.rows[C] = dict(child, updatedAt="different-terminal")
        self.tick()
        self.assertTrue(self.job()["obsolete"])
        self.run_cli("ack", self.ticket, code=1)

    def test_missing_cannot_consume_finished_event(self):
        self.start()
        self.rows[C]["status"] = "idle"
        self.tick()
        self.tick(120)
        finished = self.job()["events"]["finished"]["id"]
        del self.rows[C]
        for _ in range(3):
            self.tick()
        self.assertIn("lost", self.job()["events"])
        self.run_cli("consume", self.ticket, finished, code=1)
        self.assertNotIn("consumed", self.job()["events"]["finished"])
        self.assertFalse(self.job()["ack"])

    def second_grace(self):
        self.start()
        agent = str(uuid.UUID(int=4))
        self.ticket = self.run_cli("reserve", "codex", "--notify")["round"]
        subs = self.home / "finish-subscriptions.json"
        subs.write_text(json.dumps(json.loads(subs.read_text()) + [
            dict(id="other", callerAgentId=P, childAgentId=agent)]))
        self.rows[agent] = dict(row(agent), labels={LABEL: P, SERVER: "local"})
        self.write()
        self.run_cli("register", self.ticket, agent)
        self.tick()
        self.assertEqual(self.job()["status"], "grace")
        return self.rows.pop(agent)

    def test_other_send_recheck_invalidates_cached_missing_job(self):
        child = self.second_grace()
        self.tick()
        original = wd.local.snapshot

        def reappears(*args, **kw):
            rows = original(*args, **kw)
            self.rows[child["id"]] = dict(child, updatedAt="later")
            self.rows[P]["backgroundWork"] = {"count": 1}  # refuse the other send
            self.write()
            return rows

        with patch.object(wd.local, "snapshot", reappears):
            self.tick(1800)
        self.rows[child["id"]] = child
        self.write()
        self.run_cli("ack", self.ticket, code=1)
        self.assertTrue(self.job()["obsolete"])
        self.assertFalse(self.job()["ack"])

    def test_other_archive_recheck_prevents_later_lost(self):
        child = self.second_grace()
        first = self.rows.pop(C)
        self.tick()
        self.tick()
        archive = self.root / "archived"
        archive.write_text(json.dumps(dict(child, archivedAt="then", updatedAt="later")))
        self.tick()
        archive.unlink()
        self.rows[C] = first
        for _ in range(3):
            self.tick()
        self.assertTrue(self.job()["obsolete"])
        self.assertNotIn("lost", self.job()["events"])
        self.assertEqual(self.calls("send"), 1)  # only the first child's lost event

    def test_failed_registration_keeps_other_terminal_change(self):
        self.grace()
        other = self.run_cli("reserve", "codex")["round"]
        self.rows[C]["status"] = "error"
        self.write()
        self.run_cli("register", other, Q, code=1)
        self.assertNotIn("child", self.state()["rounds"][other])
        self.assertTrue(self.job()["obsolete"])
