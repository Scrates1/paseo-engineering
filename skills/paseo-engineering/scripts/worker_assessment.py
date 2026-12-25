#!/usr/bin/env python3
"""Read-only planning facts across all configured worker candidates in priority order."""

from copy import deepcopy


def _reviewers(flow, ctx, ledger, reviewer_ids, sl):
    unique_ids = []
    for aid in reviewer_ids:
        if aid not in unique_ids:
            unique_ids.append(aid)
    if len(unique_ids) < 2:
        return []
    result = []
    for aid in unique_ids:
        model = ledger["agents"][aid]["registered_model"]
        person = flow.actor(ctx, ledger, aid, "Reviewer", model, sl=sl)
        result.append(person)
    return result


def _active_worker_keys(sl):
    ids, sessions = set(), set()
    if not sl:
        return ids, sessions
    people = list(sl.get("authors", []))
    if sl.get("worker_identity"):
        people.append(sl["worker_identity"])
    for person in people:
        if isinstance(person, dict):
            if person.get("agent_id"):
                ids.add(person["agent_id"])
            if person.get("session"):
                sessions.add(person["session"])
    return ids, sessions


def assess_workers(flow, ctx, st, reviewer_ids, *, slice_id=None):
    """Evaluate ordered prerequisites under the caller's ledger lock."""
    try:
        ledger = deepcopy(st)
        sl = ledger["slices"][slice_id] if slice_id is not None else None
        check = flow.Ctx(ctx.run_dir, ctx.paseo_home)
        client = flow.dispatch_client(check, ledger)
        ev = flow.evidence
        workers = ev.role_candidates(client, {}, "worker")
        reviewers = _reviewers(flow, check, ledger, reviewer_ids, sl)
        candidates = ev.role_candidates(client, {}, "reviewer")
        device = flow.quota_cache.Device(client.service["home"], ev)
        device.load()
        at = flow.quota_cache.now()
        ds_row = flow._load_helper("deepseek_quota").Balance(flow, device).dispatch_view()

        def readiness(row):
            catalog_ready = row["state"] != "unverified" and (row["requestedModeId"] is None or row["modeVerified"])
            if not catalog_ready:
                return False, False
            if row["source"] == "deepseek":
                balance_ready = ds_row is None or ds_row["state"] != "exhausted"
            else:
                balance_ready = device.view(row["source"], row["pool"], at)["state"] != "exhausted"
            return catalog_ready, balance_ready

        eligible_reviewers = []
        for row in candidates:
            cat_ok, bal_ok = readiness(row)
            if cat_ok and bal_ok:
                eligible_reviewers.append(dict(row, state="available"))
        worker_ids, worker_sessions = _active_worker_keys(sl)
        matched = [
            p for p in reviewers
            if p["agent_id"] not in worker_ids and p["session"] not in worker_sessions
            and ev.matches_role({"candidates": {"reviewer": eligible_reviewers}}, "reviewer", p["model"],
                                client._runtime_options[p["agent_id"]])
        ]
        independent = len({p["session"] for p in matched}) >= 2
        facts = []
        for row in workers:
            cat_ok, bal_ok = readiness(row)
            capacity = cat_ok and bal_ok
            prereq = capacity and independent
            facts.append(dict(
                id=row["id"], family=row.get("family"), model=row.get("model"),
                catalogReady=cat_ok, balanceReady=bal_ok, capacity=capacity,
                independentReview=independent, prerequisites=prereq, authorized=prereq,
            ))
        return facts
    except (flow.FlowError, flow.agent_archive.Hold, OSError, ValueError, KeyError, TypeError,
            RuntimeError, AttributeError, OverflowError):
        return []
