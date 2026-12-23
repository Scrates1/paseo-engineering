"""Project actual ledger commits and fake daemon side effects onto Archive.tla."""
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

from test_flow import flow, REVIEWER
from test_archive import ArchiveTests, PARENT


def drive(t, stream):
    t.ready()
    scout = t.child("Explorer")
    t.register(scout)
    worker = t.managed()
    t.commit(t.checkout, "change", "reviewed")
    reviewer = t.child("Reviewer", "fix")
    t.register(reviewer, "fix")
    t.command("enter-review", "--slice", "fix", "--reviewer-model", REVIEWER, "--reviewer-agent-id", reviewer["id"])
    t.command("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
    t.command("integrate", "--slice", "fix")
    child = t.child("Triage")
    child["labels"] = {"paseo.parent-agent-id": worker["id"]}
    other = t.child("Reviewer", "fix")
    other["labels"] = {}
    worker["labels"]["paseo.parent-agent-id"] = other["id"]
    worker["status"] = "running"
    t.write(rows=[scout, worker, child, other, reviewer])
    actions = dict(evidence="Evidence", earlySent="EarlyArchive", earlyAck="EarlyConfirm",
                   verified="Accept", bound="Match", idle="Drain", leaf="Detach",
                   vacant="Leave", sent="Archive", ack="Confirm", workspace="Cleanup")
    last = {}
    late = t.checkout / "late"
    saved = t.tmp / "preserved"
    flow.write_private(t.repo / ".git" / "info" / "exclude", "/late\n")

    def observe():
        st = t.ledger()
        e, w = (st["agents"][row["id"]] for row in (scout, worker))
        rows = {r["id"]: r for r in t.rows()}
        live = rows[worker["id"]]
        hidden = t.checkout.exists() and t.git(t.checkout, "ls-files", "-v", "app.py").startswith("S ")
        state = dict(
            checkout=1 if late.exists() or hidden else (2 if saved.exists() else 0),
            evidence=bool(e.get("evidence") and e.get("no_reuse") is True),
            earlySent=bool(rows[scout["id"]]["archivedAt"]), earlyAck=bool(e.get("archived_at")),
            verified=bool(st.get("verifications") and st["verifications"][-1]["exit_code"] == 0),
            bound=live["labels"]["paseo.parent-agent-id"] == PARENT,
            idle=live["status"] in ("idle", "closed"), leaf=child["id"] not in rows,
            vacant=other["id"] not in rows, sent=bool(live["archivedAt"]), ack=bool(w.get("archived_at")),
            workspace=any(c[1] == "archive" for c in t.calls("workspace")))
        if state == last:
            return
        event = {"state": state}
        if last:
            key, = (k for k in state if state[k] != last[k])
            if key == "checkout":
                event["action"] = {1: "Drift", 2: "Restore"}[state[key]]
            else:
                event["action"] = actions[key]
        print(json.dumps(event), file=stream)
        last.update(state)

    def monitor(fn):
        def call(*args, **kwargs):
            result = fn(*args, **kwargs)
            observe()
            return result
        return call

    observe()
    with patch.object(flow, "save_state", monitor(flow.save_state)), patch.object(
            flow, "run_paseo", monitor(flow.run_paseo)):
        t.command("verify-integration", "--cmd", t.success, expected=2)
        t.assertNotIn("pending_cleanup", t.ledger())
        t.finish(scout)
        t.command("verify-integration", "--cmd", t.success, expected=2)
        rows = t.rows()
        rows[1]["labels"]["paseo.parent-agent-id"] = PARENT
        t.write(rows=rows)
        observe()
        t.command("retry-cleanup", expected=2)
        rows.pop(2)
        t.write(rows=rows)
        observe()
        t.command("retry-cleanup", expected=2)
        rows[1]["status"] = "idle"
        t.write(rows=rows)
        observe()
        t.command("retry-cleanup", expected=2)
        t.write(rows=[r for r in t.rows() if r["id"] != other["id"]])
        observe()
        flow.write_private(late, "work after approval")
        observe()
        t.command("retry-cleanup", expected=2)
        t.assertTrue(late.exists())
        t.git(t.checkout, "update-index", "--skip-worktree", "app.py")
        late.rename(saved)
        observe()
        t.command("retry-cleanup", expected=2)
        t.git(t.checkout, "update-index", "--no-skip-worktree", "app.py")
        observe()
        t.command("retry-cleanup")
        t.assertEqual(t.ledger()["state"], "COMPLETED")


if __name__ == "__main__":
    test = ArchiveTests()
    output = io.StringIO()
    try:
        test.setUp()
        test.addCleanup(test.tearDown)
        drive(test, output)
        flow.write_private(Path(os.environ["SPEC_GUARD_TRACE_PATH"]), output.getvalue())
    finally:
        test.doCleanups()
