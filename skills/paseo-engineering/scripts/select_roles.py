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


def _options(client, quota, role, counterpart):
    rows = {role: evidence.role_candidates(client, quota, role)}
    peers = [None]
    if role == "worker":
        rows["reviewer"] = evidence.role_candidates(client, quota, "reviewer")
        peers = [r for r in _available(rows["reviewer"]) if not counterpart or r["model"] == counterpart]
    elif counterpart:
        peers = [dict(model=counterpart, family=evidence.family(counterpart))]
    pairs = [(a, b) for a in _available(rows[role]) for b in peers]
    return rows, pairs


def _different(pair):
    a, b = pair
    return b is None or a["family"] != b["family"]


def _fallback(client, quota, role, pairs):
    """A same-family recommendation requires the same proof as a new ledger decision."""
    if not flow.policy_enabled():
        return None
    proofs = {}
    for candidate, peer in pairs:
        group = candidate["family"]
        if candidate["state"] != "available":
            continue
        if group not in proofs:
            opposite = "google" if group == "openai" else "openai"
            try:
                proofs[group] = evidence.role_eligibility(client, quota, group, opposite, redteam=role == "redteam")
            except ValueError:
                proofs[group] = None
        proof = proofs[group]
        if not proof or not evidence.matches_role(proof, role, candidate["model"]):
            continue
        if role == "redteam":
            if peer["model"].split("/")[0] not in quota[group].get("providers", []):
                continue
        else:
            other = "worker" if role == "reviewer" else "reviewer"
            if not evidence.matches_role(proof, other, peer["model"]):
                continue
        return (candidate, peer), proof
    return None


def _skips(rows, chosen, reason):
    result = []
    for role, entries in rows.items():
        for row in entries:
            if row == chosen.get(role):
                continue
            why = row.get("reason")
            if row["state"] == "exhausted":
                why = "quota_exhausted"
            elif role in chosen and not why:
                why = "lower_priority" if row["family"] == chosen[role]["family"] else "pair_priority"
            result.append(dict(role=role, id=row["id"], reason=why or reason))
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
        evidence.verified_model(client, counterpart)
    quota = flow.quota_snapshot(ctx, {}, refresh=refresh)
    rows, pairs = _options(client, quota, role, counterpart)
    pair = next((p for p in pairs if _different(p)), None)
    result.update(refreshed=getattr(ctx, "refreshed", False), quota=quota)
    chosen = {}
    if pair:
        result["reason"] = "cross_family" if pair[1] else "role_priority"
    elif pairs and result["refreshed"]:
        decision = _fallback(client, quota, role, pairs)
        if decision:
            pair, proof = decision
            result.update(fallback=True, requires_disclosure=True, eligibility=proof,
                          reason="verified_opposite_exhaustion")
    if pair:
        candidate, peer = pair
        chosen[role] = candidate
        result.update(status="selected", selected=_public(candidate))
        if role == "worker":
            chosen["reviewer"] = peer
            result["reviewer"] = _public(peer)
    else:
        result["reason"] = "no_verified_pair" if pairs or role == "worker" else "no_eligible_profile"
        if pairs and not refresh and flow.policy_enabled():
            result.update(requires_refresh=True, reason="refresh_required")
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
