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


    def test_strict_model_candidates_and_legacy_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "role-routes.json"
            base = evidence.role_routes()
            base.pop("modelCandidates", None)
            flow.write_private(path, json.dumps(base))
            self.assertEqual(evidence.role_routes(path), base)
            high = dict(provider="codex", model="gpt-6.1-sol", thinkingOptionId="high")
            for invalid in (None, [], {"__proto__": [high]}, {"x": []}, {"x": None}, {"x": [high, high]},
                            {"x": [None]}, {"x": [dict(high, thinkingOptionId=str(i)) for i in range(51)]}):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    flow.write_private(path, json.dumps(dict(base, modelCandidates=invalid)))
                    evidence.role_routes(path)
            for row in (dict(high, modeId="other"), dict(high, thinkingOptionId=None),
                        dict(high, thinkingOptionId="constructor"), dict(high, provider="codex/other"),
                        dict(high, model="gpt-6.1-sol/other"), dict(high, model="claude"),
                        dict(high, model="auto"), dict(high, provider="anthropic"), dict(high, model=None)):
                with self.subTest(row=row), self.assertRaises(ValueError):
                    flow.write_private(path, json.dumps(dict(base, modelCandidates={"x": [row]})))
                    evidence.role_routes(path)
            valid = dict(base, modelCandidates={"new": [high, dict(high, thinkingOptionId="low")]})
            flow.write_private(path, json.dumps(valid))
            self.assertEqual(evidence.role_routes(path), valid)


