"""Project actual ledger commits and fake daemon side effects onto Archive.tla."""
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

from test_flow import flow
from test_archive import ArchiveTests, PARENT


def drive(t, stream):
    t.ready()
    scout = t.child("Explorer")
    t.register(scout)
    worker = t.managed()
    t.commit(t.checkout, "change", "reviewed")
    t.command("enter-review", "--slice", "fix", "--reviewer-model", "anthropic/claude")
    t.command("record-review", "--slice", "fix", "--verdict", "PASS", "--blockers", "0")
    t.command("integrate", "--slice", "fix")
    child = t.child("Triage")
    child["labels"] = {"paseo.parent-agent-id": worker["id"]}
    other = t.child("Reviewer", "fix")
    other["labels"] = {}
    worker["labels"]["paseo.parent-agent-id"] = other["id"]
    worker["status"] = "running"
    t.write(rows=[scout, worker, child, other])
    actions = dict(evidence="Evidence", earlySent="EarlyArchive", earlyAck="EarlyConfirm",
                   verified="Accept", bound="Match", idle="Drain", leaf="Detach",
                   vacant="Leave", sent="Archive", ack="Confirm", workspace="Cleanup")
    last = {}

    def observe():
        st = t.ledger()
        e, w = (st["agents"][row["id"]] for row in (scout, worker))
        rows = {r["id"]: r for r in t.rows()}
        live = rows[worker["id"]]
        state = dict(
            evidence=bool(e.get("evidence")),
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
        t.write(rows=t.rows()[:2])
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
