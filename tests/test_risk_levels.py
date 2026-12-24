"""Risk routing against a disposable daemon, actual ledger and Git worktrees."""
import json
import os
import uuid
from pathlib import Path
from unittest.mock import patch

from test_review_policy import DISCLOSED, PARENT, REVIEWER, UPDATED, WORKER, ReviewFixture, flow


class LevelFixture(ReviewFixture):
    sites = ("--symptom", "wrong total", "--root", "rounding")
    high = ("triage", *sites, "--re-triage", "--gear", "2", "--risk", "high", "--risk-reason", "permissions")
    ordinary = ("triage", *sites, "--gear", "1", "--risk", "ordinary", "--risk-reason", "bounded algorithm")
    assign = ("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", PARENT)

    def primary(self):
        os.environ.pop("PASEO_PARENT_AGENT_ID", None)
        self.row = dict(id=PARENT, labels={}, provider=WORKER, updatedAt=UPDATED, archivedAt=None,
                        cwd=str(self.repo), workspaceId="wks_main", status="running")
        self.native = str(uuid.uuid4())
        self.write(rows=[self.row])
        self.metadata(self.row, self.native)
        self.usage(50, 50)
        self.command(*self.init)
        self.l2 = (*self.ordinary, "--level", "L2", "--verify-cmd", self.success, "--verify-entry", "README.md")

    def isolate_primary(self, slices="fix"):
        self.primary()
        self.command(*self.l2, "--slices", slices)
        self.command(*self.isolate)

    def implement_primary(self, slices="fix"):
        self.isolate_primary(slices)
        self.command(*self.assign)
        self.commit(self.wt("fix"), "change", "algorithm")
        self.other = self.registered("Reviewer", REVIEWER)
        self.enter = self.enter_args(self.other, REVIEWER)

    def merge_primary(self, slices="fix"):
        self.implement_primary(slices)
        self.command(*self.enter)
        self.passed()
        self.command("integrate", "--slice", "fix")


class PrimaryOwnership(LevelFixture):
    discard = ("discard-slice", "--slice", "fix", "--reason", "withdraw")

    def test_no_children_dirty_checkout_survives_escalation(self):
        self.isolate_primary()
        wt = self.wt("fix")
        new = wt / "draft"
        flow.write_private(new, "untracked user work")
        self.refused(*self.discard)
        self.assertEqual(new.read_text(), "untracked user work")
        new.rename(self.tmp / "saved")
        self.command(*self.assign)
        tracked = wt / "app.py"
        flow.write_private(tracked, "uncommitted work")
        self.refused(*self.discard)
        self.command(*self.high)
        self.refused(*self.discard)
        self.assertEqual(tracked.read_text(), "uncommitted work")
        self.git(wt, "add", "app.py")
        self.refused(*self.discard)
        self.assertFalse(self.ledger().get("agents"))
        self.assertEqual(self.slice("fix")["state"], "SUPERSEDED")

    def test_wrong_owner_before_assignment_and_during_cleanup_retry(self):
        self.isolate_primary()
        wt = self.wt("fix")
        with patch.dict(os.environ, PASEO_AGENT_ID=str(uuid.uuid4())):
            self.refused(*self.high)
            self.refused(*self.discard)
        self.metadata(self.row, str(uuid.uuid4()))
        self.refused(*self.discard)
        self.metadata(self.row, self.native)
        self.command(*self.high)
        self.command("record-explore", "--author-models", WORKER, "--summary", "design only")
        self.assertEqual(self.ledger()["participants"][PARENT]["role"], "Explorer")
        self.child("Reviewer", "fix")  # Bystander, never registered.
        self.command(*self.discard, expected=2)
        self.assertEqual(self.ledger()["pending_cleanup"]["slices"], ["fix"])
        self.write(rows=[self.row])
        with patch.dict(os.environ, PASEO_AGENT_ID=str(uuid.uuid4())):
            self.refused("retry-cleanup")
        self.metadata(self.row, str(uuid.uuid4()))
        self.refused("retry-cleanup")
        self.metadata(self.row, self.native)
        late = wt / "new"
        flow.write_private(late, "late user work")
        self.command("retry-cleanup", expected=2)
        self.assertEqual(late.read_text(), "late user work")
        late.rename(self.tmp / "saved")
        self.command("retry-cleanup")
        self.assertFalse(wt.exists() or self.ledger().get("pending_cleanup"))
        self.assertFalse(self.calls("usage") or self.calls("archive"))

    def test_conflicting_parent_signals_and_valid_primary(self):
        self.isolate_primary()
        path = self.metadata_path(self.row)
        original = json.loads(path.read_bytes())
        parent = {"paseo.parent-agent-id": str(uuid.uuid4())}
        for labels in (parent, {"paseo.parent-server-id": "local"}, {"paseo.parent-agent-id": ""}, None):
            with self.subTest(stored=labels):
                flow.write_private(path, json.dumps(dict(original, labels=labels)))
                self.refused(*self.assign)
        flow.write_private(path, json.dumps(original))
        for detail in ({"ParentAgentId": "other"}, {"ParentServerId": "local"}, {"ParentAgentId": False}):
            self.write(rows=[self.row], detail=detail)
            self.refused(*self.assign)
        self.write(rows=[dict(self.row, labels=parent)], detail={"ParentAgentId": None})
        self.refused(*self.assign)
        self.write(rows=[self.row])
        self.assertFalse(self.calls("usage"))
        self.command(*self.assign)
        flow.write_private(path, json.dumps(dict(original, labels=parent)))
        self.refused(*self.discard)
        flow.write_private(path, json.dumps(original))
        self.command(*self.discard)
        self.assertFalse(self.wt("fix").exists())