class SelectionTests(ReviewFixture):
    def setUp(self):
        super().setUp()
        root = self.tmp / "skill"
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        self.selector = scripts / "select_roles.py"
        for name in ("flow.py", "select_roles.py", "review_evidence.py", "agent_archive.py"):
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
        fields.setdefault("defaultMode", "known")
        fields.setdefault("thinking", ["high"])
        self.write(**data, profiles=self.profiles, **fields)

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

    def test_first_custom_entity_keeps_its_identity_and_skips_exhausted_primary(self):
        self.routes["roles"]["explorer"] = ["primary", "backup"]
        self.routes["modelCandidates"] = {"primary": [
            dict(provider="antigravity", model="gemini-4-carbon", thinkingOptionId="high"),
            dict(provider="codex", model="gpt-6.2-astra"),
        ]}
        self.configure((50, 0))
        result = self.select("explorer")
        selected = result["selected"]
        self.assertEqual((selected["id"], selected["candidateIndex"], selected["route"]),
                         ("primary", 2, "codex/gpt-6.2-astra"))
        self.assertEqual(selected["modeId"], "known")
        self.assertIsNone(selected["thinkingOptionId"])
        self.assertEqual(len(result["skipped"]), 1)
        self.assertEqual(result["skipped"][0]["candidateIndex"], 1)
        self.assertEqual(result["skipped"][0]["route"], "antigravity/gemini-4-carbon")
        self.routes["modelCandidates"]["primary"].pop()
        self.select("explorer", expected=2)
        self.assertEqual(self.select("explorer", "--profile-id", "backup")["selected"]["id"], "backup")

    def custom_pair(self):
        self.routes["roles"].update(worker=["backup", "primary"], reviewer=["primary", "backup"],
                                    redteam=["primary", "backup"])
        self.routes["modelCandidates"] = {
            "backup": [dict(provider="codex", model="gpt-6.1-sol", thinkingOptionId="high"),
                       dict(provider="antigravity", model="gemini-4-neon")],
            "primary": [dict(provider="antigravity", model="gemini-4-carbon", thinkingOptionId="high"),
                        dict(provider="codex", model="gpt-6.2-astra")],
        }

    def test_custom_pairs_and_redteam_keep_identity_in_both_directions(self):
        self.custom_pair()
        for balances, i, j in (((50, 50), 1, 1), ((None, None), 1, 1), ((50, 0), 1, 2), ((0, 50), 2, 1)):
            self.configure(balances)
            pair = self.select("worker")
            self.assertEqual((pair["selected"]["id"], pair["selected"]["candidateIndex"]), ("backup", i))
            self.assertEqual((pair["reviewer"]["id"], pair["reviewer"]["candidateIndex"]), ("primary", j))
            self.assertEqual(pair["fallback"], i != j)
            for duty in ("redteam", "reviewer"):
                result = self.select(duty, "--counterpart", pair["selected"]["route"])
                self.assertEqual(result["selected"], pair["reviewer"])
                self.assertEqual(result["requires_disclosure"], i != j)
        for balances in ((0, 0), (None, 0), (0, None)):
            self.configure(balances)
            self.select("worker", expected=2)
        self.configure((0, 50))
        self.routes["modelCandidates"]["primary"].pop()
        self.select("worker", expected=2)

    def test_explicit_nonprimary_and_device_override_replaces_and_deduplicates(self):
        self.custom_pair()
        self.routes["roles"]["explorer"] = ["missing", "primary"]
        self.configure((50, 0))
        self.assertEqual(self.select("explorer")["selected"]["candidateIndex"], 2)
        for key in ("missing", "backup", "nonexistent"):
            self.select("explorer", "--profile-id", key, expected=2)
        self.profiles[6].update(provider="codex", model="gpt-6.2-astra", thinkingOptionId=None)
        self.configure((0, 50))
        blocked = self.select("explorer", "--profile-id", "primary", expected=2)
        self.assertEqual([(x["candidateIndex"], x["route"]) for x in blocked["skipped"]],
                         [(1, "codex/gpt-6.2-astra")])
        self.profiles[6].update(provider="codex", model="gpt-missing")
        self.configure((50, 50))
        result = self.select("explorer", "--profile-id", "primary")
        self.assertEqual(result["selected"]["candidateIndex"], 2)
        self.assertEqual(result["skipped"][0]["reason"], "model_not_listed")
        self.profiles[6].update(disabled=True)
        self.configure((50, 50))
        self.select("explorer", "--profile-id", "primary", expected=2)

    def test_option_order_and_mode_are_local_to_one_profile(self):
        self.routes["roles"]["explorer"] = ["bad-thinking", "backup"]
        self.routes["modelCandidates"] = {"bad-thinking": [
            dict(provider="codex", model="gpt-6.2-astra", thinkingOptionId=opt)
            for opt in ("unsupported", "high")]}
        self.configure((50, 50))
        result = self.select("explorer")
        self.assertEqual(result["skipped"][0]["thinkingOptionId"], "unsupported")
        self.assertEqual(result["selected"]["thinkingOptionId"], "high")
        self.assertEqual(result["selected"]["candidateIndex"], 2)
        self.profiles[7].update(modeId="invalid")
        self.configure((50, 50), modeIds=["known"])
        result = self.select("explorer", expected=2)
        self.assertEqual(result["skipped"][1]["reason"], "unsupported_mode")

    def test_cross_dispatch_binds_registered_id_device_and_live_options(self):
        self.custom_pair()
        self.routes["roles"]["reviewer"].append("missing")
        self.routes["modelCandidates"]["primary"][1]["thinkingOptionId"] = "high"
        flow.write_private(self.config, json.dumps(self.routes))
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.configure((50, 50))
            self.begin()
            self.command(*self.isolate)
            model = "codex/gpt-6.2-astra"
            row = self.child("Worker", "fix", model=model)
            registration = ("register-agent", "--agent-id", row["id"], "--server-id", "local", "--role",
                            "Worker", "--slice", "fix", "--profile-id")
            self.refused(*registration, "unmapped")
            self.command(*registration, "primary")
            self.refused(*registration, "backup")
            path = self.metadata_path(row)
            record = json.loads(path.read_bytes())
            assign = ("assign-worker", "--slice", "fix", "--agent-id", row["id"], "--model", model)
            for fields in (dict(modeId="known"), dict(thinkingOptionId="high", modeId="requested"),
                           dict(thinkingOptionId="high", modeId="known", profileId="backup")):
                live = dict(record, runtimeInfo=dict(record["runtimeInfo"], **fields))
                flow.write_private(path, json.dumps(live))
                self.refused(*assign)
            record["runtimeInfo"].update(thinkingOptionId="high", modeId="known")
            flow.write_private(path, json.dumps(record))
            self.refused(*assign, "--reviewer-profile-id", "missing")
            self.command(*assign, "--reviewer-profile-id", "backup")
            self.assertEqual(self.slice("fix")["worker_identity"]["profile_id"], "primary")
            self.commit(self.wt("fix"), "change", "fix")
            other = self.registered("Reviewer", "antigravity/gemini-4-carbon",
                                    runtime=dict(modeId="known", thinkingOptionId="high"))
            self.refused(*self.enter_args(other, "antigravity/gemini-4-carbon"))

    def test_worker_retry_and_replacement_revalidate_the_pinned_reviewer(self):
        self.custom_pair()
        self.configure((50, 50))
        flow.write_private(self.config, json.dumps(self.routes))
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.begin()
            self.command(*self.isolate)
            runtime = dict(thinkingOptionId="high", modeId="requested")
            first, second = (self.registered("Worker", WORKER, runtime=runtime) for _ in range(2))
            assign = ("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id")
            self.command(*assign, first, "--reviewer-profile-id", "backup")
            for worker in (first, second):
                self.command(*assign, worker)
                self.assertEqual(self.slice("fix")["reviewer_profile_id"], "backup")
                self.assertEqual(self.slice("fix")["worker_agent_id"], worker)
            self.commit(self.wt("fix"), "change", "fix")
            other = "antigravity/gemini-4-carbon"
            reviewer = self.registered("Reviewer", other, runtime=dict(modeId="known", thinkingOptionId="high"))
            self.refused(*self.enter_args(reviewer, other))
            # The Worker is still eligible, but its pinned Reviewer lost its only cross-family route.
            self.routes["modelCandidates"]["backup"].pop()
            flow.write_private(self.config, json.dumps(self.routes))
            self.refused(*assign, second)
            self.refused(*assign, first)
            self.refused(*assign, first, "--reviewer-profile-id", "missing")
            self.command(*assign, first, "--reviewer-profile-id", "primary")
            self.assertEqual(self.slice("fix")["reviewer_profile_id"], "primary")
            self.command(*self.enter_args(reviewer, other))

    def test_disclosed_worker_cannot_pin_an_exhausted_reviewer_on_legacy_routes(self):
        self.routes.pop("modelCandidates", None)
        self.configure((50, 0))
        flow.write_private(self.config, json.dumps(self.routes))
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.begin()
            self.command(*self.isolate)
            worker = self.registered("Worker", WORKER, runtime=dict(thinkingOptionId="high"))
            assign = ("assign-worker", "--slice", "fix", "--agent-id", worker, "--model", WORKER,
                      "--disclosure", "Independent review using verified exhausted opposite pool")
            self.command(*assign, "--reviewer-profile-id", "paseo_eng_reviewer_codex")
            self.refused(*assign, "--reviewer-profile-id", "paseo_eng_reviewer_gemini")
            self.command(*assign)
            self.assertEqual(self.slice("fix")["reviewer_profile_id"], "paseo_eng_reviewer_codex")

    def test_default_profile_controls_all_same_family_dispatch_and_review(self):
        self.custom_pair()
        self.configure((50, 0))
        self.assertTrue(self.select("worker")["requires_disclosure"])
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.begin()
            self.command(*self.isolate)
            worker = self.registered("Worker", WORKER, runtime=dict(thinkingOptionId="high", modeId="requested"))
            assign = ("assign-worker", "--slice", "fix", "--agent-id", worker, "--model", WORKER)
            notice = ("--disclosure", "Independent review using verified exhausted opposite pool")
            self.refused(*assign)
            self.command(*assign, *notice)
            self.assertEqual(self.slice("fix")["worker_identity"]["profile_id"], "backup")
            self.commit(self.wt("fix"), "change", "fix")
            for model in (WORKER, "codex/gpt-6.2-astra"):
                reviewer = self.registered("Reviewer", model, runtime=dict(modeId="known"))
                enter = self.enter_args(reviewer, model)
                if model == WORKER:
                    self.refused(*enter, *notice)
                else:
                    self.command(*enter, *notice)
            self.passed()
            self.complete()

    def test_custom_profile_requires_proven_default_mode_on_the_selected_provider(self):
        self.custom_pair()
        self.profiles[6].pop("modeId")
        self.configure((50, 0), defaultMode="auto-review", modeIds=["auto-review", "requested", "full-access"])
        selected = self.select("worker")["reviewer"]
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.begin()
            self.command(*self.isolate)
            worker = self.registered("Worker", WORKER, runtime=dict(thinkingOptionId="high", modeId="requested"))
            notice = ("--disclosure", "Independent review using verified exhausted opposite pool")
            self.command("assign-worker", "--slice", "fix", "--agent-id", worker, "--model", WORKER,
                         "--reviewer-profile-id", "primary", *notice)
            self.commit(self.wt("fix"), "change", "fix")
            model = "codex/gpt-6.2-astra"
            for mode in ("full-access", None, "auto-review"):
                reviewer = self.registered("Reviewer", model, runtime=dict(profileId="primary", modeId=mode))
                enter = self.enter_args(reviewer, model)
                (self.command if mode == "auto-review" else self.refused)(*enter, *notice)
            self.assertIsNone(selected["requestedModeId"])
            self.assertTrue(selected["modeVerified"])
            self.assertEqual(selected["modeId"], "auto-review")

    def test_worker_matches_both_catalog_defaults_when_custom_profile_omits_them(self):
        self.custom_pair()
        self.profiles[5].pop("modeId")
        self.profiles[5].pop("thinkingOptionId")
        self.routes["modelCandidates"]["backup"][0].pop("thinkingOptionId")
        self.configure((50, 50), defaultMode="auto-review", defaultThinkingOptionId="high",
                       thinking=["low", "high"])
        worker = self.select("worker")["selected"]
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.begin()
            self.command(*self.isolate)
            assign = ("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id")
            for mode, option in (("full-access", "high"), ("auto-review", "low"), ("auto-review", None)):
                runtime = dict(profileId="backup", modeId=mode, thinkingOptionId=option)
                self.refused(*assign, self.registered("Worker", WORKER, runtime=runtime))
            self.assertEqual((worker["modeId"], worker["thinkingOptionId"]), ("auto-review", "high"))
            runtime = dict(profileId="backup", modeId="auto-review", thinkingOptionId="high")
            self.command(*assign, self.registered("Worker", WORKER, runtime=runtime))

    def test_custom_default_options_are_not_guessed_without_catalog_evidence(self):
        self.custom_pair()
        self.profiles[6].pop("modeId")
        self.configure((50, 0), defaultMode=None)
        reviewer = self.select("worker")["reviewer"]
        self.assertFalse(reviewer["modeVerified"])
        self.assertIsNone(reviewer["modeId"])
        self.assertIsNone(reviewer["thinkingOptionId"])
        self.configure((50, 0), defaultThinkingOptionId="absent")
        self.select("worker", expected=2)

    def test_slice_extension_requires_pinned_reviewer_even_on_same_model(self):
        self.routes["roles"]["reviewer"] = ["first", "second"]
        self.profiles.extend(dict(id=key, provider="antigravity", model="gemini-4-neon")
                             for key in ("first", "second"))
        self.configure((50, 50))
        flow.write_private(self.config, json.dumps(self.routes))
        with patch.object(evidence, "ROLE_ROUTES", self.config):
            self.begin("2")
            for agent in self.prepare_design():
                self.finish(agent)
            self.command("align", "--slices", "fix", "--verify-cmd", self.success, "--auto-authorized")
            self.pre_review()
            self.command(*self.isolate)
            worker = self.registered("Worker", WORKER)
            self.command("assign-worker", "--slice", "fix", "--agent-id", worker, "--model", WORKER,
                         "--reviewer-profile-id", "first")
            reviewers = []
            for key in ("first", "first", "second", "first"):
                reviewer = self.child("Reviewer", "fix", model=REVIEWER)["id"]
                self.command("register-agent", "--agent-id", reviewer, "--server-id", "local", "--role",
                             "Reviewer", "--slice", "fix", "--profile-id", key)
                reviewers.append(reviewer)
            for case in ("empty", "duplicate"):
                head = self.commit(self.wt("fix"), "change", case)
                for lens, reviewer in zip(("A", "B"), reviewers):
                    self.command(*self.enter_args(reviewer, REVIEWER, lens=lens))
                self.command("record-review", "--slice", "fix", "--lens", "A", "--verdict", "BLOCKING",
                             "--blockers", "1", "--counterexample", case, "--summary", "A blocked and B passed")
            report = self.tmp / "report.md"
            flow.write_private(report, "Reviewed " + head)
            extension = ("resolve-dispute", "--slice", "fix", "--reason", "evidence", "--action", "extend",
                         "--head", head, "--reviewer-model", REVIEWER, "--report", str(report), "--acceptance-intact",
                         "--replay", "empty handled", "--no-recurrence", "--scope-unchanged", "--no-major-regression",
                         "--risk-reduced", "--budget-ok", "--next-step", "handle duplicates", "--reviewer-agent-id")
            self.refused(*extension, reviewers[2])
            self.command(*extension, reviewers[3])
            self.assertTrue(self.slice("fix")["extended"])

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
            for role, args in (("worker", ()), ("reviewer", ("--counterpart", worker)),
                               ("redteam", ("--counterpart", worker))):
                result = self.select(role, *args)
                self.assertEqual(result["selected"]["provider"], provider)
                self.assertTrue(result["requires_disclosure"] and result["refreshed"])
                self.assertIn(["usage", "--refresh", "--json"], self.batch)
                self.assertTrue(result["eligibility"]["reason"])
            cached = json.loads(self.data.read_bytes())["reports"]
            self.configure((50, 50), cached_reports=cached)
            self.assertFalse(self.select("worker")["fallback"])
            self.configure((None, None), cached_reports=cached, refresh_fails=True)
            self.select("worker", expected=2)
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
        self.assertEqual(self.select("worker")["selected"]["id"], "backup")
        self.assertEqual(self.select("redteam", "--counterpart", WORKER)["selected"]["id"], "challenge")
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
