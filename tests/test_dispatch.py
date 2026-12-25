"""Offline usage and wait contracts. Only temporary fake binaries are on PATH."""

import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

dispatch = importlib.import_module("skills.paseo-engineering.scripts.dispatch")
quotas = importlib.import_module("skills.paseo-engineering.scripts.agy_quota").quotas


NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)
HOUR = "2030-01-01T01:00:00Z"
DAY = "2030-01-02T00:00:00Z"
WEEK = "2030-01-08T00:00:00Z"


def usage():
    groups = []
    for name, key in (("Claude and GPT models", "3p"), ("Gemini Models", "gemini")):
        groups.append({"name": name, "buckets": [
            {"window": "5h", "id": key + "-5h", "remaining_fraction": 1, "reset_time": HOUR},
            {"window": "weekly", "id": key + "-weekly", "remaining_fraction": .7, "reset_time": DAY},
        ]})
    return {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}}


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.doc = usage()
        self.buckets = self.doc["command"]["data"]["groups"][0]["buckets"]
        self.short, self.week = self.buckets

    def group(self):
        return quotas(self.doc, NOW)["3p"]

    def test_thresholds_and_weekly_pace(self):
        for fraction, tier in ((1, "normal"), (.60, "normal"), (.59, "steady"),
                               (.30, "steady"), (.29, "serial"), (.15, "serial"),
                               (.14, "reserve"), (.05, "reserve"), (.04, "queue"), (0, "cooldown")):
            self.short["remaining_fraction"] = fraction
            self.assertEqual(self.group()["tier"], tier)
        self.short["remaining_fraction"] = 1
        self.assertEqual(self.group()["tier"], "normal")
        self.week["reset_time"] = WEEK
        self.assertEqual(self.group()["week_elapsed"], 0)
        self.assertEqual(self.group()["tier"], "serial")
        self.week["remaining_fraction"] = .9
        self.assertEqual(self.group()["tier"], "normal")

    def test_disabled_and_exhausted(self):
        self.short["remaining_fraction"] = 0
        self.assertEqual(self.group()["until"], HOUR)
        self.week["remaining_fraction"] = 0
        self.assertEqual(self.group()["until"], DAY)
        self.short["remaining_fraction"] = 1
        self.assertEqual(self.group()["until"], DAY)
        self.week.update(disabled=True, reset_time=None)
        self.assertEqual(self.group()["tier"], "normal")
        self.assertNotIn("week_elapsed", self.group())
        self.short["disabled"] = True
        self.assertEqual(self.group()["tier"], "unknown")
        self.week.update(disabled=False, reset_time=DAY)
        self.assertEqual(self.group()["until"], DAY)

    def test_unknown_is_local_to_identifiable_group(self):
        for key, values in (("id", ["gemini-weekly"]), ("disabled", [None, 1, "false"]),
                            ("reset_time", [HOUR.replace("01:00", "00:00"), "2029-12-31T01:00:00Z",
                                            None, "2030-02-01T00:00:00Z", "private"]),
                            ("remaining_fraction", [True, -1, 1.1, "0.1", float("nan")])):
            for value in values:
                original = self.week.get(key)
                self.week[key] = value
                self.assertEqual(self.group(), {"tier": "unknown"})
                if original is None:
                    self.week.pop(key)
                else:
                    self.week[key] = original
        self.buckets.pop()
        self.assertEqual(self.group()["tier"], "unknown")
        self.buckets.append(self.short)
        self.assertEqual(self.group()["tier"], "unknown")
        self.assertEqual(quotas(self.doc, NOW)["gemini"]["tier"], "normal")


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.calls = self.home / "calls"
        self.calls.touch()
        for name in ("paseo", "agy"):
            script = self.home / name
            script.write_text(f"""#!{sys.executable} -B
import os, sys
from pathlib import Path
home = Path(__file__).parent
with (home / 'calls').open('a') as log:
    print(Path(__file__).name, *sys.argv[1:], file=log)
print('private', file=sys.stderr)
print((home / 'data').read_text())
sys.exit(int(os.environ['EXIT']))
""")
            if os.name == "nt":
                launcher = self.home / (name + ".cmd")
                launcher.write_text(f'@echo off\n"{sys.executable}" -B "%~dp0{name}" %*\n')
            else:
                script.chmod(0o700)
        values = {"HOME": tmp.name, "PATH": tmp.name, "EXIT": "0"}
        if os.name == "nt":
            values["SystemRoot"] = os.environ["SystemRoot"]
            values["ComSpec"] = os.path.join(values["SystemRoot"], "System32", "cmd.exe")
        env = patch.dict(os.environ, values, clear=True)
        env.start()
        self.addCleanup(env.stop)
        clock = patch.object(dispatch, "datetime")
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)

    def run_command(self, args, doc, code=0, **decode):
        raw = doc if isinstance(doc, str) else json.dumps(doc)
        (self.home / "data").write_text(raw)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(dispatch.main(args.split()), code)
        self.assertNotIn("private", out.getvalue())
        self.assertLess(len(out.getvalue()), 700)
        return json.loads(out.getvalue(), **decode)

    def raw_budget(self, window, token, reset=DAY):
        doc = usage()
        short, week = doc["command"]["data"]["groups"][0]["buckets"]
        week.update(remaining_fraction=1, reset_time=reset)
        bucket = week if window == "weekly" else short
        bucket["remaining_fraction"] = "raw"
        raw = json.dumps(doc).replace('"raw"', token)
        return self.run_command("plan agy/gpt agy/gpt", raw, parse_float=Decimal)

    def test_exact_tier_edges_in_both_windows(self):
        for window in ("weekly", "5h"):
            for token, tier in (("0.049999999999999999", "queue"), ("0.05", "reserve"),
                                ("0.14999999999999999", "reserve"), ("0.15", "serial"),
                                ("0.29999999999999999", "serial"), ("0.30", "steady"),
                                ("0.59999999999999999", "steady"), ("0.60", "normal")):
                with self.subTest(window=window, token=token):
                    result = self.raw_budget(window, token)
                    second = "queue" if tier in ("serial", "reserve") else tier
                    self.assertEqual(result["routes"], [tier, second])
                    remaining = result["groups"]["3p"]["windows"][window][0]
                    self.assertEqual(remaining, Decimal(token))

    def test_exact_weekly_pace_limit(self):
        reset = "2030-01-06T14:24:00Z"  # Exactly 80% of the week left.
        for token in ("0.7", "0.70000000000000001"):
            self.assertEqual(self.raw_budget("weekly", token, reset)["routes"], ["normal"] * 2)
        below = "0.6" + "9" * 40
        self.assertEqual(self.raw_budget("weekly", below, reset)["routes"], ["serial", "queue"])

    def test_reject_invalid_numbers_even_in_unrelated_fields(self):
        for token in ("NaN", "Infinity", "-Infinity", "1e9999", "1e-9999",
                      "1e" + "9" * 50, "0." + "9" * 10000):
            with self.subTest(token=token[:16]):
                extra = '{"private":' + token + ','
                plan = extra + json.dumps(usage())[1:]
                wait = extra + '"status":"idle","agentId":"fake"}'
                self.assertEqual(self.run_command("plan agy/gpt", plan, 1)["routes"], ["unknown"])
                self.assertEqual(self.run_command("wait fake", wait, 1), {"status": "unknown"})

    def test_minimum_calls_serial_and_refresh(self):
        self.assertEqual(self.run_command("plan codex codex non-agy", {}), {"routes": ["native"] * 3})
        self.assertEqual(self.calls.read_text(), "")
        doc = usage()
        doc["private"] = "private" * 10000
        short = doc["command"]["data"]["groups"][0]["buckets"][0]
        args = "plan agy/gpt agy/gemini agy/gpt codex"
        for left, first, second in ((.2, "serial", "queue"), (.1, "reserve", "queue"),
                                    (0, "cooldown", "cooldown"), (1, "normal", "normal")):
            short["remaining_fraction"] = left
            self.assertEqual(self.run_command(args, doc)["routes"], [first, "normal", second, "native"])
        self.assertEqual(self.calls.read_text().splitlines(), ["agy usage --json"] * 4)

    def test_expiry_needs_fresh_data(self):
        doc = usage()
        bucket = doc["command"]["data"]["groups"][1]["buckets"][0]
        bucket["remaining_fraction"] = 0
        args = "plan agy/gemini"
        self.assertEqual(self.run_command(args, doc)["routes"], ["cooldown"])
        dispatch.datetime.now.return_value = datetime(2030, 1, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(self.run_command(args, doc, 1)["routes"], ["unknown"])
        bucket.update(reset_time="2030-01-01T06:00:00Z", remaining_fraction=1)
        self.assertEqual(self.run_command(args, doc)["routes"], ["normal"])
        self.assertEqual(self.calls.read_text().splitlines(), ["agy usage --json"] * 3)

    def test_accept_role_free_routes_and_reject_invalid_classes(self):
        self.assertEqual(
            self.run_command("plan agy/gemini agy/claude agy/gpt agy/3p claude deepseek gemini codex non-agy",
                             usage())["routes"],
            ["normal", "normal", "normal", "normal", "native", "native", "native", "native", "native"],
        )
        self.calls.write_text("")
        for name in ("anthropic", "proxy/claude", "agy/sonnet", "acp"):
            with self.subTest(name=name):
                self.assertEqual(self.run_command("plan codex " + name, usage(), 2), {"problem": "arguments"})
        self.assertEqual(self.calls.read_text(), "")

    def test_usage_failure_never_disables_native(self):
        doc = usage()
        rows = doc["command"]["data"]["groups"]
        for bad in ("{", [], '{"private":' + "9" * 10000 + "}", dict(doc, status="ERROR"), dict(doc, error="private"),
                    dict(doc, timedOut=True), dict(doc, command={"name": "private"}),
                    '{"status":"private","status":"SUCCESS",' + json.dumps(doc)[1:]):
            self.assertEqual(self.run_command("plan agy/gemini codex non-agy", bad, 1)["routes"],
                             ["unknown", "native", "native"])
        rows.pop()
        self.run_command("plan agy/gpt", doc, 1)
        rows.append(rows[0])
        self.run_command("plan agy/gpt", doc, 1)
        os.environ["EXIT"] = "1"
        self.assertEqual(self.run_command("plan agy/gpt", usage(), 1)["problem"], "error")

    def test_wait_whitelist_and_identity(self):
        doc = {"agentId": "fake", "message": "private" * 10000}
        for state in ("permission", "running", "idle", "timeout", "error", "private"):
            expected = "unknown" if state == "private" else state
            code = int(expected in ("timeout", "error", "unknown"))
            self.assertEqual(self.run_command("wait fake", dict(doc, status=state), code),
                             {"status": expected})
        for change, expected in (({"agentId": "other"}, "unknown"), ({"timedOut": True}, "timeout"),
                                 ({"error": "private"}, "error")):
            self.assertEqual(self.run_command("wait fake", dict(doc, status="idle", **change), 1),
                             {"status": expected})
        self.assertEqual(self.calls.read_text().splitlines(), ["paseo wait fake --timeout 3600s --json"] * 9)

    def test_wait_seconds_and_zero_exit_timeout(self):
        doc = {"agentId": "fake", "status": "timeout", "message": "private" * 1000}
        self.assertEqual(self.run_command("wait fake 7200", doc, 1), {"status": "timeout"})
        for seconds in ("0", "-1", "86401", "1.2", "1s", "9" * 10000):
            self.run_command("wait fake " + seconds, doc, 2)
        self.assertEqual(self.calls.read_text(), "paseo wait fake --timeout 7200s --json\n")

    @patch.object(subprocess, "run")
    def test_deadlines_and_missing_binary(self, run):
        run.side_effect = subprocess.TimeoutExpired("private", 3605, output=b"private")
        self.assertEqual(self.run_command("wait fake", {}, 1), {"status": "timeout"})
        self.assertEqual(run.call_args.kwargs["timeout"], 3605)
        self.run_command("wait fake 86400", {}, 1)
        self.assertEqual(run.call_args.kwargs["timeout"], 86405)
        self.assertEqual(self.run_command("plan agy/gemini", {}, 1)["problem"], "timeout")
        self.assertEqual(run.call_args.kwargs["timeout"], 20)
        run.side_effect = FileNotFoundError("private")
        self.assertEqual(self.run_command("wait fake", {}, 1), {"status": "error"})
        self.assertEqual(run.call_count, 4)

    def test_windows_path_and_fixed_arguments(self):
        launcher = self.home / "paseo.cmd"
        launcher.touch()
        with patch.object(sys, "platform", "win32"), patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b'{"status":"idle","agentId":"fake"}')
            self.assertEqual(self.run_command("wait fake", {}), {"status": "idle"})
            self.assertEqual(run.call_args.args[0], [str(launcher), "wait", "fake", "--timeout", "3600s", "--json"])
            self.assertFalse(run.call_args.kwargs.get("shell"))
            program = self.home / "paseo.exe"
            program.touch()
            self.assertEqual(dispatch.windows_executable("paseo"), str(program))
            os.environ["PATH"] = ""
            self.assertEqual(self.run_command("wait fake", {}, 1), {"status": "error"})
            run.assert_called_once()

    def test_watchdog_rejects_unsupported_platform_before_imports(self):
        script = Path(dispatch.__file__).with_name("watchdog.py")
        runner = """
import runpy, sys
sys.platform = "win32"
sys.modules["fcntl"] = None
sys.path.insert(0, sys.argv.pop(1))
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        before = set(self.home.iterdir())
        proc = subprocess.run([sys.executable, "-B", "-c", runner, str(script.parent),
                               str(script), "reserve", "agy/gpt"],
                              cwd=self.home, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("requires Linux", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(self.calls.read_text(), "")
        self.assertEqual(set(self.home.iterdir()), before)

    def test_cli_entrypoint_and_invalid_arguments(self):
        (self.home / "data").write_text(json.dumps({"status": "permission", "agentId": "fake"}))
        for args in ("wait fake", "wait --private", "plan agy/private", "plan", "private", ""):
            proc = subprocess.run([sys.executable, "-B", dispatch.__file__, *args.split()],
                                  cwd=self.home, capture_output=True, text=True, timeout=5)
            self.assertEqual(proc.stderr, "")
            good = args == "wait fake"
            self.assertEqual(proc.returncode, 0 if good else 2)
            self.assertEqual(json.loads(proc.stdout), {"status": "permission"} if good else
                             {"problem": "arguments"})
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
