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


def _options(client, quota, role, counterpart, *, profile_id, counterpart_profile_id):
    rows = {role: evidence.role_candidates(client, quota, role, profile_id)}
    peers = [None]
    if role == "worker":
        rows["reviewer"] = evidence.role_candidates(client, quota, "reviewer", counterpart_profile_id)
        peers = [r for r in _available(rows["reviewer"]) if not counterpart or r["model"] == counterpart]
    elif counterpart:
        other = "worker" if role == "reviewer" else "explorer"
        key = counterpart_profile_id
        if role == "reviewer" or key is not None:
            key = evidence.bound_profile(client, other, counterpart, key)
        peers = [dict(model=counterpart, family=evidence.family(counterpart), id=key)]
    candidates = _available(rows[role])
    return rows, candidates, peers


def _cross(candidates, peers):
    # At most one first peer per family needs consideration for a cross pair.
    first = {}
    for peer in peers:
        if peer is None:
            return (candidates[0], None) if candidates else None
        first.setdefault(peer["family"], peer)
    for candidate in candidates:
        for family, peer in first.items():
            if candidate["family"] != family:
                return candidate, peer
    return None


def _same_pairs(candidates, peers):
    # Proof and availability are shared across models of the same identity.
    seen = set()
    for candidate in candidates:
        if candidate["state"] != "available":
            continue
        for peer in peers:
            if peer.get("state", "available") != "available" or candidate["family"] != peer["family"]:
                continue
            key = candidate["family"], candidate["id"], peer["id"]
            if key not in seen:
                seen.add(key)
                yield candidate, peer


def _fallback(client, quota, role, pairs):
    """A same-family recommendation requires the same proof as a new ledger decision."""
    if not flow.policy_enabled():
        return None
    for candidate, peer in pairs:
        group = candidate["family"]
        opposite = "google" if group == "openai" else "openai"
        other = "worker" if role == "reviewer" else "reviewer"
        bindings = {role: [candidate["id"]], other: [peer["id"]]}
        try:
            proof = evidence.role_eligibility(client, quota, group, opposite,
                                              redteam=role == "redteam", bindings=bindings)
        except ValueError:
            continue
        if not proof or not evidence.matches_role(proof, role, candidate["model"], profile_id=candidate["id"]):
            continue
        if role == "redteam":
            if peer["model"].split("/")[0] not in quota[group].get("providers", []):
                continue
        elif not evidence.matches_role(proof, other, peer["model"], profile_id=peer["id"]):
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
            entry = dict(role=role, id=row["id"], reason=why or reason)
            if "candidateIndex" in row:
                entry["candidateIndex"] = row["candidateIndex"]
            if row.get("model"):
                entry.update(route=row["model"], provider=row["source"], model=row["model"].split("/", 1)[1],
                             thinkingOptionId=row["thinkingOptionId"])
            result.append(entry)
    return result


def _empty(role):
    return dict(status="wait", role=role, selected=None, reviewer=None, reason="unverified_inputs", skipped=[],
                fallback=False, requires_disclosure=False, refreshed=False, quota={})


def recommend(ctx, role, counterpart=None, refresh=False, *, profile_id=None, counterpart_profile_id=None):
    client = ctx.dispatch_client
    result = _empty(role)
    if counterpart_profile_id is not None and role != "worker" and not counterpart:
        raise ValueError("counterpart route required")
    if counterpart is not None:
        if role not in ("worker", "reviewer", "redteam"):
            raise ValueError("no counterpart for this role")
        evidence.verified_model(client, counterpart)
    for force in (refresh, True):
        quota = flow.quota_snapshot(ctx, {}, refresh=force)
        rows, candidates, peers = _options(client, quota, role, counterpart, profile_id=profile_id,
                                           counterpart_profile_id=counterpart_profile_id)
        pair = _cross(candidates, peers)
        if pair or not candidates or not peers or getattr(ctx, "refreshed", False):
            break
    result.update(refreshed=getattr(ctx, "refreshed", False), quota=quota)
    chosen = {}
    if pair:
        result["reason"] = "cross_family" if pair[1] else "role_priority"
    elif candidates and peers and result["refreshed"]:
        decision = _fallback(client, quota, role, _same_pairs(candidates, peers))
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
        result["reason"] = "no_verified_pair" if counterpart or role == "worker" else "no_eligible_profile"
    result["skipped"] = _skips(rows, chosen, result["reason"])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=evidence.ROLES, required=True)
    parser.add_argument("--profile-id", metavar="ID")
    parser.add_argument("--counterpart", metavar="PROVIDER/MODEL")
    parser.add_argument("--counterpart-profile-id", metavar="ID")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--json", action="store_true", required=True)
    args = parser.parse_args(argv)
    ctx = flow.Ctx(Path.cwd(), None)
    ctx.dispatch_client = LocalCatalog(ctx)
    try:
        if os.environ.get("PASEO_HOST"):
            raise ValueError("local daemon required")
        result = recommend(ctx, args.role, args.counterpart, args.refresh, profile_id=args.profile_id,
                           counterpart_profile_id=args.counterpart_profile_id)
    except (flow.FlowError, ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
        # Neither CLI diagnostics nor user-defined profile fields are safe to echo.
        result = _empty(args.role)
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result["status"] == "selected" else 2


if __name__ == "__main__":
    sys.exit(main())
