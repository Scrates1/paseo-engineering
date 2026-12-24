"""Offline quota protocol. Each read builds a new command context and reopens the device cache."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
