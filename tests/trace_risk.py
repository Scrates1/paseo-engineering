"""Observe real primary-author approval, revision and escalation transitions."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from test_risk_levels import LevelFixture, REVIEWER, flow


def cleanup(t, observe):
    discard = ("discard-slice", "--slice", "fix", "--reason", "preserved")
    t.command(*t.high)
    observe("Escalate")
    with patch.dict(os.environ, PASEO_AGENT_ID="12345678-1234-1234-1234-123456789aaa"):
        t.refused(*discard)
        observe("ObserveGuard")
    late = t.wt("fix") / "late"
    flow.write_private(late, "untracked")
    t.refused(*discard)
    observe("ObserveGuard")
    late.rename(t.tmp / "saved")
    observe("ObserveGuard")
    t.command(*discard)
    t.assertFalse(t.wt("fix").exists() or t.ledger().get("agents"))
    observe("Discard")


def drive(t, mode):
    rows = []
    t.isolate_primary()

    def observe(action=None):
        st = t.ledger()
        sl = st["slices"]["fix"]
        owner = sl.get("worker_identity", {})
        reviewer = sl.get("review_identities", {}).get("default")
        stage = st["state"] if st["state"] in ("COMPLETED", "DELIVERY_BLOCKED") else sl["state"]
        wt = t.wt("fix")
        head = sl.get("integrated_sha") or sl.get("cleanup_head") or t.git(wt, "rev-parse", "HEAD")
        guard = "ready"
        if os.environ["PASEO_AGENT_ID"] != st["coordinator_id"]:
            guard = "foreign"
        elif wt.exists() and not flow.wt_is_clean(wt):
            guard = "dirty"
        state = dict(stage=stage, level=st["level"], guard=guard,
                     primary=owner == st["primary_identity"] and owner.get("agent_id") == st["coordinator_id"] and
                     st["participants"][st["coordinator_id"]]["role"] == "PrimaryAuthor",
                     separate=bool(reviewer and reviewer["session"] != owner["session"]),
                     revised=bool(sl.get("withdrawn_reviews")), current=sl["approved_head_sha"] == head)
        rows.append(json.dumps(dict(state=state, action=action) if action else dict(state=state)))

    observe()
    t.command(*t.assign)
    observe("Bind")
    if mode == "cleanup":
        cleanup(t, observe)
    else:
        review(t, mode, observe)
    flow.write_private(Path(os.environ["SPEC_GUARD_TRACE_PATH"]), "\n".join(rows) + "\n")


def review(t, mode, observe):
    t.commit(t.wt("fix"), "change", "first")
    reviewer = t.registered("Reviewer", REVIEWER)
    for revision in range(2 if mode == "verify" else 1):
        if revision:
            t.commit(t.wt("fix"), "change", "second")
            t.refused("integrate", "--slice", "fix")
            t.command("reopen-review", "--slice", "fix", "--reason", "revision")
            observe("Revise")
        t.command(*t.enter_args(reviewer, REVIEWER))
        observe("Open")
        t.passed()
        observe("Approve")
    if mode == "early":
        t.command(*t.high)
        t.refused("integrate", "--slice", "fix")
        observe("Escalate")
    else:
        t.command("integrate", "--slice", "fix")
        observe("Merge")
        if mode == "late":
            t.command(*t.high, expected=2)
            t.refused("verify-integration", "--cmd", t.success)
            observe("Seal")
        else:
            t.command("verify-integration", "--cmd", t.success)
            observe("Verify")


if __name__ == "__main__":
    fixture = LevelFixture()
    try:
        fixture.setUp()
        fixture.addCleanup(fixture.tearDown)
        drive(fixture, sys.argv[1])
    finally:
        fixture.doCleanups()
