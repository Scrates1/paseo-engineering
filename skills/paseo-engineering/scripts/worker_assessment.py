#!/usr/bin/env python3
"""Read-only planning facts. No selector, authorization switch or dispatch entry point."""

from copy import deepcopy


def _flash(ev, client, profile, providers):
    source, leaf = "deepseek", "deepseek-flash"
    matches = [p for p in providers if p["provider"] == source]
    ev._require(len(matches) == 1 and ev._active(matches[0]) and matches[0].get("status") == "available"
                and str(matches[0].get("enabled")).lower() in ("enabled", "true"), "provider_not_ready")
    provider = matches[0]
    models = client.read("provider", "models", source)
    ev._require(isinstance(models, list), "unknown_models")
    found = [m for m in models if m["id"] == leaf]
    ev._require(len(found) == 1 and ev._active(found[0]) and ev._active(profile)
                and profile.get("thinkingOptionId") == "high", "model_not_ready")
    mode = profile.get("modeId")
    if mode is None:
        mode = provider.get("defaultMode")
    options = ev._options(dict(profile, modeId=mode), provider, found[0])
    ev._require(options["modeVerified"], "unverified_mode")
    return dict(id=profile["id"], family=source, source=source, model=source + "/" + leaf,
                pool=source, **options)


def _workers(ev, client):
    # The existing two-family inventory stays closed. Resolve the third route only
    # for exact Worker profile IDs, without adding it to any fallback pool.
    ev._catalog(client)
    workers = ev.role_candidates(client, {}, "worker")
    profiles = ev._profiles(client)
    for index, row in enumerate(workers):
        matches = [p for p in profiles if p["id"] == row["id"]]
        if len(matches) != 1 or matches[0].get("provider") != "deepseek":
            continue
        if matches[0].get("model") != "deepseek-flash":
            continue
        try:
            workers[index] = _flash(ev, client, matches[0], client._review_providers)
        except ValueError:
            workers[index] = dict(id=row["id"], family="deepseek")
    return workers


def _reviewers(flow, ctx, ledger, reviewer_ids, sl):
    if len(reviewer_ids) != 2 or len(set(reviewer_ids)) != 2:
        return []
    result = []
    for aid in reviewer_ids:
        model = ledger["agents"][aid]["registered_model"]
        person = flow.actor(ctx, ledger, aid, "Reviewer", model, sl=sl)
        result.append(person)
    return result


def assess_workers(flow, ctx, st, reviewer_ids, *, slice_id=None):
    """Evaluate ordered prerequisites under the caller's ledger lock. Never authorize.

    Recheck two live registered reviewers against a scratch copy of the participant
    registry. Future policy must still bind the actual Worker session through flow.
    """
    try:
        ledger = deepcopy(st)
        sl = ledger["slices"][slice_id] if slice_id is not None else None
        check = flow.Ctx(ctx.run_dir, ctx.paseo_home)
        client = flow.dispatch_client(check, ledger)
        ev = flow.evidence
        workers = _workers(ev, client)
        reviewers = _reviewers(flow, check, ledger, reviewer_ids, sl)
        candidates = ev.role_candidates(client, {}, "reviewer")
        device = flow.quota_cache.Device(client.service["home"], ev)
        device.load()
        balance = flow._load_helper("deepseek_quota").Balance(flow, device).view()

        def available(row):
            if "model" not in row:
                return False
            if row["family"] == "deepseek":
                return bool(balance and balance["state"] == "available")
            return device.view(row["source"], row["pool"], flow.quota_cache.now())["state"] == "available"

        verified = [dict(r, state="available") for r in candidates if available(r) and
                    (r["requestedModeId"] is None or r["modeVerified"])]
        pair = len(reviewers) == 2 and all(
            ev.matches_role({"candidates": {"reviewer": verified}}, "reviewer", p["model"],
                            client._runtime_options[p["agent_id"]]) for p in reviewers)
        families = {p["family"] for p in reviewers}
        facts = []
        for row in workers:
            group = row.get("family")
            dual = pair and group is not None and group not in families
            if group == "deepseek":
                dual = dual and families == {"openai", "google"}
            capacity = available(row)
            facts.append(dict(id=row["id"], family=group, model=row.get("model"),
                              capacity=capacity, independentReview=dual,
                              prerequisites=capacity and dual, authorized=False))
        return facts
    except (flow.FlowError, flow.agent_archive.Hold, OSError, ValueError, KeyError, TypeError,
            RuntimeError, AttributeError, OverflowError):
        return []
