"""Check the durable, projected and proof states across two account bindings."""
import json
import os
from pathlib import Path

from test_quota_cache import DeviceTest, KEY, cache, flow


def run(test):
    lines = []

    def emit(action, phase, proof):
        device = cache.Device(None, flow.evidence)
        device.load()
        record = device.records[KEY[0]]
        public = next(p for p in device.public()["pools"] if p["pool"] == KEY[1])
        state = dict(phase=phase, saved=bool(record["guards"]), status=test.state(),
                     visible=public["state"], proof=KEY in proof)
        lines.append(json.dumps(dict(action=action, state=state) if action else dict(state=state)))

    test.reply = [test.report(0, 60, None)]
    test.query()
    emit(None, "A", {})
    test.reply *= 2
    emit("Duplicate", "A", test.query(True))
    other = dict(test.report(60, 70, 33), id="other")
    emit("Switch", "B", test.advance(other))
    emit("CheckOther", "checked", test.advance(other))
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
