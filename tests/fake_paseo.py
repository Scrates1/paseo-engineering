"""Only used with a disposable HOME, fake server and synthetic metadata."""
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

home = Path(os.environ["HOME"])
assert home == Path(os.environ["MOCK_PASEO_ROOT"]).parent == Path(__file__).resolve().parent.parent


def store(path, text):
    assert path.parent == home and not path.is_symlink()
    fd, tmp = tempfile.mkstemp(dir=str(home))
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


args = sys.argv[1:]
if args[:1] == ["--home"]:
    assert args[1] == str(home)
    args = args[2:]
log = home / "calls"
store(log, log.read_text(encoding="utf-8") + json.dumps(args) + "\n")
data = home / "fake.json"
state = json.loads(data.read_text())
rows = state["rows"]
mode = state.get("mode")
if args == ["--version"]:
    print(state.get("version", "0.20.2"))
    sys.exit(0)
if args == ["status", "--json"]:
    result = dict(daemonVersion="0.20.2", serverId="local", home=str(home), connectedDaemon="reachable", localDaemon="running")
    result.update(state.get("service", {}))
elif args == ["ls", "--global", "--all", "--json"]:
    if mode == "malformed":
        sys.exit("private output")
    result = rows
    if "second" in state:
        if state.get("listed"):
            result = state["second"]
        state["listed"] = True
        store(data, json.dumps(state))
    result = [dict(r, cwd="~" + r["cwd"][len(str(home)):]) if (r.get("cwd") or "").startswith(str(home) + os.sep)
              else r for r in result]
elif args == ["provider", "ls", "--json"]:
    result = [dict(provider=p, enabled="Enabled", status="available") for p in state.get("providers", ("codex", "antigravity"))]
    if "defaultMode" in state:
        for provider in result:
            provider["defaultMode"] = state["defaultMode"]
elif args[:2] == ["provider", "models"]:
    assert args[3:] == ["--json"]
    default_models = {
        "codex": ["gpt-6.1-sol", "gpt-6.2-astra", "gpt-6.3-astra"],
        "gemini": ["auto", "gemini-3.8-flash"],
        "deepseek": ["deepseek-flash"],
        "claude": ["claude-opus-4-8[1m]", "claude-sonnet-4-6"],
        "copilot": ["gpt-5.2", "claude-sonnet-4-6"],
        "openrouter": ["anthropic/claude-3.7-sonnet", "deepseek-ai/DeepSeek-V3", "mistralai/mistral-large"],
        "opencode": ["anthropic/claude-sonnet-4", "deepseek-v4"],
        "custom-opencode": ["custom-coder-v1"],
        "antigravity": ["gemini-4-neon", "gemini-4-carbon", "claude-opus-5-5", "gpt-6.3-astra"],
    }
    catalog = state.get("models", default_models)
    raw_models = catalog.get(args[2], [])
    result = [dict(m) if isinstance(m, dict) else {"id": m} for m in raw_models]
    if "thinking" in state:
        for model in result:
            model.setdefault("thinkingOptionIds", state["thinking"])
elif args == ["daemon", "config", "get", "daemon.agentProfiles", "--json"]:
    profiles = [dict(id=f"paseo_eng_{role}_{suffix}", provider=source, model=leaf)
                for suffix, source, leaf, roles in (
                    ("codex", "codex", "gpt-6.1-sol", ("worker", "reviewer", "redteam")),
                    ("gemini", "antigravity", "gemini-4-neon", ("worker", "reviewer")))
                for role in roles]
    result = {"value": state.get("profiles", profiles)}
elif args == ["usage", "--json"]:
    result = state.get("cached_reports", state.get("reports", []))
elif args == ["usage", "--refresh", "--json"] or args[:2] == ["usage", "inspect"]:
    if state.get("refresh_fails"):
        sys.exit("refresh failure")
    result = state.get("reports", [])
    stamp = datetime.now(timezone.utc).isoformat()
    for report in result:
        if not state.get("replay"):
            report.update(fetchedAt=stamp, successfulAt=stamp)
    if args[1] == "inspect":
        assert args[3:] == ["--refresh", "--json"]
        result = next((row for row in result if row["id"] == args[2]), None)
elif args[0] == "inspect":
    assert args[2:] == ["--json"]
    row = next(r for r in rows if r["id"] == args[1])
    result = dict(Id=args[1], ParentAgentId=row["labels"].get("paseo.parent-agent-id"),
                  Cwd=row["cwd"], UpdatedAt=row["updatedAt"], ArchivedAt=row["archivedAt"],
                  Status=row.get("status"), PendingPermissions=[])
    if "provider" in row:
        result["Provider"], result["Model"] = row["provider"].split("/", 1)
    result.update(state.get("detail", {}))
elif args[0] == "archive":
    assert args[2:] == ["--json"]
    if mode == "fail":
        sys.exit("private output")
    if mode != "noop":
        row = next(r for r in rows if r["id"] == args[1])
        assert not row["archivedAt"]
        row.update(archivedAt="2026-12-16T01:30:00.123Z", status="closed")
        store(data, json.dumps(state))
    result = {}
elif args[:2] == ["project", "create"]:
    result = {"id": "project"}
elif args[:2] == ["workspace", "create"]:
    branch = args[args.index("--new-branch") + 1]
    wt = home / branch
    subprocess.run(["git", "-C", str(home / "repo"), "worktree", "add", "-qb", branch, str(wt)], check=True)
    result = {"workspaceId": "wks_" + branch, "cwd": str(wt), "isolation": "worktree"}
    store(home / "workspace.json", json.dumps(result))
elif args == ["workspace", "ls", "--background", "--json"]:
    ws = json.loads((home / "workspace.json").read_text())
    if mode == "wrong-workspace":
        ws["cwd"] = str(home / "repo")
    result = [ws] if ws else []
elif args[:2] == ["workspace", "archive"]:
    assert args[3:] == ["--json"]
    if mode == "workspace-fail":
        sys.exit("private output")
    ws = json.loads((home / "workspace.json").read_text())
    assert args[2] == ws["workspaceId"]
    subprocess.run(["git", "-C", str(home / "repo"), "worktree", "remove", ws["cwd"]], check=True)
    store(home / "workspace.json", "null")
    result = dict(workspaceId=ws["workspaceId"], status="archived", archivedAt="2026-12-16T01:30:00.123Z")
else:
    sys.exit("unexpected invocation")
print(json.dumps(result))
