"""Exercise the production CLI against temporary repositories and isolated fake Paseo accounts."""
import json
import os
import subprocess
import uuid
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from test_archive import ArchiveFixture, PARENT, UPDATED
from test_flow import flow, WORKER, REVIEWER

DISCLOSED = ("--disclosure", "Ordinary change. Other family pool exhausted. Separate sessions disclosed.")
HIGH_DISCLOSED = ("--disclosure", "High risk. Other family pool exhausted. Separate sessions disclosed.")


class ReviewFixture(ArchiveFixture):
    def setUp(self):
        super().setUp()
        # A deployment that opts out of fallback must still test both feature states.
        settings = self.tmp / "enabled-policy.json"
        flow.write_private(settings, json.dumps(dict(version=2, quota_fallback=True, max_age_seconds=120)))
        replacement = patch.object(flow.evidence, "POLICY", settings)
        replacement.start()
        self.addCleanup(replacement.stop)

    def usage(self, codex=50, gemini=0, *, stale=False, expired=False):
        now = datetime.now(timezone.utc)
        stamp = (now - timedelta(minutes=10) if stale else now).isoformat()
        reset = now + timedelta(hours=-1 if expired else 2)
        reports = []
        for source, window, remaining in (("codex", "weekly", codex), ("antigravity", "gemini-weekly", gemini)):
            if remaining is None:
                continue
            data = dict(id=window, remainingPct=remaining, usedPct=100 - remaining, resetsAt=reset.isoformat())
            reports.append(dict(id=source + ":local", sourceId=source, fetchedAt=stamp, successfulAt=stamp,
                                report=dict(status="available", windows=[data])))
        self.write(rows=self.rows(), reports=reports, replay=stale)

    def survivor(self, model):
        self.usage(50 if model == WORKER else 0, 0 if model == WORKER else 50)

    def begin(self, gear="1", risk="ordinary", slices="fix"):
        self.command(*self.init)
        self.command("triage", "--gear", gear, "--slices", slices, "--symptom", "incorrect summary",
                     "--root", "summary formatting", "--risk", risk, "--risk-reason",
                     "output only" if risk == "ordinary" else "security boundary")

    def legacy_high_gear1(self):
        # An already-triaged ledger written before risk routing existed.
        self.begin()
        old = self.ledger()
        del old["level"]
        old["risk"] = dict(level="high", reason="security boundary")
        flow.write_private(self.state_file, json.dumps(old))

    def registered(self, role, model, sid="fix", *, session=None, runtime=None):
        row = self.child(role, sid, model=model, session=session)
        if runtime:
            path = self.metadata_path(row)
            record = json.loads(path.read_bytes())
            record["runtimeInfo"].update(runtime)
            flow.write_private(path, json.dumps(record))
        self.register(row, sid)
        return row["id"]

    def implement_as(self, model, *, sid="fix", disclosure=DISCLOSED):
        self.command("isolate", "--slice", sid, "--branch", sid, "--backend", "git")
        worker = self.registered("Worker", model, sid)
        self.command("assign-worker", "--slice", sid, "--model", model, "--agent-id", worker, *disclosure)
        self.commit(self.wt(sid), "change", sid)
        return worker

    def gear1(self, model=WORKER, risk="ordinary"):
        if risk == "high":
            self.legacy_high_gear1()
        else:
            self.begin(risk=risk)
        self.survivor(model)
        self.implement_as(model, disclosure=HIGH_DISCLOSED if risk == "high" else DISCLOSED)
        return "fix", self.registered("Reviewer", model), model

    @staticmethod
    def enter_args(reviewer, model=WORKER, *, lens="default", sid="fix"):
        return ("enter-review", "--slice", sid, "--reviewer-model", model,
                "--reviewer-agent-id", reviewer, "--lens", lens)

    def passed(self, lens="default"):
        self.command("record-review", "--slice", "fix", "--lens", lens, "--verdict", "PASS", "--blockers", "0")

    def refused(self, *args):
        before = self.ledger_snapshot()
        self.command(*args, expected=2)
        self.assertEqual(self.ledger_snapshot(), before)

    def complete(self):
        approved = self.slice("fix")["approved_head_sha"]
        self.assertEqual(approved, self.git(self.wt("fix"), "rev-parse", "HEAD"))
        self.command("integrate", "--slice", "fix")
        self.assertEqual(self.ledger()["state"], "MERGED_PENDING_VERIFY")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), approved)
        self.command("verify-integration", "--cmd", self.success)
        self.assertEqual(self.ledger()["state"], "COMPLETED")
        self.assertFalse(self.wt("fix").exists())


def active_profiles():
    targets = (("codex", WORKER, "codex/gpt-6.2-astra"),
               ("gemini", "antigravity/gemini-4-carbon", REVIEWER))
    rows = []
    for suffix, worker, reviewer in targets:
        for role, full in (("worker", worker), ("reviewer", reviewer)):
            source, model = full.split("/")
            rows.append(dict(id=f"paseo_eng_{role}_{suffix}", provider=source, model=model, thinkingOptionId="high"))
    return rows


