"""One-shot Coordinator advice. Never starts, resumes or replaces an agent."""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

if __package__:
    from .agy_quota import UTC_FORMAT, quotas
else:
    from agy_quota import UTC_FORMAT, quotas


# Transport-qualified candidate classes, independent of flow.py model families.
POOLS = {
    "agy/gemini": "gemini",
    "agy/claude": "3p",
    "agy/gpt": "3p",
    "agy/3p": "3p",
    "claude": "native",
    "deepseek": "native",
    "gemini": "native",
    "codex": "native",
    "non-agy": "native",
}
WAIT_STATES = ("idle", "running", "permission", "error", "timeout")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def bounded_number(token):
    # Bound both the input and its magnitude before exact rational arithmetic.
    if len(token) > 64:
        raise ValueError
    try:
        number = Decimal(token)
    except InvalidOperation:
        raise ValueError from None
    if not number.is_finite() or abs(number.adjusted()) > 64:
        raise ValueError
    return number


def compact(value):
    """Keep projected fractions as exact JSON numbers, including at tier edges."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(map(compact, value)) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + compact(v) for k, v in value.items()) + "}"
    return json.dumps(value, allow_nan=False)


def windows_executable(name):
    # Resolve the fixed CLI name on PATH without Windows' implicit cwd search.
    for directory in os.get_exec_path():
        directory = directory.strip('"')
        if not os.path.isabs(directory):
            continue
        for suffix in (".exe", ".cmd"):
            candidate = os.path.join(directory, name + suffix)
            if os.path.isfile(candidate):
                return candidate
    raise FileNotFoundError(name)


def once(args, seconds, project):
    try:
        if sys.platform == "win32":
            args = [windows_executable(args[0]), *args[1:]]
        proc = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=seconds)
        if proc.returncode:
            return "error"
        doc = json.loads(proc.stdout, object_pairs_hook=unique, parse_int=bounded_number,
                         parse_float=bounded_number, parse_constant=bounded_number)
        if not isinstance(doc, dict):
            return "unknown"
        if any(doc.get(k) for k in ("timeout", "timedOut", "timed_out")):
            return "timeout"
        if doc.get("error") or doc.get("errors") or doc.get("success", True) is not True:
            return "error"
        return project(doc)
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "error"
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
        return "unknown"


def wait(agent, seconds):
    def status(doc):
        if doc["agentId"] == agent and doc["status"] in WAIT_STATES:
            return doc["status"]
        return "unknown"

    return once(["paseo", "wait", agent, "--timeout", f"{seconds}s", "--json"], seconds + 5, status)


def plan(candidates):
    pools = [POOLS[c] for c in candidates]
    result = {"routes": []}
    if any(pool != "native" for pool in pools):
        def snapshot(doc):
            now = datetime.now(timezone.utc)
            result["checked"] = now.strftime(UTC_FORMAT)
            return quotas(doc, now)

        groups = once(["agy", "usage", "--json"], 20, snapshot)
        if isinstance(groups, str):
            result["problem"] = groups
            groups = {key: {"tier": "unknown"} for key in ("gemini", "3p")}
        result["groups"] = groups

    limited = set()
    for pool in pools:
        route = "native" if pool == "native" else groups[pool]["tier"]
        if route in ("serial", "reserve"):
            if pool in limited:
                route = "queue"
            limited.add(pool)
        result["routes"].append(route)
    return result


def wait_seconds(args):
    if len(args) not in (2, 3) or args[0] != "wait":
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args[1]):
        return None
    if len(args) == 2:
        return 3600
    if re.fullmatch(r"[1-9][0-9]{0,4}", args[2]) and int(args[2]) <= 86400:
        return int(args[2])
    return None


def main(args):
    seconds = wait_seconds(args)
    if seconds is not None:
        result = {"status": wait(args[1], seconds)}
        failed = result["status"] in ("timeout", "unknown", "error")
    elif len(args) >= 2 and args[0] == "plan" and all(c in POOLS for c in args[1:]):
        result = plan(args[1:])
        failed = "unknown" in result["routes"]
    else:
        print('{"problem":"arguments"}')
        return 2
    print(compact(result))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
