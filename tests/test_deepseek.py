"""Disposable credentials, transport and daemon. Never query a real account."""

import io
import json
import os
import ssl
import subprocess
import sys
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

from test_review_policy import ReviewFixture, active_profiles, flow, REVIEWER

adapter = flow._load_helper("deepseek_quota")
assessment = flow._load_helper("worker_assessment")
status = flow._load_helper("quota_status")
cache = flow.quota_cache
FLASH = dict(id="flash", provider="deepseek", model="deepseek-flash", thinkingOptionId="high")
OK = b'{"is_available":true,"balance_infos":[{"total_balance":"987.65","account":"PRIVATE"}]}'


@unittest.skipUnless(os.name == "posix", "requires POSIX credential guarantees")
class BalanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.time = datetime.now(timezone.utc).replace(microsecond=0)
        self.key = self.home / ".config/deepseek/api-key"
        flow.write_private(self.key, "fixture-key\n")
        self.start(patch.dict(os.environ, HOME=str(self.home), PASEO_HOME=str(self.home), PASEO_HOST="",
                              HTTPS_PROXY="https://proxy.example.com", SSLKEYLOGFILE=str(self.home / "tls")))
        self.start(patch.object(cache, "now", lambda: self.time))
        self.transport = self.start(patch.object(adapter.http.client, "HTTPSConnection"))
        self.conn = self.transport.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.length = 0
        self.response.read.return_value = OK
        self.device = cache.Device(None, flow.evidence)
        self.balance = adapter.Balance(flow, self.device)

    def start(self, obj):
        self.addCleanup(obj.stop)
        return obj.start()

    def state(self):
        return adapter.Balance(flow, cache.Device(None, flow.evidence)).view()["state"]

    def due(self):
        record = self.balance.load(self.balance.current())
        return self.balance.due(record, manual=False)

    def test_direct_request_anonymous_projection_restart_and_expiry(self):
        cli = [sys.executable, "-I", "-B", status.__file__, "--json"]
        self.assertEqual(json.loads(subprocess.check_output(cli))["pools"][0]["state"], "unknown")
        self.assertFalse(self.device.root.exists())
        self.balance.refresh()
        args, kwargs = self.transport.call_args
        self.assertEqual(args, ("api.deepseek.com",))
        self.assertTrue(kwargs["context"].check_hostname)
        self.assertEqual(kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertFalse((self.home / "tls").exists())
        self.conn.request.assert_called_once_with("GET", "/user/balance",
                                                 headers={"Authorization": "Bearer fixture-key"})
        self.conn.close.assert_called_once()
        with patch.object(adapter.os, "read", side_effect=AssertionError):
            row = self.balance.view()
        self.assertEqual(row, dict(source="deepseek", pool="deepseek", state="available",
                                   fetchedAt=cache.utc(self.time),
                                   expiresAt=cache.utc(self.time + timedelta(seconds=self.device.ttl))))
        self.assertEqual(json.loads(subprocess.check_output(cli)), dict(version=1, pools=[row]))
        self.assertEqual(self.balance.path.stat().st_mode & 0o777, 0o600)
        for forbidden in ("fixture-key", "PRIVATE", "987.65", "balance_infos", str(self.home)):
            self.assertNotIn(forbidden, self.balance.path.read_text() + json.dumps(row))
        self.time += timedelta(seconds=self.device.ttl)
        self.assertEqual(self.state(), "unknown")
        self.assertTrue(self.due())
        self.transport.assert_called_once()

    def test_cooldown_survives_expiry_and_failed_manual_recheck(self):
        self.response.read.return_value = b'{"is_available":false}'
        self.balance.refresh()
        self.assertEqual(self.state(), "exhausted")
        self.time += timedelta(days=30)
        self.assertEqual(self.state(), "unknown")
        self.assertEqual(self.balance.dispatch_view()["state"], "exhausted")
        self.assertIsNone(self.balance.dispatch_view()["expiresAt"])
        self.assertFalse(self.due())
        self.response.status = 429
        self.balance.refresh()
        self.balance.refresh()
        self.assertEqual(self.transport.call_count, 2)
        self.assertEqual(self.balance.dispatch_view()["state"], "exhausted")
        self.time += cache.BACKOFF
        self.assertFalse(self.due())
        self.response.status = 200
        self.response.read.return_value = OK
        self.balance.refresh()
        self.assertEqual(self.state(), "available")
        self.assertEqual(self.balance.dispatch_view()["state"], "available")
        self.time += timedelta(seconds=self.device.ttl)
        self.assertEqual(self.balance.dispatch_view()["state"], "unknown")

    def test_bad_responses_revoke_positive_and_back_off(self):
        self.balance.refresh()
        for code, data in [(302, OK), (307, OK), (401, OK), (500, OK), (200, b"[]"),
                           (200, b'{"is_available":true,"is_available":false}'),
                           (200, b'{"is_available":true,"x":NaN}'), (200, OK + b" " * 65536),
                           (200, b'{"is_available":"true"}'), (200, b'{"is_available":1}'),
                           (200, b'{"is_available":null}'), (200, b'{}'), (200, b'\xff')]:
            self.response.status = code
            self.response.read.return_value = data
            count = self.transport.call_count
            self.balance.refresh()
            self.balance.refresh()
            self.assertEqual(self.transport.call_count, count + 1)
            self.assertEqual(self.state(), "unknown")
            self.assertFalse(self.due())
            self.time += cache.BACKOFF
            self.assertTrue(self.due())

    def test_path_components_links_owner_modes_special_files_and_header_injection(self):
        for path in (self.key, self.key.parent, self.key.parent.parent, self.home):
            alias = path.with_name("moved")
            if path == self.home:
                alias = self.home / "alias"
                alias.symlink_to(self.home)
                with patch.dict(os.environ, HOME=str(alias)):
                    self.balance.refresh()
                alias.unlink()
                continue
            path.rename(alias)
            path.symlink_to(alias)
            self.balance.refresh()
            self.assertIsNone(self.balance.view())
            path.unlink()
            alias.rename(path)
        os.link(self.key, self.home / "hard")
        self.balance.refresh()
        (self.home / "hard").unlink()
        with patch.object(os, "getuid", return_value=os.getuid() + 1):
            self.balance.refresh()
        for mode in (0o400, 0o644, 0o700, 0o660, 0o4600):
            self.key.chmod(mode)
            self.balance.refresh()
        self.key.unlink()
        os.mkfifo(self.key)
        self.balance.refresh()
        self.key.unlink()
        for text in ("", "value\r\nOther: header", "a" * 4097, "two words", "a\nb"):
            flow.write_private(self.key, text)
            self.balance.refresh()
        self.transport.assert_not_called()

    def test_midflight_rotation_device_change_and_credential_renewal(self):
        def rotate(_):
            flow.write_private(self.key, "other")
            return OK

        self.response.read.side_effect = rotate
        self.balance.refresh()
        self.assertEqual(self.state(), "unknown")
        self.assertNotIn("available", self.balance.path.read_text())
        self.response.read.side_effect = None
        self.balance.refresh()
        self.assertEqual(self.state(), "available")
        flow.write_private(self.home / "server-id", "next-device")
        self.assertEqual(self.state(), "unknown")
        self.response.read.return_value = b'{"is_available":false}'
        self.balance.refresh()
        self.assertFalse(self.due())
        flow.write_private(self.key, "rotated")
        self.assertTrue(self.due())
        self.assertEqual(self.balance.dispatch_view()["state"], "unknown")
        self.key.unlink()
        self.assertIsNone(self.balance.view())
        self.assertIsNone(self.balance.dispatch_view())

    def race_write(self, target, emit=lambda action: None):
        """Queue B after A's last binding check but before its actual rename."""
        replace, lock = os.replace, flow.ledger_lock
        rotated, queued = Event(), Event()

        def response(_):
            if rotated.is_set():
                emit("TakeOver")
                return b'{"is_available":false}'
            return OK

        self.response.read.side_effect = response

        def intercept(src, dst):
            if Path(dst) == self.balance.path and not rotated.is_set():
                if json.loads(Path(src).read_bytes())["balance"]["state"] == "available":
                    emit("Begin")
                    flow.write_private(target, "replacement")
                    emit("Rotate")
                    rotated.set()
                    self.assertTrue(queued.wait(10))
            replace(src, dst)

        @contextmanager
        def observe(root):
            waiter = rotated.is_set()
            if waiter:
                emit("Queue")
                queued.set()
            with lock(root):
                yield
                if not waiter:
                    emit("Discard")
                    self.assertNotIn("available", self.balance.path.read_text())
                    self.assertEqual(self.state(), "unknown")

        with patch.object(os, "replace", intercept), patch.object(flow, "ledger_lock", observe):
            with ThreadPoolExecutor(max_workers=2) as pool:
                writer = pool.submit(self.balance.refresh)
                self.assertTrue(rotated.wait(10))
                other = adapter.Balance(flow, cache.Device(None, flow.evidence))
                waiter = pool.submit(other.refresh)
                writer.result(timeout=15)
                waiter.result(timeout=15)
        self.assertEqual(self.transport.call_count, 2)
        self.assertEqual(self.state(), "exhausted")
        emit("Success")

    def test_key_change_during_atomic_write_keeps_waiting_refresh(self):
        self.race_write(self.key)

    def test_device_change_during_atomic_write_keeps_waiting_refresh(self):
        self.race_write(self.home / "server-id")

    def test_expired_or_corrupt_concurrent_write_cannot_satisfy_manual_refresh(self):
        lock = flow.ledger_lock

        @contextmanager
        def expire(root):
            with lock(root):
                if state == "corrupt":
                    flow.write_private(self.balance.path, "{}")
                else:
                    self.balance.save(self.balance.current(), state, state == "exhausted")
                    self.time += timedelta(seconds=self.device.ttl)
                yield

        for state in ("available", "exhausted", "unknown", "corrupt"):
            count = self.transport.call_count
            with patch.object(flow, "ledger_lock", expire):
                self.balance.refresh()
            self.assertEqual(self.transport.call_count, count + 1)
            self.assertEqual(self.state(), "available")

    def test_concurrent_waiters_recheck_inside_lock(self):
        barrier = Barrier(4)
        lock = flow.ledger_lock

        @contextmanager
        def wait(root):
            barrier.wait(timeout=10)
            with lock(root):
                yield

        with patch.object(flow, "ledger_lock", wait), ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda _: self.balance.refresh(), range(4)))
        self.transport.assert_called_once()
        self.assertEqual(self.state(), "available")

        @contextmanager
        def rotate(root):
            with lock(root):
                flow.write_private(self.key, "replacement")
                yield

        with patch.object(flow, "ledger_lock", rotate):
            self.balance.refresh()
        self.transport.assert_called_once()
        self.assertEqual(self.state(), "unknown")

    def test_unsafe_cache_and_corruption(self):
        self.balance.refresh()
        record = json.loads(self.balance.path.read_bytes())
        record["balance"]["checked"] = "bad"
        flow.write_private(self.balance.path, json.dumps(record))
        self.assertEqual(self.state(), "unknown")
        self.balance.path.unlink()
        self.balance.path.symlink_to(self.key)
        self.assertEqual(self.state(), "unknown")
        with self.assertRaises(ValueError):
            self.balance.refresh()
        self.transport.assert_called_once()


