"""Check the durable, projected and proof states across two account bindings."""
import json
import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from test_quota_cache import DeviceTest, KEY, cache, flow


def run(test):
    lines = []
    first = cache.account(test.report())

    def emit(action, phase, proof):
        device = cache.Device(None, flow.evidence)
        device.load()
        record = device.records[KEY[0]]
        public = next(p for p in device.public()["pools"] if p["pool"] == KEY[1])
        state = dict(phase=phase, saved=first in record["guards"], status=test.state(),
                     visible=public["state"], proof=KEY in proof and test.calls[-1] == ("usage", "--refresh"))
        lines.append(json.dumps(dict(action=action, state=state) if action else dict(state=state)))

    test.reply = [test.report(0, 60, None)]
    test.query()
    emit(None, "A", {})
    test.reply *= 2
    emit("Duplicate", "A", test.query(True))
    other = dict(test.report(60, 70, 33), id="other")
    emit("Switch", "B", test.advance(other))
    emit("CheckOther", "checked", test.advance(other))
    test.time += timedelta(seconds=122)
    test.login()
    test.reply = [dict(test.mixed("partial", 0), id="C")]
    original = test.read

    def inspect(*args):
        if "inspect" in args:
            test.calls.append(args)
            test.time += timedelta(seconds=1)
            return dict(test.report(None, 70, None), id="C")
        return original(*args)

    with patch.object(test, "read", inspect):
        emit("Mixed", "mixed", test.query())
    test.assertEqual(test.calls[-1], ("usage", "inspect", "C", "--refresh"))
    emit("RetryPartial", "mixed", test.advance(dict(test.report(None, 70, None), id="C")))
    neutral = dict(test.mixed("label", 40), id="other")
    emit("Neutral", "neutral", test.advance(neutral))
    emit("VerifyNeutral", "verified", test.advance(neutral))
    emit("ReturnPartial", "back", test.advance(test.report(None, 60, None)))
    test.login()
    emit("RotateLogin", "back", test.advance(test.report(None, 60, None)))
    emit("Recover", "done", test.advance(test.report(80, 60, None)))
    flow.write_private(Path(os.environ["SPEC_GUARD_TRACE_PATH"]), "\n".join(lines) + "\n")


if __name__ == "__main__":
    fixture = DeviceTest()
    try:
        fixture.setUp()
        run(fixture)
    finally:
        fixture.doCleanups()
