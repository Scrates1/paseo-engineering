"""Record calls, evidence and published device states from the real quota adapter."""
import json
import os
from collections import deque
from datetime import timedelta
from pathlib import Path

from test_quota_cache import DeviceTest, KEY, flow


def run(test):
    queue = deque()
    lines = []
    cursor = 0

    def emit(action=None, proof=False, invalid=False):
        nonlocal cursor
        batch = test.calls[cursor:]
        cursor = len(test.calls)
        state = dict(waiting=len(queue), status=test.state(), bound=test.state() == "exhausted",
                     reads=len(batch), proof=proof, fresh=("usage", "--refresh") in batch, invalid=invalid)
        lines.append(json.dumps(dict(action=action, state=state) if action else dict(state=state)))

    emit()
    for _ in range(2):
        queue.append(test.query)
        emit("Queue")
    queue.popleft()()
    emit("Load")
    queue.popleft()()
    emit("Hit")
    test.time += timedelta(seconds=1)
    test.reply = [test.report(None, 50)]
    emit("Reject", KEY in test.query(True))
    test.time += timedelta(seconds=1)
    test.reply = [test.report(50, 50)]
    emit("Confirm", KEY in test.query(True))
    test.login()
    emit("Invalidate", invalid=True)
    test.time += timedelta(seconds=31)
    test.query()
    emit("Replay", invalid=True)
    test.time += timedelta(seconds=31)
    test.query()
    emit("Replay", invalid=True)
    test.reply = [test.report(0, 80)]
    test.reply[0]["report"]["windows"][1]["resetsAt"] = (test.time - timedelta(seconds=1)).isoformat()
    emit("ElapsedSibling", KEY in test.query(True))
    flow.write_private(Path(os.environ["SPEC_GUARD_TRACE_PATH"]), "\n".join(lines) + "\n")


if __name__ == "__main__":
    fixture = DeviceTest()
    try:
        fixture.setUp()
        run(fixture)
    finally:
        fixture.doCleanups()
