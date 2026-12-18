"""Local admission and optional reconciliation. No launch or replacement API."""

import sys

if __name__ == "__main__" and sys.platform != "linux":
    sys.exit("watchdog.py requires Linux. No action taken.")

import argparse
import json
import os
import time
import uuid

if __package__:
    from . import dispatch, watch_local as local, watch_quota as quota, watch_timeline as timeline
else:
    import dispatch
    import watch_local as local
    import watch_quota as quota
    import watch_timeline as timeline


def reserve(state, args):
    parent = local.actor()
    rows = local.snapshot(state)
    local.require(parent in rows)
    project = local.project(rows[parent])
    local.require(local.inspect(state, parent, None)[0] in ("running", "idle"))
    pool = dispatch.POOLS[args.route]
    now = int(time.time())
    tier = quota.admit(state, pool, args.essential, now)
    if pool != "native":
        # Quota observations outlive any failure in the subsequent reservation.
        local.save(state)
    if pool != "native" and tier != "cooldown" and time.time() >= state["snapshot"]["expires"]:
        tier = "unknown"
    if tier in ("unknown", "queue", "cooldown"):
        return dict(blocked=tier, pool=pool, until=state["cooldown"].get(pool))
    ticket = str(uuid.uuid4())
    previous = [local.digest(s["id"]) for s in local.subscriptions(before_launch=True)
                if s["callerAgentId"] == parent]
    state["rounds"][ticket] = dict(parent=parent, project=project, pool=pool,
                                   tier=tier, route=args.route, reserved=now,
                                   previous=previous, notify=args.notify,
                                   boundaries=timeline.boundaries(rows, parent))
    return dict(round=ticket, pool=pool, tier=tier)


def register(state, job, child):
    local.check_id(child)
    local.require(child != job["parent"] and "child" not in job and
                  all(j.get("child") != child for j in state["rounds"].values()), "duplicate")
    rows = local.snapshot(state)
    local.require(child in rows)
    row = rows[child]
    boundaries = job.pop("boundaries", None)
    job["boundary"] = None if boundaries is None else boundaries.get(local.digest(child), [None, 1])
    job["child"] = child
    turn = local.subscription(job)
    local.require(turn and turn not in job.pop("previous") and turn not in state["seen"], "old-turn")
    now = int(time.time())
    job.update(turn=turn, workspace=local.workspace(row, job["parent"]),
               start=now, progress=now, step=0, misses=0, events={}, ack=False)
    local.confirm(state, job, rows)
    state["seen"].append(turn)
    return dict(registered=True)


def reason(job, row, now):
    status = row["status"]
    if local.background(row) or job.get("long") and status == "running":
        return "deadline" if now >= job["start"] + 7200 else "active"
    if status in ("error", "closed"):
        return status if now - job.get("idle", now) >= 120 else "grace"
    if status == "initializing":
        return "startup" if now - job["start"] >= 180 else "starting"
    if status == "idle":
        return "finished" if now - job.get("idle", now) >= 120 else "grace"
    elapsed = now - job["progress"]
    return "stalled" if elapsed >= 1800 else "quiet" if elapsed >= 900 else "running"


ALERTS = {"error", "closed", "startup", "deadline", "finished", "quiet", "stalled",
          "permission", "lost"}


def verified_reason(state, job, now, idle=False, seen=None):
    rows = local.snapshot(state, seen=seen)
    pending = local.confirm(state, job, rows, idle, event=True)
    return "permission" if pending else reason(job, rows[job["child"]], now)


def record(job, cause, now):
    job["status"] = cause
    if cause in ALERTS and cause not in job["events"]:
        event = dict(id=str(uuid.uuid4()), at=now, delivery="local")
        if cause in ("finished", "error", "closed"):
            event["terminal"] = job["idle_stamp"]
        job["events"][cause] = event


def reconcile(state, ticket, job, rows, now, *, notify, seen):
    child = job["child"]
    parent = job["parent"]
    if child not in rows:
        if child in seen:
            return
        local.require(parent in rows and local.workspace(rows[parent], None) == job["project"])
        if job["misses"] < 2:
            local.current(job, missing=True)
            job["misses"] += 1
            record(job, "missing", now)
            return
        ready = local.confirm_missing(state, job, rows, seen=seen)
        job["misses"] += 1
        cause = "lost"
        record(job, cause, now)
        if not ready:
            return
    else:
        row = local.bound(job, rows)
        if row["status"] in ("idle", "closed", "error") and not local.background(row):
            job.setdefault("idle_stamp", local.terminal_stamp(row))
            job.setdefault("idle", now)
            if job.get("pending_ack"):
                job["status"] = "ack-pending"
                return
        else:
            job.pop("idle", None)
        cause = reason(job, row, now)
        if cause in ALERTS or cause == "active":
            pending = local.inspect(state, child, parent, row)
            local.require(pending[0] == row["status"], "changed")
            if pending[1]:
                cause = "permission"
        record(job, cause, now)
    events = job["events"]
    if (not notify or not job["notify"] or cause == "quiet" or cause not in ALERTS
            or events[cause]["delivery"] != "local"
            or any(e["delivery"] == "unknown" for e in events.values())
            or rows[parent]["status"] != "idle"):
        return
    # Fresh child and then parent inspection. No conditional enqueue exists.
    if cause != "lost":
        local.require(verified_reason(state, job, now, idle=True, seen=seen) == cause, "changed")
    event = events[cause]
    event.update(delivery="unknown", claimed=now)
    local.save(state)
    if local.send(state, parent, ticket, event["id"], cause):
        event["delivery"] = "queued"


