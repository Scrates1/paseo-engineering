"""Offline quota protocol. Each read builds a new command context and reopens the device cache."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path
from unittest.mock import patch

from test_flow import flow

cache = flow.quota_cache
STATUS = Path(flow.__file__).with_name("quota_status.py").resolve()
AGY = "antigravity"
KEY = (AGY, "gemini")


class DeviceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), PASEO_HOME=str(self.home), PASEO_HOST="",
                         ANTIGRAVITY_HOME=str(self.home), CODEX_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.time = datetime.now(timezone.utc).replace(microsecond=0)
        clock = patch.object(cache, "now", lambda: self.time)
        clock.start()
        self.addCleanup(clock.stop)
        self.calls = []
        self.device = cache.Device(None, flow.evidence)
        self.reply = [self.report()]

    def report(self, primary=0, secondary=0, third=50):
        limits = [("gemini-weekly", primary, 7200), ("gemini-5h", secondary, 1800), ("3p-weekly", third, 3600)]
        windows = [dict(id=key, remainingPct=pct, resetsAt=(self.time + timedelta(seconds=seconds)).isoformat())
                   for key, pct, seconds in limits if pct is not None]
        stamp = self.time.isoformat()
        return dict(sourceId=AGY, id="antigravity:PRIVATE", account=dict(label="PERSONAL"),
                    successfulAt=stamp, fetchedAt=stamp, report=dict(status="available", windows=windows))

    def read(self, *args):
        self.calls.append(args)
        if args[:2] == ("usage", "inspect"):
            return self.reply[0] if self.reply else None
        return self.reply

    def query(self, refresh=False, *, routes=(KEY,)):
        device = cache.Device(None, flow.evidence)
        return flow.device_read(device, self, routes, refresh=refresh)

    def state(self):
        device = cache.Device(None, flow.evidence)
        device.load()
        return device.view(*KEY, self.time)["state"]

    def login(self):
        flow.write_private(self.home / "antigravity-oauth-token", "synthetic")

    def test_offline_read_and_restart(self):
        self.assertEqual(self.query()[KEY]["state"], "exhausted")
        path = self.device.path
        modified = path.stat().st_mtime_ns
        self.time += timedelta(minutes=45)
        for _ in range(100):
            self.assertEqual(self.query()[KEY]["state"], "exhausted")
        self.assertEqual(self.calls, [("usage",)])
        self.assertEqual(modified, path.stat().st_mtime_ns)
        for secret in ("PRIVATE", "PERSONAL", str(self.home)):
            self.assertNotIn(secret, path.read_text())
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        view = subprocess.check_output([sys.executable, "-I", "-B", str(STATUS), "--json"], cwd=self.home)
        result = json.loads(view)
        self.assertEqual(result["version"], 1)
        gemini, third = result["pools"]
        self.assertEqual(set(gemini), {"source", "pool", "state", "fetchedAt", "expiresAt"})
        self.assertEqual(gemini["state"], "exhausted")
        self.assertEqual(gemini["expiresAt"], cache.utc(self.time + timedelta(minutes=75)))
        self.assertEqual(third["state"], "available")

    def test_new_zero_does_not_erase_sibling_or_license_fallback(self):
        self.reply = [self.report(0, 50)]
        self.query()
        self.time += timedelta(seconds=1)
        self.reply = [self.report(None, 0)]
        self.assertFalse(self.query(True))
        self.time += timedelta(seconds=1)
        self.reply = [self.report(50, None)]
        self.assertFalse(self.query(True))
        self.assertEqual(self.state(), "exhausted")
        self.time += timedelta(seconds=1)
        self.reply = [self.report(100, 100)]
        self.assertEqual(self.query(True)[KEY]["state"], "available")

    def test_force_rejects_replay_conflict_older_account_and_failure(self):
        self.query()
        for reply in (self.reply, [self.report(50, 50)], [], None):
            self.reply = reply
            self.assertFalse(self.query(True))
            self.assertEqual(self.state(), "exhausted")
        self.time += timedelta(seconds=1)
        self.reply = [dict(self.report(50, 50), account=dict(label="OTHER"))]
        self.assertFalse(self.query(True))
        self.assertEqual(self.state(), "unknown")
        self.time += timedelta(seconds=1)
        self.reply = [self.report(50, 50)]
        self.assertNotIn(KEY, self.query(True))
        self.assertEqual(self.calls.count(("usage", "--refresh")), 6)

    def test_bad_refresh_never_hides_binding_zero(self):
        self.query()
        self.time += timedelta(seconds=1)
        row = self.report(80, 70)
        for candidate in (dict(row, report={"status": "not_fetched"}, fetchedAt=None),
                          dict(row, fetchedAt="bad"), dict(row, successfulAt=None),
                          dict(row, id="another", report={"status": "error"})):
            self.reply = [candidate]
            self.assertFalse(self.query(True))
            self.assertEqual(self.state(), "exhausted")
            self.assertEqual(self.query()[KEY]["state"], "exhausted")
        self.assertEqual(self.calls.count(("usage",)), 1)

    def test_elapsed_sibling_allows_exclusion_only(self):
        self.reply = [self.report(0, 80)]
        self.reply[0]["report"]["windows"][1]["resetsAt"] = (self.time - timedelta(seconds=1)).isoformat()
        self.assertFalse(self.query(True))
        self.assertEqual(self.state(), "exhausted")
        self.time += timedelta(seconds=1)
        self.reply = [self.report(60, 0)]
        self.reply[0]["report"]["windows"][0]["resetsAt"] = (self.time - timedelta(seconds=1)).isoformat()
        self.assertFalse(self.query(True))
        self.time += timedelta(hours=1)
        self.assertEqual(self.state(), "exhausted")

    def replay_after_backoff(self, expected):
        read = self.read
        with patch.object(self, "read", lambda *args: None if "inspect" in args else read(*args)):
            for seconds in (0, 31, 32, 33):
                self.time += timedelta(seconds=seconds)
                self.assertEqual(self.query()[KEY]["state"], expected)
                self.assertEqual(self.state(), expected)
            self.assertFalse(self.query(True))
            self.assertEqual(self.state(), expected)

    def test_logout_and_failed_inspect_cannot_rebind_old_report(self):
        self.login()
        self.time += timedelta(seconds=10)
        self.reply = [self.report(80, 60)]
        self.assertEqual(self.query()[KEY]["state"], "available")
        self.time += timedelta(seconds=1)
        (self.home / "antigravity-oauth-token").unlink()
        self.replay_after_backoff("unknown")
        self.time += timedelta(seconds=1)
        self.reply = [self.report(80, 60)]
        self.assertEqual(self.query(True)[KEY]["state"], "available")

    def test_account_switch_rejects_old_account_after_successive_failures(self):
        self.reply = [self.report(80, 60)]
        self.assertEqual(self.query()[KEY]["state"], "available")
        original = self.reply
        self.time += timedelta(seconds=1)
        self.reply = [dict(self.report(), id="newB")]
        self.assertFalse(self.query(True))
        self.reply = original
        self.replay_after_backoff("exhausted")
        self.time += timedelta(seconds=1)
        self.reply = [dict(self.report(80, 60), id="newB")]
        self.assertEqual(self.query(True)[KEY]["state"], "available")

    def test_account_change_to_unconfirmed_positive_requires_live_recheck(self):
        self.reply = [self.report(80, 60)]
        self.query()
        original = self.reply
        self.time += timedelta(seconds=1)
        self.reply = [dict(self.report(50, 60), id="newB")]
        self.assertFalse(self.query(True))
        self.reply = original
        self.replay_after_backoff("unknown")

    def advance(self, row):
        self.time += timedelta(seconds=1)
        self.reply = [dict(row, fetchedAt=self.time.isoformat(), successfulAt=self.time.isoformat())]
        return self.query(True)

    def test_returning_account_must_recheck_each_depleted_window(self):
        self.query()
        # Same report ID and label, distinct account key inside the descriptor.
        other = dict(self.report(60, 70), account=dict(label="PERSONAL", key="SECOND"))
        self.assertFalse(self.advance(other))
        self.assertEqual(self.state(), "unknown")
        self.assertEqual(self.advance(other)[KEY]["state"], "available")
        self.assertNotIn("SECOND", self.device.path.read_text())
        for row in (self.report(None, 80), self.report(70, None), self.report(None, 80)):
            self.assertFalse(self.advance(row))
            self.assertEqual(self.state(), "exhausted")
        self.assertEqual(self.advance(self.report(60, 70))[KEY]["state"], "available")

    def test_switch_does_not_require_an_unrelated_pool_on_either_account(self):
        first = self.report(0, 60, None)
        other = dict(self.report(80, 50, 33), id="other")
        self.assertEqual(self.advance(first)[KEY]["state"], "exhausted")
        self.assertFalse(self.advance(other))
        self.assertEqual(self.advance(other)[KEY]["state"], "available")
        for _ in range(3):
            self.advance(first)
            self.assertEqual(self.query()[KEY]["state"], "exhausted")
        self.assertEqual(self.advance(first)[KEY]["state"], "exhausted")

    def test_switch_away_from_depleted_third_party_pool_to_gemini_only(self):
        third = (AGY, "3p")
        first = self.report(80, 60, 0)
        other = dict(self.report(80, 60, None), id="other")
        self.assertEqual(self.advance(first)[third]["state"], "exhausted")
        self.assertFalse(self.advance(other))
        self.assertEqual(self.advance(other)[KEY]["state"], "available")
        self.assertEqual(self.query(routes=[third])[third]["state"], "unknown")
        self.assertFalse(self.advance(self.report(80, 60, None)))
        self.assertEqual(self.query(routes=[third])[third]["state"], "exhausted")

    def test_third_party_only_account_cannot_supply_gemini_evidence(self):
        self.query()
        other = dict(self.report(None, None, 50), id="other")
        self.assertFalse(self.advance(other))
        self.assertNotIn(KEY, self.advance(other))
        self.assertEqual(self.state(), "unknown")
        for _ in range(2):
            self.assertFalse(self.advance(self.report(None, 70)))
            self.assertEqual(self.state(), "exhausted")

    def test_invalid_reset_cannot_replace_account(self):
        self.reply = [self.report(0, 80)]
        self.query()
        error = dict(code="quota_exhausted", pool="gemini", resetsAt="not-a-date")
        for row in (dict(self.report(), report=dict(status="error", error=error)),
                    self.report(50, 50, 60)):
            changed = dict(row, id="B")
            if len(changed["report"].get("windows", [])) == 3:
                changed["report"]["windows"][0]["resetsAt"] = "malformed"
            self.assertFalse(self.advance(changed))
            self.assertEqual(self.state(), "exhausted")
            for _ in range(2):
                self.assertFalse(self.advance(self.report(None, 70)))
                self.assertEqual(self.state(), "exhausted")

    def test_login_rotation_preserves_only_matching_zero_guards(self):
        self.query()
        self.time += timedelta(seconds=10)
        self.login()
        self.assertFalse(self.advance(self.report(None, 60)))
        self.assertEqual(self.state(), "exhausted")
        self.login()
        self.assertFalse(self.advance(dict(self.report(60, 50), accountId="another")))
        self.assertEqual(self.state(), "unknown")
        self.assertEqual(self.advance(dict(self.report(60, 50), accountId="another"))[KEY]["state"], "available")
        self.assertFalse(self.advance(self.report(60, None)))
        self.assertEqual(self.state(), "exhausted")

    def test_duplicate_report_preserves_identical_public_and_scheduling_exclusions(self):
        # Keep the simulated clock behind the separate Fleet process.
        self.time -= timedelta(seconds=10)
        self.reply = [self.report()]
        self.query()
        self.time += timedelta(seconds=2)
        self.reply = [self.report(50, 50), dict(self.report(50, 50), id="B")]
        self.assertFalse(self.query(True))
        current = self.query()[KEY]
        public = json.loads(subprocess.check_output([sys.executable, "-I", "-B", str(STATUS), "--json"]))
        row = public["pools"][0]
        self.assertEqual(current["state"], "exhausted")
        self.assertEqual(row["state"], current["state"])
        self.assertEqual(row["expiresAt"], current["expiresAt"])

    def test_inactive_limits_expire_and_cannot_be_copied_to_another_device(self):
        self.query()
        other = dict(self.report(60, 60), id="other")
        self.advance(other)
        device = cache.Device(None, flow.evidence)
        device.load()
        self.assertEqual(len(device.records[AGY]["guards"]), 1)
        copy = self.home / "second"
        copy.mkdir()
        second = cache.Device(copy, flow.evidence)
        second.root.mkdir(mode=0o700)
        flow.write_private(second.path, self.device.path.read_text())
        second.load()
        self.assertFalse(second.records)
        self.time += timedelta(seconds=1800)
        self.advance(dict(self.report(60, 60), id="other"))
        device.load()
        saved = next(iter(device.records[AGY]["guards"].values()))
        self.assertEqual([w["id"] for w in saved["gemini"]["windows"]], ["gemini-weekly"])
        self.time += timedelta(seconds=5400)
        self.advance(dict(self.report(60, 60), id="other"))
        device.load()
        self.assertFalse(device.records[AGY]["guards"])

    def mixed(self, kind, remaining):
        row = dict(self.report(remaining, 60, 50), id="B")
        windows = row["report"]["windows"]
        sibling = windows[-1]
        if kind == "absent":
            windows.pop()
        elif kind == "flag":
            sibling.update(disabled=True, remainingPct=None)
        elif kind == "label":
            sibling.update(label="3p · Disabled", remainingPct=None)
        elif kind in ("elapsed", "partial"):
            index = 1 if kind == "partial" else 2
            windows[index]["resetsAt"] = (self.time - timedelta(seconds=1)).isoformat()
        elif kind == "conflict":
            sibling.update(disabled=True)
        elif kind == "duplicate":
            windows.append(dict(sibling))
        elif kind == "malformed":
            windows[1]["resetsAt"] = "not-a-time"
        return row

    def switch_path(self, kind, *, ordinary, rotate, remaining):
        self.reply = [self.report(80 if remaining == 0 else 0, 60, 50)]
        self.query(True)
        self.time += timedelta(seconds=122)
        if rotate:
            self.login()
        incoming = self.mixed(kind, remaining)
        if not ordinary:
            self.assertNotIn(KEY, self.advance(incoming))
            return
        self.reply = [incoming]
        original = self.read

        def read(*args):
            if "inspect" in args:
                self.calls.append(args)
                self.time += timedelta(seconds=1)
                return dict(self.report(None, 70, None), id="B")
            return original(*args)

        with patch.object(self, "read", read):
            # The 3p report is due even when A still has a binding Gemini zero.
            self.query(routes=[KEY, (AGY, "3p")])
        self.assertEqual(self.calls[-1], ("usage", "inspect", "B", "--refresh"))

    def test_all_ingress_paths_keep_weekly_zero_before_partial_refresh(self):
        for kind, ordinary, rotate in product(("absent", "flag", "label", "elapsed", "partial"), (0, 1), (0, 1)):
            home = self.home / (kind + str(ordinary) + str(rotate))
            home.mkdir()
            with self.subTest(path=home.name), patch.dict(os.environ, PASEO_HOME=str(home)):
                self.switch_path(kind, ordinary=ordinary, rotate=rotate, remaining=0)
                self.assertEqual(self.state(), "exhausted")
                for _ in range(2):
                    self.assertNotIn(KEY, self.advance(dict(self.report(None, 60, None), id="B")))
                    self.assertEqual(self.state(), "exhausted")
                self.assertEqual(self.advance(dict(self.report(30, 60, None), id="B"))[KEY]["state"], "available")

    def test_neutral_sibling_does_not_veto_account_recovery(self):
        for kind, ordinary, rotate in product(("absent", "flag", "label", "elapsed"), (0, 1), (0, 1)):
            home = self.home / (kind + str(ordinary) + str(rotate))
            home.mkdir()
            with self.subTest(path=home.name), patch.dict(os.environ, PASEO_HOME=str(home)):
                self.switch_path(kind, ordinary=ordinary, rotate=rotate, remaining=30)
                self.assertEqual(self.advance(self.mixed(kind, 30))[KEY]["state"], "available")
                self.assertEqual(self.state(), "available")
                self.assertNotIn(KEY, self.advance(self.report(None, 70)))
                self.assertEqual(self.state(), "exhausted")

    def test_structural_error_cannot_switch_but_unique_zero_still_binds_on_return(self):
        for kind in ("duplicate", "conflict", "malformed"):
            home = self.home / kind
            home.mkdir()
            with self.subTest(kind=kind), patch.dict(os.environ, PASEO_HOME=str(home)):
                self.reply = [self.report(0, 60, None)]
                self.query(True)
                self.assertFalse(self.advance(self.mixed(kind, 0)))
                device = cache.Device(None, flow.evidence)
                device.load()
                self.assertEqual(device.records[AGY]["account"], cache.account(self.report()))
                for _ in range(2):
                    self.assertNotIn(KEY, self.advance(dict(self.report(None, 70, None), id="B")))
                    self.assertEqual(self.state(), "exhausted")

    def test_untrusted_reports_cannot_plant_an_account_exclusion(self):
        for kind in ("time", "future", "duplicate", "contradiction", "failure"):
            home = self.home / kind
            home.mkdir()
            with self.subTest(kind=kind), patch.dict(os.environ, PASEO_HOME=str(home)):
                self.reply = [self.report(60, 60, None)]
                self.query(True)
                self.time += timedelta(seconds=1)
                row = self.mixed("absent", 0)
                if kind == "time":
                    row["fetchedAt"] = (self.time - timedelta(seconds=5)).isoformat()
                elif kind == "future":
                    row["successfulAt"] = (self.time + timedelta(seconds=5)).isoformat()
                elif kind == "duplicate":
                    row["report"]["windows"].append(dict(row["report"]["windows"][0], remainingPct=80))
                elif kind == "contradiction":
                    row["report"]["windows"][0].update(usedPct=10)
                else:
                    row["error"] = "failed"
                self.reply = [row]
                self.assertFalse(self.query(True))
                other = dict(self.report(None, 70, None), id="B")
                self.advance(other)
                self.assertEqual(self.advance(other)[KEY]["state"], "available")

    def test_expiry_and_login_refresh_the_exact_report(self):
        self.query()
        self.time += timedelta(seconds=121)
        other = (AGY, "3p")
        self.assertEqual(self.query(routes=[KEY, other])[other]["state"], "unknown")
        self.assertEqual(self.calls[-1], ("usage", "inspect", "antigravity:PRIVATE", "--refresh"))
        self.assertEqual(self.state(), "exhausted")
        self.login()
        self.assertEqual(self.state(), "unknown")
        self.reply = [self.report(70, 80)]
        self.assertEqual(self.query()[KEY]["state"], "available")
        self.assertEqual(self.calls[-1][1], "inspect")
        self.assertEqual(self.calls.count(("usage", "--refresh")), 0)

    def test_first_read_after_login_cannot_adopt_old_daemon_report(self):
        self.time -= timedelta(minutes=1)
        self.reply = [self.report()]
        self.time += timedelta(minutes=2)
        self.login()
        self.assertEqual(self.query()[KEY]["state"], "unknown")
        self.assertEqual(self.calls[-1][1], "inspect")

    def test_login_during_request_and_clock_rollback(self):
        self.query()
        self.time -= timedelta(seconds=1)
        self.assertEqual(self.state(), "unknown")
        with self.assertRaises(ValueError):
            self.query(True)
        self.time += timedelta(seconds=2)
        self.reply = [self.report(70, 80)]

        def change(*args):
            self.login()
            return self.reply

        with patch.object(self, "read", change), self.assertRaises(ValueError):
            self.query(True)
        self.assertEqual(self.state(), "unknown")

    def test_duplicate_source_corrupt_file_and_retry_bound(self):
        self.reply *= 2
        for _ in range(5):
            self.assertEqual(self.query()[KEY]["state"], "unknown")
        self.assertEqual(len(self.calls), 1)
        flow.write_private(self.device.path, "{")
        self.assertEqual(self.state(), "unknown")
        self.reply = [self.report()]
        self.assertEqual(self.query()[KEY]["state"], "exhausted")

    @unittest.skipUnless(os.name == "posix", "POSIX links")
    def test_redirected_file_is_never_read_or_replaced(self):
        self.device.root.mkdir(mode=0o700)
        target = self.home / "external"
        flow.write_private(target, "untouched")
        self.device.path.symlink_to(target)
        with self.assertRaises(ValueError):
            self.query()
        self.assertEqual(target.read_text(), "untouched")

    def test_valid_zero_expires_only_at_last_reset_and_failure_backs_off(self):
        self.query()
        self.time += timedelta(seconds=7200)
        self.assertEqual(self.state(), "unknown")
        for _ in range(10):
            self.assertEqual(self.query()[KEY]["state"], "unknown")
        self.assertEqual(self.calls.count(("usage", "inspect", "antigravity:PRIVATE", "--refresh")), 1)
        self.time += timedelta(seconds=31)
        self.reply = [self.report(50, 50)]
        self.assertEqual(self.query()[KEY]["state"], "available")

    def test_concurrent_cold_misses_coalesce(self):
        script = """