class RoleProjectionTests(ReviewFixture):
    config = ["daemon", "config", "get", "daemon.agentProfiles", "--json"]

    def projection(self, *, budgets=(50, 0, 50, 50), profiles=None, offline=None):
        now = datetime.now(timezone.utc)
        stamp, reset = now.isoformat(), (now + timedelta(hours=1)).isoformat()
        catalog = {"codex": ["gpt-6.1-sol", "gpt-6.2-astra", "gpt-lite"], "gemini": ["gemini-3.8-flash"],
                   "antigravity": ["gemini-4-neon", "gemini-4-carbon", "gemini-lite", "gpt-lite"]}
        codex, agy, direct, third = budgets
        reports = []
        for source, limits in (("codex", [("weekly", codex)]), ("gemini", [("weekly", direct)]),
                               ("antigravity", [("gemini-weekly", agy), ("3p-weekly", third)])):
            windows = [dict(id=name, remainingPct=pct, resetsAt=reset) for name, pct in limits if pct is not None]
            reports.append(dict(id=source + ":local", sourceId=source, fetchedAt=stamp, successfulAt=stamp,
                                report=dict(status="available", windows=windows)))
        self.reads = []

        def read(*args):
            self.reads.append(args)
            if args == ("provider", "ls"):
                return [dict(provider=p, enabled=True, status="unavailable" if p == offline else "available")
                        for p in catalog]
            if args[:2] == ("provider", "models"):
                return [dict(id=m, thinkingOptionIds=["high"]) for m in catalog[args[2]]]
            if args == tuple(self.config[:-1]):
                defaults = active_profiles()
                defaults.append(dict(defaults[1], id="paseo_eng_redteam_codex"))
                return dict(value=profiles if profiles is not None else defaults)
            self.assertIn(args, (("usage",), ("usage", "--refresh")))
            if "--refresh" in args:
                fresh = datetime.now(timezone.utc).isoformat()
                return [dict(row, fetchedAt=fresh, successfulAt=fresh) for row in reports]
            return reports

        self.st = dict(task_token="task", review_policy="2+2", dispatch_policy=2, alignment_epoch=1,
                       risk=dict(level="high", reason="architecture"))
        home = self.tmp / str(uuid.uuid4())
        home.mkdir()
        self.ctx = SimpleNamespace(dispatch_client=SimpleNamespace(read=read), paseo_home=home)

    def dispatch(self, model, author=None, *, command="enter-review", notice=True):
        def person(value):
            return dict(model=value, family=flow.evidence.family(value))
        args = SimpleNamespace(command=command, disclosure=HIGH_DISCLOSED[1] if notice else None)
        return flow.authorize(self.ctx, self.st, args, [person(model)], [person(author)] if author else [],
                              worker=command == "assign-worker")

    def test_both_directions_bind_roles_despite_another_pool_and_verify_again_on_recovery(self):
        for budgets, reviewer, worker, weak, designer in (
                ((50, 0, None, 50), "codex/gpt-6.2-astra", WORKER, "codex/gpt-lite", "codex/gpt-lite"),
                ((0, 50, 50, 50), REVIEWER, "antigravity/gemini-4-carbon", "antigravity/gemini-lite",
                 "antigravity/gemini-lite")):
            self.projection(budgets=budgets)
            self.assertTrue(self.dispatch(reviewer, worker))
            self.assertTrue(self.dispatch(reviewer, designer, command="record-redteam"))
            self.assertTrue(self.dispatch(worker, command="assign-worker"))
            with self.assertRaises(flow.FlowError):
                self.dispatch(worker, command="assign-worker", notice=False)
            for participant, owner in ((weak, worker), (reviewer, weak)):
                with self.assertRaises(flow.FlowError):
                    self.dispatch(participant, owner)
            self.assertEqual(self.reads.count(("usage", "--refresh")), 1)
            self.assertEqual(self.reads.count(tuple(self.config[:-1])), 1)
            self.projection(budgets=(50, 50, 50, 50))
            with self.assertRaises(flow.FlowError):
                self.dispatch(reviewer, worker)
            self.assertNotIn(tuple(self.config[:-1]), self.reads)

    def test_full_exhaustion_does_not_admit_unselected_sibling_models(self):
        for budgets, weak in (((50, 0, 0, 50), "codex/gpt-lite"),
                              ((0, 50, 50, 0), "antigravity/gemini-lite")):
            self.projection(budgets=budgets)
            with self.subTest(weak=weak), self.assertRaises(flow.FlowError):
                self.dispatch(weak, weak)
            with self.assertRaises(flow.FlowError):
                self.dispatch(weak, command="assign-worker")
            self.assertNotIn("degradations", self.st)

    def test_single_family_reviewer_exhaustion_blocks_worker_on_either_side(self):
        path = self.tmp / "routes.json"
        config = flow.evidence.role_routes()
        direct = "gemini/gemini-3.8-flash"
        for worker, budgets, key, model in (
                (WORKER, (50, 0, 50, 50), "gemini", REVIEWER),
                (REVIEWER, (0, 50, 50, 50), "codex", "codex/gpt-6.2-astra"),
                (WORKER, (50, 50, 50, 0), "codex", "antigravity/gpt-lite"),
                (direct, (50, 0, 50, 50), "gemini", REVIEWER)):
            profiles = active_profiles()
            profile_id = "paseo_eng_reviewer_" + key
            target = next(r for r in profiles if r["id"] == profile_id)
            target["provider"], target["model"] = model.split("/")
            config["roles"]["reviewer"] = [profile_id]
            flow.write_private(path, json.dumps(config))
            for notice in (False, True):
                self.projection(profiles=profiles, budgets=budgets)
                with self.subTest(worker=worker, reviewer=model, notice=notice), patch.object(
                        flow.evidence, "ROLE_ROUTES", path):
                    with self.assertRaisesRegex(flow.FlowError, "eligible review"):
                        self.dispatch(worker, command="assign-worker", notice=notice)
                    self.assertEqual(self.reads.count(tuple(self.config[:-1])), 1)
                    self.assertEqual(self.reads.count(("usage", "--refresh")), int(notice))
                    self.assertNotIn("degradations", self.st)
            self.projection(profiles=profiles, budgets=(50, 50, 50, 50))
            with patch.object(flow.evidence, "ROLE_ROUTES", path):
                self.assertFalse(self.dispatch(worker, command="assign-worker", notice=False))
                self.assertNotIn(tuple(self.config[:-1]), self.reads)

    def test_live_dispatch_requires_explicit_options_but_a_plan_can_only_bind_a_model(self):
        roles = active_profiles()
        roles[0]["modeId"] = "confirmed"
        self.begin()
        self.usage()
        self.write(**json.loads(self.data.read_bytes()), profiles=roles, defaultMode="confirmed",
                   thinking=["high", "low"])
        self.command(*self.isolate)
        worker = self.registered("Worker", WORKER)
        path = self.metadata_path(self.rows()[0])
        record = json.loads(path.read_bytes())
        assign = ("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", worker, *DISCLOSED)
        self.refused(*assign)  # Neither option exists in this registered runtime yet.
        for thinking, mode in (("high", None), (None, "confirmed"), ("low", "confirmed"), ("high", "other")):
            record["runtimeInfo"].update(thinkingOptionId=thinking, modeId=mode)
            flow.write_private(path, json.dumps(record))
            with self.subTest(thinking=thinking, mode=mode):
                self.refused(*assign)
        record["runtimeInfo"].update(thinkingOptionId="high", modeId="confirmed")
        flow.write_private(path, json.dumps(record))
        self.command(*assign)
        proof = self.ledger()["degradations"][-1]["eligibility"]
        self.assertTrue(flow.evidence.matches_role(proof, "worker", WORKER))
        self.assertFalse(flow.evidence.matches_role(proof, "worker", WORKER, {}))

    def test_confirmed_reviewer_shortage_cannot_be_hidden_by_omitting_disclosure(self):
        direct = "gemini/gemini-3.8-flash"
        for worker, budgets in ((WORKER, (50, 0, 50, 0)), (direct, (0, 0, 50, 50))):
            for other_worker_available in (False, True):
                profiles = active_profiles()
                if worker == WORKER or other_worker_available:
                    role = 1 if worker == WORKER else 0
                    profiles[role].update(provider="antigravity", model="gpt-lite")
                if worker == direct or other_worker_available:
                    profiles[2].update(provider="gemini", model="gemini-3.8-flash")
                for notice in (False, True):
                    self.projection(profiles=profiles, budgets=budgets)
                    with self.subTest(worker=worker, alternative=other_worker_available, notice=notice):
                        with self.assertRaisesRegex(flow.FlowError, "eligible review"):
                            self.dispatch(worker, command="assign-worker", notice=notice)
                        self.assertNotIn("degradations", self.st)
                        self.assertEqual(self.reads.count(("usage", "--refresh")), int(notice))

    def test_exhausted_reviewers_are_decisive_before_incomplete_worker_evidence(self):
        direct = "gemini/gemini-3.8-flash"
        for worker, budgets, other in ((WORKER, (50, 0, None, 0), 2), (direct, (None, 0, 50, 0), 0)):
            profiles = active_profiles()
            profiles[1].update(provider="antigravity", model="gpt-lite")
            profiles[2].update(provider="gemini", model="gemini-3.8-flash")
            for issue in ("unknown", "missing", "conflict", "duplicate", "malformed"):
                rows = [dict(row) for row in profiles]
                if issue == "missing":
                    rows.pop(other)
                elif issue == "conflict":
                    rows[other]["model"] = "auto"
                elif issue == "duplicate":
                    rows.append(rows[other])
                elif issue == "malformed":
                    rows[other] = None
                for notice in (False, True):
                    self.projection(profiles=rows, budgets=budgets)
                    with self.subTest(worker=worker, issue=issue, notice=notice):
                        with self.assertRaisesRegex(flow.FlowError, "eligible review"):
                            self.dispatch(worker, command="assign-worker", notice=notice)
                        self.assertNotIn("degradations", self.st)
            # The opposite reviewer now uses the unreported route. An ordinary
            # cross-family assignment is possible, but fallback still needs proof.
            profiles[other + 1].update(provider=profiles[other]["provider"], model=profiles[other]["model"])
            self.projection(profiles=profiles, budgets=budgets)
            self.assertFalse(self.dispatch(worker, command="assign-worker", notice=False))
            with self.assertRaises(flow.FlowError):
                self.dispatch(worker, command="assign-worker")
            with self.assertRaises(flow.FlowError):
                self.dispatch(worker, worker)
            self.assertNotIn("degradations", self.st)

    def test_surviving_nonrole_route_is_not_a_verified_role_pair(self):
        for budgets, weak in (((0, 0, 0, 50), "antigravity/gpt-lite"), ((0, 0, 50, 0), "gemini/gemini-3.8-flash"),
                              ((None, 0, 0, 50), "antigravity/gpt-lite"), ((0, None, 50, 0), "gemini/gemini-3.8-flash")):
            self.projection(budgets=budgets)
            with self.subTest(budgets=budgets), self.assertRaises(flow.FlowError):
                self.dispatch(weak, weak)
            for notice in (True, False):
                with self.assertRaises(flow.FlowError):
                    self.dispatch(weak, command="assign-worker", notice=notice)
            self.assertNotIn("degradations", self.st)
            self.assertEqual(self.reads.count(tuple(self.config[:-1])), 1)
        for budgets, reviewer, worker in (((50, 0, 0, 0), "codex/gpt-6.2-astra", WORKER),
                                          ((0, 50, 0, 0), REVIEWER, "antigravity/gemini-4-carbon"),
                                          ((50, 0, 0, None), "codex/gpt-6.2-astra", WORKER),
                                          ((0, 50, None, 0), REVIEWER, "antigravity/gemini-4-carbon")):
            self.projection(budgets=budgets)
            self.assertTrue(self.dispatch(reviewer, worker))
            self.assertEqual(self.reads.count(tuple(self.config[:-1])), 1)
            self.projection(budgets=budgets, profiles=[])
            with self.assertRaises(flow.FlowError):
                self.dispatch(reviewer, worker)

    def test_partial_exhaustion_does_not_imply_role_eligibility(self):
        roles = active_profiles()
        altered = [roles[:-1], roles + roles[-1:]]
        for change in (dict(provider="codex", model="gpt-6.1-sol"), dict(model="gemini-other"),
                       dict(provider="gemini", model="gemini-3.8-flash"), dict(enabled=False),
                       dict(model="gemini-claude"), dict(thinkingOptionId="low"), dict(archivedAt=UPDATED)):
            altered.append(roles[:-1] + [dict(roles[-1], **change)])
        for profiles in altered:
            with self.subTest(profiles=profiles), self.assertRaises(flow.FlowError):
                self.projection(profiles=profiles)
                self.dispatch("codex/gpt-6.2-astra", WORKER)
        other = roles[:-1] + [dict(roles[-1], provider="gemini", model="gemini-3.8-flash")]
        for pct, offline in ((None, None), (50, "gemini")):
            self.projection(profiles=other, budgets=(50, 0, pct, 50), offline=offline)
            with self.assertRaises(flow.FlowError):
                self.dispatch("codex/gpt-6.2-astra", WORKER)
        self.projection(profiles=[])
        self.assertFalse(self.dispatch("gemini/gemini-3.8-flash", WORKER))
        self.assertNotIn(tuple(self.config[:-1]), self.reads)
        with self.assertRaises(flow.FlowError):
            self.dispatch(REVIEWER, WORKER)
        self.assertFalse(self.dispatch(WORKER, "gemini/gemini-3.8-flash", command="assign-worker", notice=False))
        with self.assertRaises(flow.FlowError):
            self.dispatch(WORKER, command="assign-worker")

    def test_actual_routes_control_swapped_defaults_and_reject_ambiguous_providers(self):
        profiles = active_profiles()
        for first, second in ((0, 2), (1, 3)):
            profiles[first]["id"], profiles[second]["id"] = profiles[second]["id"], profiles[first]["id"]
        profiles[0].pop("thinkingOptionId")
        self.projection(profiles=profiles)
        reviewer = "codex/gpt-6.2-astra"
        self.assertTrue(self.dispatch(reviewer, WORKER))
        for change in ("repeat", "archived", "wrong pool", "missing thinking options"):
            self.projection(profiles=profiles)
            quota = flow.quota_snapshot(self.ctx, self.st, refresh=True)
            client = self.ctx.dispatch_client
            if change == "repeat":
                client._review_providers.append(dict(provider="antigravity", enabled=False))
            elif change == "archived":
                client._review_providers[0].update(archived=True)
            elif change == "wrong pool":
                quota["google"]["pools"][-1]["pool"] = "3p"
            else:
                client._review_inventory["codex"][1].pop("thinkingOptionIds")
            with self.subTest(change=change), self.assertRaises(flow.FlowError):
                self.dispatch(reviewer, WORKER)

    def test_registered_roles_control_a_masked_pool_in_both_review_steps(self):
        self.begin()
        self.usage(50, 0)
        data = json.loads(self.data.read_bytes())
        data["reports"].append(dict(data["reports"][0], id="gemini:local", sourceId="gemini"))
        self.write(**data, providers=["codex", "antigravity", "gemini"], profiles=active_profiles(), thinking=["high"])
        self.command(*self.isolate)
        worker = self.registered("Worker", WORKER, runtime=dict(thinkingOptionId="high"))
        assign = ("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", worker)
        self.refused(*assign)
        self.command(*assign, *DISCLOSED)
        self.commit(self.wt("fix"), "change", "ready")
        wrong = self.registered("Reviewer", WORKER, runtime=dict(thinkingOptionId="high"))
        self.refused(*self.enter_args(wrong), *DISCLOSED)
        model = "codex/gpt-6.2-astra"
        reviewer = self.registered("Reviewer", model, runtime=dict(thinkingOptionId="high"))
        self.command(*self.enter_args(reviewer, model), *DISCLOSED)
        self.passed()
        self.complete()
        self.assertEqual(self.calls("daemon"), [self.config] * 6)
        self.assertEqual(self.calls("usage").count(["usage", "--refresh", "--json"]), 5)
        for receipt in self.ledger()["degradations"]:
            self.assertEqual(receipt["quota"]["google"]["state"], "available")
            self.assertEqual(receipt["eligibility"]["roles"]["google"]["reviewer"]["state"], "exhausted")
            self.assertTrue(receipt["eligibility"]["reason"])

    def test_role_timeout_never_licenses_fallback(self):
        self.begin()
        self.usage(50, 0)
        self.write(**json.loads(self.data.read_bytes()), providers=["codex", "antigravity", "gemini"])
        self.command(*self.isolate)
        worker = self.registered("Worker", WORKER)
        original = flow.run_paseo
        seen = []

        def fail_config(ctx, args, timeout=None):
            if args == self.config:
                seen.append(timeout)
                raise subprocess.TimeoutExpired("daemon", timeout)
            return original(ctx, args, timeout=timeout)

        with patch.object(flow, "run_paseo", fail_config):
            self.refused("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", worker, *DISCLOSED)
        self.assertEqual(seen, [2])


