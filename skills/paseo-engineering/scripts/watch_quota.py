"""Called under the same user lock as registration and confirmed release."""

from datetime import datetime, timezone

if __package__:
    from . import dispatch, watch_local as local
else:
    import dispatch
    import watch_local as local


def epoch(stamp):
    return datetime.strptime(stamp, dispatch.UTC_FORMAT).replace(tzinfo=timezone.utc).timestamp()


def refresh(state, now):
    def read():
        groups = dispatch.once(["agy", "usage", "--json"], 20, lambda doc:
                               dispatch.quotas(doc, datetime.fromtimestamp(now, timezone.utc)))
        if isinstance(groups, str):
            raise ValueError
        return groups

    try:
        groups = local.retry(read)
    except local.Refused:
        groups = {key: {"tier": "unknown"} for key in ("gemini", "3p")}
    expires = now + 60
    tiers = {}
    for pool, group in groups.items():
        tiers[pool] = group["tier"]
        for window in group.get("windows", {}).values():
            if window != "disabled":
                expires = min(expires, epoch(window[1]))
        if "until" in group:
            state["cooldown"][pool] = max(state["cooldown"].get(pool, 0), epoch(group["until"]))
    state["snapshot"] = dict(checked=now, expires=expires, tiers=tiers)


def admit(state, pool, essential, now):
    if pool == "native":
        return "native"
    if now < state["cooldown"].get(pool, 0):
        return "cooldown"
    cached = state.get("snapshot", {})
    if not cached.get("checked", now + 1) <= now < cached.get("expires", 0):
        refresh(state, now)
    tier = state["snapshot"]["tiers"][pool]
    if tier == "reserve" and not essential:
        return "queue"
    for job in state["rounds"].values():
        if job["pool"] == pool and (tier in ("serial", "reserve") or
                                    job["tier"] in ("serial", "reserve")):
            return "queue" if tier not in ("unknown", "cooldown") else tier
    return tier