from types import SimpleNamespace
from test_quota_cache import DeviceTest, KEY, cache, flow, datetime, timezone
def read(*args):
    print('read')
    t = DeviceTest()
    t.time = datetime.now(timezone.utc)
    return [t.report()]
d = cache.Device(None, flow.evidence)
assert flow.device_read(d, SimpleNamespace(read=read), [KEY], refresh=False)[KEY]['state'] == 'exhausted'
"""
        jobs = [subprocess.Popen([sys.executable, "-B", "-c", script], cwd=Path(__file__).parent,
                                 stdout=subprocess.PIPE) for _ in range(6)]
        output = [job.communicate(timeout=20)[0] for job in jobs]
        self.assertTrue(all(job.returncode == 0 for job in jobs))
        self.assertEqual(output.count(b"read\n"), 1)

    def test_dynamic_providers_claude_credentials_and_63_pool_cap(self):
        # Claude monitors CLAUDE_CONFIG_DIR/.credentials.json, never ~/.claude.json.
        claude_dir = self.home / "claude-cfg"
        claude_dir.mkdir()
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(claude_dir)):
            k1 = cache.device_key(self.home, "claude")
            flow.write_private(self.home / ".claude.json", "ui-state")
            self.assertEqual(cache.device_key(self.home, "claude"), k1)
            flow.write_private(claude_dir / ".credentials.json", "token")
            self.assertNotEqual(cache.device_key(self.home, "claude"), k1)
        # Dynamic source (copilot) has modified=0 so fresh 0% reports are never false-rejected.
        flow.write_private(self.home / "server-id", "srv-1")
        _, copilot_mod = cache.device_key(self.home, "copilot")
        self.assertEqual(copilot_mod, 0)
        stamp = self.time.isoformat()
        reset = (self.time + timedelta(hours=2)).isoformat()
        copilot_entry = dict(sourceId="copilot", id="copilot:local", fetchedAt=stamp, successfulAt=stamp,
                             report=dict(status="available", windows=[
                                 dict(id="premium_interactions", remainingPct=0, resetsAt=reset)]))
        self.reply = [copilot_entry]
        self.assertEqual(self.query(routes=[("copilot", "copilot")])[("copilot", "copilot")]["state"], "exhausted")
        # 63-pool cap: active routes admitted ahead of 70 synthetic daemon spam entries.
        spam = [dict(sourceId=f"p{i:02d}", id=f"p{i:02d}:local", fetchedAt=stamp, successfulAt=stamp,
                     report=dict(status="available", windows=[dict(id="weekly", remainingPct=50, resetsAt=reset)]))
                for i in range(70)]
        z_route = dict(sourceId="zroute", id="zroute:local", fetchedAt=stamp, successfulAt=stamp,
                       report=dict(status="available", windows=[dict(id="weekly", remainingPct=0, resetsAt=reset)]))
        self.reply = spam + [z_route]
        fresh_home = self.home / "cap-test"
        fresh_home.mkdir()
        with patch.dict(os.environ, PASEO_HOME=str(fresh_home)):
            dev = cache.Device(fresh_home, flow.evidence)
            # Read-only view/due on unrecorded sources must not consume cap slots.
            self.assertEqual(dev.view("unknown_src", "unknown_src", self.time)["state"], "unknown")
            self.assertFalse(dev.due("deepseek", "deepseek", self.time))
            self.assertEqual(dev.view("deepseek", "deepseek", self.time)["state"], "unknown")
            self.assertEqual(dev.update("deepseek", []), {})
            with self.assertRaises(ValueError):
                dev.identify({}, dict(sourceId="deepseek", id="ds:1", fetchedAt=stamp, successfulAt=stamp),
                             started=None, expected=None, at=self.time)
            flow.device_read(dev, self, [("zroute", "zroute")], refresh=True)
            pub = dev.public()
            self.assertEqual(len(pub["pools"]), cache.MAX_CACHE_POOLS)
            self.assertTrue(any(r["source"] == "zroute" and r["state"] == "exhausted" for r in pub["pools"]))
            self.assertNotIn("deepseek", dev.records)