class RiskLevels(LevelFixture):
    def test_l1_escalation_preserves_user_edits_and_reviews_whole_task(self):
        guide = (Path(flow.__file__).parents[1] / "SKILL.md").read_text(encoding="utf-8")
        for rule in ("No required ledger", "starting HEAD", "Never hide task edits", "complete app.py delta",
                     "submitted diff and delivered result", "overlap inseparably", "Never reset"):
            self.assertIn(rule, guide)
        user = self.repo / "README.md"
        flow.write_private(user, "user edits")
        start = flow.compute_repo_snapshot(self.repo)
        task = self.repo / "app.py"
        flow.write_private(task, task.read_text().replace("41", "42"))
        delta = self.git(self.repo, "diff", start["head_sha"], "--", "app.py")
        self.assertTrue(delta)
        self.assertFalse(self.run_dir.exists() or self.calls())
        self.begin("2", risk="high")
        self.usage(50, 50)
        for scout in self.prepare_design():
            self.finish(scout)
        self.command("align", "--slices", "fix", "--verify-cmd", self.success)
        self.pre_review()
        self.managed(backend="git")
        self.assertEqual(self.slice("fix")["slice_base"], start["head_sha"])
        self.commit(self.checkout, "app.py", task.read_text())
        self.assertEqual(self.git(self.checkout, "diff", start["head_sha"], "HEAD"), delta)
        for lens in "AB":
            review = self.registered("Reviewer", REVIEWER)
            self.command(*self.enter_args(review, REVIEWER, lens=lens))
            self.passed(lens)
        target = self.tmp / "delivery"
        self.git(self.repo, "worktree", "add", "--detach", str(target), start["head_sha"])
        self.command("integrate", "--slice", "fix", "--into-worktree", str(target))
        self.command("verify-integration", "--cmd", self.success)
        self.assertEqual(self.git(target, "diff", start["head_sha"], "HEAD"), delta)
        self.assertEqual(user.read_text(), "user edits")
        self.assertEqual(self.git(self.repo, "diff", start["head_sha"], "--", "app.py"), delta)

    def test_fresh_only_plan_and_protected_floor(self):
        self.primary()
        self.refused(*self.ordinary, "--level", "L2")
        for risk in ("high", "unknown"):
            args = ("triage", *self.sites, "--gear", "1", "--risk", risk, "--risk-reason", "uncertain")
            self.refused(*args)
            self.refused(*args, "--level", "L2", "--verify-cmd", self.success)
        self.assertEqual(self.calls("usage"), [])
        self.command("triage", *self.sites, "--gear", "2")
        self.assertEqual(self.ledger()["level"], "L3")
        self.refused(*self.ordinary, "--re-triage")
        self.refused(*self.l2, "--re-triage")
        self.command("triage", *self.sites, "--gear", "2", "--re-triage",
                     "--risk", "ordinary", "--risk-reason", "new evidence")
        self.refused(*self.isolate, "--user-override", "skip")
        self.refused("align", "--slices", "fix", "--user-override", "skip")
        self.refused(*self.ordinary, "--re-triage")

    def test_legacy_and_active_tasks_cannot_opt_in(self):
        self.primary()
        st = self.ledger()
        del st["level"]
        flow.write_private(self.state_file, json.dumps(st))
        self.refused(*self.l2)
        self.command(*self.ordinary, "--slices", "fix")
        self.refused(*self.l2, "--re-triage")
        self.command(*self.isolate)
        self.refused(*self.assign)

    def test_actual_primary_only_no_child_or_alias(self):
        self.isolate_primary()
        self.assertEqual(self.calls("usage"), [])
        self.refused(*self.isolate, "--user-override", "skip")
        self.register(self.child("Worker", "fix"), "fix", expected=2)
        self.refused(*self.assign[:-1], self.rows()[1]["id"])
        self.refused(*self.assign[:4], REVIEWER, "--agent-id", PARENT)
        for field in ("PASEO_PARENT_AGENT_ID", "PASEO_AGENT_ID"):
            with patch.dict(os.environ, {field: str(uuid.uuid4())}):
                self.refused(*self.assign)
        self.command(*self.assign)
        self.assertEqual(self.ledger()["participants"][PARENT]["role"], "PrimaryAuthor")
        self.assertNotIn(PARENT, self.ledger().get("agents", {}))
        self.commit(self.wt("fix"), "change", "algorithm")
        alias = self.registered("Reviewer", REVIEWER, session=self.native)
        self.refused(*self.enter_args(alias, REVIEWER))
        self.refused(*self.enter_args(PARENT))
        other = self.registered("Reviewer", REVIEWER)
        self.metadata(self.row, str(uuid.uuid4()))
        self.refused(*self.enter_args(other, REVIEWER))

    def test_fallback_requires_fresh_permission_and_recovery(self):
        self.isolate_primary()
        self.usage()
        self.refused(*self.assign)
        self.command(*self.assign, *DISCLOSED)
        self.commit(self.wt("fix"), "change", "algorithm")
        same = self.registered("Reviewer", WORKER)
        self.refused(*self.enter_args(same))
        self.command(*self.enter_args(same), *DISCLOSED)
        self.passed()
        self.usage(50, 50)
        self.refused("integrate", "--slice", "fix")

    def test_commit_bound_approval_full_regression_and_cleanup(self):
        self.implement_primary()
        self.assertEqual(self.ledger()["verification_plan"]["cmd"], self.success)
        self.refused("align", "--verify-cmd", "other")
        self.command(*self.enter)
        self.passed()
        self.commit(self.wt("fix"), "comment", "another commit")
        self.refused("integrate", "--slice", "fix")
        self.command("reopen-review", "--slice", "fix", "--reason", "changed")
        self.command(*self.enter)
        self.passed()
        self.command("integrate", "--slice", "fix")
        self.refused("verify-integration", "--cmd", "other")
        self.command("verify-integration", "--cmd", self.success)
        self.assertEqual(self.ledger()["state"], "COMPLETED")
        self.assertEqual(self.calls("archive"), [["archive", self.other, "--json"]])
        self.assertFalse(self.wt("fix").exists())

    def test_rejections_and_primary_survive_escalation_to_design(self):
        self.implement_primary()
        for n in range(2):
            self.command(*self.enter)
            self.command("record-review", "--slice", "fix", "--verdict", "BLOCKING",
                         "--blockers", "1", "--counterexample", "rounding at zero")
            if not n:
                self.refused(*self.ordinary, "--re-triage")
                self.refused(*self.l2, "--re-triage")
                self.commit(self.wt("fix"), "change", "revision")
        self.assertEqual(self.ledger()["level"], "L3")
        self.assertEqual(len(self.ledger()["rejected_heads"]), 2)
        self.refused(*self.ordinary, "--re-triage")
        self.command(*self.high)
        self.command("record-explore", "--author-models", WORKER, "--summary", "new design")
        self.assertEqual(self.ledger()["participants"][PARENT]["role"], "PrimaryAuthor")
        self.assertEqual(self.slice("fix")["authors"], self.ledger()["explore"]["authors"])
        self.assertEqual(flow.review_slots(self.ledger()), 2)
        challenger = self.registered("Red-Team", REVIEWER, None)
        self.command("record-redteam", "--model", REVIEWER, "--agent-id", challenger, "--summary", "cases")
        self.command("align", "--slices", "new", "--verify-cmd", self.success, "--verify-entry", "README.md")
        self.refused("isolate", "--slice", "new", "--branch", "new", "--backend", "git", "--user-override", "skip")

    def assert_blocked(self):
        before = self.ledger()
        self.command(*self.high, expected=2)
        self.assertEqual(self.ledger()["state"], "DELIVERY_BLOCKED")
        for key in ("slices", "verification_plan", "participants", "initial_base_sha"):
            self.assertEqual(self.ledger()[key], before[key])
        self.refused("verify-integration", "--cmd", self.success)
        self.refused(*self.ordinary, "--re-triage")
        self.refused(*self.high)
        self.refused("align", "--slices", "new", "--user-override", "skip")
        self.refused("isolate", "--slice", "new", "--branch", "new", "--backend", "git")
        self.refused("retry-cleanup")
        self.assertTrue(self.wt("fix").exists())

    def test_partial_delivery_blocked(self):
        self.merge_primary("fix,second")
        self.assertEqual(self.ledger()["state"], "EXECUTION_READY")
        self.assert_blocked()

    def test_pending_delivery_blocked(self):
        self.merge_primary()
        self.assertEqual(self.ledger()["state"], "MERGED_PENDING_VERIFY")
        self.assert_blocked()
