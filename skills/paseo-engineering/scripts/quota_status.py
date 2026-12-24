#!/usr/bin/env python3
"""Anonymous local Fleet projection. Only --refresh may contact the local daemon."""

import argparse
import importlib.util
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", required=True)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    path = Path(__file__).resolve().with_name("select_roles.py")
    if path.is_symlink():
        raise ImportError("redirected selector")
    spec = importlib.util.spec_from_file_location("select_roles", str(path))
    selector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selector)
    flow = selector.flow
    result = dict(version=1, pools=[])
    try:
        device = flow.quota_cache.Device(None, flow.evidence)
        if args.refresh:
            client = selector.LocalCatalog(flow.Ctx(Path.cwd(), str(device.home)))
            flow.device_read(device, client, [], refresh=True)
        else:
            device.load()
        result = device.public()
    except (flow.FlowError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, OverflowError):
        print(json.dumps(result))
        return 2
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
