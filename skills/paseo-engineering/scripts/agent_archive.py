#!/usr/bin/env python3
"""Local Paseo child identity and quiescence checks. Never fetch message bodies."""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import sqlite3
from pathlib import Path

CLOSED_WITHOUT_BACKGROUND = "0.20.2"
ROLES = ("Triage", "Explorer", "Red-Team", "Worker", "Reviewer")
EARLY = ("Explorer", "Red-Team")


class Hold(Exception):
    """Unsafe or indeterminate. Only safe diagnostic text belongs here."""


def require(condition, message):
    if not condition:
        raise Hold(message)


def full_id(value):
    require(isinstance(value, str) and re.fullmatch(
        r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", value), "full agent UUID required")
    return value


def timestamp(value):
    if type(value) is int:
        return value > 0
    if isinstance(value, str):
        try:
            return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
        except ValueError:
            return False
    return False


def check_coordinator(ctx, st):
    parent = full_id(os.environ.get("PASEO_AGENT_ID"))
    require(parent == st.get("coordinator_id") and str(ctx.run_dir) == st.get("run_dir"),
            "coordinator or task directory mismatch")


def local_service(ctx, st):
    check_coordinator(ctx, st)
    require(not os.environ.get("PASEO_HOST"), "remote or ambiguous PASEO_HOST")
    try:
        home = Path(ctx.paseo_home or os.environ.get("PASEO_HOME") or Path.home() / ".paseo").expanduser().resolve()
        server_file = home / "server-id"
        require(not server_file.is_symlink(), "symlinked server-id")
        server = server_file.read_text(encoding="utf-8").strip()
    except (RuntimeError, OSError, UnicodeError):
        raise Hold("local server-id unavailable") from None
    require(server and not any(c.isspace() for c in server) and
            os.environ.get("PASEO_SERVER_ID", server) == server, "local server-id mismatch")
    service = {"home": str(home), "server": server}
    if st.get("agent_service") or st.get("agents"):
        require(st.get("agent_service") == service, "registered service mismatch")
    return service


def queue_empty(home, agent_id):
    path = Path(home) / "paseo.db"
    require(not path.is_symlink(), "symlinked queue database")
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            count, = db.execute(
                "SELECT COUNT(*) FROM agent_message_queue_items WHERE recipient_id = ?", (agent_id,)
            ).fetchone()
    except sqlite3.Error:
        raise Hold("queue count unavailable") from None
    require(count == 0, "queued messages")


def labels(st, record):
    result = {"flow-task": st["task_token"], "flow-role": record["role"], "flow-epoch": str(record["epoch"])}
    if record.get("dispatch"):
        result["flow-slice"] = record["dispatch"]
    return result


def checkout_path(value):
    """The ls command abbreviates HOME, while inspect returns an absolute path."""
    require(isinstance(value, str) and value, "unknown checkout")
    if value == "~" or value.startswith(("~/", "~\\")):
        home = os.environ.get("HOME")
        require(home, "cannot expand checkout")
        value = home + value[1:]
    path = Path(value)
    require(path.is_absolute(), "unknown checkout")
    try:
        return path.resolve()
    except (ValueError, RuntimeError, OSError):
        raise Hold("cannot resolve checkout") from None


def member(row, workspace_id, worktree):
    if workspace_id and row.get("workspaceId") == workspace_id:
        return True
    cwd = checkout_path(row.get("cwd"))
    return worktree == cwd or worktree in cwd.parents


def check_descendants(rows, agent_id):
    # The daemon follows parent labels across workspaces. Do not filter by
    # registration, task, role or parent-server-id when looking for bystanders.
    children = {}
    for row in rows:
        metadata = row.get("labels")
        require(isinstance(metadata, dict), "cannot establish child relationships")
        parent = metadata.get("paseo.parent-agent-id")
        if parent is not None:
            require(isinstance(parent, str), "ambiguous parent label")
            children.setdefault(parent, []).append(row)
    todo = [agent_id]
    seen = set()
    while todo:
        parent = todo.pop()
        require(parent not in seen, "ambiguous descendant graph")
        seen.add(parent)
        for child in children.get(parent, []):
            require(timestamp(child.get("archivedAt")), "unarchived or unknown descendant")
            todo.append(full_id(child.get("id")))


class LocalAgents:
    def __init__(self, ctx, st, call):
        self.ctx = ctx
        self.st = st
        self.call = call
        self.service = local_service(ctx, st)
        self.daemon_version = None

    def request(self, *args):
        require(local_service(self.ctx, self.st) == self.service, "local service changed")
        return self.call(self.service["home"], list(args))

    def read(self, *args):
        try:
            return json.loads(self.request(*args, "--json"))
        except ValueError:
            raise Hold(f"invalid {args[0]} JSON") from None

    def listing(self):
        status = self.read("status")
        require(isinstance(status, dict) and status.get("serverId") == self.service["server"]
                and status.get("home") == self.service["home"]
                and status.get("connectedDaemon") == "reachable" and status.get("localDaemon") == "running",
                "cannot verify local daemon")
        version = status.get("daemonVersion")
        require(self.daemon_version in (None, version), "daemon version changed during cleanup")
        self.daemon_version = version
        rows = self.read("ls", "--global", "--all")
        require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), "invalid ls rows")
        return rows

    def lookup(self, agent_id, record, rows=None):
        full_id(agent_id)
        parent = self.st["coordinator_id"]
        require(agent_id != parent and record["role"] in ROLES, "invalid child or role")
        matches = [r for r in (self.listing() if rows is None else rows) if r.get("id") == agent_id]
        require(len(matches) == 1, "child missing or ambiguous")
        row = dict(matches[0])
        row["cwd"] = str(checkout_path(row.get("cwd")))
        expected = labels(self.st, record)
        expected.update({"paseo.parent-agent-id": parent, "paseo.parent-server-id": self.service["server"]})
        actual = row.get("labels")
        require(isinstance(actual, dict) and all(actual.get(k) == v for k, v in expected.items())
                and actual.get("flow-slice") == expected.get("flow-slice")
                and row.get("serverId", self.service["server"]) == self.service["server"],
                "parent, service or dispatch labels mismatch")
        for key in ("cwd", "workspaceId"):
            value = row.get(key)
            require(isinstance(value, str) and value.strip() and record.get(key, value) == value,
                    f"missing or changed {key}")
        require(timestamp(row.get("updatedAt")), "unknown updatedAt")
        require("archivedAt" in row and (row["archivedAt"] is None or timestamp(row["archivedAt"])),
                "unknown archivedAt")
        return row

    def inspect(self, row):
        detail = self.read("inspect", row["id"])
        require(isinstance(detail, dict) and detail.get("Id") == row["id"]
                and detail.get("UpdatedAt") == row["updatedAt"]
                and detail.get("ArchivedAt", False) == row["archivedAt"]
                and checkout_path(detail.get("Cwd")) == Path(row["cwd"])
                and detail.get("ParentAgentId") == self.st["coordinator_id"]
                and detail.get("ParentServerId", self.service["server"]) == self.service["server"]
                and detail.get("ServerId", self.service["server"]) == self.service["server"],
                "inspect identity mismatch")
        return detail

    def register(self, agent_id, role, sl, server):
        require(server == self.service["server"], "dispatch server mismatch")
        record = {"role": role, "epoch": self.st["alignment_epoch"]}
        if sl:
            record.update(slice=sl["id"], dispatch=sl["dispatch_id"])
        previous = self.st.get("agents", {}).get(agent_id)
        if previous:
            require(not previous.get("archived_at") and not previous.get("evidence"), "dispatch already released")
            require(all(previous.get(k) == record.get(k) for k in ("role", "epoch", "dispatch")),
                    "agent already bound to a different dispatch")
        row = self.lookup(agent_id, previous or record)
        require(row["archivedAt"] is None, "cannot adopt an archived agent")
        self.inspect(row)
        if previous:
            return
        for owner in self.st["slices"].values():
            if not owner.get("cleaned_at") and member(row, owner["workspace_id"], Path(owner["worktree"])):
                require(owner is sl, "managed workspace member must match its slice dispatch")
        if role == "Worker":
            require(sl and row["cwd"] == sl["worktree"] and
                    (not sl["workspace_id"] or row["workspaceId"] == sl["workspace_id"]),
                    "worker outside assigned worktree or workspace")
        record.update(cwd=row["cwd"], workspaceId=row["workspaceId"], registered_update=row["updatedAt"])
        # Registration tracks even incomplete launches for safe cleanup. Pin
        # any known route now and require actual runtime proof at each use.
        route = row.get("provider")
        if isinstance(route, str) and "/" in route:
            record["registered_model"] = route
        self.st.setdefault("agents", {})[agent_id] = record

    def check_idle(self, row):
        status = row.get("status")
        require(status in ("idle", "closed", "error"), "running or unknown status")
        # 0.20.2 omits the entire key for stored closed sessions. A present
        # but malformed summary never qualifies, even on a closed session.
        if status == "closed" and "backgroundWork" not in row:
            require(self.daemon_version == CLOSED_WITHOUT_BACKGROUND
                    and self.request("--version").strip() == CLOSED_WITHOUT_BACKGROUND,
                    "unknown background work on this version")
        else:
            bg = row.get("backgroundWork")
            counts = (bg.get("count"), bg.get("runningCount", 0)) if isinstance(bg, dict) else (None,)
            require(all(type(count) is int and count == 0 for count in counts),
                    "background work present or unknown")
        detail = self.inspect(row)
        require(str(detail.get("Status")).lower() == status, "inconsistent inspect status")
        pending = detail.get("PendingPermissions")
        require((type(pending) is int and pending == 0) or pending in ("0", []),
                "permissions pending or unknown")
        queue_empty(self.service["home"], row["id"])

    def archive(self, agent_id, record, checkpoint, confirm=None):
        rows = self.listing()
        row = self.lookup(agent_id, record, rows)
        if row["archivedAt"] is None:
            require(not record.get("archived_at"), "previously archived child reopened")
            update = row["updatedAt"]
            # A failed initial lookup gives us no terminal revision to trust on restart.
            expected = record.get("release_update", record["registered_update"] if record.get("hold") else update)
            if update != expected:
                require(confirm == [agent_id, str(update)], "updatedAt changed; recheck dispatch before retry")
            record["release_update"] = update
            check_descendants(rows, agent_id)
            self.check_idle(row)
            checkpoint()
            # Re-sample after the durable intent. The CLI has no atomic compare-and-archive.
            rows = self.listing()
            fresh = self.lookup(agent_id, record, rows)
            if fresh["archivedAt"] is None:
                require(fresh["updatedAt"] == update, "updatedAt changed during cleanup")
                require(fresh.get("status") == row["status"], "status changed during cleanup")
                check_descendants(rows, agent_id)
                self.check_idle(fresh)
                self.request("archive", agent_id, "--json")
                fresh = self.lookup(agent_id, record)
                require(fresh["archivedAt"] is not None, "archive unconfirmed")
            row = fresh
        require(row.get("status") in ("idle", "closed", "error"), "ambiguous archived child status")
        record["archived_at"] = row["archivedAt"]

    def guard_workspace(self, workspace_id, worktree):
        """Workspace archival can terminate agents, including ones we never dispatched."""
        rows = self.listing()
        agents = self.st.get("agents", {})
        worktree = Path(worktree)
        if workspace_id:
            require(workspace_id != os.environ.get("PASEO_WORKSPACE_ID"), "coordinator workspace protected")
        for row in rows:
            archived = timestamp(row.get("archivedAt"))
            if archived and (not workspace_id or row.get("workspaceId") != workspace_id):
                # Historical rows can refer to deleted or relocated checkouts.
                # They still participate in the descendant graph below.
                continue
            if workspace_id and not archived:
                require(isinstance(row.get("workspaceId"), str) and row["workspaceId"],
                        "unknown workspace membership")
            if member(row, workspace_id, worktree):
                require(row.get("id") != self.st["coordinator_id"] and archived, "unarchived workspace member")
                require(row.get("status") in ("idle", "closed", "error"), "ambiguous archived workspace member")
                check_descendants(rows, full_id(row.get("id")))
        for agent_id, record in agents.items():
            if member(record, workspace_id, worktree):
                row = self.lookup(agent_id, record, rows)
                require(record.get("archived_at") and row["archivedAt"] == record["archived_at"],
                        "workspace child not confirmed archived")
        return rows

    def workspace_entries(self, workspace_id):
        require(isinstance(workspace_id, str) and re.fullmatch(r"wks_[A-Za-z0-9_-]+", workspace_id),
                "unrecognized workspace ID")
        entries = self.read("workspace", "ls", "--background")
        require(isinstance(entries, list) and all(isinstance(r, dict) for r in entries),
                "unknown workspace listing")
        return entries

    def confirm_workspace_absent(self, sl, worktree):
        """Read-only reconciliation for an interrupted pre-upgrade archive."""
        workspace_id = sl.get("workspace_id")
        rows = self.guard_workspace(workspace_id, worktree)
        bound = False
        for aid, record in self.st["agents"].items():
            row = self.lookup(aid, record, rows)
            require(timestamp(record.get("archived_at")) and record["archived_at"] == row["archivedAt"]
                    and row.get("status") in ("idle", "closed", "error"), "unconfirmed prior child archive")
            if (record.get("slice") == sl["id"] and record.get("dispatch") == sl["dispatch_id"]
                    and record.get("workspaceId") == workspace_id and record.get("cwd") == str(worktree)):
                bound = True
        require(bound, "prior workspace binding unconfirmed")
        for entry in self.workspace_entries(workspace_id):
            wid = entry.get("workspaceId")
            require(isinstance(wid, str) and wid.strip() and wid != workspace_id
                    and checkout_path(entry.get("cwd")) != worktree, "workspace absence unconfirmed")

    def archive_workspace(self, workspace_id, worktree, *, before_remove, recovering=False):
        """Check the actual workspace binding, including background workspaces."""
        entries = self.workspace_entries(workspace_id)
        matches = [r for r in entries if r.get("workspaceId") == workspace_id]
        if not matches and recovering and not worktree.exists():
            # The CLI may have succeeded immediately before an interruption.
            return
        require(len(matches) == 1 and matches[0].get("isolation") == "worktree"
                and checkout_path(matches[0].get("cwd")) == worktree, "workspace binding changed")
        require(not any(r is not matches[0] and checkout_path(r.get("cwd")) == worktree for r in entries),
                "another workspace shares the checkout")
        self.guard_workspace(workspace_id, worktree)
        before_remove()
        result = self.read("workspace", "archive", workspace_id)
        require(isinstance(result, dict) and result.get("workspaceId") == workspace_id
                and result.get("status") == "archived" and timestamp(result.get("archivedAt")),
                "workspace archive unconfirmed")
        require(not worktree.exists(), "Paseo retained the checkout")
