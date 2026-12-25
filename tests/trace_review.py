"""Replay role-free Gear 1 and Gear 2 review lifecycles with reopen and mid-turn pool depletion."""
import io
import json
import os
import sys
from pathlib import Path

from test_review_policy import ReviewFixture, WORKER, flow


def _pool_state(quota, model):
    source = model.split("/", 1)[0]
    group = flow.evidence.family(model)
    pool = flow.evidence.pool_for(source, group)
    for row in quota.get("pools", ()):
        if row.get("source") == source and row.get("pool") == pool:
            return row.get("state", "unknown")
    return "unknown"


def _setup_slice(t, *, gear, risk):
    t.begin(gear=gear, risk=risk)
    t.usage(50, 50)
    if gear == "2":
        author, opponent = t.prepare_design(author_model=WORKER, opponent_model=WORKER)
        t.finish(author)
        t.finish(opponent)
        t.command("align", "--slices", "fix", "--verify-cmd", t.success, "--auto-authorized")
        t.pre_review(model=WORKER, worker=WORKER)
    t.command("isolate", "--slice", "fix", "--branch", "fix", "--backend", "git")
    worker = t.registered("Worker", WORKER)
    t.command("assign-worker", "--slice", "fix", "--model", WORKER, "--agent-id", worker)
    t.commit(t.wt("fix"), "change", "ready")
    return "fix", t.git(t.wt("fix"), "rev-parse", "HEAD")


def drive(t, output, mode):
    dual = mode != "gear1"
    risk = "high" if mode == "high" else "ordinary"
    sid, head = _setup_slice(t, gear="2" if dual else "1", risk=risk)
    ledger = t.ledger()
    owner = t.slice(sid)["worker_identity"]
    rev_a = t.registered("Reviewer", WORKER)
    rev_b = t.registered("Reviewer", WORKER) if dual else None
    quota = flow.quota_snapshot(flow.Ctx(t.run_dir, t.home), ledger, refresh=True)
    state = dict(
        stage=0,
        risk=ledger["risk"]["level"],
        reason=bool(ledger["risk"]["reason"].strip()),
        separate=True,
        pool=_pool_state(quota, WORKER),
        opened_ok=False,
        dual=dual,
        lenses=0,
        approved=False,
        reopened=False,
    )
    print(json.dumps({"state": state}), file=output)

    def emit(action, *, pool_override=None):
        sl = t.slice(sid)
        stage_map = {"IMPLEMENTING": 0, "IN_REVIEW": 1, "REVIEW_PASSED": 2, "INTEGRATED": 4}
        state["stage"] = stage_map[sl["state"]]
        lenses = sl.get("review_identities", {})
        sessions = {p["session"] for p in lenses.values()}
        state["separate"] = owner["session"] not in sessions and len(sessions) == len(lenses)
        state["lenses"] = len(lenses)
        state["approved"] = sl["approved_head_sha"] == head
        if action == "Open":
            state["opened_ok"] = state["pool"] != "exhausted"
        elif action == "Reopen":
            state["reopened"] = True
            state["opened_ok"] = False
            t.assertFalse(sl["approved_head_sha"] or sl["lens_passes"])
        if pool_override is not None:
            state["pool"] = pool_override
        print(json.dumps({"action": action, "state": state}), file=output)

    if dual:
        t.command(*t.enter_args(rev_a, WORKER, lens="A"))
        emit("Open")
        t.command(*t.enter_args(rev_b, WORKER, lens="B"))
        emit("AddLens")
        t.passed("A")
        t.passed("B")
        emit("Pass")
        t.command("reopen-review", "--slice", sid, "--reason", "second pass")
        emit("Reopen")
        t.command(*t.enter_args(rev_a, WORKER, lens="A"))
        emit("Open")
        t.command(*t.enter_args(rev_b, WORKER, lens="B"))
        emit("AddLens")
        t.usage(0, 0)
        depleted = flow.quota_snapshot(flow.Ctx(t.run_dir, t.home), t.ledger(), refresh=True)
        t.assertEqual(_pool_state(depleted, WORKER), "exhausted")
        emit("Deplete", pool_override="exhausted")
        t.passed("A")
        t.passed("B")
        emit("Pass")
    else:
        t.command(*t.enter_args(rev_a, WORKER))
        emit("Open")
        t.passed()
        emit("Pass")
        t.command("reopen-review", "--slice", sid, "--reason", "second pass")
        emit("Reopen")
        t.command(*t.enter_args(rev_a, WORKER))
        emit("Open")
        t.usage(0, 0)
        depleted = flow.quota_snapshot(flow.Ctx(t.run_dir, t.home), t.ledger(), refresh=True)
        t.assertEqual(_pool_state(depleted, WORKER), "exhausted")
        emit("Deplete", pool_override="exhausted")
        t.passed()
        emit("Pass")

    t.command("integrate", "--slice", sid)
    t.assertEqual(t.git(t.repo, "rev-parse", "HEAD"), head)
    emit("Merge")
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
