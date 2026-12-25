"""Local Paseo boundary and crash-safe, per-user watchdog store (Linux)."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager, suppress

if __package__:
    from .dispatch import unique
    from .review_evidence import family
else:
    from dispatch import unique
    from review_evidence import family


class Refused(Exception):
    pass


def require(condition, reason="identity"):
    if not condition:
        raise Refused(reason)


def digest(*values):
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def home():
    return Path.home() / ".paseo"


def server_id():
    return (home() / "server-id").read_text().strip()


def instance():
    require(not os.environ.get("PASEO_HOST") and
            os.environ.get("PASEO_HOME", str(home())) == str(home()), "remote")
    server = server_id()
    machine = Path("/etc/machine-id").read_text().strip()
    require(machine and server and home().stat().st_uid == os.getuid())
    return digest(machine, os.getuid(), str(home().resolve()), server)


def directory():
    root = Path.home()
    for part in (".local", "state", "paseo-watchdog"):
        root = root / part
        require(not root.is_symlink(), "private-directory-required")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    stat = root.lstat()
    require(not root.is_symlink() and stat.st_uid == os.getuid()
            and not stat.st_mode & 0o077, "private-directory-required")
    return root


@contextmanager
def lock(name, blocking=True):
    require(name in ("singleton", "transaction"))
    fd = os.open(directory() / name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def save(state):
    root = directory()
    path = root / "ledger.json"
    require(not path.is_symlink(), "private-directory-required")
    mode = path.stat().st_mode & 0o600 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=root)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(state, allow_nan=False).encode())
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    fd = os.open(root, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def transaction():
    with lock("transaction"):
        path = directory() / "ledger.json"
        require(not path.is_symlink(), "private-directory-required")
        local = instance()
        try:
            state = json.loads(path.read_bytes(), object_pairs_hook=unique)
        except FileNotFoundError:
            state = dict(instance=local, rounds={}, cooldown={}, seen=[])
        require(state["instance"] == local, "instance-changed")
        yield state
        save(state)


def retry(read):
    for delay in (1, 2, None):
        try:
            return read()
        except (OSError, ValueError, KeyError, TypeError, RecursionError,
                subprocess.SubprocessError):
            if delay is None:
                raise Refused("infrastructure") from None
            time.sleep(delay)


def cli(state, *args):
    require(instance() == state["instance"])
    env = {k: v for k, v in os.environ.items() if not k.startswith("PASEO_")}
    data = subprocess.check_output(
        ["paseo", *args, "--json", "--home", str(home())], env=env,
        timeout=8, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    result = json.loads(data, object_pairs_hook=unique)
    if isinstance(result, dict) and (result.get("error") or result.get("errors")
                                    or result.get("success", True) is not True):
        raise ValueError
    return result


def snapshot(state, archived=False, seen=None):
    def read():
        rows = cli(state, "ls", "--global", "--background", *(["--all"] if archived else []))
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not isinstance(r.get("id"), str) or not r["id"] for r in rows):
            raise ValueError
        return unique([(row["id"], row) for row in rows])
    rows = retry(read)
    if seen is not None:
        seen.update(rows)
    # Each list is evidence for every binding, regardless of which ticket read it.
    changed = False
    for job in state["rounds"].values():
        row = rows.get(job.get("child"))
        if row is None or job.get("obsolete"):
            continue
        if job.get("misses"):
            job["misses"] = 0
            job["status"] = "present-unverified"
            changed = True
        try:
            check_terminal(job, row)
        except Refused as err:
            if str(err) == "old-turn":
                job["obsolete"] = True
            else:
                job["terminal_unverified"] = True
            job["problem"] = str(err)
            changed = True
        else:
            if job.pop("terminal_unverified", False):
                changed = True
    if changed:
        # Persist before a later refusal can roll back the invoking operation.
        save(state)
    return rows


def check_id(agent):
    require(isinstance(agent, str) and str(uuid.UUID(agent)) == agent)


def inspect(state, agent, parent, row=None):
    def read():
        info = cli(state, "inspect", agent)
        if not isinstance(info, dict) or not isinstance(info["PendingPermissions"], list):
            raise ValueError
        require(info["Id"] == agent and info["Archived"] is False
                and info["ParentAgentId"] == parent and not info.get("ArchivedAt"))
        if row is not None:
            require(row["provider"] == info["Provider"] + "/" + info["Model"], "provider")
            if row["status"] in ("idle", "closed", "error"):
                require(info["UpdatedAt"] == row["updatedAt"], "changed")
        return info["Status"], bool(info["PendingPermissions"])
    return retry(read)


def workspace(row, parent):
    labels = row.get("labels")
    key = row.get("workspaceId")
    require(isinstance(labels, dict) and labels.get("paseo.parent-agent-id") == parent
            and labels.get("paseo.parent-server-id") == (server_id() if parent else None)
            and isinstance(key, str) and key and "archivedAt" in row and row["archivedAt"] is None
            and row.get("status") in ("initializing", "running", "idle", "error", "closed"))
    return digest(key)


def background(row):
    work = row.get("backgroundWork")
    if work is None:
        return False
    require(isinstance(work, dict))
    count = work.get("runningCount", work.get("count"))
    require(type(count) is int and count >= 0)
    return count > 0


def actor():
    agent = os.environ.get("PASEO_AGENT_ID")
    check_id(agent)
    return agent


def project(row):
    key = workspace(row, None)
    require(key == digest(os.environ.get("PASEO_WORKSPACE_ID")))
    return key


def subscriptions(before_launch=False):
    def read():
        try:
            data = (home() / "finish-subscriptions.json").read_bytes()
        except FileNotFoundError:
            if before_launch:
                return []
            raise
        entries = json.loads(data, object_pairs_hook=unique)
        if not isinstance(entries, list):
            raise ValueError
        for item in entries:
            if not all(isinstance(item[k], str) and item[k]
                       for k in ("id", "childAgentId", "callerAgentId")):
                raise ValueError
        return entries
    return retry(read)


def subscription(job):
    matches = [s for s in subscriptions() if s["childAgentId"] == job["child"]]
    if not matches:
        return None
    require(len(matches) == 1 and matches[0]["callerAgentId"] == job["parent"]
            and not matches[0].get("serverId"), "foreign-subscription")
    return digest(matches[0]["id"])


def current(job, row=None, *, missing=False):
    if __package__:
        from . import watch_timeline
    else:
        import watch_timeline

    require(not job.get("obsolete"), "old-turn")
    turn = subscription(job)
    require(turn is None or turn == job["turn"], "old-turn")
    require(not job.get("terminal_unverified"), "changed")
    # Only absence checks may defer the fingerprint comparison until reappearance.
    if not missing or row is not None:
        check_terminal(job, row)
    proven = watch_timeline.verify(job)
    if turn is None:
        # A list read can precede the daemon's final subscription removal.
        require(row is not None, "missing-unverified")
        require(row["status"] in ("idle", "error", "closed") and proven, "turn-unverified")


def provider(job, row):
    require(isinstance(row.get("provider"), str), "provider")
    transport, sep, model = row["provider"].partition("/")
    require(sep == "/" and transport and model and model != "-", "provider")
    try:
        group = family(row["provider"])
    except ValueError:
        raise Refused("provider") from None
    if transport == "antigravity":
        expected_pool = "gemini" if group == "google" else "3p"
        require(job.get("pool") == expected_pool, "provider")
        if group == "google":
            require(job["route"] == "agy/gemini", "provider")
        elif group == "anthropic":
            require(job["route"] in ("agy/claude", "agy/3p"), "provider")
        else:
            require(job["route"] in ("agy/gpt", "agy/3p"), "provider")
    else:
        require(job["pool"] == "native" and job["route"] in (transport, "non-agy"), "provider")


def terminal_stamp(row):
    stamp = row.get("updatedAt")
    require(isinstance(stamp, str) and stamp, "changed")
    return digest(row["status"], stamp)


def check_terminal(job, row):
    # A grace observation or pending receipt already pins this turn, even
    # before an event exists and before a later turn reaches the timeline.
    stamps = [job[key] for key in ("idle_stamp", "pending_ack") if key in job]
    stamps.extend(job["events"][cause].get("terminal")
                  for cause in ("finished", "error", "closed") if cause in job["events"])
    if stamps:
        require(row is not None, "missing-unverified")
        require(row.get("status") in ("initializing", "running", "idle", "error", "closed"), "changed")
        require(row["status"] in ("idle", "error", "closed"), "old-turn")
        require(set(stamps) == {terminal_stamp(row)}, "old-turn")


def binding(job, rows):
    parent, child = job["parent"], job["child"]
    require(parent in rows and child in rows)
    require(workspace(rows[parent], None) == job["project"]
            and workspace(rows[child], parent) == job["workspace"])
    row = rows[child]
    provider(job, row)
    return row


def bound(job, rows):
    current(job, rows.get(job["child"]))
    return binding(job, rows)


def confirm(state, job, rows, idle=False, event=False):
    row = bound(job, rows)
    status, pending = inspect(state, job["child"], job["parent"], row)
    require(status == row["status"], "changed")
    confirm_owner(state, job, rows, idle, event)
    current(job, row)
    return pending


def confirm_owner(state, job, rows, idle, event):
    owner = rows[job["parent"]]
    require(workspace(owner, None) == job["project"])
    control, blocked = inspect(state, job["parent"], None)
    require(control == owner["status"] and control in ("running", "idle"))
    available = not blocked and not background(owner)
    if event:
        require(available and (not idle or control == "idle"), "busy")
    return available and control == "idle"


def confirm_missing(state, job, rows, *, consuming=False, seen=None):
    current(job, missing=True)
    require(job["misses"] >= (3 if consuming else 2) and job["child"] not in rows
            and job["parent"] in rows,
            "not-missing")
    all_rows = snapshot(state, archived=True, seen=seen)
    require(job["child"] not in all_rows and job["parent"] in all_rows, "missing-unverified")
    ready = confirm_owner(state, job, all_rows, idle=False, event=consuming)
    current(job, missing=True)
    return ready


def send(state, parent, ticket, event, cause):
    # One call only. The caller has already durably recorded an unknown outcome.
    prompt = f"Read-only {cause}: watchdog.py consume {ticket} {event}. Never dispatch or retry."
    try:
        reply = cli(state, "send", parent, prompt, "--behavior", "queue", "--no-wait")
        return (isinstance(reply, dict) and reply.get("agentId") == parent
                and reply.get("status") in ("queued", "sent"))
    except (Refused, OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return False