def tick(notify):
    with local.transaction() as state:
        now = int(time.time())
        jobs = [(ticket, j) for ticket, j in state["rounds"].items()
                if "child" in j and not j["ack"] and not j.get("obsolete")]
        if not jobs or now - state.get("last", -60) < 60:
            return dict(skipped=True)
        state["last"] = now
        try:
            rows = local.snapshot(state)
        except local.Refused as err:
            state["health"] = str(err)
            return dict(blocked=str(err))
        state["health"] = "ok"
        seen = set(rows)
        for ticket, job in jobs:
            if job.get("obsolete"):
                continue
            try:
                reconcile(state, ticket, job, rows, now, notify=notify, seen=seen)
                job.pop("problem", None)
            except local.Refused as err:
                mark_problem(job, err)
        return dict(checked=len(jobs))


def operate(state, args):
    action = args.action
    if action == "status":
        return state
    if action == "reserve":
        return reserve(state, args)
    job = state["rounds"].get(args.round)
    local.require(job, "unknown-round")
    if action == "release" and args.admin:
        local.require(not os.environ.get("PASEO_AGENT_ID"))
    else:
        local.require(local.actor() == job.get("child" if action == "progress" else "parent"))
        if action != "progress":
            local.require(local.digest(os.environ.get("PASEO_WORKSPACE_ID")) == job["project"])
    if action == "release":
        del state["rounds"][args.round]
        return dict(released=True)
    if action == "register":
        return register(state, job, args.child)
    local.require("child" in job and not job["ack"] and not job.get("obsolete"), "inactive")
    try:
        result = observe(state, job, args)
        job.pop("problem", None)
        return result
    except local.Refused as err:
        mark_problem(job, err)
        # Preserve evidence even when the requested receipt itself is refused.
        return dict(blocked=str(err))


def mark_problem(job, err):
    if str(err) in ("old-turn", "foreign-subscription"):
        job["obsolete"] = True
    job["problem"] = str(err)


def acknowledge(state, job, rows):
    # Check for supersession even if this receipt will be refused.
    try:
        local.current(job, rows.get(job["child"]))
    except local.Refused as err:
        if str(err) != "turn-unverified":
            raise
    row = local.binding(job, rows)
    local.require(row["status"] in ("idle", "closed", "error") and not local.background(row),
                  "not-finished")
    status, pending = local.inspect(state, job["child"], job["parent"], row)
    local.require(status == row["status"] and not pending, "not-finished")
    local.confirm_owner(state, job, rows, idle=False, event=False)
    stamp = local.terminal_stamp(row)
    try:
        local.current(job, row)
    except local.Refused as err:
        if str(err) == "turn-unverified":
            # Suppress a matching reminder without accepting an unproven receipt.
            job["pending_ack"] = stamp
        raise
    job.pop("pending_ack", None)
    job["ack"] = int(time.time())
    return dict(ack=True)


def observe(state, job, args):
    action = args.action
    rows = local.snapshot(state)
    if action == "ack":
        return acknowledge(state, job, rows)
    missing = action == "consume" and job["child"] not in rows
    if missing:
        local.confirm_missing(state, job, rows, consuming=True)
    else:
        row = local.bound(job, rows)
    now = int(time.time())
    if action == "progress":
        local.require(local.digest(os.environ.get("PASEO_WORKSPACE_ID")) == job["workspace"])
        local.require(args.step > job["step"] and row["status"] == "running", "stale")
        job.update(step=args.step, progress=now, long=args.long)
        return dict(recorded=True)
    cause = "lost" if missing else verified_reason(state, job, now)
    event = job["events"].get(cause)
    local.require(event and event["id"] == args.event
                  and event["delivery"] in ("queued", "unknown") and "consumed" not in event,
                  "stale-or-duplicate")
    if cause in ("finished", "error", "closed"):
        job["ack"] = now
    event["consumed"] = now
    return dict(read_only=cause, child=job["child"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("reserve", "register", "progress", "ack", "consume", "release",
                 "status", "once", "run"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        if name in ("register", "progress", "ack", "consume", "release"):
            cmd.add_argument("round")
        if name == "reserve":
            cmd.add_argument("route", choices=dispatch.POOLS)
            cmd.add_argument("--notify", action="store_true")
            cmd.add_argument("--essential", action="store_true")
        elif name == "register":
            cmd.add_argument("child")
        elif name == "progress":
            cmd.add_argument("step", type=int)
            cmd.add_argument("--long", action="store_true")
        elif name == "consume":
            cmd.add_argument("event")
        elif name == "release":
            cmd.add_argument("--confirmed-stopped", required=True, action="store_true")
            cmd.add_argument("--admin", action="store_true")
        elif name in ("once", "run"):
            cmd.add_argument("--notify", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action in ("once", "run"):
            with local.lock("singleton", blocking=False):
                while True:
                    start = time.monotonic()
                    result = tick(args.notify)
                    if args.action == "once":
                        break
                    time.sleep(max(0, 60 - (time.monotonic() - start)))
        else:
            with local.transaction() as state:
                result = operate(state, args)
    except local.Refused as err:
        result = dict(blocked=str(err))
    except BlockingIOError:
        result = dict(blocked="already-running")
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        result = dict(blocked="invalid-state-or-input")
    print(json.dumps(result))
    return int("blocked" in result)


if __name__ == "__main__":
    sys.exit(main())
