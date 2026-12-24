"""Run the installed-style read-only selector against disposable profiles and quotas."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_review_policy import ReviewFixture, active_profiles, flow, WORKER, REVIEWER

evidence = flow.evidence


class RouteContractTests(unittest.TestCase):
    def test_strict_ordered_roles_and_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "role-routes.json"
            base = evidence.role_routes()
            roles = base["roles"]
            self.assertEqual(set(roles), set(evidence.ROLES))
            for invalid in ([], [str(i) for i in range(51)], ["dup", "dup"], ["a" * 129], [""], [False],
                            ["/tmp"], ["-id"], [".dot"], ["trailing\n"], ["two IDs"], "id"):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    flow.write_private(path, json.dumps(dict(base, roles=dict(roles, reviewer=invalid))))
                    evidence.role_routes(path)
            for invalid in (dict(base, version=True), dict(base, version=2), dict(base, other=[]),
                            dict(base, roles={"worker": ["a"]}), dict(base, roles=dict(roles, other=["a"]))):
                with self.assertRaises(ValueError):
                    flow.write_private(path, json.dumps(invalid))
                    evidence.role_routes(path)
            flow.write_private(path, '{"version":1,' + json.dumps(base)[1:])
            with self.assertRaises(ValueError):
                evidence.role_routes(path)
            ids = ["_same", "Z.1_2-x", "a" * 128] + [str(i) for i in range(47)]
            valid = dict(base, roles=dict(roles, worker=ids, reviewer=ids))
            flow.write_private(path, json.dumps(valid))
            self.assertEqual(evidence.role_routes(path), valid)


class SelectionTests(ReviewFixture):
    def setUp(self):
        super().setUp()
        root = self.tmp / "skill"
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        self.selector = scripts / "select_roles.py"
        for name in ("flow.py", "select_roles.py", "quota_cache.py", "quota_status.py", "review_evidence.py",
                     "agent_archive.py", "deepseek_quota.py"):
            flow.write_private(scripts / name, Path(flow.__file__).with_name(name).read_text(encoding="utf-8"))
        self.config = root / "role-routes.json"
        self.policy = root / "review-policy.json"
        self.routes = evidence.role_routes()
        flow.write_private(self.policy, json.dumps(evidence.policy()))
        self.profiles = active_profiles()
        self.profiles.append(dict(self.profiles[1], id="paseo_eng_redteam_codex"))
        self.profiles.append(dict(self.profiles[0], id="backup", notes="PRIVATE-NOTE", modeId="requested"))
        self.profiles.append(dict(self.profiles[2], id="primary", modeId="known"))
        self.profiles.append(dict(self.profiles[1], id="bad-thinking", thinkingOptionId="unsupported"))

    def configure(self, budgets, **fields):
        self.usage(*budgets)
        data = json.loads(self.data.read_bytes())
        self.write(**data, profiles=self.profiles, thinking=["high"], defaultMode="known", **fields)

    def select(self, role, *args, expected=0):
        flow.write_private(self.config, json.dumps(self.routes))
        before = len(self.calls())
        process = subprocess.run([sys.executable, "-B", str(self.selector), "--role", role, "--json", *args],
                                 capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(process.returncode, expected, (process.stdout, process.stderr))
        self.assertEqual(process.stderr, "")
        self.assertNotIn("PRIVATE-NOTE", process.stdout)
        self.assertNotIn(str(self.tmp), process.stdout)
        self.assertFalse(self.run_dir.exists())
        self.batch = self.calls()[before:]
        self.assertTrue(all(c[0] in ("usage", "provider", "daemon") for c in self.batch))
        self.assertEqual(len(self.batch), len({tuple(c) for c in self.batch}))
        result = json.loads(process.stdout)
        self.assertEqual(result["status"], "wait" if expected else "selected")
        return result

    def test_fleet_refresh_is_visible_to_selector_but_never_authorizes_it(self):
        self.configure((50, 0))
        status = [sys.executable, "-I", "-B", str(self.selector.with_name("quota_status.py")), "--json"]
        self.assertEqual(json.loads(subprocess.check_output(status))["pools"], [])
        self.assertFalse(self.calls("usage"))
        manual = json.loads(subprocess.check_output(status + ["--refresh"]))
        self.assertEqual(self.calls("usage"), [["usage", "--refresh", "--json"]])
        self.assertEqual(json.loads(subprocess.check_output(status)), manual)
        pending = self.select("worker", expected=2)
        self.assertTrue(pending["requires_refresh"])
        self.assertFalse(any(call[0] == "usage" for call in self.batch))
        self.configure((50, 50))
        subprocess.check_output(status + ["--refresh"])
        self.assertFalse(self.select("worker")["fallback"])
        self.assertFalse(any(call[0] == "usage" for call in self.batch))

    def test_pair_order_and_unsupported_choices(self):
        self.routes["roles"].update(worker=["missing", "bad-thinking", "primary", "backup"],
                                    reviewer=["paseo_eng_reviewer_gemini", "paseo_eng_reviewer_codex"])
        self.configure((None, None))
        result = self.select("worker")
        self.assertEqual(result["selected"]["id"], "primary")
        self.assertEqual(result["selected"]["modeId"], "known")
        self.assertEqual(result["reviewer"]["provider"], "codex")
        self.assertIn("unsupported_thinking", [row["reason"] for row in result["skipped"]])
        self.assertFalse(result["fallback"])
        self.assertEqual([c for c in self.batch if c[0] == "usage"], [["usage", "--json"]])
        # A reversed pair takes precedence over the first same-family pair.
        self.routes["roles"]["reviewer"] = ["paseo_eng_reviewer_gemini"]
        result = self.select("worker")
        self.assertEqual(result["selected"]["id"], "backup")
        self.assertEqual(result["selected"]["requestedModeId"], "requested")
        self.assertFalse(result["selected"]["modeVerified"])
        self.assertIsNone(result["selected"]["modeId"])

    def test_requested_reviewer_cannot_hide_an_eligible_opposite_reviewer(self):
        self.configure((50, 50))
        self.routes["roles"]["worker"] = ["backup", "primary"]
        result = self.select("worker", "--counterpart", "codex/gpt-6.2-astra")
        self.assertEqual(result["selected"]["id"], "primary")
        self.assertFalse(result["fallback"])
        self.routes["roles"]["worker"] = ["backup"]
        blocked = self.select("worker", "--counterpart", "codex/gpt-6.2-astra", expected=2)
        self.assertFalse(blocked["fallback"])
        self.assertEqual(self.select("worker")["reviewer"]["route"], REVIEWER)

    def test_cross_with_counterpart_and_standalone_priority(self):
        self.configure((50, 50))
        for role in ("reviewer", "redteam"):
            result = self.select(role, "--counterpart", REVIEWER)
            self.assertEqual(result["selected"]["family"], "openai")
            self.assertFalse(result["fallback"])
            self.select(role, "--counterpart", "codex/gpt-missing", expected=2)
        for role in ("coordinator", "triage", "explorer"):
            self.routes["roles"][role] = ["primary", "backup"]
            self.assertEqual(self.select(role)["selected"]["id"], "primary")

    def test_both_directions_use_refresh_and_wait_on_recovery_or_uncertainty(self):
        for budgets, provider, worker in (((50, 0), "codex", WORKER),
                                          ((0, 50), "antigravity", "antigravity/gemini-4-carbon")):
            self.configure(budgets)
            if provider == "antigravity":
                self.select("worker", "--refresh")
            for role, args in (("worker", ()), ("reviewer", ("--counterpart", worker)),
                               ("redteam", ("--counterpart", worker))):
                pending = self.select(role, *args, expected=2)
                self.assertTrue(pending["requires_refresh"])
                self.assertNotIn(["usage", "--refresh", "--json"], self.batch)
                result = self.select(role, *args, "--refresh")
                self.assertEqual(result["selected"]["provider"], provider)
                self.assertTrue(result["requires_disclosure"] and result["refreshed"])
                self.assertIn(["usage", "--refresh", "--json"], self.batch)
                self.assertTrue(result["eligibility"]["reason"])
            cached = json.loads(self.data.read_bytes())["reports"]
            self.configure((50, 50), cached_reports=cached)
            self.assertFalse(self.select("worker", "--refresh")["fallback"])
            self.configure((None, None), cached_reports=cached, refresh_fails=True)
            self.select("worker", "--refresh", expected=2)
        self.configure((50, 0))
        flow.write_private(self.policy, json.dumps(dict(evidence.policy(), quota_fallback=False)))
        self.select("worker", "--refresh", expected=2)
        self.assertEqual([c for c in self.batch if c[0] == "usage"], [["usage", "--refresh", "--json"]])

    def test_ambiguous_or_missing_opposite_never_proves_exhaustion(self):
        self.configure((50, 0))
        for ids in (["backup"], ["backup", "missing"], ["backup", "bad-thinking"]):
            self.routes["roles"]["reviewer"] = ids
            self.select("worker", expected=2)
        self.profiles.append(dict(self.profiles[-2]))
        self.routes["roles"]["reviewer"] = ["backup", "primary"]
        self.configure((50, 0))
        self.select("worker", expected=2)

    def test_gate_and_selector_share_custom_candidates_and_redteam_routes(self):
        self.profiles.append(dict(self.profiles[1], id="challenge"))
        self.routes["roles"].update(worker=["backup", "primary"], reviewer=["backup", "challenge", "primary"],
                                    redteam=["challenge", "primary"])
        self.configure((50, 0))
        self.assertEqual(self.select("worker", "--refresh")["selected"]["id"], "backup")
        self.assertEqual(self.select("redteam", "--counterpart", WORKER, "--refresh")["selected"]["id"], "challenge")
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.begin("2")
            author = self.child("Explorer", model=WORKER)
            self.register(author)
            self.command("record-explore", "--author-models", WORKER, "--author-agent-ids", author["id"],
                         "--summary", "choices")
            for model in (WORKER, "codex/gpt-6.2-astra"):
                agent = self.registered("Red-Team", model, None, runtime=dict(thinkingOptionId="high"))
                args = ("record-redteam", "--model", model, "--agent-id", agent, "--summary", "analysis",
                        "--disclosure", "Separate reviewer using verified quota")
                (self.refused if model == WORKER else self.command)(*args)
