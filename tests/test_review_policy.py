"""Exercise the production CLI against temporary repositories and isolated fake Paseo accounts."""
import json
import os
import subprocess
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from test_archive import ArchiveFixture, PARENT, UPDATED
from test_flow import flow, WORKER, REVIEWER

DISCLOSED = ("--disclosure", "Operator note recorded with fresh quota verification.")
HIGH_DISCLOSED = ("--disclosure", "High-risk operator note recorded with fresh quota verification.")


class ReviewFixture(ArchiveFixture):
    def setUp(self):
        super().setUp()
        settings = self.tmp / "enabled-policy.json"
        flow.write_private(settings, json.dumps(dict(version=2, max_age_seconds=120)))
        replacement = patch.object(flow.evidence, "POLICY", settings)
        replacement.start()
        self.addCleanup(replacement.stop)

    def usage(self, codex=50, gemini=0, *, stale=False, expired=False, third=None):
        now = datetime.now(timezone.utc)
        stamp = (now - timedelta(minutes=10) if stale else now).isoformat()
        reset = now + timedelta(hours=-1 if expired else 2)
        reports = []
        if codex is not None:
            data = dict(id="weekly", remainingPct=codex, usedPct=100 - codex, resetsAt=reset.isoformat())
            reports.append(dict(id="codex:local", sourceId="codex", fetchedAt=stamp, successfulAt=stamp,
                                report=dict(status="available", windows=[data])))
        agy_windows = []
        if gemini is not None:
            agy_windows.append(dict(id="gemini-weekly", remainingPct=gemini, usedPct=100 - gemini,
                                    resetsAt=reset.isoformat()))
        if third is not None:
            agy_windows.append(dict(id="3p-weekly", remainingPct=third, usedPct=100 - third,
                                    resetsAt=reset.isoformat()))
        if agy_windows:
            reports.append(dict(id="antigravity:local", sourceId="antigravity", fetchedAt=stamp,
                                successfulAt=stamp, report=dict(status="available", windows=agy_windows)))
        self.write(rows=self.rows(), reports=reports, replay=stale)

    def begin(self, gear="1", risk="ordinary", slices="fix"):
        self.command(*self.init)
        self.command("triage", "--gear", gear, "--slices", slices, "--symptom", "incorrect summary",
                     "--root", "summary formatting", "--risk", risk, "--risk-reason",
                     "output only" if risk == "ordinary" else "security boundary")

    def registered(self, role, model, sid="fix", *, session=None, runtime=None):
        row = self.child(role, sid, model=model, session=session)
        if runtime:
            path = self.metadata_path(row)
            record = json.loads(path.read_bytes())
            record["runtimeInfo"].update(runtime)
            flow.write_private(path, json.dumps(record))
        self.register(row, sid)
        return row["id"]

    def implement_as(self, model, *, sid="fix", disclosure=(), content=None):
        self.command("isolate", "--slice", sid, "--branch", sid, "--backend", "git")
        worker = self.registered("Worker", model, sid)
        self.command("assign-worker", "--slice", sid, "--model", model, "--agent-id", worker, *disclosure)
        self.commit(self.wt(sid), "change", content if content is not None else sid)
        return worker

    def gear1(self, model=WORKER, risk="ordinary"):
        self.begin(risk=risk)
        self.usage(50, 50)
        self.implement_as(model)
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
            source, model = full.split("/", 1)
            rows.append(dict(id=f"paseo_eng_{role}_{suffix}", provider=source, model=model, thinkingOptionId="high"))
    return rows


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
        self.implement_as(WORKER)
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

    def test_normal_dispatch_reuses_device_snapshot_and_skips_usage_on_pass_and_integrate(self):
        assign = self.assign()
        self.split_reports((50, 50), (0, 0))
        self.check_calls([self.cached], *assign)
        self.commit(self.wt("fix"), "change", "ready")
        same = self.registered("Reviewer", WORKER)
        self.check_calls([], *self.enter_args(same, WORKER))
        # C8: Mid-turn depletion after enter-review never blocks PASS or integrate.
        self.usage(0, 0)
        flow.quota_snapshot(flow.Ctx(self.run_dir, self.home), self.ledger(), refresh=True)
        self.check_calls([], "record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
        self.check_calls([], "integrate", "--slice", "fix")
        self.assertFalse(self.ledger().get("degradations"))

    def test_cached_exhaustion_blocks_until_confirmed_recovery(self):
        assign = self.assign()
        self.split_reports((0, 50), (0, 50))
        self.check_calls([self.cached], *assign, rejected=True)
        for fresh, fail in (((None, 50), False), ((50, 50), True), ((None, None), False)):
            self.split_reports((0, 50), fresh, fail=fail)
            self.check_calls([], *assign, rejected=True)
            self.check_calls([self.fresh], *assign, *DISCLOSED, rejected=True)
        self.split_reports((0, 50), (50, 50))
        self.check_calls([self.fresh], *assign, *DISCLOSED)
        # C8: render_status tolerates optional disclosure receipts without an exhausted key.
        status_out = self.command("status")
        self.assertIn("Dispatch disclosures", status_out)

    def test_stale_zero_survives_ttl(self):
        assign = self.assign()
        self.split_reports((0, 50), (None, None), stale=True)
        self.check_calls([self.cached, ["usage", "inspect", "antigravity:local", "--refresh", "--json"]],
                         *assign, rejected=True)

    def test_unknown_quota_never_blocks_configured_models(self):
        assign = self.assign()
        self.split_reports((None, None), (None, None), fail=True)
        self.check_calls([self.cached], *assign)
        self.check_calls([], *assign)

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
            self.command(*assign, *DISCLOSED)
        self.assertIn((self.cached, 2), seen)
        self.assertIn((self.fresh, 30), seen)
        self.assertTrue(all(timeout == 30 for args, timeout in seen if args != self.cached))

    def test_explicit_thinking_option_uses_live_model_catalog(self):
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
        self.write(rows=self.rows())
        self.command(*assign)

    def test_agy_3p_exhaustion_blocks_claude_and_gpt_but_allows_agy_gemini(self):
        self.begin()
        self.usage(50, 50, third=0)
        self.command(*self.isolate)
        for blocked_model in ("antigravity/claude-opus-5-5", "antigravity/gpt-6.3-astra"):
            w = self.registered("Worker", blocked_model)
            self.refused("assign-worker", "--slice", "fix", "--model", blocked_model, "--agent-id", w)
        ok_worker = self.registered("Worker", "antigravity/gemini-4-carbon")
        self.command("assign-worker", "--slice", "fix", "--model", "antigravity/gemini-4-carbon", "--agent-id", ok_worker)


class ReviewPolicyTests(ReviewFixture):
    def test_role_free_gear_one_and_two_with_claude_deepseek_openrouter_and_same_model(self):
        for model in (WORKER, REVIEWER, "claude/claude-opus-4-8[1m]", "openrouter/anthropic/claude-3.7-sonnet"):
            with self.subTest(model=model):
                self.run_dir = self.tmp / ("run-" + str(uuid.uuid4())[:8])
                self.begin("2", risk="high")
                self.write(rows=[], providers=["codex", "antigravity", "claude", "openrouter", "deepseek"])
                author, opponent = self.prepare_design(author_model=model, opponent_model=model)
                self.finish(author)
                self.finish(opponent)
                self.command("align", "--slices", "fix", "--verify-cmd", self.success, "--auto-authorized")
                same = self.registered("Reviewer", model, None)
                self.refused("record-prereview", "--reviewer-a-model", model, "--reviewer-b-model", model,
                             "--reviewer-a-agent-id", same, "--reviewer-b-agent-id", same,
                             "--planned-worker-models", model, "--blockers", "0")
                self.pre_review(model=model, worker=model)
                self.implement_as(model, content=model)
                a, b = (self.registered("Reviewer", model) for _ in range(2))
                self.command(*self.enter_args(a, model, lens="A"))
                self.refused(*self.enter_args(a, model, lens="B"))
                self.passed("A")
                self.refused(*self.enter_args(a, model, lens="B"))
                self.refused("integrate", "--slice", "fix")
                self.command(*self.enter_args(b, model, lens="B"))
                self.passed("B")
                self.complete()
                self.assertFalse(self.ledger().get("degradations"))

    def test_custom_provider_non_uuid_cross_provider_alias_rejected(self):
        self.begin()
        self.write(rows=[], providers=["custom-opencode", "opencode"])
        self.command(*self.isolate)
        w = self.registered("Worker", "custom-opencode/custom-coder-v1", session="sess_shared_9988")
        self.command("assign-worker", "--slice", "fix", "--model", "custom-opencode/custom-coder-v1", "--agent-id", w)
        self.commit(self.wt("fix"), "change", "ready")
        alias = self.registered("Reviewer", "opencode/deepseek-v4", session="sess_shared_9988")
        self.refused(*self.enter_args(alias, "opencode/deepseek-v4"))

    def test_prereview_rejects_unverified_and_exhausted_planned_workers(self):
        self.begin("2")
        self.usage(0, 50)
        author, opponent = self.prepare_design(author_model=REVIEWER, opponent_model=REVIEWER)
        self.finish(author)
        self.finish(opponent)
        self.command("align", "--slices", "fix", "--verify-cmd", self.success, "--auto-authorized")
        a, b = (self.registered("Reviewer", REVIEWER, None) for _ in range(2))
        self.refused("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER,
                     "--reviewer-a-agent-id", a, "--reviewer-b-agent-id", b,
                     "--planned-worker-models", "codex/nonexistent-model", "--blockers", "0")
        self.refused("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER,
                     "--reviewer-a-agent-id", a, "--reviewer-b-agent-id", b,
                     "--planned-worker-models", WORKER, "--blockers", "0")

    def test_running_coordinator_updated_at_and_archived_guard_trap6(self):
        self.begin("2")
        later = "2026-12-16T01:05:00.123Z"
        row = dict(id=PARENT, labels={}, provider=WORKER, updatedAt=later, archivedAt=None,
                   cwd=str(self.repo), workspaceId="wks_main", status="running")
        self.write(rows=[row])
        native = str(uuid.uuid4())
        self.metadata(row, native)
        path = self.metadata_path(row)
        stored = json.loads(path.read_bytes())
        # Trap #6: stored["updatedAt"] <= row["updatedAt"] allowed while running & unarchived.
        stored["updatedAt"] = UPDATED
        stored["archivedAt"] = None
        flow.write_private(path, json.dumps(stored))
        self.command("record-explore", "--author-models", WORKER, "--summary", "coordinator design")
        # stored["archivedAt"] != None must always be rejected.
        self.command("triage", "--gear", "2", "--re-triage", "--symptom", "x", "--root", "y")
        stored["archivedAt"] = UPDATED
        flow.write_private(path, json.dumps(stored))
        self.refused("record-explore", "--author-models", WORKER, "--summary", "archived stored")
        # stored["updatedAt"] > row["updatedAt"] must be rejected.
        stored["archivedAt"] = None
        stored["updatedAt"] = "2026-12-16T02:00:00.000Z"
        flow.write_private(path, json.dumps(stored))
        self.refused("record-explore", "--author-models", WORKER, "--summary", "future stored")

    def test_risk_bound_and_identity_guards_enforced_in_authorize_and_check_lenses(self):
        _, reviewer, model = self.gear1()
        self.command(*self.enter_args(reviewer, model))
        state = self.ledger()
        for bad_risk in (None, {}, dict(level="high", reason="  "), dict(level="ordinary", reason=True),
                         dict(level="unclassified", reason="unclear")):
            flow.write_private(self.state_file, json.dumps(dict(state, risk=bad_risk)))
            self.refused("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
        flow.write_private(self.state_file, json.dumps(state))
        self.passed()
        self.complete()

    def test_author_alias_and_replacement_cannot_self_review(self):
        self.begin("2")
        native = str(uuid.uuid4())
        author = self.registered("Explorer", WORKER, None, session=native)
        self.command("record-explore", "--author-models", WORKER, "--author-agent-ids", author, "--summary", "design")
        challenger = self.registered("Red-Team", "codex/gpt-6.2-astra", None, session=native)
        self.refused("record-redteam", "--model", "codex/gpt-6.2-astra", "--agent-id", challenger, "--summary",
                     "changed model, same provider thread")
        self.assertEqual(self.ledger()["state"], "EXPLORED")

        self.run_dir = self.tmp / "run-replace"
        self.begin(slices="fix,other")
        self.usage(50, 50)
        original = self.implement_as(WORKER)
        old = next(r for r in self.rows() if r["id"] == original)
        native_w = json.loads(self.metadata_path(old).read_bytes())["runtimeInfo"]["sessionId"]
        replacement = self.registered("Worker", WORKER)
        self.command("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", replacement)
        self.implement_as(WORKER, sid="other")
        for sid in ("fix", "other"):
            alias = self.registered("Reviewer", "codex/gpt-6.2-astra", sid, session=native_w)
            self.refused(*self.enter_args(alias, "codex/gpt-6.2-astra", sid=sid))

    def test_reassignment_requires_stable_departing_worker_and_rejects_disabled_model(self):
        _, _, model = self.gear1()
        worker = self.slice("fix")["worker_agent_id"]
        old = next(row for row in self.rows() if row["id"] == worker)
        self.metadata(old, str(uuid.uuid4()))
        new = self.registered("Worker", model)
        self.refused("assign-worker", "--slice", "fix", "--model", model, "--agent-id", new)
        # C4: Disabled model in live catalog rejects identity().
        self.run_dir = self.tmp / "run-disabled"
        self.begin(slices="fix2")
        self.write(rows=[], providers=["codex"], models={"codex": [{"id": "gpt-6.1-sol", "disabled": True}]})
        self.command("isolate", "--slice", "fix2", "--branch", "fix2", "--backend", "git")
        w = self.registered("Worker", WORKER, "fix2")
        self.refused("assign-worker", "--slice", "fix2", "--model", WORKER, "--agent-id", w)

    @unittest.skipUnless(os.name == "posix", "requires POSIX DeepSeek credential guarantees")
    def test_expired_deepseek_cooldown_blocks_flow_dispatch(self):
        flow.write_private(self.home / ".config/deepseek/api-key", "fixture-key\n")
        device = flow.quota_cache.Device(self.home, flow.evidence)
        balance = flow._load_helper("deepseek_quota").Balance(flow, device)
        binding = balance.current()
        old = flow.quota_cache.utc(datetime.now(timezone.utc) - timedelta(hours=3))
        row = dict(binding=binding, checked=old, state="exhausted", cooldown=True)
        doc = dict(version=1, balance=row, checksum=flow.quota_cache.digest(row))
        flow.write_private(balance.path, json.dumps(doc, sort_keys=True))
        self.begin()
        self.write(rows=[], providers=["deepseek", "codex"])
        self.command(*self.isolate)
        w = self.registered("Worker", "deepseek/deepseek-flash")
        self.refused("assign-worker", "--slice", "fix", "--model", "deepseek/deepseek-flash", "--agent-id", w)
        self.assertNotIn("deepseek", (self.home / "quota-v1/state.json").read_text())