@unittest.skipUnless(os.name == "posix", "requires POSIX credential guarantees")
class Plans(ReviewFixture):
    def setUp(self):
        super().setUp()
        flow.write_private(self.home / ".config/deepseek/api-key", "fixture-key")
        self.device = cache.Device(None, flow.evidence)
        self.balance = adapter.Balance(flow, self.device)
        self.ctx = flow.Ctx(self.run_dir, str(self.home))

    def test_fleet_entry_no_raw_diagnostics_and_no_daemon_substitution(self):
        sources = ("antigravity", "claude", "codex", "copilot", "gemini")
        self.assertFalse(cache.is_cache_source("deepseek"))
        self.write(rows=[], reports=[dict(id=s, sourceId=s, report={"status": "not_fetched"})
                                     for s in (*sources, "deepseek")])
        output = io.StringIO()
        errors = io.StringIO()
        with patch.object(adapter.http.client, "HTTPSConnection", side_effect=OSError("fixture-key PRIVATE")):
            with patch.object(sys, "argv", ["quota_status.py", "--json", "--refresh"]):
                with redirect_stdout(output), redirect_stderr(errors):
                    self.assertEqual(status.main(), 0)
        self.assertEqual(errors.getvalue(), "")
        self.assertNotIn("fixture-key", output.getvalue())
        self.assertNotIn("PRIVATE", output.getvalue())
        result = json.loads(output.getvalue())
        # antigravity (2) + claude + codex + copilot + gemini + deepseek (1) = 7 pools.
        self.assertEqual(len(result["pools"]), 7)
        self.assertEqual(result["pools"][-1], dict(source="deepseek", pool="deepseek", state="unknown",
                                                 fetchedAt=None, expiresAt=None))
        self.assertNotIn("deepseek", self.device.path.read_text())

    def prepare(self, second="codex/gpt-6.2-astra", shared=False):
        self.begin()
        self.command(*self.isolate)
        session = str(uuid.uuid4())
        options = dict(thinkingOptionId="high")
        ids = [self.registered("Reviewer", REVIEWER, session=session, runtime=options),
               self.registered("Reviewer", second, session=session if shared else None, runtime=options)]
        self.usage(50, 50)
        self.data_set = dict(json.loads(self.data.read_bytes()),
                             profiles=active_profiles() + [FLASH],
                             providers=["codex", "antigravity", "deepseek"], thinking=["high"], defaultMode="active")
        self.write(**self.data_set)
        routes = flow.evidence.role_routes()
        routes["roles"]["worker"].insert(1, "flash")
        routes["roles"]["worker"].append("missing_worker_profile")
        config = self.tmp / "routes.json"
        flow.write_private(config, json.dumps(routes))
        replacement = patch.object(flow.evidence, "ROLE_ROUTES", config)
        replacement.start()
        self.addCleanup(replacement.stop)
        flow.quota_snapshot(self.ctx, self.ledger(), refresh=True)
        with patch.object(adapter, "_request", return_value=True):
            self.balance.refresh()
        return ids

    def assess(self, ids):
        st = self.ledger()
        result = assessment.assess_workers(flow, self.ctx, st, ids, slice_id="fix")
        self.assertEqual(st, self.ledger())
        return result

    def test_order_exact_capacity_live_reviewers_and_role_free_authorization(self):
        ids = self.prepare()
        facts = self.assess(ids)
        self.assertEqual([r["family"] for r in facts], ["openai", "deepseek", "google", None])
        self.assertEqual([r["catalogReady"] for r in facts], [True, True, True, False])
        self.assertEqual([r["balanceReady"] for r in facts], [True, True, True, False])
        self.assertEqual([r["prerequisites"] for r in facts], [True, True, True, False])
        self.assertEqual([r["authorized"] for r in facts], [True, True, True, False])
        self.assertFalse(self.assess(ids[:1])[1]["prerequisites"])
        self.assertEqual(flow.dispatch_family("deepseek/deepseek-flash"), "deepseek")
        # Provider offline -> catalogReady False, short-circuits balanceReady False.
        self.write(**dict(self.data_set, providers=["codex", "antigravity"]))
        offline = self.assess(ids)[1]
        self.assertFalse(offline["catalogReady"])
        self.assertFalse(offline["balanceReady"])
        # Unsupported thinking option -> catalogReady False.
        self.write(**dict(self.data_set, profiles=active_profiles() + [dict(FLASH, thinkingOptionId="low")]))
        self.assertFalse(self.assess(ids)[1]["prerequisites"])
        # Exhausted DeepSeek balance blocks even after 120s TTL (dispatch_view cooldown).
        self.write(**self.data_set)
        with patch.object(adapter, "_request", return_value=False):
            self.balance.refresh()
        self.assertFalse(self.assess(ids)[1]["balanceReady"])
        old = cache.utc(datetime.now(timezone.utc) - timedelta(hours=1))
        rec = json.loads(self.balance.path.read_bytes())
        rec["balance"]["checked"] = old
        rec["checksum"] = cache.digest(rec["balance"])
        flow.write_private(self.balance.path, json.dumps(rec, sort_keys=True))
        self.assertEqual(self.balance.view()["state"], "unknown")
        self.assertFalse(self.assess(ids)[1]["balanceReady"])
        # Absent API key never blocks user-configured DeepSeek profile.
        (self.home / ".config/deepseek/api-key").unlink()
        self.assertTrue(self.assess(ids)[1]["balanceReady"])

    def test_reused_native_session_is_ineligible(self):
        ids = self.prepare(shared=True)
        self.assertEqual(self.assess(ids), [])

    def test_same_family_distinct_reviewers_are_eligible_when_independent(self):
        ids = self.prepare(second=REVIEWER)
        facts = self.assess(ids)
        self.assertTrue(facts[1]["independentReview"])
        self.assertTrue(facts[1]["authorized"])
