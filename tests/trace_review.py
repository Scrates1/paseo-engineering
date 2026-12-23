"""Replay quota recovery between actual approval and integration in a disposable ledger."""
import io
import json
import os
import sys
from pathlib import Path

from test_review_policy import DISCLOSED, HIGH_DISCLOSED, REVIEWER, ReviewFixture, flow


def drive(t, output, risk):
    notice = HIGH_DISCLOSED if risk == "high" else DISCLOSED
    sid, reviewer, model = t.gear1(risk=risk)
    head = t.git(t.wt(sid), "rev-parse", "HEAD")
    initial = t.ledger()
    owner = t.slice(sid)["worker_identity"]
    evidence = initial["degradations"][-1]
    pool = evidence["exhausted"]
    cursor = len(t.calls("usage"))
    t.command(*t.enter_args(reviewer, model), *notice)
    approved_actor = t.slice(sid)["review_identities"]["default"]
    receipt = t.ledger()["degradations"][-1]
    t.assertEqual(receipt["risk"]["level"], risk)
    state = dict(stage=0, risk=initial["risk"]["level"],
                 separate=owner["session"] != approved_actor["session"],
                 same=owner["family"] == approved_actor["family"],
                 proof=evidence["quota"][pool]["state"] == "exhausted",
                 recovered=False, disclosed=bool(receipt["disclosure"]), refreshed=False)
    print(json.dumps({"state": state}), file=output)

    def observe(action):
        nonlocal cursor
        reads = t.calls("usage")
        batch = reads[cursor:]
        cursor = len(reads)
        if action == "Reopen":
            t.assertFalse(batch)
        else:
            expected = ["usage", "--refresh", "--json"] if state["same"] else ["usage", "--json"]
            t.assertEqual(batch, [expected])
        state["refreshed"] = ["usage", "--refresh", "--json"] in batch
        sl = t.slice(sid)
        state["stage"] = {"IMPLEMENTING": 0, "IN_REVIEW": 1, "REVIEW_PASSED": 2, "INTEGRATED": 4}[sl["state"]]
        if sl["state"] == "IN_REVIEW":
            person = sl["review_identities"]["default"]
            state.update(separate=person["session"] != owner["session"], same=person["family"] == owner["family"])
        if sl["state"] == "IMPLEMENTING":
            t.assertFalse(sl["approved_head_sha"] or sl["lens_passes"])
            state["same"] = False
        if sl["state"] in ("REVIEW_PASSED", "INTEGRATED"):
            t.assertEqual(sl["approved_head_sha"], head)
        print(json.dumps({"action": action, "state": state}), file=output)

    observe("Open")
    t.passed()
    observe("Pass")
    t.usage(50, 50)
    t.refused("integrate", "--slice", sid)
    reports = json.loads(t.data.read_bytes())["reports"]
    state["recovered"] = all(r["report"]["windows"][0]["remainingPct"] > 0 for r in reports)
    observe("Recover")
    t.command("reopen-review", "--slice", sid, "--reason", "pool recovered")
    observe("Reopen")
    other = t.registered("Reviewer", REVIEWER)
    t.command(*t.enter_args(other, REVIEWER))
    observe("Open")
    t.passed()
    observe("Pass")
    t.command("integrate", "--slice", sid)
    t.assertEqual(t.git(t.repo, "rev-parse", "HEAD"), head)
    observe("Merge")
    t.command("verify-integration", "--cmd", t.success)
    t.assertEqual(t.ledger()["state"], "COMPLETED")


if __name__ == "__main__":
    test = ReviewFixture()
    stream = io.StringIO()
    try:
        test.setUp()
        test.addCleanup(test.tearDown)
        drive(test, stream, sys.argv[1] if len(sys.argv) > 1 else "ordinary")
        flow.write_private(Path(os.environ["SPEC_GUARD_TRACE_PATH"]), stream.getvalue())
    finally:
        test.doCleanups()
