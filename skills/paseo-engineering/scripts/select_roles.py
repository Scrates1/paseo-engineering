#!/usr/bin/env python3
"""Read-only, ordered role recommendations. No dispatch, inference or ledger writes."""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path


def _load_flow():
    path = Path(__file__).resolve().with_name("flow.py")
    if path.is_symlink():
        raise ImportError("refusing symlinked flow.py")
    spec = importlib.util.spec_from_file_location("flow", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


flow = _load_flow()
evidence = flow.evidence


class LocalCatalog:
    """Read only the current machine's daemon, once per requested endpoint."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.results = {}

    def read(self, *args):
        if args not in self.results:
            brief = args in (("usage",), evidence.PROFILE_COMMAND)
            try:
                data = flow.run_paseo(self.ctx, [*args, "--json"], timeout=2 if brief else 30)
                self.results[args] = json.loads(data, object_pairs_hook=evidence._unique)
            except (flow.FlowError, ValueError, subprocess.TimeoutExpired, RecursionError):
                self.results[args] = None
        return self.results[args]


def _public(candidate):
    if not candidate:
        return None
    return dict(candidate, provider=candidate["source"], route=candidate["model"],
                model=candidate["model"].split("/", 1)[1])


def _available(rows):
    return [row for row in rows if row["state"] in ("available", "unknown")]


def _skips(rows, chosen, reason):
    result = []
    for role, entries in rows.items():
        for row in entries:
            if row == chosen.get(role):
                continue
            if row["state"] == "exhausted":
                why = "quota_exhausted"
            elif row["state"] == "unverified":
                why = row.get("reason") or reason
            elif role in chosen:
                why = "lower_priority"
            else:
                why = reason
            result.append(dict(role=role, id=row["id"], reason=why))
    return result


def _empty(role):
    return dict(status="wait", role=role, selected=None, reviewer=None, reason="unverified_inputs", skipped=[],
                fallback=False, requires_refresh=False, requires_disclosure=False, refreshed=False, quota={})


def recommend(ctx, role, counterpart=None, refresh=False):
    client = ctx.dispatch_client
    result = _empty(role)
    if counterpart:
        if role not in ("worker", "reviewer", "redteam"):
            raise ValueError("no counterpart for this role")
        try:
            evidence.verified_model(client, counterpart)
        except ValueError:
            result["reason"] = "counterpart_unverified"
            return result
    quota = flow.quota_snapshot(ctx, {}, refresh=refresh)
    result.update(refreshed=getattr(ctx, "refreshed", False), quota=quota)
    rows = {role: evidence.role_candidates(client, quota, role)}
    chosen = {}
    if role == "worker":
        rows["reviewer"] = evidence.role_candidates(client, quota, "reviewer")
        workers = _available(rows["worker"])
        rev_pool = [r for r in rows["reviewer"] if not counterpart or r.get("model") == counterpart]
        reviewers = _available(rev_pool)
        if workers and reviewers:
            chosen["worker"] = workers[0]
            chosen["reviewer"] = reviewers[0]
            result.update(status="selected", reason="role_priority",
                          selected=_public(workers[0]), reviewer=_public(reviewers[0]))
        else:
            worker_exhausted = not workers and any(r["state"] == "exhausted" for r in rows["worker"])
            reviewer_exhausted = not reviewers and any(r["state"] == "exhausted" for r in rev_pool)
            result["reason"] = "quota_exhausted" if (worker_exhausted or reviewer_exhausted) else "no_verified_pair"
    else:
        eligible = _available(rows[role])
        if eligible:
            chosen[role] = eligible[0]
            result.update(status="selected", reason="role_priority", selected=_public(eligible[0]))
        else:
            any_exhausted = any(r["state"] == "exhausted" for r in rows[role])
            result["reason"] = "quota_exhausted" if any_exhausted else "no_eligible_profile"
    result["skipped"] = _skips(rows, chosen, result["reason"])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=evidence.ROLES, required=True)
    parser.add_argument("--counterpart", metavar="PROVIDER/MODEL")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--json", action="store_true", required=True)
    args = parser.parse_args(argv)
    ctx = flow.Ctx(Path.cwd(), os.environ.get("PASEO_HOME"))
    ctx.dispatch_client = LocalCatalog(ctx)
    try:
        if os.environ.get("PASEO_HOST"):
            raise ValueError("local daemon required")
        result = recommend(ctx, args.role, args.counterpart, args.refresh)
    except (flow.FlowError, ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
        # Neither CLI diagnostics nor user-defined profile fields are safe to echo.
        result = _empty(args.role)
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result["status"] == "selected" else 2


if __name__ == "__main__":
    sys.exit(main())