class GeminiCliTests(ReviewFixture):
    cli = "gemini/gemini-3.8-flash"

    def metadata(self, row, session):
        super().metadata(row, session)
        if row["provider"] == self.cli:
            path = self.metadata_path(row)
            data = json.loads(path.read_bytes())
            data["runtimeInfo"]["thinkingOptionId"] = None
            data["persistence"].update(nativeHandle=session, metadata=dict(provider="acp", model=data["config"]["model"]))
            flow.write_private(path, json.dumps(data))

    def test_gemini_cli_challenges_then_independently_reviews_codex(self):
        self.begin("2", risk="high")
        self.write(rows=[], providers=["codex", "gemini"])
        author, opponent = self.prepare_design(opponent_model=self.cli)
        self.finish(author)
        self.finish(opponent)
        self.command("align", "--slices", "fix", "--verify-cmd", self.success, "--auto-authorized")
        self.pre_review(model=self.cli)
        self.implement_as(WORKER, disclosure=())
        for lens in ("A", "B"):
            row = self.child("Reviewer", "fix", model=self.cli)
            self.register(row, "fix")
            enter = self.enter_args(row["id"], self.cli, lens=lens)
            if lens == "A":
                path = self.metadata_path(row)
                saved = path.read_text()
                broken = json.loads(saved)
                broken["persistence"]["nativeHandle"] = str(uuid.uuid4())
                flow.write_private(path, json.dumps(broken))
                self.refused(*enter)
                flow.write_private(path, saved)
                self.write(rows=self.rows(), providers=["codex"])
                self.refused(*enter)
                self.write(rows=self.rows(), providers=["codex", "gemini"])
            self.command(*enter)
            self.passed(lens)
        self.complete()
        people = [p for p in self.ledger()["participants"].values() if p["model"] == self.cli]
        self.assertEqual(len({p["session"] for p in people}), 5)
        self.assertFalse(self.ledger().get("degradations"))
        self.assertNotIn(["usage", "--refresh", "--json"], self.calls("usage"))


