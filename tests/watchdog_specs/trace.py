"""Project actual durable state, including the pre-send commit, at synthetic IDs."""

import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root), str(root / "tests")]
from test_watchdog import Fixture, P, Q, C, wd


def exercise(f, out):
    run = f.run_cli
    attempts = receipts = 0

    def emit(action=None):
        jobs = f.state()["rounds"].values()
        serial = [j for j in jobs if j["pool"] == "3p"]
        job = next(iter(serial), {})
        event = job.get("events", {}).get("finished", {})
        snapshot = dict(owners=[1 if j["parent"] == P else 2 for j in serial],
                        gem=any(j["pool"] == "gemini" for j in jobs),
                        registered="child" in job, delivery=event.get("delivery", "none"),
                        claims=attempts, receipts=receipts, ack=bool(job.get("ack")),
                        obsolete=job.get("obsolete", False),
                        frozen=int(job.get("obsolete", False) and "claimed" in event),
                        late=bool(job.get("ack") and action == "Claim"))
        assert ("consumed" in event) == bool(receipts)
        line = dict(state=snapshot)
        if action:
            line["action"] = action
        print(json.dumps(line), file=out)

    def release(ticket):
        run("release", ticket, "--confirmed-stopped")

    def observe_send(*args):
        nonlocal attempts
        attempts += 1
        emit("Claim")
        return original(*args)

    run("status")
    emit()
    f.rows[C].update(provider="antigravity/claude-opus-5-5", status="idle")
    f.write()
    for outcome in ("queued", "ack", "stale_before", "stale_after", "unknown"):
        f.actor(P)
        ticket = run("reserve", "agy/claude", "--notify")["round"]
        emit("Reserve")
        f.actor(Q)
        assert run("reserve", "agy/gpt", code=1)["blocked"] == "queue"
        gem = run("reserve", "agy/gemini")["round"]
        emit("Gemini")
        release(gem)
        emit("Gemini")
        f.actor(P)
        f.sub(outcome)
        f.timeline(outcome)
        run("register", ticket, C)
        emit("Register")
        f.sub(None)
        f.tick(notify=False)
        f.tick(120, False)
        emit("Ready")
        if outcome == "stale_before":
            f.timeline("intervening")
            f.tick()
            emit("Supersede")
            run("ack", ticket, code=1)
        elif outcome == "ack":
            run("ack", ticket)
            emit("Ack")
            f.tick()
        else:
            if outcome == "unknown":
                (f.root / "unknown").touch()
            original = wd.local.send
            with patch.object(wd.local, "send", observe_send):
                f.tick()
                if outcome != "unknown":
                    emit("Queued")
                f.tick()
            event = f.state()["rounds"][ticket]["events"]["finished"]
            if outcome == "stale_after":
                f.sub("other")
                run("consume", ticket, event["id"], code=1)
                emit("Supersede")
                f.sub(None)
            else:
                assert event["delivery"] == outcome
                run("consume", ticket, event["id"])
                receipts += 1
                emit("Consume")
            run("consume", ticket, event["id"], code=1)
        release(ticket)
        attempts = receipts = 0
        emit("Release")
    f.actor(Q)
    ticket = run("reserve", "agy/gpt")["round"]
    emit("Reserve")
    release(ticket)
    emit("Release")
    assert f.calls("send") == 3


if __name__ == "__main__":
    destination = Path(os.environ["SPEC_GUARD_TRACE_PATH"])
    fixture = Fixture()
    try:
        fixture.setUp()
        with destination.open("w") as stream:
            exercise(fixture, stream)
    finally:
        fixture.doCleanups()
