"""Run the installed-style read-only selector against disposable profiles and quotas."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from test_review_policy import ReviewFixture, active_profiles, flow, WORKER

evidence = flow.evidence


class RouteContractTests(unittest.TestCase):
    def test_strict_ordered_roles_and_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "role-routes.json"
            base = evidence.role_routes()
            roles = base["roles"]
            self.assertEqual(set(roles), set(evidence.ROLES))
            for invalid in ([], [str(i) for i in range(51)], ["dup", "dup"], ["a" * 129], [""], [False],
                            ["/tmp"], ["-id"], [".dot"], ["trailing\n"], ["two IDs"], "id",
                            ["__proto__"], ["constructor"], ["prototype"]):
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
        self.profiles.append(dict(id="claude_pro", provider="claude", model="claude-opus-4-8[1m]", thinkingOptionId="high"))
        self.profiles.append(dict(id="agy_claude", provider="antigravity", model="claude-opus-5-5", thinkingOptionId="high"))
        self.profiles.append(dict(id="agy_gpt", provider="antigravity", model="gpt-6.3-astra", thinkingOptionId="high"))
        self.profiles.append(dict(id="ds_flash", provider="deepseek", model="deepseek-flash", thinkingOptionId="high"))
        self.profiles.append(dict(id="or_claude", provider="openrouter", model="anthropic/claude-3.7-sonnet"))

    def configure(self, budgets, **fields):
        self.usage(*budgets)
        data = json.loads(self.data.read_bytes())
        providers = fields.pop("providers", ["codex", "antigravity", "claude", "deepseek", "openrouter"])
        data.update(fields)
        self.write(**data, profiles=self.profiles, providers=providers, thinking=["high"], defaultMode="known")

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
        self.assertFalse(result["fallback"])
        self.assertFalse(result["requires_refresh"])
        self.assertFalse(result["requires_disclosure"])
        return result

    def test_pure_priority_order_across_any_active_provider_and_unknown_quota(self):
        self.routes["roles"].update(
            worker=["missing", "bad-thinking", "claude_pro", "or_claude", "primary", "backup"],
            reviewer=["or_claude", "paseo_eng_reviewer_gemini"],
        )
        self.configure((None, None))
        result = self.select("worker")
        self.assertEqual(result["reason"], "role_priority")
        self.assertEqual(result["selected"]["id"], "claude_pro")
        self.assertEqual(result["selected"]["route"], "claude/claude-opus-4-8[1m]")
        self.assertEqual(result["reviewer"]["id"], "or_claude")
        self.assertEqual(result["reviewer"]["model"], "anthropic/claude-3.7-sonnet")
        skipped = {(r["role"], r["id"]): r["reason"] for r in result["skipped"]}
        self.assertEqual(skipped[("worker", "missing")], "missing_profile")
        self.assertEqual(skipped[("worker", "bad-thinking")], "unsupported_thinking")
        self.assertEqual(skipped[("worker", "primary")], "lower_priority")

    def test_same_family_priority_does_not_reorder_or_request_refresh(self):
        self.routes["roles"].update(worker=["primary", "backup"], reviewer=["paseo_eng_reviewer_gemini", "paseo_eng_reviewer_codex"])
        self.configure((50, 50))
        result = self.select("worker")
        self.assertEqual(result["reason"], "role_priority")
        self.assertEqual(result["selected"]["id"], "primary")
        self.assertEqual(result["selected"]["modeId"], "known")
        self.assertEqual(result["reviewer"]["id"], "paseo_eng_reviewer_gemini")
        # Even when Gemini is exhausted, selects next non-exhausted candidate directly (no requires_refresh).
        self.configure((50, 0))
        result = self.select("worker", "--refresh")
        self.assertEqual(result["selected"]["id"], "backup")
        self.assertEqual(result["selected"]["requestedModeId"], "requested")
        self.assertFalse(result["selected"]["modeVerified"])
        self.assertIsNone(result["selected"]["modeId"])
        self.assertEqual(result["reviewer"]["id"], "paseo_eng_reviewer_codex")
        skipped = {(r["role"], r["id"]): r["reason"] for r in result["skipped"]}
        self.assertEqual(skipped[("worker", "primary")], "quota_exhausted")
        self.assertEqual(skipped[("reviewer", "paseo_eng_reviewer_gemini")], "quota_exhausted")

    def test_agy_3p_exhaustion_skips_claude_and_gpt_while_preserving_agy_gemini(self):
        now = datetime.now(timezone.utc)
        stamp, reset = now.isoformat(), (now + timedelta(hours=2)).isoformat()
        reports = [
            dict(id="antigravity:local", sourceId="antigravity", fetchedAt=stamp, successfulAt=stamp,
                 report=dict(status="available", windows=[
                     dict(id="gemini-weekly", remainingPct=80, resetsAt=reset),
                     dict(id="3p-weekly", remainingPct=0, resetsAt=reset),
                 ])),
        ]
        self.configure((None, None), reports=reports)
        self.routes["roles"].update(worker=["agy_claude", "agy_gpt", "primary"], reviewer=["primary"])
        result = self.select("worker", "--refresh")
        self.assertEqual(result["selected"]["id"], "primary")
        skipped = {(r["role"], r["id"]): r["reason"] for r in result["skipped"]}
        self.assertEqual(skipped[("worker", "agy_claude")], "quota_exhausted")
        self.assertEqual(skipped[("worker", "agy_gpt")], "quota_exhausted")

    def test_counterpart_validation_and_fixed_reviewer_without_family_filter(self):
        self.configure((50, 50))
        self.routes["roles"].update(worker=["backup", "primary"],
                                    reviewer=["paseo_eng_reviewer_codex", "paseo_eng_reviewer_gemini"])
        # Fixed Codex reviewer pairs with top-priority Codex worker without cross-family rejection.
        result = self.select("worker", "--counterpart", "codex/gpt-6.2-astra")
        self.assertEqual(result["selected"]["id"], "backup")
        self.assertEqual(result["reviewer"]["route"], "codex/gpt-6.2-astra")
        # Unverified counterpart returns specific counterpart_unverified reason.
        for role in ("worker", "reviewer", "redteam"):
            bad = self.select(role, "--counterpart", "codex/gpt-missing", expected=2)
            self.assertEqual(bad["reason"], "counterpart_unverified")
        for role in ("coordinator", "triage", "explorer"):
            self.routes["roles"][role] = ["primary", "backup"]
            self.assertEqual(self.select(role)["selected"]["id"], "primary")

    def test_all_exhausted_returns_quota_exhausted_wait_reason(self):
        self.configure((0, 0))
        self.routes["roles"].update(worker=["backup", "primary"], reviewer=["paseo_eng_reviewer_gemini"])
        blocked = self.select("worker", "--refresh", expected=2)
        self.assertEqual(blocked["reason"], "quota_exhausted")
        rev_blocked = self.select("reviewer", "--counterpart", WORKER, expected=2)
        self.assertEqual(rev_blocked["reason"], "quota_exhausted")

    @unittest.skipUnless(os.name == "posix", "requires POSIX DeepSeek credential guarantees")
    def test_expired_deepseek_cooldown_still_skips_deepseek_candidate(self):
        flow.write_private(self.home / ".config/deepseek/api-key", "fixture-key\n")
        device = flow.quota_cache.Device(self.home, evidence)
        balance = flow._load_helper("deepseek_quota").Balance(flow, device)
        binding = balance.current()
        old = flow.quota_cache.utc(datetime.now(timezone.utc) - timedelta(hours=2))
        row = dict(binding=binding, checked=old, state="exhausted", cooldown=True)
        doc = dict(version=1, balance=row, checksum=flow.quota_cache.digest(row))
        flow.write_private(balance.path, json.dumps(doc, sort_keys=True))
        self.configure((50, 50))
        self.routes["roles"].update(worker=["ds_flash", "primary"], reviewer=["paseo_eng_reviewer_gemini"])
        result = self.select("worker")
        self.assertEqual(result["selected"]["id"], "primary")
        skipped = {(r["role"], r["id"]): r["reason"] for r in result["skipped"]}
        self.assertEqual(skipped[("worker", "ds_flash")], "quota_exhausted")
        self.assertNotIn("deepseek", (self.home / "quota-v1/state.json").read_text())

    def test_personal_agent_system_prompt_passthrough_and_disabled_skip(self):
        self.profiles.append(dict(
            self.profiles[2],
            id="personal_off",
            name="Disabled Personal Agent",
            enabled=False,
            systemPrompt="Should be skipped when disabled",
        ))
        self.profiles.append(dict(
            self.profiles[2],
            id="personal_bad_prompt",
            name="Bad Prompt Agent",
            systemPrompt=123,
        ))
        self.profiles.append(dict(
            self.profiles[2],
            id="personal_architect",
            name="  Personal Architect  ",
            systemPrompt="  Focus on clean root invariants.\r\nZero redundant compatibility shims.  ",
        ))
        self.routes["roles"].update(
            worker=["personal_off", "personal_bad_prompt", "personal_architect", "primary"],
            reviewer=["paseo_eng_reviewer_gemini"],
        )
        self.configure((50, 50))
        result = self.select("worker")
        self.assertEqual(result["selected"]["id"], "personal_architect")
        self.assertEqual(result["selected"]["profileName"], "Personal Architect")
        self.assertEqual(
            result["selected"]["systemPrompt"],
            "Focus on clean root invariants.\nZero redundant compatibility shims.",
        )
        skipped = {(r["role"], r["id"]): r["reason"] for r in result["skipped"]}
        self.assertEqual(skipped[("worker", "personal_off")], "inactive_profile")
        self.assertEqual(skipped[("worker", "personal_bad_prompt")], "invalid_system_prompt")