class UsageReadTests(ReviewFixture):
    cached = ["usage", "--json"]
    fresh = ["usage", "--refresh", "--json"]

    def split_reports(self, cached, fresh, *, fail=False, **options):
        self.usage(*cached, **options)
        rows = json.loads(self.data.read_bytes())["reports"]
        self.usage(*fresh)
        self.write(**json.loads(self.data.read_bytes()), cached_reports=rows, refresh_fails=fail)

    def check_calls(self, expected, *args, rejected=False):
        before = len(self.calls("usage"))
        if rejected:
            self.refused(*args)
        else:
            self.command(*args)
        self.assertEqual(self.calls("usage")[before:], expected)

    def assign(self, worker=WORKER):
        self.begin()
        self.command(*self.isolate)
        aid = self.registered("Worker", worker)
        return ("assign-worker", "--slice", "fix", "--model", worker, "--agent-id", aid)

    def test_normal_cross_family_reuses_device_snapshot(self):
        assign = self.assign()
        self.split_reports((50, 50), (0, 0))
        self.check_calls([self.cached], *assign)
        self.commit(self.wt("fix"), "change", "ready")
        cross = self.registered("Reviewer", REVIEWER)
        self.check_calls([], *self.enter_args(cross, REVIEWER))
        self.check_calls([], "record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
        self.check_calls([], "integrate", "--slice", "fix")
        self.assertFalse(self.ledger().get("degradations"))

    def test_cached_exhaustion_needs_positive_route_recovery(self):
        assign = self.assign()
        self.split_reports((0, 50), (0, 50))
        self.check_calls([self.cached], *assign, rejected=True)
        for fresh, fail in (((None, 50), False), ((50, 50), True), ((None, None), False)):
            self.split_reports((0, 50), fresh, fail=fail)
            self.check_calls([], *assign, rejected=True)
            self.check_calls([self.fresh], *assign, *DISCLOSED, rejected=True)
        self.split_reports((0, 50), (50, 50))
        self.check_calls([self.fresh], *assign, *DISCLOSED)

    def test_real_authorization_rejects_partial_recovery_after_account_round_trip(self):
        assign = self.assign() + DISCLOSED
        self.usage(0, 0)
        self.check_calls([self.fresh], *assign, rejected=True)
        self.usage(50, 0)
        data = json.loads(self.data.read_bytes())
        codex = data["reports"][0]
        codex["accountKey"] = "other"
        self.write(**data)
        self.check_calls([self.fresh], *assign, rejected=True)
        del codex["accountKey"]
        codex["report"]["windows"][0]["id"] = "5h"
        self.write(**data)
        for _ in range(2):
            self.check_calls([self.fresh], *assign, rejected=True)
        self.assertFalse(self.ledger().get("degradations"))
        self.usage(50, 0)
        self.check_calls([self.fresh], *assign)
        self.assertEqual(len(self.ledger()["degradations"]), 1)

    def test_real_gate_requires_weekly_recovery_across_mixed_account_refreshes(self):
        assign = self.assign(REVIEWER) + DISCLOSED
        self.usage(0, 60)
        data = json.loads(self.data.read_bytes())
        agy = data["reports"][1]
        windows = agy["report"]["windows"]
        windows[0]["id"] = "3p-weekly"
        self.write(**data)
        self.check_calls([self.fresh], *assign, rejected=True)
        agy["id"] = "B"
        elapsed = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        windows.append(dict(windows[0], id="gemini-5h", resetsAt=elapsed))
        windows[0].update(id="gemini-weekly", remainingPct=0, usedPct=100)
        self.write(**data)
        self.check_calls([self.fresh], *assign, rejected=True)
        windows[:] = [dict(windows[0], id="gemini-5h", remainingPct=70, usedPct=30)]
        self.write(**data)
        for _ in range(2):
            self.check_calls([self.fresh], *assign, rejected=True)
        self.assertFalse(self.ledger().get("degradations"))
        windows.append(dict(windows[0], id="gemini-weekly"))
        windows.append(dict(id="3p-weekly", label="Disabled", remainingPct=None))
        self.write(**data)
        self.check_calls([self.fresh], *assign)
        self.assertEqual(len(self.ledger()["degradations"]), 1)

    def test_login_usage_zero_precedes_partial_inspect_and_real_fallback_gate(self):
        assign = self.assign(REVIEWER)
        with patch.dict(os.environ, ANTIGRAVITY_HOME=str(self.tmp)):
            self.usage(0, 60)
            flow.quota_snapshot(flow.Ctx(self.run_dir, self.home), self.ledger(), refresh=True)
            flow.write_private(self.tmp / "antigravity-oauth-token", "synthetic")
            self.usage(0, 0)
            cached = json.loads(self.data.read_bytes())["reports"]
            cached[1]["id"] = "accountB"
            self.usage(0, 70)
            data = json.loads(self.data.read_bytes())
            data["reports"][1]["id"] = "accountB"
            data["reports"][1]["report"]["windows"][0]["id"] = "gemini-5h"
            self.write(**data, cached_reports=cached)
            exact = ["usage", "inspect", "accountB", "--refresh", "--json"]
            self.check_calls([self.cached, exact], *assign, rejected=True)
            for _ in range(2):
                self.check_calls([self.fresh], *assign, *DISCLOSED, rejected=True)
            self.assertFalse(self.ledger().get("degradations"))
            data["reports"][1]["report"]["windows"][0]["id"] = "gemini-weekly"
            self.write(**data)
            self.check_calls([self.fresh], *assign, *DISCLOSED)

    def test_stale_zero_survives_ttl(self):
        assign = self.assign()
        self.split_reports((0, 50), (None, None), stale=True)
        self.check_calls([self.cached, ["usage", "inspect", "antigravity:local", "--refresh", "--json"]],
                         *assign, rejected=True)

    def test_unknown_cross_family_can_continue_without_exhaustion(self):
        assign = self.assign()
        self.split_reports((None, None), (None, None), fail=True)
        self.check_calls([self.cached], *assign)
        self.check_calls([], *assign)

    def test_stale_available_refreshes_only_due_reports(self):
        assign = self.assign()
        self.split_reports((50, 50), (None, None), stale=True, fail=True)
        self.check_calls([self.cached] + [["usage", "inspect", key + ":local", "--refresh", "--json"]
                                          for key in ("antigravity", "codex")], *assign)

    def test_only_cached_usage_has_a_short_timeout(self):
        assign = self.assign()
        original = flow.run_paseo
        seen = []

        def slow(ctx, args, timeout=None):
            seen.append((args, timeout))
            if args[0] == "usage":
                raise subprocess.TimeoutExpired("usage", timeout)
            return original(ctx, args, timeout=timeout)

        with patch.object(flow, "run_paseo", slow):
            self.command(*assign)
            self.refused(*assign, *DISCLOSED)
        self.assertIn((self.cached, 2), seen)
        self.assertIn((self.fresh, 30), seen)
        self.assertTrue(all(timeout == 30 for args, timeout in seen if args != self.cached))

    def test_explicit_thinking_option_uses_existing_catalog(self):
        assign = self.assign()
        row = self.rows()[0]
        path = self.metadata_path(row)
        stored = json.loads(path.read_bytes())
        stored["runtimeInfo"]["thinkingOptionId"] = "high"
        flow.write_private(path, json.dumps(stored))
        self.write(rows=self.rows(), thinking=["low"])
        self.refused(*assign)
        self.write(rows=self.rows(), thinking=["high", "low"])
        self.command(*assign)
        # A provider that omits optional catalog metadata is still supported.
        self.write(rows=self.rows())
        self.command(*assign)

    def test_second_lens_never_changes_an_earlier_decision_silently(self):
        self.begin("2")
        self.split_reports((50, 50), (50, 0))
        author, opponent = self.prepare_design()
        self.finish(author)
        self.finish(opponent)
        self.command("align", "--slices", "fix", "--verify-cmd", self.success, "--auto-authorized")
        self.pre_review()
        self.implement_as(WORKER, disclosure=())
        self.assertEqual(self.calls("usage"), [self.cached])
        for first, second in (("A", "B"), ("B", "A")):
            cross = self.registered("Reviewer", REVIEWER)
            same = self.registered("Reviewer", WORKER)
            self.check_calls([], *self.enter_args(cross, REVIEWER, lens=first))
            self.passed(first)
            before = len(self.calls())
            self.check_calls([self.fresh], *self.enter_args(same, lens=second), *DISCLOSED, rejected=True)
            calls = self.calls()[before:]
            self.assertEqual(calls.count(["ls", "--global", "--all", "--json"]), 1)
            self.assertEqual(calls.count(["provider", "ls", "--json"]), 1)
            self.assertEqual(len([c for c in calls if c[:2] == ["provider", "models"]]), 2)
            self.assertCountEqual([c[1] for c in calls if c[0] == "inspect"],
                                  [cross, same, self.slice("fix")["worker_agent_id"]])
            self.command("reopen-review", "--slice", "fix", "--reason", "quota changed")
            self.split_reports((50, 50), (50, 50))
            flow.quota_snapshot(flow.Ctx(self.run_dir, self.home), self.ledger(), refresh=True)
            self.split_reports((50, 50), (50, 0))

    def forced_path(self, model, survivor):
        assign = self.assign(model)
        both_available = (50, 50)
        self.split_reports(survivor, (None, None), fail=True)
        self.check_calls([self.fresh], *assign, *DISCLOSED, rejected=True)
        self.split_reports(both_available, survivor)
        self.check_calls([self.fresh], *assign, *DISCLOSED)
        self.commit(self.wt("fix"), "change", "ready")
        same = self.registered("Reviewer", model)
        enter = self.enter_args(same, model) + DISCLOSED
        self.split_reports(survivor, both_available)
        self.check_calls([self.fresh], *enter, rejected=True)
        self.split_reports(both_available, survivor)
        self.check_calls([self.fresh], *enter)
        passed = ("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
        self.split_reports(survivor, (None, None), fail=True)
        self.check_calls([self.fresh], *passed, rejected=True)
        self.split_reports(both_available, survivor)
        self.check_calls([self.fresh], *passed)
        self.split_reports(survivor, both_available)
        self.check_calls([self.fresh], "integrate", "--slice", "fix", rejected=True)
        self.split_reports(both_available, survivor)
        self.check_calls([self.fresh], "integrate", "--slice", "fix")

    def test_codex_only_forces_one_read_each_time(self):
        self.forced_path(WORKER, (50, 0))

    def test_gemini_only_forces_one_read_each_time(self):
        self.forced_path(REVIEWER, (0, 50))


class ReviewPolicyTests(ReviewFixture):
    def test_reassignment_requires_stable_departing_worker(self):
        _, _, model = self.gear1()
        worker = self.slice("fix")["worker_agent_id"]
        old = next(row for row in self.rows() if row["id"] == worker)
        self.metadata(old, str(uuid.uuid4()))
        new = self.registered("Worker", model)
        self.refused("assign-worker", "--slice", "fix", "--model", model, "--agent-id", new, *DISCLOSED)

    def test_historical_challenge_cannot_be_inherited(self):
        self.begin("2")
        old = self.ledger()
        old.pop("dispatch_policy")
        old["explore"] = dict(models=[WORKER], families=["openai"])
        old["redteam"] = {"entries": [dict(model=WORKER, family="openai", single_family_host=True)]}
        for gear, state in ((2, "FALSIFIED"), (3, "PREMORTEM_DONE"), (3, "EXECUTION_READY"),
                            (2, "ALIGNED"), (2, "EXECUTION_READY")):
            old.update(gear=gear, state=state, aligned_slices=["fix"])
            flow.write_private(self.state_file, json.dumps(old))
            if state == "EXECUTION_READY":
                self.refused(*self.isolate, "--kind", "spike" if gear == 3 else "production")
            elif state == "ALIGNED":
                a, b = (self.registered("Reviewer", REVIEWER, None) for _ in range(2))
                self.refused("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER,
                             "--reviewer-a-agent-id", a, "--reviewer-b-agent-id", b,
                             "--planned-worker-models", WORKER, "--blockers", "0")
            else:
                self.refused("align", "--slices", "fix", "--spike-hypothesis", "h", "--spike-samples", "s",
                             "--go-criteria", "g")
            self.assertEqual(self.ledger()["state"], state)

    def gear_one_path(self, model):
        _, reviewer, _ = self.gear1(model)
        self.assertNotEqual(reviewer, self.slice("fix")["worker_agent_id"])
        args = self.enter_args(reviewer, model)
        self.refused(*args)
        self.refused(*args, "--single-family-host", *DISCLOSED)
        self.command(*args, *DISCLOSED)
        self.passed()
        evidence = json.dumps(self.ledger()["degradations"])
        for item in (reviewer, model, self.slice("fix")["worker_agent_id"], DISCLOSED[1], "ordinary", "fetchedAt",
                     "resetsAt", "weekly", "exhausted"):
            self.assertIn(item, evidence)
        self.complete()

    def test_codex_only_gear_one(self):
        self.gear_one_path(WORKER)

    def test_gemini_only_gear_one(self):
        self.gear_one_path(REVIEWER)

    def gear_two_path(self, model, risk="ordinary"):
        notice = HIGH_DISCLOSED if risk == "high" else DISCLOSED
        self.begin("2", risk=risk)
        self.assertEqual(self.ledger()["dispatch_policy"], 2)
        self.survivor(model)
        author, opponent = self.prepare_design(author_model=model, opponent_model=model, disclosure=notice)
        self.finish(author)
        self.finish(opponent)
        self.command("align", "--slices", "fix", "--verify-cmd", self.success, "--auto-authorized")
        same = self.registered("Reviewer", model, None)
        self.refused("record-prereview", "--reviewer-a-model", model, "--reviewer-b-model", model,
                     "--reviewer-a-agent-id", same, "--reviewer-b-agent-id", same,
                     "--planned-worker-models", model, "--blockers", "0", *notice)
        self.pre_review(model=model, worker=model, disclosure=notice)
        self.command(*self.isolate)
        worker = self.registered("Worker", model)
        assign = ("assign-worker", "--slice", "fix", "--model", model, "--agent-id", worker, *notice)
        self.usage(50, 50)
        self.refused(*assign)
        self.usage(None, None)
        self.refused(*assign)
        self.survivor(model)
        self.command(*assign)
        self.commit(self.wt("fix"), "change", "new work")
        a, b = (self.registered("Reviewer", model) for _ in range(2))
        self.command(*self.enter_args(a, model, lens="A"), *notice)
        self.refused(*self.enter_args(a, model, lens="B"), *notice)
        self.passed("A")
        self.refused(*self.enter_args(a, model, lens="B"), *notice)
        self.refused("integrate", "--slice", "fix")
        self.command(*self.enter_args(b, model, lens="B"), *notice)
        self.passed("B")
        self.complete()
        self.assertTrue(all(call == ["usage", "--refresh", "--json"] for call in self.calls("usage")))
        receipts = self.ledger()["degradations"]
        self.assertEqual([r["command"] for r in receipts], [
            "record-redteam", "record-prereview", "assign-worker", "enter-review", "enter-review"])
        for receipt in receipts:
            self.assertEqual(receipt["risk"]["level"], risk)
            self.assertEqual(receipt["disclosure"], notice[1])
            self.assertEqual(receipt["policy_version"], 2)

    def test_codex_only_gear_two(self):
        self.gear_two_path(WORKER)

    def test_gemini_only_gear_two(self):
        self.gear_two_path(REVIEWER)

    def test_codex_only_high_risk_gear_two(self):
        self.gear_two_path(WORKER, "high")

    def test_gemini_only_high_risk_gear_two(self):
        self.gear_two_path(REVIEWER, "high")

    def test_default_design_author_must_be_the_live_coordinator(self):
        self.begin("2")
        cmd = ("record-explore", "--author-models", WORKER, "--summary", "coordinator design")
        self.refused(*cmd)
        row = dict(id=PARENT, labels={}, provider=WORKER, updatedAt=UPDATED, archivedAt=None,
                   cwd=str(self.repo), workspaceId="wks_main", status="running")
        self.write(rows=[row])
        native = str(uuid.uuid4())
        self.metadata(row, native)
        self.refused("record-explore", "--author-models", REVIEWER, "--summary", "wrong model")
        self.command(*cmd)
        self.assertEqual(self.ledger()["explore"]["authors"][0]["agent_id"], PARENT)
        self.usage()
        alias = self.registered("Red-Team", WORKER, None, session=native)
        self.refused("record-redteam", "--agent-id", alias, "--model", WORKER, "--summary", "alias", *DISCLOSED)

    def test_disabled_missing_or_bad_policy_never_grants_fallback(self):
        _, reviewer, _ = self.gear1()
        path = self.tmp / "policy.json"
        with patch.object(flow.evidence, "POLICY", path):
            for document in (None, "{}", '{"version":2,"ordinary_fallback":true,"max_age_seconds":120}',
                             '{"version":1,"ordinary_fallback":true,"max_age_seconds":120}',
                             '{"version":2,"quota_fallback":false,"max_age_seconds":120}'):
                if document:
                    flow.write_private(path, document)
                self.refused(*self.enter_args(reviewer), *DISCLOSED)
            self.usage(None, None)
            cross = self.registered("Reviewer", REVIEWER)
            self.refused(*self.enter_args(cross, REVIEWER))
            self.usage(50, 50)
            flow.quota_snapshot(flow.Ctx(self.run_dir, self.home), self.ledger(), refresh=True)
            self.command(*self.enter_args(cross, REVIEWER))
            self.passed()

    def test_author_alias_cannot_falsify_its_own_design(self):
        self.begin("2")
        self.survivor(WORKER)
        native = str(uuid.uuid4())
        author = self.registered("Explorer", WORKER, None, session=native)
        self.command("record-explore", "--author-models", WORKER, "--author-agent-ids", author, "--summary", "design")
        challenger = self.registered("Red-Team", "codex/gpt-6.2-astra", None, session=native)
        self.refused("record-redteam", "--model", "codex/gpt-6.2-astra", "--agent-id", challenger, "--summary",
                     "changed model, same provider thread", *DISCLOSED)
        self.assertEqual(self.ledger()["state"], "EXPLORED")

    def test_replacement_and_cross_slice_do_not_forget_original_worker(self):
        self.begin(slices="fix,other")
        self.survivor(WORKER)
        original = self.implement_as(WORKER)
        old = next(r for r in self.rows() if r["id"] == original)
        native = json.loads(self.metadata_path(old).read_bytes())["runtimeInfo"]["sessionId"]
        replacement = self.registered("Worker", WORKER)
        self.command("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", replacement, *DISCLOSED)
        self.implement_as(WORKER, sid="other")
        for sid in ("fix", "other"):
            alias = self.registered("Reviewer", "codex/gpt-6.2-astra", sid, session=native)
            self.refused(*self.enter_args(alias, "codex/gpt-6.2-astra", sid=sid), *DISCLOSED)

    def test_missing_registration_identity_and_forbidden_model(self):
        self.begin()
        self.command(*self.isolate)
        args = ("assign-worker", "--slice", "fix", "--model", WORKER)
        self.refused(*args)
        self.refused(*args, "--agent-id", str(uuid.uuid4()))
        worker = self.child("Worker", "fix")
        self.refused(*args, "--agent-id", worker["id"])
        self.register(worker, "fix")
        meta = self.metadata_path(worker)
        raw = meta.read_bytes()
        meta.unlink()
        self.refused(*args, "--agent-id", worker["id"])
        flow.write_private(meta, raw.decode("utf-8"))
        self.command(*args, "--agent-id", worker["id"])
        self.commit(self.wt("fix"), "change", "submitted")
        reviewer = self.registered("Reviewer", REVIEWER)
        for model in ("claude/opus", "antigravity/claude-opus-5-5", "proxy/anthropic/claude", "codex/gpt-claude",
                      "antigravity/auto", "google/gemma-3"):
            self.refused(*self.enter_args(reviewer, model))
        self.refused("enter-review", "--slice", "fix", "--reviewer-model", REVIEWER)
        self.command(*self.enter_args(reviewer, REVIEWER))
        other = next(r for r in self.rows() if r["id"] == reviewer)
        self.metadata(other, str(uuid.uuid4()))
        self.refused("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")

    def test_retry_must_refresh_quota_and_reset_approval(self):
        _, reviewer, _ = self.gear1()
        args = self.enter_args(reviewer) + DISCLOSED
        for c, g, opts in ((50, 50, {}), (0, 0, {}), (None, 0, {}), (50, None, {}),
                           (50, 0, {"stale": True}), (50, 0, {"expired": True})):
            self.usage(c, g, **opts)
            self.refused(*args)
        self.usage()
        self.command(*args)
        self.usage(50, 50)
        self.refused("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
        self.usage()
        self.passed()
        self.usage(50, 50)
        self.refused("integrate", "--slice", "fix")
        self.command("reopen-review", "--slice", "fix", "--reason", "restored quota")
        self.assertIsNone(self.slice("fix")["approved_head_sha"])
        self.refused(*args)
        cross = self.registered("Reviewer", REVIEWER)
        self.command(*self.enter_args(cross, REVIEWER))
        self.passed()
        self.complete()

    def test_unknown_reports_preserve_cross_family_review(self):
        self.legacy_high_gear1()
        self.usage(None, None)
        self.implement_as(WORKER, disclosure=())
        same = self.registered("Reviewer", WORKER)
        self.refused(*self.enter_args(same), *HIGH_DISCLOSED)
        cross = self.registered("Reviewer", REVIEWER)
        self.command(*self.enter_args(cross, REVIEWER))
        self.passed()
        self.complete()

    def test_retriage_revokes_prior_authority(self):
        self.gear1()
        self.command("triage", "--gear", "2", "--re-triage", "--slices", "new", "--symptom", "race",
                     "--root", "unsafe shared state", "--risk", "high", "--risk-reason", "concurrency")
        self.assertEqual(self.slice("fix")["state"], "SUPERSEDED")
        self.refused("integrate", "--slice", "fix")
        self.assertEqual(self.ledger()["risk"]["level"], "high")
        self.usage(50, 50)
        flow.quota_snapshot(flow.Ctx(self.run_dir, self.home), self.ledger(), refresh=True)
        self.prepare_design()
        self.command("align", "--slices", "new", "--verify-cmd", self.success)
        self.pre_review()
        self.command("isolate", "--slice", "new", "--branch", "new", "--backend", "git")
        self.usage()
        flow.quota_snapshot(flow.Ctx(self.run_dir, self.home), self.ledger(), refresh=True)
        actor = self.registered("Worker", WORKER, "new")
        assign = ("assign-worker", "--slice", "new", "--model", WORKER, "--agent-id", actor)
        self.refused(*assign)
        # A fresh exhaustion report alone cannot prove the surviving route works.
        self.usage(codex=None, gemini=0)
        self.refused(*assign, *HIGH_DISCLOSED)
        self.usage()
        self.command(*assign, *HIGH_DISCLOSED)
        before, after = self.ledger()["degradations"]
        self.assertNotEqual(before["epoch"], after["epoch"])
        self.assertEqual(after["risk"], {"level": "high", "reason": "concurrency"})
        self.assertEqual(after["disclosure"], HIGH_DISCLOSED[1])

    def test_v1_bound_ledger_requires_fresh_evidence_and_strict_marker(self):
        self.legacy_high_gear1()
        self.command(*self.isolate)
        actor = self.registered("Worker", WORKER)
        assign = ("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", actor)
        state = self.ledger()
        self.usage()
        for marker in (True, False, 1.0, 2.0, "1", 0, 3, None):
            flow.write_private(self.state_file, json.dumps(dict(state, dispatch_policy=marker)))
            self.refused(*assign, *HIGH_DISCLOSED)
        state["dispatch_policy"] = 1
        for patch in (dict(risk=dict(level="high", reason="  ")), dict(risk=dict(level="ordinary", reason=True)),
                      dict(risk=dict(level="unclassified", reason="unclear")), dict(overrides=[dict(cmd="align")])):
            flow.write_private(self.state_file, json.dumps(dict(state, **patch)))
            self.refused(*assign, *HIGH_DISCLOSED)
        flow.write_private(self.state_file, json.dumps(state))
        self.refused(*assign)
        # A fresh exhaustion report alone cannot prove the surviving route works.
        self.usage(codex=None, gemini=0)
        self.refused(*assign, *HIGH_DISCLOSED)
        self.usage()
        self.command(*assign, *HIGH_DISCLOSED)
        self.assertEqual(self.ledger()["dispatch_policy"], 1)
        self.assertEqual(self.ledger()["degradations"][-1]["policy_version"], 2)
        self.commit(self.wt("fix"), "change", "v1 work")
        reviewer = self.registered("Reviewer", WORKER)
        review = self.enter_args(reviewer) + HIGH_DISCLOSED
        self.usage(stale=True)
        self.refused(*review)
        self.usage()
        self.command(*review)

    def test_missing_risk_or_legacy_marker_bars_exception(self):
        self.ready()
        self.usage()
        self.command(*self.isolate)
        state = self.ledger()
        del state["risk"]
        flow.write_private(self.state_file, json.dumps(state))
        actor = self.registered("Worker", WORKER)
        args = ("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", actor)
        self.refused(*args, *DISCLOSED)
        legacy = self.ledger()
        legacy.pop("dispatch_policy")
        legacy.update(risk={"level": "ordinary", "reason": "legacy risk"}, prereview_single_family=True)
        flow.write_private(self.state_file, json.dumps(legacy))
        self.refused(*args, *DISCLOSED)
        self.assertEqual(self.ledger()["slices"]["fix"]["state"], "ISOLATED")
