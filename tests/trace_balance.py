"""Observe in-flight invalidation, expiry, retry and rotation in the actual cache."""

import json
import os
from datetime import timedelta
from pathlib import Path

from test_deepseek import BalanceTest, cache, flow, OK


def run(test):
    balance = test.balance
    lines = []
    original = balance.current()

    def emit(action=None, pending=False, waiter="none"):
        binding = balance.current()
        row = balance.load(binding)
        raw = json.loads(balance.path.read_bytes())["balance"] if balance.path.exists() else {}
        age = test.time - flow.evidence._utc(row["checked"]) if row else timedelta()
        state = dict(pending=pending, rotated=pending and binding != original, waiter=waiter,
                     stale=raw.get("state") == "available" and raw["binding"] != binding,
                     visible=test.state(), held=row.get("cooldown", False), due=test.due(),
                     expired=age >= timedelta(seconds=test.device.ttl),
                     backoff=not balance.due(row, manual=True))
        lines.append(json.dumps(dict(action=action, state=state) if action else dict(state=state)))

    def request(_):
        emit("Begin", pending=True)
        if rotate:
            flow.write_private(test.key, "replacement")
            emit("Rotate", pending=True)
        return response

    test.response.read.side_effect = request
    emit()
    rotate = False
    response = b'{"is_available":false}'
    balance.refresh()
    emit("Success")
    test.time += timedelta(seconds=test.device.ttl)
    emit("Expire")
    response = b'{"is_available":1}'
    balance.refresh()
    emit("Failure")
    balance.refresh()
    test.assertEqual(test.transport.call_count, 2)
    emit("RetryBlocked")
    test.time += cache.BACKOFF
    emit("RetryReady")
    response = OK
    balance.refresh()
    emit("Success")
    rotate = True
    balance.refresh()
    emit("Discard")

    def race(action):
        nonlocal original
        if action == "TakeOver":
            original = balance.current()
            test.assertEqual(test.transport.call_count, 2)
        waiter = {"Queue": "queued", "Discard": "queued", "TakeOver": "admitted"}.get(action, "none")
        emit(action, pending=action in ("Begin", "Rotate", "Queue", "TakeOver"), waiter=waiter)

    original = balance.current()
    for target in (test.key, test.home / "server-id"):
        test.transport.reset_mock()
        test.race_write(target, race)
    flow.write_private(Path(os.environ["SPEC_GUARD_TRACE_PATH"]), "\n".join(lines) + "\n")


if __name__ == "__main__":
    fixture = BalanceTest()
    try:
        fixture.setUp()
        run(fixture)
    finally:
        fixture.doCleanups()
