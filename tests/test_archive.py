"""Real flow checkpoints, temporary HOME and Git, metadata-only fake Paseo."""
import json
import os
import sqlite3
import uuid
from pathlib import Path
from unittest.mock import patch

import test_flow
from test_flow import flow, WORKER, REVIEWER

PARENT = "12345678-1234-1234-1234-123456789abc"
UPDATED = "2026-12-16T01:00:00.123Z"


class ArchiveFixture(test_flow.FlowTestBase):
    use_actor_doubles = False
    mock_source = Path(__file__).with_name("fake_paseo.py").read_text(encoding="utf-8")

    def setUp(self):
        super().setUp()
        self.home = self.tmp
        self.paseo_home = self.home
        self.init = ("init", "--repo", str(self.repo))
        self.isolate = ("isolate", "--slice", "fix", "--branch", "fix", "--backend", "git")
        self.ledger = self.state
        self.state_file = self.run_dir / "state.json"
        self.success = self.py_cmd("pass")
        os.environ.pop("PASEO_HOST", None)
        os.environ.update(HOME=str(self.home), PASEO_HOME=str(self.home),
                          PASEO_AGENT_ID=PARENT, PASEO_SERVER_ID="local", PASEO_WORKSPACE_ID="wks_main")
        self.server = self.home / "server-id"
        flow.write_private(self.server, "local\n")
        self.data = self.home / "fake.json"
        self.write(rows=[])
        self.log = self.home / "calls"
        flow.write_private(self.log, "")
        self.db = sqlite3.connect(self.home / "paseo.db")
        self.sql("CREATE TABLE agent_message_queue_items (recipient_id TEXT)")

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def command(self, *args, expected=0):
        _, out, err = self.flow(*args, expect=expected)
        return out + err

    def ready(self):
        self.gear1_ready("fix")

    def sql(self, statement, *values):
        self.db.execute(statement, values)
        self.db.commit()

    def write(self, **state):
        flow.write_private(self.data, json.dumps(state))

    def rows(self):
        return json.loads(self.data.read_bytes())["rows"]

    def calls(self, cmd=None):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [c for c in calls if not cmd or c[0] == cmd]

    def metadata_path(self, row):
        return self.home / "agents" / "fixture" / (row["id"] + ".json")

    def metadata(self, row, session):
        provider, model = row["provider"].split("/")
        metadata = dict(threadId=session)
        if provider == "antigravity":
            wrapped = {"version": 1, "data": {"sessionId": session}}
            metadata = dict(pluginProviderPersistence=wrapped)
            session = "plugin:" + json.dumps(wrapped)
        data = dict(id=row["id"], provider=provider, workspaceId=row["workspaceId"],
                    cwd=row["cwd"], config=dict(model=model), labels=row["labels"],
                    runtimeInfo=dict(provider=provider, model=model, sessionId=session),
                    persistence=dict(provider=provider, sessionId=session, metadata=metadata))
        flow.write_private(self.metadata_path(row), json.dumps(data))

    def child(self, role, sid=None, external=False, model=None, session=None):
        st = self.ledger()
        sl = st["slices"][sid] if sid else {}
        labels = {"paseo.parent-agent-id": PARENT, "paseo.parent-server-id": "local",
                  "flow-task": st["task_token"], "flow-role": role, "flow-epoch": str(st["alignment_epoch"])}
        if sl:
            labels["flow-slice"] = sl["dispatch_id"]
        if external:
            sl = {}
        row = dict(id=str(uuid.uuid4()), labels=labels, status="idle", archivedAt=None, updatedAt=UPDATED,
                   workspaceId=sl.get("workspace_id") or "wks_main", cwd=sl.get("worktree", str(self.repo)),
                   backgroundWork={"count": 0}, title="[Worker] unreliable title")
        row["provider"] = model or (REVIEWER if role in ("Reviewer", "Red-Team") else WORKER)
        self.metadata(row, session or str(uuid.uuid4()))
        state = json.loads(self.data.read_bytes())
        state["rows"].append(row)
        self.write(**state)
        return row

    def register(self, row, sid=None, expected=0, role=None):
        return self.command("register-agent", "--agent-id", row["id"], "--server-id", "local",
                            "--role", role or row["labels"]["flow-role"],
                            *(("--slice", sid) if sid else ()), expected=expected)

    def finish(self, row, expected=0):
        return self.command("finish-agent", "--agent-id", row["id"], "--no-reuse", "--evidence",
                            "report.md: failed attempt", expected=expected)

    def managed(self, sid="fix", backend="paseo"):
        self.command("isolate", "--slice", sid, "--branch", sid, "--backend", backend)
        self.checkout = self.wt(sid)
        worker = self.child("Worker", sid)
        self.register(worker, sid)
        self.command("assign-worker", "--slice", sid, "--model", WORKER, "--agent-id", worker["id"])
        return worker

    def reviewed(self, backend="paseo"):
        self.ready()
        w = self.managed(backend=backend)
        self.commit(self.checkout, "change", "reviewed")
        r = self.child("Reviewer", "fix", external=True)
        self.register(r, "fix")
        self.command("enter-review", "--slice", "fix", "--reviewer-model", REVIEWER,
                     "--reviewer-agent-id", r["id"])
        self.command("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
        self.command("integrate", "--slice", "fix")
        return w, r

    def prepare_design(self, *, author_model=WORKER, opponent_model=REVIEWER, disclosure=()):
        author = self.child("Explorer", model=author_model)
        self.register(author)
        self.command("record-explore", "--author-models", author_model, "--author-agent-ids", author["id"],
                     "--summary", "options")
        challenger = self.child("Red-Team", model=opponent_model)
        self.register(challenger)
        self.command("record-redteam", "--model", opponent_model, "--agent-id", challenger["id"],
                     "--summary", "risks", *disclosure)
        return author, challenger

    def pre_review(self, *, model=REVIEWER, worker=WORKER, disclosure=()):
        a, b = (self.child("Reviewer", model=model) for _ in range(2))
        self.register(a)
        self.register(b)
        self.command("record-prereview", "--reviewer-a-model", model, "--reviewer-b-model", model,
                     "--reviewer-a-agent-id", a["id"], "--reviewer-b-agent-id", b["id"],
                     "--planned-worker-models", worker, "--blockers", "0", *disclosure)
        return a, b


class ArchiveTests(ArchiveFixture):
    def test_legacy_no_discovery_and_read_only_status(self):
        self.command("status", expected=2)
        self.assertFalse(self.run_dir.exists())
        self.ready()
        st = self.ledger()
        for key in ("task_token", "coordinator_id", "run_dir"):
            del st[key]
        flow.write_private(self.state_file, json.dumps(st))
        self.command(*self.isolate)
        self.command("assign-worker", "--slice", "fix", "--agent-id", str(uuid.uuid4()), "--model", WORKER, expected=2)
        self.command("discard-slice", "--slice", "fix", "--reason", "abandoned")
        self.command("status")
        self.command("retry-cleanup")
        self.assertEqual(self.calls(), [])

    def test_research_only_explorer_needs_no_implementation_slice(self):
        self.command(*self.init)
        explorer = self.child("Explorer")
        self.register(explorer)
        self.command("finish-agent", "--agent-id", explorer["id"], "--no-reuse",
                     "--evidence", "Checked upstream source against the current branch")
        self.assertEqual([call[1] for call in self.calls("archive")], [explorer["id"]])
        self.assertEqual(self.ledger()["state"], "INIT")
        self.assertFalse(self.ledger()["slices"])

    def test_binding_and_retention(self):
        self.ready()
        child = self.child("Explorer")
        for bad in (PARENT, child["id"][:8], " " + child["id"]):
            self.register(dict(child, id=bad), expected=2)
        for key in child["labels"]:
            self.write(rows=[dict(child, labels={**child["labels"], key: "wrong"})])
            self.register(child, expected=2)
        self.write(rows=[child, child])
        self.register(child, expected=2)
        self.write(rows=[child], detail={"ParentAgentId": "other"})
        self.register(child, expected=2)
        self.write(rows=[child])
        self.register(child, role="Reviewer", expected=2)
        self.register(child)
        self.register(child)
        self.register(child, role="Reviewer", expected=2)
        self.command("finish-agent", "--agent-id", child["id"], "--evidence", "result", expected=2)
        self.command("finish-agent", "--agent-id", child["id"], "--no-reuse", "--evidence", " ", expected=2)
        self.command("retry-cleanup")
        self.assertFalse(self.calls("archive"))
        self.finish(child)
        self.finish(child)
        self.assertEqual(self.calls("archive"), [["archive", child["id"], "--json"]])

    def test_monitored_safety_and_metadata_only(self):
        self.ready()
        row = self.child("Red-Team")
        aid = row["id"]
        self.register(row)
        for change in ({"status": "running"}, {"status": "new"}, {"backgroundWork": {"count": 0, "runningCount": 1}}, {"backgroundWork": None},
                       {"backgroundWork": {"count": 1}}, {"backgroundWork": {"count": False}},
                       {"workspaceId": "other"}, {"cwd": "/elsewhere"}, {"archivedAt": "?"}, {"updatedAt": None},
                       {"labels": {**row["labels"], "flow-task": "other"}}, {"labels": {}}):
            self.write(rows=[dict(row, **change)])
            self.finish(row, expected=2)
        for detail in ({"Id": PARENT}, {"UpdatedAt": "other"}, {"Cwd": str(self.tmp)}, {"PendingPermissions": ["pending"]}, {"PendingPermissions": None},
                       {"Status": "running"}, {"ServerId": "elsewhere"}):
            self.write(rows=[row], detail=detail)
            self.finish(row, expected=2)
        for service in ({"serverId": "other"}, {"home": "/other"}, {"connectedDaemon": "offline"},
                        {"localDaemon": "stopped"}):
            self.write(rows=[row], service=service)
            self.finish(row, expected=2)
        self.write(rows=[row], mode="malformed")
        self.assertNotIn("private output", self.finish(row, expected=2))
        self.write(rows=[row])
        with patch.dict(os.environ, PASEO_HOST="remote"):
            self.finish(row, expected=2)
        with patch.dict(os.environ, PASEO_AGENT_ID=str(uuid.uuid4())):
            self.finish(row, expected=2)
        flow.write_private(self.server, "changed")
        self.finish(row, expected=2)
        flow.write_private(self.server, "local")
        self.sql("INSERT INTO agent_message_queue_items VALUES (?)", aid)
        self.finish(row, expected=2)
        self.sql("DROP TABLE agent_message_queue_items")
        self.finish(row, expected=2)
        self.assertFalse(self.calls("archive"))
        self.assertNotIn("private output", self.state_file.read_text())
        self.sql("CREATE TABLE agent_message_queue_items (recipient_id TEXT)")
        self.sql("INSERT INTO agent_message_queue_items VALUES (?)", PARENT)
        row["status"] = "closed"
        for bg in (None, {}, {"count": 1}, {"count": False}):
            self.write(rows=[dict(row, backgroundWork=bg)])
            self.command("retry-cleanup", expected=2)
        del row["backgroundWork"]
        for change in ({"version": "0.20.3"}, {"service": {"daemonVersion": None}},
                       {"service": {"daemonVersion": "0.20.3"}}):
            self.write(rows=[row], **change)
            self.command("retry-cleanup", expected=2)
        self.write(rows=[dict(row, status="idle")])
        self.command("retry-cleanup", expected=2)
        self.write(rows=[row], detail={"Status": "idle"})
        self.command("retry-cleanup", expected=2)
        self.write(rows=[row], second=[dict(row, backgroundWork=None)])
        self.command("retry-cleanup", expected=2)
        self.assertFalse(self.calls("archive"))
        self.write(rows=[row])
        self.command("retry-cleanup")
        self.assertEqual(len(self.calls("archive")), 1)

    def test_cascade_on_either_snapshot_and_reuse(self):
        self.ready()
        row = self.child("Explorer")
        self.register(row)
        other = self.child("Triage")
        other["labels"] = {"paseo.parent-agent-id": row["id"], "paseo.parent-server-id": "other"}
        grand = dict(other, id=str(uuid.uuid4()), labels={"paseo.parent-agent-id": other["id"]})
        self.write(rows=[row, other])
        self.finish(row, expected=2)
        self.write(rows=[row, dict(other, archivedAt=UPDATED), grand])
        self.finish(row, expected=2)
        for extra in (other, dict(other, labels=None)):
            self.write(rows=[row], second=[row, extra])
            self.finish(row, expected=2)
        changed = dict(row, updatedAt="2026-12-16T01:10:30Z")
        self.write(rows=[row], second=[changed])
        self.finish(row, expected=2)
        self.write(rows=[changed])
        self.command("retry-cleanup", expected=2)
        self.command("retry-cleanup", "--confirm-update", row["id"], UPDATED, expected=2)
        self.assertEqual(self.calls("archive"), [])
        self.command("retry-cleanup", "--confirm-update", row["id"], changed["updatedAt"])
        self.assertEqual(len(self.calls("archive")), 1)

    def test_final_gate_status_retry_and_workspace_bypass(self):
        w, r = self.reviewed()
        self.finish(w, expected=2)
        self.finish(r, expected=2)
        self.command("retry-cleanup")
        self.command("verify-integration", "--cmd", self.py_cmd("raise SystemExit(1)"), expected=4)
        self.command("verify-integration", "--cmd", self.py_cmd("open('stray', 'w').close()"), expected=4)
        (self.repo / "stray").unlink()
        self.assertFalse(self.calls("archive"))
        self.write(rows=[dict(w, status="running"), r])
        self.command("verify-integration", "--cmd", self.success, expected=2)
        self.assertEqual(self.calls("archive"), [["archive", r["id"], "--json"]])
        self.assertTrue(self.checkout.exists())
        self.assertEqual(len(self.calls("workspace")), 1)
        before = self.calls(), self.state_file.read_bytes()
        status = json.loads(self.command("status", "--json"))
        self.assertEqual(status["next"], ["retry-cleanup"])
        self.assertIn("running", status["agents"][w["id"]]["hold"])
        self.assertEqual(before, (self.calls(), self.state_file.read_bytes()))
        self.command("discard-slice", "--slice", "fix", "--reason", "bypass", expected=2)
        self.command("verify-integration", "--cmd", self.success, expected=2)
        (self.repo / "stray").touch()
        self.command("retry-cleanup", expected=2)
        (self.repo / "stray").unlink()
        other = dict(w, id=str(uuid.uuid4()), labels={})
        self.write(rows=[w, self.rows()[1], other])
        self.command("retry-cleanup", expected=2)
        self.assertTrue(self.checkout.exists())
        self.assertEqual(len(self.calls("workspace")), 1)
        self.write(rows=self.rows()[:2], mode="workspace-fail")
        self.command("retry-cleanup", expected=2)
        self.assertTrue(self.checkout.exists())
        self.write(rows=self.rows())
        self.command("retry-cleanup")
        self.command("retry-cleanup")
        self.assertEqual(len(self.calls("archive")), 2)
        self.assertFalse(self.checkout.exists())
        self.assertEqual(self.ledger()["state"], "COMPLETED")
        self.assertEqual(self.calls()[-1], ["workspace", "archive", "wks_fix", "--json"])

    def test_crash_between_archive_and_readback(self):
        w, r = self.reviewed()
        self.write(rows=[w, dict(r, archivedAt=UPDATED)])
        real = flow.run_paseo

        def crash(ctx, args, **kwargs):
            result = real(ctx, args, **kwargs)
            if args[0] == "archive":
                raise KeyboardInterrupt
            return result

        with patch.object(flow, "run_paseo", crash), self.assertRaises(KeyboardInterrupt):
            self.command("verify-integration", "--cmd", self.success)
        self.assertIn("pending_cleanup", self.ledger())
        self.command("retry-cleanup")
        self.assertEqual(self.calls("archive"), [["archive", w["id"], "--json"]])
        self.assertEqual(self.ledger()["state"], "COMPLETED")

    def test_discard_limits_scope_and_rejects_rebinding(self):
        self.ready()
        w = self.managed()
        r = self.child("Reviewer")
        self.register(r)
        self.command("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", r["id"], expected=2)
        for mode in ("fail", "noop"):
            self.write(rows=[w, r], mode=mode)
            if mode == "fail":
                self.command("discard-slice", "--slice", "fix", "--reason", "obsolete", expected=2)
            else:
                self.command("retry-cleanup", expected=2)
            self.assertTrue(self.checkout.exists())
        self.write(rows=[w, r])
        self.command("retry-cleanup")
        self.assertTrue(all(c[1] == w["id"] for c in self.calls("archive")))
        self.assertNotIn("archived_at", self.ledger()["agents"][r["id"]])
        self.command(*self.isolate)
        self.register(w, "fix", expected=2)
        self.command("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", w["id"], expected=2)

    def test_rejection_and_reviewer_reuse(self):
        self.ready()
        worker = self.managed()
        reviewer = self.child("Reviewer", "fix")
        self.register(reviewer, "fix")
        enter = ("enter-review", "--slice", "fix", "--reviewer-agent-id", reviewer["id"], "--reviewer-model")
        record = ("record-review", "--slice", "fix", "--verdict")
        self.commit(self.checkout, "change", "first")
        self.command(*enter, WORKER, expected=2)
        self.command(*enter, REVIEWER)
        self.command(*record, "BLOCKING", "--blockers", "1", "--counterexample", "empty")
        self.command("retry-cleanup", "--confirm-update", worker["id"], UPDATED)
        self.finish(reviewer, expected=2)
        self.command("assign-worker", "--slice", "fix", "--agent-id", worker["id"], "--model", WORKER)
        self.commit(self.checkout, "change", "second")
        self.command(*enter, REVIEWER)
        self.command(*record, "PASS", "--blockers", "0")
        self.command("integrate", "--slice", "fix")
        self.assertEqual(self.calls("archive"), [])
        self.command("verify-integration", "--cmd", self.success)
        self.assertCountEqual([c[1] for c in self.calls("archive")], [worker["id"], reviewer["id"]])

    def test_kill_releases_task_level_and_slice(self):
        self.command(*self.init)
        scout = self.child("Triage")
        self.register(scout)
        self.command("triage", "--gear", "3", "--symptom", "X", "--root", "Y")
        author, challenger = self.prepare_design()
        self.command("align", "--slices", "fix", "--auto-authorized", "--spike-hypothesis", "test",
                     "--spike-samples", "inputs", "--go-criteria", "no failures")
        self.command(*self.isolate, "--kind", "spike")
        self.checkout = self.run_dir / "worktrees" / "fix"
        worker = self.child("Worker", "fix")
        self.register(worker, "fix")
        self.command("assign-worker", "--slice", "fix", "--agent-id", worker["id"], "--model", WORKER)
        self.commit(self.checkout, "change", "spike")
        reviewer = self.child("Reviewer", "fix")
        self.register(reviewer, "fix")
        self.command("enter-review", "--slice", "fix", "--reviewer-model", REVIEWER, "--lens", "audit",
                     "--reviewer-agent-id", reviewer["id"])
        self.command("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0", "--lens", "audit")
        self.assertEqual(self.calls("archive"), [])
        kill = ("decide-spike", "--slice", "fix", "--decision", "kill", "--summary", "failed")
        explorer = self.child("Explorer")
        self.register(explorer)
        self.assertIn("finish-agent", self.command(*kill, expected=2))
        self.assertFalse(self.calls("archive"))
        self.assertNotIn("pending_cleanup", self.ledger())
        for row in (author, challenger, explorer):
            self.finish(row)
        self.command(*kill)
        self.assertEqual(self.ledger()["state"], "DISCARDED")
        self.assertCountEqual([c[1] for c in self.calls("archive")],
                              [row["id"] for row in (worker, scout, explorer, author, challenger, reviewer)])

    def test_task_and_epoch_isolation(self):
        self.ready()
        first = self.child("Explorer")
        self.command("triage", "--gear", "1", "--symptom", "X", "--root", "Z", "--re-triage",
                     "--risk", "ordinary", "--risk-reason", "output only")
        self.register(first, expected=2)
        second = self.child("Explorer")
        self.register(second)
        old = self.run_dir
        self.run_dir = self.home / "other-task"
        self.ready()
        self.register(first, expected=2)
        self.run_dir = old
        self.finish(second)
        self.assertEqual(self.calls("archive"), [["archive", second["id"], "--json"]])

    def test_workspace_cascade_and_rollback(self):
        self.ready()
        observer = self.child("Reviewer")
        self.register(observer)
        bystander = dict(observer, id=str(uuid.uuid4()), workspaceId="wks_fix", labels={})
        self.write(rows=[observer, bystander])
        with patch.object(flow, "_verify_new_worktree", side_effect=flow.FlowError("bad worktree")):
            result = self.command("isolate", "--slice", "fix", "--branch", "fix", "--backend", "paseo", expected=2)
        self.assertIn("rollback retained", result)
        self.assertTrue((self.home / "fix").is_dir())
        self.assertEqual(len(self.calls("workspace")), 1)
        self.assertFalse(self.calls("archive"))

    def test_reopened_and_unobserved_revision_are_never_silently_released(self):
        w, r = self.reviewed()
        e = self.child("Explorer")
        self.register(e)
        self.finish(e)
        self.write(rows=[w, r, e], mode="malformed")
        self.command("verify-integration", "--cmd", self.success, expected=2)
        w["updatedAt"] = "2026-12-16T02:05:00Z"
        self.write(rows=[w, r, e])
        self.command("retry-cleanup", expected=2)
        held = self.ledger()["agents"]
        self.assertIn("reopened", held[e["id"]]["hold"])
        self.assertIn("changed", held[w["id"]]["hold"])
        self.assertEqual([c[1] for c in self.calls("archive")], [e["id"], r["id"]])
        self.write(rows=[w, self.rows()[1], dict(e, archivedAt=UPDATED)])
        self.command("retry-cleanup", "--confirm-update", w["id"], w["updatedAt"])
        self.assertEqual(self.ledger()["state"], "COMPLETED")
        self.assertEqual([c[1] for c in self.calls("archive")], [e["id"], r["id"], w["id"]])

    def test_unregistered_workspace_member_even_without_any_successful_registration(self):
        self.ready()
        self.command("isolate", "--slice", "fix", "--branch", "fix", "--backend", "paseo")
        child = self.child("Worker", "fix")
        self.register(child, "fix", role="Reviewer", expected=2)
        before = self.ledger_snapshot()
        self.command("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", child["id"], expected=2)
        self.assertEqual(before, self.ledger_snapshot())
        self.register(child, "fix", role="Reviewer", expected=2)
        self.assertFalse(self.ledger().get("agents"))
        self.command("discard-slice", "--slice", "fix", "--reason", "end", expected=2)
        self.assertTrue(self.wt("fix").exists())
        self.assertIn("unarchived", self.ledger()["pending_cleanup"]["hold"])
        self.assertIn("unarchived", self.command("status"))
        self.assertNotIn(child["id"], json.loads(self.command("status", "--json")).get("agents", {}))
        self.write(rows=[dict(child, workspaceId="other", cwd=str(self.wt("fix") / "subdir"))])
        self.command("retry-cleanup", expected=2)
        self.assertEqual(len(self.calls("workspace")), 1)
        self.write(rows=[])
        flow.write_private(self.server, "other")
        self.command("retry-cleanup", expected=2)
        self.assertTrue(self.wt("fix").exists())
        flow.write_private(self.server, "local")
        self.command("retry-cleanup")
        self.assertFalse(self.wt("fix").exists())
        self.assertFalse(self.calls("archive"))

    def test_old_rows_do_not_mask_a_live_descendant(self):
        self.ready()
        w = self.managed()
        historical = [dict(id=str(uuid.uuid4()), labels={}, cwd=None if i % 2 else "~/gone",
                           archivedAt=UPDATED, workspaceId=None, status="closed") for i in range(588)]
        historical[-1]["labels"] = {"paseo.parent-agent-id": w["id"]}
        nested = dict(w, id=str(uuid.uuid4()), labels={"paseo.parent-agent-id": historical[-1]["id"]},
                      workspaceId="other", cwd=str(self.repo))
        self.write(rows=[w, *historical, nested])
        self.command("discard-slice", "--slice", "fix", "--reason", "end", expected=2)
        self.assertIn("descendant", self.ledger()["agents"][w["id"]]["hold"])
        self.assertFalse(self.calls("archive"))
        self.write(rows=[w, *historical, dict(nested, archivedAt=UPDATED)])
        self.command("retry-cleanup")
        self.assertEqual(self.calls("archive"), [["archive", w["id"], "--json"]])
        self.assertFalse(self.wt("fix").exists())

    def interrupt_workspace_archive(self, *args):
        real = flow.run_paseo

        def crash(ctx, args, **kwargs):
            result = real(ctx, args, **kwargs)
            if args[:2] == ["workspace", "archive"]:
                raise KeyboardInterrupt
            return result

        with patch.object(flow, "run_paseo", crash), self.assertRaises(KeyboardInterrupt):
            self.command(*args)

    def test_workspace_receipt_interruption_and_changed_binding(self):
        w, r = self.reviewed()
        self.write(rows=[w, r], mode="wrong-workspace")
        self.command("verify-integration", "--cmd", self.success, expected=2)
        self.assertFalse([c for c in self.calls("workspace") if c[1] == "archive"])
        self.assertTrue(self.checkout.exists())
        self.write(rows=self.rows())
        self.interrupt_workspace_archive("retry-cleanup")
        self.assertFalse(self.checkout.exists())
        self.assertIn("pending_cleanup", self.ledger())
        self.command("retry-cleanup")
        self.assertEqual(len([c for c in self.calls("workspace") if c[1] == "archive"]), 1)
        self.assertEqual(len(self.calls("archive")), 2)
        self.assertFalse(flow.branch_exists(self.repo, "fix"))
        self.assertEqual(self.ledger()["state"], "COMPLETED")

    def test_crash_before_later_child_was_observed(self):
        first, later = sorted(self.reviewed(), key=lambda row: row["id"])
        real = flow.run_paseo

        def crash(ctx, args, **kwargs):
            result = real(ctx, args, **kwargs)
            if args[0] == "archive":
                raise KeyboardInterrupt
            return result

        with patch.object(flow, "run_paseo", crash), self.assertRaises(KeyboardInterrupt):
            self.command("verify-integration", "--cmd", self.success)
        rows = self.rows()
        updated = "2026-12-16T02:05:00Z"
        next(r for r in rows if r["id"] == later["id"])["updatedAt"] = updated
        self.write(rows=rows)
        self.command("retry-cleanup", expected=2)
        self.assertEqual(self.calls("archive"), [["archive", first["id"], "--json"]])
        self.command("retry-cleanup", "--confirm-update", later["id"], updated)
        self.assertEqual(self.ledger()["state"], "COMPLETED")

    def test_coordinator_auto_falls_back_and_cleans_up_without_cli(self):
        self.server.unlink()
        with patch.dict(os.environ, PASEO_BIN=str(self.tmp / "missing")):
            self.ready()
            self.command("isolate", "--slice", "fix", "--branch", "fix", "--backend", "auto")
            self.assertEqual(self.slice("fix")["backend"], "git")
            self.command("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", "opaque-id", expected=2)
            self.command("discard-slice", "--slice", "fix", "--reason", "end")
        self.assertFalse(self.wt("fix").exists())
        self.assertFalse(self.calls())

    def test_compatible_upgrade_keeps_full_checks(self):
        self.ready()
        w = self.managed()
        upgrade = dict(version="0.20.3", service={"daemonVersion": "0.20.3"})
        self.write(rows=[dict(w, status="running")], **upgrade)
        self.command("discard-slice", "--slice", "fix", "--reason", "end", expected=2)
        self.assertFalse(self.calls("archive"))
        self.write(rows=[w], **upgrade)
        self.command("retry-cleanup")
        self.assertEqual(self.calls("archive"), [["archive", w["id"], "--json"]])
        self.assertFalse(self.checkout.exists())

    def test_registered_git_child_still_requires_the_original_service(self):
        self.ready()
        self.command(*self.isolate)
        child = self.child("Worker", "fix")
        self.register(child, "fix")
        with patch.dict(os.environ, PASEO_BIN=str(self.tmp / "missing")):
            self.command("discard-slice", "--slice", "fix", "--reason", "end", expected=2)
        self.assertTrue(self.wt("fix").exists())
        self.assertFalse(self.calls("archive"))
        self.command("retry-cleanup")
        self.assertEqual(self.calls("archive"), [["archive", child["id"], "--json"]])
        self.assertFalse(self.wt("fix").exists())

    def assert_drift_retained(self, worker, terminal):
        wt = self.checkout
        head = self.git(wt, "rev-parse", "HEAD")
        flow.write_private(self.repo / ".git" / "info" / "exclude", "/build/\n/later\n")
        (wt / "build").mkdir()
        flow.write_private(wt / "build" / "existing", "prior output")
        flow.write_private(wt / "later", "old")
        participants = self.rows()
        self.assertIn(worker, participants)
        self.write(rows=[dict(row, status="running") for row in participants])
        self.command(*terminal, expected=2)
        self.assertEqual(self.slice("fix")["cleanup_head"], head)
        self.assertIn("running", self.ledger()["agents"][worker["id"]]["hold"])
        self.write(rows=participants)

        def retained():
            self.command("retry-cleanup", expected=2)
            self.assertEqual(self.slice("fix")["cleanup_head"], head)
            self.assertTrue(wt.is_dir())
            self.assertFalse(self.calls("archive"))
            self.assertFalse([c for c in self.calls("workspace") if c[1] == "archive"])

        flow.write_private(wt / "later", "preserve")
        retained()
        status = json.loads(self.command("status", "--json"))
        self.assertEqual(status["slices"]["fix"]["cleanup_head"], head)
        self.assertIn("ignored", status["pending_cleanup"]["hold"])
        self.assertEqual((wt / "later").read_text(), "preserve")
        (wt / "later").rename(self.tmp / "keep-later")
        for rel in ("new", "build/extra"):
            with self.subTest(rel=rel):
                flow.write_private(wt / rel, "keep")
                retained()
                self.assertEqual((wt / rel).read_text(), "keep")
                (wt / rel).rename(self.tmp / ("saved-" + Path(rel).name))
        flow.write_private(wt / "app.py", "changed")
        retained()
        self.git(wt, "add", "app.py")
        retained()
        self.assertEqual(self.git(wt, "show", ":app.py"), "changed")
        self.git(wt, "commit", "-qm", "later")
        later = self.git(wt, "rev-parse", "HEAD")
        retained()
        self.assertEqual(self.git(self.repo, "rev-parse", "fix"), later)
        self.git(wt, "branch", "-m", "preserved")
        self.git(wt, "branch", "fix", head)
        retained()
        self.git(wt, "checkout", "-q", "fix")
        with patch.object(flow, "git_raw", wraps=flow.git_raw) as calls:
            self.command("retry-cleanup")
        for call in calls.call_args_list:
            if call.args[1:3] == ("worktree", "remove"):
                self.assertNotIn("--force", call.args)
        self.assertFalse(wt.exists())
        self.assertEqual((self.tmp / "keep-later").read_text(), "preserve")
        self.assertEqual(self.git(self.repo, "rev-parse", "preserved"), later)
        self.assertFalse(flow.branch_exists(self.repo, "fix"))
        self.assertCountEqual(self.calls("archive"), [["archive", row["id"], "--json"] for row in participants])

    def test_verified_git_cleanup_rejects_drift_while_worker_busy(self):
        worker, _ = self.reviewed("git")
        self.assert_drift_retained(worker, ("verify-integration", "--cmd", self.success))
        self.assertEqual(self.ledger()["state"], "COMPLETED")

    def test_discard_paseo_cleanup_rejects_drift_while_worker_busy(self):
        self.ready()
        worker = self.managed()
        self.assert_drift_retained(worker, ("discard-slice", "--slice", "fix", "--reason", "end"))

    def test_integrated_slice_requires_approved_head_before_release(self):
        self.reviewed()
        self.commit(self.checkout, "extra", "post-review")
        self.command("verify-integration", "--cmd", self.success, expected=2)
        self.assertFalse(self.calls("archive"))
        self.assertNotIn("pending_cleanup", self.ledger())
        self.assertTrue(self.checkout.exists())

    def test_scout_evidence_scoped_to_each_dispatch(self):
        self.ready()
        unrelated = self.child("Explorer")
        self.register(unrelated)
        for role in ("Explorer", "Red-Team"):
            self.command(*self.isolate)
            scout = self.child(role, "fix")
            self.register(scout, "fix")
            discard = ("discard-slice", "--slice", "fix", "--reason", "end")
            before = self.ledger_snapshot(), self.calls()
            self.assertIn("finish-agent", self.command(*discard, expected=2))
            self.command("finish-agent", "--agent-id", scout["id"], "--evidence", "result", expected=2)
            self.assertEqual(before, (self.ledger_snapshot(), self.calls()))
            self.finish(scout)
            self.command(*discard)
            self.assertFalse(self.wt("fix").exists())
            self.assertNotIn("archived_at", self.ledger()["agents"][unrelated["id"]])
        self.assertEqual(len(self.calls("archive")), 2)

    def test_final_release_requires_all_scout_evidence_before_command(self):
        worker, reviewer = self.reviewed()
        scouts = [self.child(role) for role in ("Explorer", "Red-Team")]
        for row in scouts:
            self.register(row)
        marker = self.tmp / "verification-ran"
        verify = ("verify-integration", "--cmd", self.py_cmd(
            "from pathlib import Path\nPath(%r).touch()" % str(marker)))
        for scout in scouts:
            before = self.ledger_snapshot(), self.calls()
            self.assertIn(scout["id"], self.command(*verify, expected=2))
            self.assertEqual(before, (self.ledger_snapshot(), self.calls()))
            self.assertFalse(marker.exists())
            self.finish(scout)
        self.command(*verify)
        self.assertTrue(marker.exists())
        self.assertCountEqual([c[1] for c in self.calls("archive")],
                              [row["id"] for row in [worker, reviewer, *scouts]])

    def test_dispute_discard_requires_evidence_even_for_an_external_scout(self):
        self.command(*self.init)
        self.command("triage", "--gear", "2", "--symptom", "X", "--root", "Y")
        self.prepare_design()
        self.command("align", "--slices", "fix")
        self.pre_review()
        self.managed(backend="git")
        scout = self.child("Red-Team", "fix", external=True)
        self.register(scout, "fix")
        for _ in range(2):
            self.command("record-verify-fail", "--slice", "fix", "--summary", "failed")
        discard = ("resolve-dispute", "--slice", "fix", "--action", "discard", "--reason", "end")
        self.assertIn("finish-agent", self.command(*discard, expected=2))
        self.assertNotIn("pending_cleanup", self.ledger())
        self.assertFalse(self.calls("archive"))
        self.finish(scout)
        self.command(*discard)
        self.assertFalse(self.wt("fix").exists())

    def simulate_prior_pending(self):
        state = self.ledger()
        self.assertIn("pending_cleanup", state)
        for key in ("cleanup_head", "cleanup_ignored", "removal_started"):
            state["slices"]["fix"].pop(key, None)
        for record in state["agents"].values():
            record.pop("no_reuse", None)
        flow.write_private(self.state_file, json.dumps(state))

    def test_prior_pending_request_cannot_bypass_no_reuse_confirmation(self):
        self.ready()
        self.command(*self.isolate)
        scout = self.child("Explorer", "fix")
        self.register(scout, "fix")
        self.write(rows=[dict(scout, status="running")])
        self.finish(scout, expected=2)
        self.command("discard-slice", "--slice", "fix", "--reason", "end", expected=2)
        self.simulate_prior_pending()
        self.write(rows=[scout])
        self.assertIn("finish-agent", self.command("retry-cleanup", expected=2))
        self.assertFalse(self.calls("archive"))
        self.finish(scout)
        self.assertFalse(self.calls("archive"))
        later = self.commit(self.wt("fix"), "later", "keep me")
        self.assertIn("--legacy-backup", self.command("retry-cleanup", expected=2))
        recover = ("retry-cleanup", "--legacy-backup", "fix")
        for invalid in ("fix", "main", "missing"):
            self.command(*recover, invalid, expected=2)
        self.assertNotIn("cleanup_head", self.slice("fix"))
        self.assertFalse(self.calls("archive"))
        self.git(self.repo, "branch", "preserved", later)
        self.command(*recover, "preserved")
        self.assertEqual(self.git(self.repo, "rev-parse", "preserved"), later)
        self.assertFalse(self.wt("fix").exists())
        self.assertEqual(self.calls("archive"), [["archive", scout["id"], "--json"]])

    def test_paseo_rechecks_after_last_workspace_observation(self):
        self.ready()
        worker = self.managed()
        real = flow.agent_archive.LocalAgents.guard_workspace
        late = self.checkout / "late"

        def insert_file(client, *args):
            real(client, *args)
            if self.calls("workspace")[-1][1] == "ls":
                flow.write_private(late, "new work")

        with patch.object(flow.agent_archive.LocalAgents, "guard_workspace", insert_file):
            self.command("discard-slice", "--slice", "fix", "--reason", "end", expected=2)
        self.assertEqual(late.read_text(), "new work")
        self.assertFalse([c for c in self.calls("workspace") if c[1] == "archive"])
        late.rename(self.tmp / "preserved")
        self.command("retry-cleanup")
        self.assertFalse(self.checkout.exists())
        self.assertEqual(self.calls("archive"), [["archive", worker["id"], "--json"]])

    def paused_git_verification(self):
        self.reviewed("git")
        rows = self.rows()
        self.write(rows=[dict(r, status="running") for r in rows])
        self.command("verify-integration", "--cmd", self.success, expected=2)
        self.write(rows=rows)

    def test_hidden_index_entries_block_release_without_index_edits(self):
        self.paused_git_verification()
        wt = self.checkout
        index = Path(self.git(wt, "rev-parse", "--absolute-git-dir")) / "index"
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                self.git(wt, "update-index", "--" + flag, "app.py")
                flow.write_private(wt / "app.py", "preserve")
                before = index.read_bytes()
                self.assertIn("index", self.command("retry-cleanup", expected=2))
                self.assertEqual(index.read_bytes(), before)
                self.assertEqual((wt / "app.py").read_text(), "preserve")
                self.assertFalse(self.calls("archive"))
                self.git(wt, "update-index", "--no-" + flag, "app.py")
                (wt / "app.py").rename(self.tmp / flag)
                self.git(wt, "checkout", "--", "app.py")
        self.command("retry-cleanup")
        self.assertEqual(self.ledger()["state"], "COMPLETED")

    def test_prior_verified_cleanup_uses_approval_and_empty_ignored_allowance(self):
        self.paused_git_verification()
        self.simulate_prior_pending()
        wt = self.checkout
        approved = self.slice("fix")["approved_head_sha"]
        self.command("retry-cleanup", "--legacy-backup", "fix", "main", expected=2)
        later = self.commit(wt, "extra", "keep")
        self.command("retry-cleanup", expected=2)
        self.assertEqual(self.git(wt, "rev-parse", "HEAD"), later)
        self.git(wt, "branch", "-m", "preserved")
        self.git(wt, "checkout", "-qb", "fix", approved)
        flow.write_private(self.repo / ".git" / "info" / "exclude", "/late\n")
        flow.write_private(wt / "late", "preserve")
        self.assertIn("ignored", self.command("retry-cleanup", expected=2))
        self.assertEqual(self.slice("fix")["cleanup_head"], approved)
        (wt / "late").rename(self.tmp / "saved")
        self.assertFalse(self.calls("archive"))
        self.command("retry-cleanup")
        self.assertEqual(self.ledger()["state"], "COMPLETED")
        self.assertFalse(wt.exists())

    def assert_rollback_protection(self, backend, hidden=False):
        self.ready()
        scout = self.child("Triage")
        self.register(scout)
        flow.write_private(self.repo / ".git" / "info" / "exclude", "/local-output\n")
        wt = self.home / "fix" if backend == "paseo" else self.run_dir / "worktrees" / "fix"
        verify = flow._verify_new_worktree
        guard = flow.agent_archive.LocalAgents.guard_workspace
        path = wt / ("app.py" if hidden else "local-output")

        initial = True

        def fail_initial(*args):
            nonlocal initial
            if initial:
                initial = False
                raise flow.FlowError("failed initial checkout verification")
            return verify(*args)

        def insert_work(client, *args):
            guard(client, *args)
            if backend == "git" or self.calls("workspace")[-1][1] == "ls":
                if hidden:
                    self.git(wt, "update-index", "--assume-unchanged", "app.py")
                flow.write_private(path, "keep")

        with patch.object(flow, "_verify_new_worktree", fail_initial), patch.object(
                flow.agent_archive.LocalAgents, "guard_workspace", insert_work):
            result = self.command("isolate", "--slice", "fix", "--branch", "fix", "--backend", backend, expected=2)
        self.assertIn("rollback retained", result)
        self.assertIn("index" if hidden else "ignored", result)
        self.assertEqual(path.read_text(), "keep")
        self.assertTrue(flow.branch_exists(self.repo, "fix"))
        self.assertFalse([c for c in self.calls("workspace") if c[1] == "archive"])

    def test_paseo_rollback_preserves_late_ignored_work(self):
        self.assert_rollback_protection("paseo")

    def test_git_rollback_preserves_late_ignored_work(self):
        self.assert_rollback_protection("git")

    def test_rollback_preserves_hidden_index_changes(self):
        self.assert_rollback_protection("paseo", hidden=True)

    def prior_workspace_checkpoint(self, *, failed=False):
        self.reviewed()
        if failed:
            self.write(rows=self.rows(), mode="workspace-fail")
            self.command("verify-integration", "--cmd", self.success, expected=2)
            self.write(rows=self.rows())
        else:
            self.interrupt_workspace_archive("verify-integration", "--cmd", self.success)
        self.assertEqual(self.checkout.exists(), failed)
        # Reproduce the unpublished on-disk shape without requiring Git history in CI.
        state = self.ledger()
        sl = state["slices"]["fix"]
        self.assertEqual(sl["cleanup_head"], sl["approved_head_sha"])
        self.assertNotIn("archived", sl)
        del sl["cleanup_ignored"], sl["removal_started"]
        flow.write_private(self.state_file, json.dumps(state))
        return state

    def test_prior_workspace_receipt_requires_confirmed_absence(self):
        state = self.prior_workspace_checkpoint()
        pin = state["slices"]["fix"]["cleanup_head"]
        ws = self.home / "workspace.json"
        for entry in ({"workspaceId": "wks_fix", "cwd": str(self.checkout), "isolation": "worktree"},
                      {"workspaceId": "wks_other", "cwd": str(self.checkout)}, {"unknown": True}):
            flow.write_private(ws, json.dumps(entry))
            self.command("retry-cleanup", expected=2)
            self.assertNotIn("archived", self.slice("fix"))
            self.assertEqual(self.git(self.repo, "rev-parse", "fix"), pin)
        flow.write_private(ws, "null")
        self.command("retry-cleanup")
        self.assertEqual(self.ledger()["state"], "COMPLETED")
        self.assertTrue(self.slice("fix")["archived"])
        self.assertEqual(self.slice("fix")["cleanup_head"], pin)
        self.assertFalse(flow.branch_exists(self.repo, "fix"))
        self.assertEqual(len([c for c in self.calls("workspace") if c[1] == "archive"]), 1)
        self.assertEqual(len(self.calls("archive")), 2)

    def test_prior_workspace_receipt_cannot_replace_missing_or_inconsistent_proof(self):
        state = self.prior_workspace_checkpoint()
        original = json.dumps(state)
        pin = state["slices"]["fix"]["cleanup_head"]
        base = state["slices"]["fix"]["base_sha"]
        for change in ("modern", "unpinned", "different", "child", "identity", "verification"):
            state = json.loads(original)
            sl = state["slices"]["fix"]
            if change == "modern":
                sl["cleanup_ignored"] = []
            elif change == "unpinned":
                del sl["cleanup_head"]
            elif change == "different":
                sl["cleanup_head"] = base
            elif change == "identity":
                sl["workspace_id"] = "wks_mismatch"
            elif change == "child":
                del next(iter(state["agents"].values()))["archived_at"]
            else:
                state["verifications"][-1]["exit_code"] = 1
            flow.write_private(self.state_file, json.dumps(state))
            self.command("retry-cleanup", expected=2)
            if change == "unpinned":
                self.command("retry-cleanup", expected=2)
            self.assertNotIn("archived", self.slice("fix"))
            self.assertEqual(self.git(self.repo, "rev-parse", "fix"), pin)
        flow.write_private(self.state_file, original)
        self.git(self.repo, "update-ref", "refs/heads/fix", base, pin)
        self.command("retry-cleanup", expected=2)
        self.assertEqual(self.git(self.repo, "rev-parse", "fix"), base)
        self.assertNotIn("archived", self.slice("fix"))
        self.assertEqual(len([c for c in self.calls("workspace") if c[1] == "archive"]), 1)
        self.assertEqual(len(self.calls("archive")), 2)

    def test_prior_workspace_failure_with_live_checkout_still_checks_changes(self):
        self.prior_workspace_checkpoint(failed=True)
        late = self.checkout / "new-work"
        flow.write_private(late, "keep")
        self.command("retry-cleanup", expected=2)
        self.assertEqual(late.read_text(), "keep")
        self.assertEqual(len([c for c in self.calls("workspace") if c[1] == "archive"]), 1)
        late.rename(self.tmp / "saved")
        self.command("retry-cleanup")
        self.assertEqual(len([c for c in self.calls("workspace") if c[1] == "archive"]), 2)
        self.assertEqual(self.ledger()["state"], "COMPLETED")
