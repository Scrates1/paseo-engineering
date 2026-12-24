#!/usr/bin/env python3
"""Gatekeeper state machine for the paseo-engineering skill.

Zero external dependencies (Python 3.8+ standard library only).

Usage:
    python3 <skill-dir>/scripts/flow.py [--run-dir DIR | --task-id ID [--paseo-home DIR]] <subcommand> [args]

The ledger lives in ``<run_dir>/state.json`` and ``<run_dir>/status.md`` (both mode 0600).
Default ``run_dir`` is ``${PASEO_HOME:-~/.paseo}/runs/<task-id>``.

Physical safety gates enforced here can never be bypassed by ``--user-override``:
  (a) independent, evidence-gated review, (b) a clean, committed ``approved_head_sha`` with zero open
  blockers before merge, (c) ``spike``/``probe`` slices are never mergeable, and
  (d) conflict-free merges only (conflicts abort cleanly and send the slice to ``NEEDS_REBASE``).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

# flow.py is also loaded directly by file path, outside a package.
def _load_helper(name):
    path = Path(__file__).resolve().with_name(name + ".py")
    if path.is_symlink():
        raise ImportError(f"refusing symlinked {name}.py")
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_archive = _load_helper("agent_archive")
evidence = _load_helper("review_evidence")
quota_cache = _load_helper("quota_cache")


try:  # POSIX advisory locking; silently unavailable on Windows.
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore

try:  # Windows CRT byte-range locking; silently unavailable on POSIX.
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover
    msvcrt = None  # type: ignore

SCHEMA_VERSION = 1
ROUND_CAP = 2
REVIEW_CHECKS = ("no_recurrence", "scope_unchanged", "acceptance_intact",
                 "no_major_regression", "risk_reduced", "budget_ok")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
LENSES = ("default", "A", "B", "audit")
KINDS = ("production", "spike", "probe")
WORK_STATES = ("ISOLATED", "IMPLEMENTING", "CHANGES_REQUESTED")
TERMINAL_SLICE_STATES = ("INTEGRATED", "DISCARDED", "SPIKE_CLOSED")
EXIT_GATE = 2
EXIT_CONFLICT = 3
EXIT_VERIFY_FAILED = 4
PROVIDER_STATUSES = ("available", "unavailable", "error")
PROVIDER_ENABLED_VALUES = ("enabled", "disabled", "true", "false")

DAEMON_DOWN_RE = re.compile(
    r"econnrefused|not running|could not connect|cannot connect|couldn't connect|unable to connect|"
    r"failed to connect|connection refused|no daemon|daemon (?:is )?(?:not|unavailable|offline|down)|"
    r"is the daemon running",
    re.IGNORECASE,
)

# Providers that only ever serve a single model family. Multi-family routers (e.g. antigravity,
# opencode, copilot) are deliberately absent so distinct models are never grouped by router name.
SINGLE_FAMILY_PROVIDERS = {
    "claude": "anthropic",
    "anthropic": "anthropic",
    "codex": "openai",
    "openai": "openai",
    "gemini": "google",
    "google": "google",
    "deepseek": "deepseek",
    "qwen": "qwen",
}


class FlowError(Exception):
    """A rejected transition. ``save`` persists ledger mutations made before the failure."""

    def __init__(self, message: str, code: int = EXIT_GATE, save: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.save = save


class PaseoUnavailable(FlowError):
    """Paseo CLI missing or daemon not reachable (the only condition allowing auto fallback)."""


class Ctx:
    def __init__(self, run_dir: Path, paseo_home: Optional[str]) -> None:
        self.run_dir = run_dir
        self.paseo_home = paseo_home
        self.cleanup_slices: List[str] = []


# --------------------------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------------------------


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def decode(data: bytes) -> str:
    return data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)


def non_empty(value: Optional[str], name: str) -> str:
    text = (value or "").strip()
    if not text:
        raise FlowError(f"{name} must be a non-empty value")
    return text


def parse_csv(value: Optional[str]) -> List[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def validate_id(value: str, what: str = "slice id") -> str:
    text = (value or "").strip()
    if not ID_RE.match(text):
        raise FlowError(f"invalid {what} {value!r}: use [A-Za-z0-9._-], max 64 chars")
    return text


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _assert_not_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise FlowError(f"refusing symlinked {label}: {path}")


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper) and hasattr(stream, "reconfigure"):
            enc = (stream.encoding or "").lower().replace("_", "-")
            with contextlib.suppress(OSError, ValueError):
                if enc != "utf-8":
                    stream.reconfigure(encoding="utf-8", errors="replace")
                elif stream.errors != "replace":
                    stream.reconfigure(errors="replace")


def _git_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def git_raw(repo: Any, *args: str, input_bytes: Optional[bytes] = None,
            c_locale: bool = False) -> subprocess.CompletedProcess:
    env = _git_env()
    if c_locale:
        env["LC_ALL"] = "C"
    return subprocess.run(
        ["git", "-C", str(repo)] + list(args),
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def git_bytes(repo: Any, *args: str) -> bytes:
    res = git_raw(repo, *args)
    if res.returncode != 0:
        raise FlowError(f"git {' '.join(args)} failed in {repo}: {decode(res.stderr).strip()}")
    return res.stdout


def git_out(repo: Any, *args: str) -> str:
    return decode(git_bytes(repo, *args)).strip()


def git_ok(repo: Any, *args: str) -> bool:
    return git_raw(repo, *args).returncode == 0


def identity_args(repo: Any) -> List[str]:
    res = git_raw(repo, "config", "user.email")
    if res.returncode == 0 and decode(res.stdout).strip():
        return []
    return ["-c", "user.name=Paseo Gatekeeper", "-c", "user.email=gatekeeper@localhost"]


def git_common_dir(path: Any) -> Path:
    raw = git_out(path, "rev-parse", "--git-common-dir")
    p = Path(raw)
    if not p.is_absolute():
        p = Path(path) / p
    return p.resolve()


def branch_exists(repo: Any, branch: str) -> bool:
    return git_ok(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")


def list_branches(repo: Any) -> List[str]:
    out = git_out(repo, "for-each-ref", "--format=%(refname)", "refs/heads")
    return [line[len("refs/heads/"):] for line in out.splitlines() if line.startswith("refs/heads/")]


def is_ancestor(repo: Any, ancestor: str, descendant: str) -> bool:
    return git_ok(repo, "merge-base", "--is-ancestor", ancestor, descendant)


def wt_is_clean(wt: Any) -> bool:
    # -uall overrides a repository-level status.showUntrackedFiles=no that would hide untracked files.
    return git_bytes(wt, "status", "--porcelain=v1", "-z", "-uall") == b""


def diff_sha(wt: Any, base: str, tip: str) -> str:
    return sha256_bytes(git_bytes(wt, "diff", "--binary", "--no-ext-diff", "--no-color", f"{base}..{tip}"))


# --------------------------------------------------------------------------------------------
# Core helper rules
# --------------------------------------------------------------------------------------------


def compute_repo_snapshot(repo_root: Any) -> Dict[str, Any]:
    """Return ``{head_sha, is_clean, diff_hash}`` covering tracked AND untracked content."""
    repo = Path(repo_root)
    head = git_out(repo, "rev-parse", "--verify", "HEAD")
    status = git_bytes(repo, "status", "--porcelain=v1", "-z", "-uall")
    diff = git_bytes(repo, "diff", "--binary", "--no-ext-diff", "--no-color", "HEAD")
    staged = git_bytes(repo, "diff", "--cached", "--binary", "--no-ext-diff", "--no-color", "HEAD")
    others = git_bytes(repo, "ls-files", "--others", "--exclude-standard", "-z")
    h = hashlib.sha256()
    for label, blob in ((b"status", status), (b"diff", diff), (b"staged", staged)):
        h.update(label + b"\0" + str(len(blob)).encode() + b"\0" + blob)
    rels = sorted(p for p in others.split(b"\0") if p)
    for rel in rels:
        full = repo / os.fsdecode(rel)
        try:
            st = os.lstat(str(full))
        except OSError:
            flag, digest = b"missing", sha256_bytes(b"")
        else:
            if stat.S_ISLNK(st.st_mode):
                flag, digest = b"symlink", sha256_bytes(os.fsencode(os.readlink(str(full))))
            elif stat.S_ISREG(st.st_mode):
                fh = hashlib.sha256()
                with open(str(full), "rb") as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        fh.update(chunk)
                flag, digest = ("file:%o" % (st.st_mode & 0o777)).encode(), fh.hexdigest()
            else:
                flag, digest = b"other", sha256_bytes(b"")
        h.update(b"untracked\0" + rel + b"\0" + flag + b"\0" + digest.encode() + b"\0")
    return {"head_sha": head, "is_clean": status == b"", "diff_hash": h.hexdigest()}


def verify_main(st: Dict[str, Any]) -> Dict[str, Any]:
    snap = compute_repo_snapshot(st["repo_root"])
    if snap["head_sha"] != st["expected_main_head_sha"]:
        raise FlowError(
            "HARD GATE: main repository HEAD drifted from the ledger "
            f"(expected {st['expected_main_head_sha']}, found {snap['head_sha']}); rogue commits are not allowed"
        )
    if snap["diff_hash"] != st["main_diff_hash"]:
        raise FlowError(
            "HARD GATE: main repository working tree changed since it was recorded "
            "(tracked edits, staged changes, or untracked file content differ)"
        )
    return snap


def normalize_family(raw: Optional[str]) -> str:
    spec = (raw or "").strip().lower()
    if not spec:
        raise FlowError("model spec must be non-empty")
    if "/" in spec:
        parts = [seg.strip() for seg in spec.split("/")]
        if any(not seg for seg in parts):
            raise FlowError(f"invalid model spec {raw!r}")
        name = "/".join(parts[1:])
        leaf = parts[-1]
        segments = parts[:-1]
    else:
        name, leaf, segments = spec, spec, []
    if (
        "claude" in name
        or leaf.startswith("claude-")
        or (any(seg in ("claude", "anthropic") for seg in segments) and any(t in leaf for t in ("opus", "sonnet", "haiku")))
    ):
        return "anthropic"
    if (
        any(s.startswith(("gpt-", "chatgpt", "codex", "o1", "o3", "o4")) for s in (name, leaf))
        or "gpt-" in name
        or "chatgpt" in name
        or "codex" in name
    ):
        return "openai"
    if "gemini" in name or "gemma" in name:
        return "google"
    if "deepseek" in name:
        return "deepseek"
    if "qwen" in name:
        return "qwen"
    for seg in reversed(segments):
        if seg in SINGLE_FAMILY_PROVIDERS:
            return SINGLE_FAMILY_PROVIDERS[seg]
    head = re.split(r"[-:]", leaf, maxsplit=1)[0]
    if not head:
        raise FlowError(f"invalid model spec {raw!r}")
    return f"other:{head}"


# --------------------------------------------------------------------------------------------
# Paseo CLI integration
# --------------------------------------------------------------------------------------------


def find_paseo_bin() -> Optional[str]:
    env_bin = os.environ.get("PASEO_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file() and os.access(str(p), os.X_OK):
            return str(p)
        if os.name == "nt" and p.parent.is_dir():
            return shutil.which(p.name, path=str(p.parent))
        return None
    found = shutil.which("paseo")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin"
    return shutil.which("paseo", path=str(local_bin)) if local_bin.is_dir() else None


def run_paseo(ctx: Ctx, argv: List[str], timeout: Optional[int] = None) -> str:
    binary = find_paseo_bin()
    if not binary:
        raise PaseoUnavailable("paseo CLI not found (PASEO_BIN / PATH / ~/.local/bin/paseo)")
    cmd = [binary]
    env = dict(os.environ)
    if ctx.paseo_home:
        cmd += ["--home", str(ctx.paseo_home)]
        env.pop("PASEO_HOST", None)
    cmd += argv
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=timeout)
    except OSError as exc:
        raise PaseoUnavailable(f"cannot execute paseo CLI: {exc}")
    out, err = decode(res.stdout), decode(res.stderr)
    if res.returncode != 0:
        msg = (err.strip() or out.strip() or f"exit {res.returncode}")
        if DAEMON_DOWN_RE.search(msg):
            raise PaseoUnavailable(f"paseo daemon unavailable: {msg}")
        raise FlowError(f"paseo {' '.join(argv)} failed (exit {res.returncode}): {msg}")
    return out


def parse_json_output(text: str) -> Any:
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    for idx, ch in enumerate(stripped):
        if ch in "[{":
            try:
                return json.loads(stripped[idx:])
            except ValueError:
                continue
    raise FlowError(f"could not parse JSON from paseo output: {stripped[:200]!r}")


def pick_field(obj: Any, *keys: str) -> Optional[str]:
    if isinstance(obj, list) and len(obj) == 1:
        obj = obj[0]
    if not isinstance(obj, dict):
        return None
    for key in keys:
        val = obj.get(key)
        if isinstance(val, (str, int)) and str(val):
            return str(val)
    for nest in ("workspace", "project", "data", "result"):
        if isinstance(obj.get(nest), dict):
            found = pick_field(obj[nest], *keys)
            if found:
                return found
    return None


def online_model_specs(ctx: Ctx) -> List[str]:
    """Live probe only (``paseo provider ls`` + ``provider models``); there is no offline override."""
    providers = parse_json_output(run_paseo(ctx, ["provider", "ls", "--json"]))
    if not isinstance(providers, list):
        raise FlowError(f"unexpected 'paseo provider ls --json' payload: {providers!r}")
    specs: List[str] = []
    for item in providers:
        if not isinstance(item, dict):
            raise FlowError(f"malformed provider entry in 'paseo provider ls --json': {item!r}")
        if "error" in item:
            raise FlowError(f"provider entry reports an error: {item!r}")
        raw_name = item.get("provider", item.get("id"))
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise FlowError(f"provider entry without a valid string identifier: {item!r}")
        name = raw_name.strip()
        raw_status = item.get("status")
        if not isinstance(raw_status, str) or raw_status.strip().lower() not in PROVIDER_STATUSES:
            raise FlowError(f"provider {name!r} has a missing or unknown status: {item!r}")
        status = raw_status.strip().lower()
        if "enabled" not in item:
            raise FlowError(f"provider {name!r} entry lacks an explicit enabled flag: {item!r}")
        raw_enabled = item["enabled"]
        if isinstance(raw_enabled, bool):
            enabled = raw_enabled
        elif isinstance(raw_enabled, str) and raw_enabled.strip().lower() in PROVIDER_ENABLED_VALUES:
            enabled = raw_enabled.strip().lower() in ("enabled", "true")
        else:
            raise FlowError(f"provider {name!r} has an invalid enabled flag: {item!r}")
        if status != "available" or not enabled:
            continue
        models = parse_json_output(run_paseo(ctx, ["provider", "models", name, "--json"]))
        if not isinstance(models, list) or not models:
            raise FlowError(f"online provider {name!r} returned no usable model list: {models!r}")
        for m in models:
            if not isinstance(m, dict) or "error" in m:
                raise FlowError(f"online provider {name!r} returned a malformed model entry: {m!r}")
            mid = m.get("id", m.get("model"))
            if not isinstance(mid, str) or not mid.strip():
                raise FlowError(f"online provider {name!r} returned a model entry without an id: {m!r}")
            specs.append(f"{name}/{mid.strip()}")
    return specs


def paseo_create_worktree(ctx: Ctx, repo: Path, branch: str, base: str, background: bool) -> Tuple[str, str, Path]:
    proj = parse_json_output(run_paseo(ctx, ["project", "create", "--json", str(repo)]))
    project_id = pick_field(proj, "projectId", "id")
    if not project_id:
        raise FlowError(f"paseo project create returned no projectId: {proj!r}")
    argv = [
        "workspace", "create", "--isolation", "worktree", "--project", project_id, "--path", str(repo),
        "--mode", "branch-off", "--new-branch", branch, "--base", base,
        "--background" if background else "--no-background", "--json",
    ]
    ws = parse_json_output(run_paseo(ctx, argv))
    ws_id = pick_field(ws, "workspaceId", "id")
    cwd = pick_field(ws, "cwd", "worktreeRoot", "path")
    if not ws_id or not cwd:
        err = FlowError(f"paseo workspace create returned no workspaceId/cwd: {ws!r}")
        err.workspace_id = ws_id  # type: ignore[attr-defined]  # caller archives what was created
        err.worktree = _lookup_workspace_cwd(ctx, ws_id, background) if ws_id else None  # type: ignore[attr-defined]
        raise err
    return project_id, ws_id, Path(cwd)


def _lookup_workspace_cwd(ctx: Ctx, ws_id: str, background: bool = False) -> Optional[Path]:
    """Resolve a workspace's checkout path strictly by its id via ``paseo workspace ls``.

    ``workspace ls`` hides background workspaces unless ``--background`` is passed, so both listings are
    consulted (the one matching the creation mode first).
    """
    fg = ["workspace", "ls", "--json"]
    bg = ["workspace", "ls", "--background", "--json"]
    for argv in ((bg, fg) if background else (fg, bg)):
        try:
            listing = parse_json_output(run_paseo(ctx, argv))
        except FlowError:
            continue
        if isinstance(listing, dict):
            listing = listing.get("workspaces")
        if not isinstance(listing, list):
            continue
        for item in listing:
            if isinstance(item, dict) and ws_id in (item.get("workspaceId"), item.get("id")):
                cwd = pick_field(item, "cwd", "worktreeRoot", "path")
                if cwd:
                    return Path(cwd)
    return None


# --------------------------------------------------------------------------------------------
# Ledger I/O
# --------------------------------------------------------------------------------------------


def resolve_run_dir(args: argparse.Namespace) -> Path:
    if args.run_dir:
        raw = Path(args.run_dir).expanduser()
        _assert_not_symlink(raw, "run directory")
        return raw.resolve()
    if args.task_id:
        task_id = validate_id(args.task_id, "task id")
        if args.paseo_home:
            home = Path(args.paseo_home).expanduser()
        else:
            home = Path(os.environ.get("PASEO_HOME") or str(Path.home() / ".paseo")).expanduser()
        try:
            home_real = home.resolve()
        except (OSError, RuntimeError) as exc:
            raise FlowError(f"cannot resolve paseo home {home}: {exc}") from exc
        if home_real.exists() and not home_real.is_dir():
            raise FlowError(f"paseo home {home} is not a directory")
        runs_dir = home_real / "runs"
        _assert_not_symlink(runs_dir, "runs directory")
        candidate = runs_dir / task_id
        _assert_not_symlink(candidate, "run directory")
        resolved = candidate.resolve()
        if resolved == home_real or home_real not in resolved.parents:
            raise FlowError(f"resolved run directory {resolved} escapes paseo home {home_real}")
        return resolved
    raise FlowError("one of --run-dir or --task-id is required")


def write_private(path: Path, text: str) -> None:
    _assert_not_symlink(path.parent, "ledger directory")
    _assert_not_symlink(path, "ledger file")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    fd_owned = False
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        fd_owned = True
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(tmp_path), 0o600)
        _assert_not_symlink(path, "ledger file")
        os.replace(str(tmp_path), str(path))
    except BaseException:
        if not fd_owned:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def load_state(run_dir: Path) -> Dict[str, Any]:
    _assert_not_symlink(run_dir, "run directory")
    path = run_dir / "state.json"
    _assert_not_symlink(path, "ledger file")
    if not path.is_file():
        raise FlowError(f"no gatekeeper ledger at {path}; run 'init --repo <path>' first")
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(run_dir: Path, st: Dict[str, Any]) -> None:
    st["updated_at"] = now_iso()
    write_private(run_dir / "state.json", json.dumps(st, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    write_private(run_dir / "status.md", render_status(st))


@contextlib.contextmanager
def ledger_lock(run_dir: Path) -> Iterator[None]:
    _assert_not_symlink(run_dir, "run directory")
    run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = run_dir / ".lock"
    _assert_not_symlink(lock_path, "lock file")
    if fcntl is None and msvcrt is None:  # pragma: no cover
        yield
        return
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        if lock_path.is_symlink():
            raise FlowError(f"refusing symlinked lock file: {lock_path}") from exc
        raise
    locked = False
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        elif msvcrt is not None:  # pragma: no cover
            for attempt in range(3):
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    locked = True
                    break
                except OSError:
                    if attempt == 2:
                        raise
        yield
    finally:
        if locked:
            with contextlib.suppress(OSError):
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                elif msvcrt is not None:  # pragma: no cover
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)


@contextlib.contextmanager
def host_bench_lock(paseo_home: Optional[str]) -> Iterator[None]:
    base = Path(paseo_home or os.environ.get("PASEO_HOME") or (Path.home() / ".paseo")).expanduser()
    _assert_not_symlink(base, "paseo home")
    lock_dir = base / "locks"
    _assert_not_symlink(lock_dir, "locks directory")
    lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = lock_dir / "heavy-bench.lock"
    _assert_not_symlink(lock_path, "benchmark lock file")
    if fcntl is None and msvcrt is None:  # pragma: no cover
        yield
        return
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        if lock_path.is_symlink():
            raise FlowError(f"refusing symlinked benchmark lock file: {lock_path}") from exc
        raise
    locked = False
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        elif msvcrt is not None:  # pragma: no cover
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            locked = True
        yield
    finally:
        if locked:
            with contextlib.suppress(OSError):
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                elif msvcrt is not None:  # pragma: no cover
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)


def cmd_with_bench_lock(a: argparse.Namespace) -> int:
    tokens = list(a.bench_cmd or [])
    if tokens and tokens[0] == "--":
        tokens = tokens[1:]
    if not tokens:
        raise FlowError("with-bench-lock requires a command after '--'")
    timeout_sec = int(a.timeout) if a.timeout is not None else None
    if timeout_sec is not None and timeout_sec < 1:
        raise FlowError("--timeout must be >= 1")
    use_shell = len(tokens) == 1
    cmd_arg: Any = tokens[0] if use_shell else tokens
    with host_bench_lock(a.paseo_home):
        try:
            proc = subprocess.run(cmd_arg, shell=use_shell, timeout=timeout_sec, check=False)
        except subprocess.TimeoutExpired:
            print(f"[flow] REJECTED: command timed out after {timeout_sec}s under bench lock", file=sys.stderr)
            return 124
    return int(proc.returncode)


def log_event(st: Dict[str, Any], cmd: str, detail: str) -> None:
    st.setdefault("events", []).append({"at": now_iso(), "cmd": cmd, "detail": detail})


# --------------------------------------------------------------------------------------------
# State helpers
# --------------------------------------------------------------------------------------------


def get_slice(st: Dict[str, Any], sid: str) -> Dict[str, Any]:
    sl = st.get("slices", {}).get(sid)
    if not sl:
        raise FlowError(f"unknown slice {sid!r}")
    return sl


def _reject_closed_slice_ids(st: Dict[str, Any], slice_ids: List[str]) -> None:
    slices = st.get("slices", {})
    for sid in slice_ids:
        existing_state = slices.get(sid, {}).get("state")
        if existing_state in ("SPIKE_CLOSED", "INTEGRATED"):
            raise FlowError(f"slice {sid!r} is already {existing_state}; choose a distinct production slice id")


def set_slice_state(sl: Dict[str, Any], new: str, note: str = "") -> None:
    sl["state"] = new
    sl.setdefault("history", []).append({"at": now_iso(), "state": new, "note": note})


def require_gear_state(st: Dict[str, Any], allowed: Dict[int, Tuple[str, ...]], cmd: str) -> None:
    gear = st.get("gear")
    if gear not in allowed or st["state"] not in allowed[gear]:
        legal = "; ".join(f"gear {g}: {', '.join(s)}" for g, s in allowed.items())
        raise FlowError(f"{cmd} is not legal in task state {st['state']} (gear {gear}); legal: {legal}")


def bump_epoch(st: Dict[str, Any]) -> None:
    st["alignment_epoch"] = int(st.get("alignment_epoch", 0)) + 1


def clear_prereview(st: Dict[str, Any]) -> None:
    for key in ("prereview", "prereview_reviewer_families", "prereview_single_family"):
        st.pop(key, None)


def invalidate_credentials(st: Dict[str, Any], reason: str) -> None:
    for key in ("explore", "redteam", "alignment", "spike"):
        st.pop(key, None)
    clear_prereview(st)
    st.pop("risk", None)
    st["aligned_slices"] = []
    for sl in st.get("slices", {}).values():
        if sl["state"] not in TERMINAL_SLICE_STATES and sl["state"] != "SUPERSEDED":
            set_slice_state(sl, "SUPERSEDED", reason)
    bump_epoch(st)


def escalate_to_gear2(st: Dict[str, Any], sl: Dict[str, Any], reason: str) -> None:
    block_single_review(st, reason)
    st["level"] = "L3"
    invalidate_credentials(st, f"superseded by Gear 1 -> Gear 2 escalation ({reason})")
    sl["capped"] = True
    set_slice_state(sl, "MUST_ESCALATE_GEAR2", reason)
    st["gear"] = 2
    st["state"] = "TRIAGED"


def maybe_hit_cap(st: Dict[str, Any], sl: Dict[str, Any], rounds: int, what: str) -> str:
    if rounds < ROUND_CAP:
        return ""
    if st.get("gear") == 1:
        escalate_to_gear2(st, sl, f"{rounds} {what} rounds in Gear 1")
        return "MUST_ESCALATE_GEAR2: task re-routed to Gear 2 (state TRIAGED)"
    sl["capped"] = True
    if "cap_reason" in sl:
        sl["cap_reason"] = "verify"
    set_slice_state(sl, "ROUND_CAP_REACHED", f"{rounds} {what} rounds")
    return "ROUND_CAP_REACHED: use resolve-dispute (re-triage | discard | user-escalate)"


def agent_client(ctx, st):
    def call(home, args):
        try:
            brief = args == ["usage", "--json"] or args == [*evidence.PROFILE_COMMAND, "--json"]
            timeout = 2 if brief else 30
            data = run_paseo(Ctx(ctx.run_dir, home), args, timeout=timeout)
            if args[0] == "usage":
                json.loads(data, object_pairs_hook=evidence._unique)
            return data
        except (FlowError, subprocess.TimeoutExpired, ValueError, RecursionError):
            # CLI errors can include JSON and message content.
            raise agent_archive.Hold(f"paseo {args[0]} failed or timed out") from None
    client = agent_archive.LocalAgents(ctx, st, call)
    st.setdefault("agent_service", client.service)
    return client


def dispatch_client(ctx, st):
    # One command under the ledger lock. Never reuse this view for cleanup.
    if not hasattr(ctx, "dispatch_client"):
        ctx.dispatch_client = agent_client(ctx, st)
    return ctx.dispatch_client


def check_primary_owner(ctx, st):
    """Pin the real task owner before isolation, independently of child registration."""
    agent_archive.check_coordinator(ctx, st)
    if os.environ.get("PASEO_PARENT_AGENT_ID"):
        raise FlowError("child cannot act as task owner")
    client = dispatch_client(ctx, st)
    try:
        owner = evidence.identity(client, st["coordinator_id"], None)
        evidence.verified_model(client, owner["model"])
    except ValueError as exc:
        raise FlowError(f"cannot verify primary owner: {exc}") from None
    previous = st.get("participants", {}).get(st["coordinator_id"])
    if (st.setdefault("primary_identity", owner) != owner
            or previous and previous != dict(owner, role=previous.get("role"))):
        raise FlowError("primary owner session or model changed")
    ctx.primary_owner = owner  # One CLI transition, like the dispatch client.


def check_dispatch(st, agent_id, role, sl=None):
    aid = non_empty(agent_id, "registered agent ID")
    if role == "Worker" and st.get("level") == "L2":
        if (aid != st.get("coordinator_id") or os.environ.get("PASEO_PARENT_AGENT_ID")
                or st["gear"] != 1 or st["state"] != "EXECUTION_READY" or not st.get("verification_plan")
                or st.get("risk", {}).get("level") != "ordinary" or not sl or sl["kind"] != "production"
                or sl["epoch"] != st["alignment_epoch"] or sl["id"] not in st["aligned_slices"]):
            raise FlowError("L2 requires the actual primary session on this isolated production slice")
        return None
    if role == "Explorer" and aid == st.get("coordinator_id"):
        return None
    record = st.get("agents", {}).get(aid)
    if (not record or record["role"] != role or record["epoch"] != st.get("alignment_epoch")
            or record.get("dispatch") != (sl or {}).get("dispatch_id")
            or record.get("slice") != (sl or {}).get("id")
            or record.get("archived_at") or record.get("evidence") or record.get("hold")):
        raise FlowError("require a live registered agent matching the exact role, epoch and dispatch")
    return record


def participant(ctx, st, agent_id, role, model, *, sl=None):
    record = check_dispatch(st, agent_id, role, sl)
    if record and record.get("registered_model", model) != model:
        raise FlowError("model differs from registered route")
    if record is None and hasattr(ctx, "primary_owner"):
        return ctx.primary_owner
    return evidence.identity(dispatch_client(ctx, st), agent_id.strip(), record)


def dispatch_family(model):
    try:
        return evidence.family(model)
    except ValueError as exc:
        raise FlowError(f"HARD GATE #2: ineligible provider/model ({exc})") from None


def participant_entry(st, actual, role):
    entry = dict(actual, role=role)
    if role == "Explorer" and actual["agent_id"] == st.get("coordinator_id"):
        previous = st.get("participants", {}).get(actual["agent_id"])
        if previous == dict(actual, role="PrimaryAuthor"):
            return previous
    return entry


def actor(ctx, st, aid, role, model, *, sl=None):
    """Bind a real runtime session once, even across discard, realignment and reassignment."""
    family = dispatch_family(model)
    try:
        actual = participant(ctx, st, aid, role, model, sl=sl)
    except ValueError as exc:
        raise FlowError(f"cannot verify participant: {exc}") from None
    if (not actual.get("session") or not actual.get("agent_id") or actual["model"] != model
            or actual["family"] != family or (aid and actual["agent_id"] != aid.strip())):
        raise FlowError("agent identity, declared model or live session mismatch")
    people = st.setdefault("participants", {})
    # The same primary can later contribute design evidence under L3.
    # Never change its recorded implementation role or admit a reviewer alias.
    if role == "Worker" and st.get("level") == "L2":
        role = "PrimaryAuthor"
    entry = participant_entry(st, actual, role)
    if any(x["session"] == actual["session"] and x != entry for x in people.values()):
        raise FlowError("independent runtime sessions required; role or agent alias conflict")
    if people.setdefault(actual["agent_id"], entry) != entry:
        raise FlowError("agent changed runtime session, role or model")
    return actual


def device_read(device, client, routes, *, refresh):
    def read(*args):
        try:
            return client.read(*args)
        except agent_archive.Hold:
            return None

    if fcntl is None and msvcrt is None:
        raise FlowError("device locking unavailable")
    with ledger_lock(device.root):
        rows = device.run(read, routes, refresh=refresh)
        device.save(write_private)
        return rows


def quota_snapshot(ctx, st, *, refresh=False):
    """Share a forced observation only within one ledger transition."""
    if hasattr(ctx, "quota") and (not refresh or getattr(ctx, "refreshed", False)):
        return ctx.quota
    try:
        client = dispatch_client(ctx, st)
        groups = evidence._routes(evidence._catalog(client))
        routes = {group: [(s, prefix.rstrip("-") or s) for s, prefix in items] for group, items in groups.items()}
        device = quota_cache.Device(getattr(ctx, "paseo_home", None), evidence)
        rows = device_read(device, client, sum(routes.values(), []), refresh=refresh)
        if refresh and not rows:
            raise FlowError("no fresh quota evidence")
        ctx.quota = {group: evidence.summarize([rows.get(key, quota_cache.unknown(*key)) for key in keys])
                     for group, keys in routes.items()}
        ctx.refreshed = refresh
        return ctx.quota
    except (ValueError, TypeError, KeyError, AttributeError, OSError, OverflowError, agent_archive.Hold) as exc:
        raise FlowError("cannot establish local quota state") from exc


def policy_enabled():
    try:
        policy = evidence.policy()
    except (OSError, ValueError):
        return False
    return policy["quota_fallback"] is True


def fallback_eligible(st):
    """A v1 binding identifies a tracked task. Only the current policy can grant a new decision."""
    marker = st.get("dispatch_policy")
    risk = st.get("risk")
    return (type(marker) is int and marker in (1, evidence.POLICY_VERSION)
            and bool(st.get("task_token")) and st.get("review_policy") == "2+2" and not st.get("overrides")
            and isinstance(risk, dict) and risk.get("level") in ("ordinary", "high")
            and isinstance(risk.get("reason"), str) and bool(risk["reason"].strip()) and policy_enabled())


def pool_exhausted(quota, person):
    route = person["model"].split("/", 1)[0]
    group = quota.get(person["family"], {})
    return group.get("state") == "exhausted" or any(
        p["source"] == route and p["state"] == "exhausted" for p in group.get("pools", [])
    )


def role_projection(ctx, st, quota, family, opposite, *, required, redteam):
    # Even a fully exhausted family proves nothing about which models were
    # selected on the remaining side. Ordinary cross-family work stays cheap.
    full = quota.get(opposite, {}).get("state") == "exhausted"
    # A sole configured Reviewer can also use a depleted sibling of the Worker's pool.
    if not full and not any(p["state"] == "exhausted" for g in quota.values() for p in g.get("pools", [])):
        return None
    try:
        proof = evidence.role_eligibility(dispatch_client(ctx, st), quota, family, opposite, redteam=redteam)
        if proof and not getattr(ctx, "refreshed", False):
            raise FlowError("role-based fallback requires fresh quota evidence and --disclosure")
        return proof
    except evidence.NoEligiblePair as exc:
        raise FlowError(str(exc)) from None
    except (agent_archive.Hold, ValueError, KeyError, TypeError, AttributeError):
        if required or full:
            raise FlowError("cannot establish eligible role pools") from None
        return None  # Missing profiles alone cannot disqualify ordinary cross-family work.


def match_roles(client, eligibility, candidates, counterparts, role):
    options = getattr(client, "_runtime_options", {})

    def matches(person, required):
        return evidence.matches_role(eligibility, required, person["model"], options.get(person.get("agent_id")))

    if not all(matches(p, role) for p in candidates):
        raise FlowError("fallback candidate does not match the verified role")
    if role != "redteam":
        other = "reviewer" if role == "worker" else "worker"
        if any(p["family"] == candidates[0]["family"] and not matches(p, other) for p in counterparts):
            raise FlowError("fallback counterpart does not match the verified role")


def authorize(ctx, st, a, candidates, counterparts, *, worker=False, planned=False, repeat=False):
    """Fresh evidence per command. A previous decision is an audit receipt, never permission."""
    actors = {p["family"] for p in candidates}
    others = {p["family"] for p in counterparts}
    same = bool(actors.intersection(others))
    disclosed_worker = worker and a.disclosure is not None
    quota = quota_snapshot(ctx, st, refresh=same or disclosed_worker)
    active = candidates + counterparts if planned else candidates
    if any(pool_exhausted(quota, person) for person in active):
        raise FlowError("dispatch pool exhausted; wait for recovery or use an eligible route")
    family = candidates[0]["family"]
    opposite = "openai" if family == "google" else "google"
    # A worker still needs a future review pair even if pre-review has already finished.
    eligibility = None
    if same or worker:
        role = "worker" if worker else ("redteam" if a.command == "record-redteam" else "reviewer")
        eligibility = role_projection(ctx, st, quota, family, opposite, required=same or disclosed_worker,
                                      redteam=role == "redteam")
        if eligibility:
            match_roles(dispatch_client(ctx, st), eligibility, candidates, counterparts, role)
    exhausted = eligibility is not None
    if disclosed_worker and not exhausted and quota.get(opposite, {}).get("state") != "available":
        raise FlowError("cannot establish fallback or recovery for the requested worker")
    if not same and not (worker and exhausted):
        return False
    paired = candidates if worker else candidates + counterparts
    live = quota.get(family, {})
    if (not fallback_eligible(st) or {p["family"] for p in paired} != {family}
            or live.get("state") != "available" or not exhausted
            or any(p["model"].split("/")[0] not in live.get("providers", []) for p in paired)):
        raise FlowError("HARD GATE #2: heterogeneous review required; choose an independent reviewer "
                        "from a distinct known model family or wait for fresh quota evidence")
    if not repeat:
        text = non_empty(a.disclosure, "--disclosure (prior notice to the user)")
        st.setdefault("degradations", []).append({
            "policy_version": evidence.POLICY_VERSION,
            "at": now_iso(), "command": a.command, "epoch": st["alignment_epoch"],
            "slice": getattr(a, "slice", None), "lens": getattr(a, "lens", None),
            "risk": st["risk"], "exhausted": opposite, "quota": quota, "disclosure": text,
            "candidates": candidates, "counterparts": counterparts,
            **({"eligibility": eligibility} if eligibility else {}),
        })
    return True


def confirm_actor(ctx, st, person, role, *, sl=None):
    if not person:
        raise FlowError("unverified historical approval; re-establish the registered roles")
    current = actor(ctx, st, person["agent_id"], role, person["model"], sl=sl)
    if current != person:
        raise FlowError("participant identity changed")
    return current


def authors_of(sl):
    people = sl.get("authors", [])
    if (not people or {x["family"] for x in people} != set(sl["author_families"])
            or {x["agent_id"] for x in people} != set(sl.get("author_ids", []))):
        raise FlowError("cannot establish all implementation authors; re-triage required")
    return people


def check_worker(ctx, st, sl):
    owners = authors_of(sl)
    current = confirm_actor(ctx, st, sl.get("worker_identity"), "Worker", sl=sl)
    if current not in owners or current["agent_id"] != sl["worker_agent_id"]:
        raise FlowError("worker assignment changed")
    for previous in owners:
        registration = st.get("agents", {}).get(previous["agent_id"])
        if previous != current and registration and registration.get("dispatch") == sl["dispatch_id"]:
            confirm_actor(ctx, st, previous, "Worker", sl=sl)
    return owners


def check_lenses(ctx, st, sl, a, *, merged=False, newcomer=None):
    owners = authors_of(sl) if merged else check_worker(ctx, st, sl)
    lenses = sl.get("review_identities", {})
    expected = set(sl["active_lenses"]) | set(sl["lens_passes"])
    if merged or sl["state"] == "REVIEW_PASSED":
        expected = set(sl.get("merged_lenses", ())) if merged else set(_allowed_lenses(st, sl))
        if any(sl["lens_passes"].get(key) != sl["approved_head_sha"] for key in expected):
            raise FlowError("missing signed review of the approved commit")
    if not expected or set(lenses) != expected or len({p["session"] for p in lenses.values()}) != len(expected):
        raise FlowError("require independent registered reviewers for all lenses")
    for reviewer in lenses.values():
        if merged:
            if st.get("participants", {}).get(reviewer["agent_id"]) != dict(reviewer, role="Reviewer"):
                raise FlowError("unverifiable merged approval")
        else:
            confirm_actor(ctx, st, reviewer, "Reviewer", sl=sl)
    if not merged:
        # Plan the entire set before consulting usage, including already passed
        # lenses. No lens may approve on an earlier snapshot than its peer.
        reviewers = list(lenses.values()) + ([newcomer] if newcomer else [])
        return authorize(ctx, st, a, reviewers, owners, repeat=newcomer is None)


def cmd_register_agent(ctx, st, a):
    if not st.get("task_token") or st["state"] in ("DISCARDED", "COMPLETED"):
        raise FlowError("registration requires an open task initialized by this coordinator")
    if a.agent_id in st.get("unregistered_ids", {}):
        raise FlowError("register before assigning the agent to a checkpoint")
    sl = get_slice(st, validate_id(a.slice)) if a.slice else None
    if a.role == "Worker" and st.get("level") == "L2":
        raise FlowError("L2 has no child Worker")
    if a.role == "Worker" and not sl:
        raise FlowError("Worker requires --slice")
    if sl and (sl["state"] in TERMINAL_SLICE_STATES or sl["state"] == "SUPERSEDED"
               or not sl.get("dispatch_id")):
        raise FlowError("registration requires an active slice dispatch")
    agent_client(ctx, st).register(a.agent_id, a.role, sl, a.server_id)
    return f"registered {a.role} {a.agent_id}"


def cmd_finish_agent(ctx, st, a):
    record = st.get("agents", {}).get(a.agent_id)
    if not record or record["role"] not in agent_archive.EARLY or not a.no_reuse:
        raise FlowError("early finish requires a registered Explorer or Red-Team and --no-reuse")
    evidence = non_empty(a.evidence, "--evidence")
    if record.get("evidence", evidence) != evidence:
        raise FlowError("evidence already recorded; use retry-cleanup")
    pending = st.get("pending_cleanup")
    if pending:
        # Older ledgers could enter cleanup without first retiring every scout.
        dispatches = {get_slice(st, sid)["dispatch_id"] for sid in pending["slices"]}
        if scout_finished(record) or not (task_release(st, pending) or record.get("dispatch") in dispatches):
            raise FlowError("cleanup pending; run retry-cleanup")
        record.update(evidence=evidence, no_reuse=True)
        return "evidence recorded; run retry-cleanup"
    record.update(evidence=evidence, no_reuse=True)
    return drain_agents(ctx, st, only=a.agent_id)


def scout_finished(record):
    return bool((record.get("evidence") or "").strip()) and record.get("no_reuse") is True


def task_release(st, pending):
    return pending.get("command") == "verify-integration" or (
        pending.get("command") == "decide-spike" and st["state"] == "DISCARDED")


def require_scout_evidence(st, dispatch=None):
    missing = [aid for aid, record in st.get("agents", {}).items()
               if record["role"] in agent_archive.EARLY and not scout_finished(record)
               and (dispatch is None or record.get("dispatch") == dispatch)]
    if missing:
        raise FlowError("run finish-agent --evidence <result> --no-reuse for: " + ", ".join(missing))


def preserved_head(st, branch):
    repo = st["repo_root"]
    managed = {sl["branch"] for sl in st["slices"].values() if not sl.get("cleaned_at")}
    ref = "refs/heads/" + branch
    if (branch in managed or branch not in list_branches(repo)
            or git_raw(repo, "symbolic-ref", "-q", ref).returncode != 1):
        raise FlowError("preserve the commit on an independent local branch outside the managed slices")
    return git_out(repo, "show-ref", "--verify", "--hash", ref)


def cmd_retry_cleanup(ctx, st, a):
    if a.legacy_backup:
        sid, branch = a.legacy_backup
        pending = st.get("pending_cleanup", {})
        sl = get_slice(st, sid)
        if (pending.get("command") not in ("discard-slice", "resolve-dispute", "decide-spike")
                or pending.get("slices") != [sid] or sl["state"] not in ("DISCARDED", "SPIKE_CLOSED")
                or sl.get("cleaned_at") or any(k in sl for k in ("cleanup_head", "cleanup_ignored", "removal_started"))):
            raise FlowError("--legacy-backup requires an unpinned pre-upgrade termination")
        # Never derive a missing authorization from the disposable ref itself.
        sl.update(cleanup_backup=branch, cleanup_head=preserved_head(st, branch))
        check_slice_cleanup(st, sl)
    return drain_agents(ctx, st, confirm=a.confirm_update, retry=True)


def guarded_cleanup(st, workspace_id):
    # A failed or skipped registration does not make a managed workspace safe to remove.
    # L2 can have no children. Its binding survives escalation, discard and retries.
    return bool(st.get("agents") or "primary_identity" in st or st.get("level") == "L2"
                or (workspace_id and st.get("task_token") and st.get("coordinator_id")))


def request_cleanup(ctx, st, sl):
    if guarded_cleanup(st, sl.get("workspace_id")):
        require_scout_evidence(st, sl["dispatch_id"])
        # Pin the authorization with the terminal decision, before any child can delay cleanup.
        if sl["state"] == "INTEGRATED":
            sl["cleanup_head"] = sl.get("approved_head_sha")
        else:
            sl["cleanup_head"] = git_out(st["repo_root"], "rev-parse", "--verify", "refs/heads/" + sl["branch"])
        check_slice_cleanup(st, sl, authorize=True)
        ctx.cleanup_slices.append(sl["id"])
    else:
        cleanup_slice(ctx, st, sl)


def drain_agents(ctx, st, only=None, confirm=None, *, retry=False):
    pending = st.get("pending_cleanup", {})
    slices = [get_slice(st, sid) for sid in pending.get("slices", [])]
    closing = {sl["dispatch_id"] for sl in slices}
    verified = pending.get("command") == "verify-integration"
    release_all = task_release(st, pending)
    if verified:
        _verify_integration_integrity(st, st.get("integration_target") or st["repo_root"], "before cleanup")
    if release_all:
        require_scout_evidence(st)
    for sl in slices:
        if not release_all:
            require_scout_evidence(st, sl["dispatch_id"])
        if not sl.get("cleaned_at"):
            try:
                if retry and verified:
                    recover_prior_archive(ctx, st, sl)
                check_slice_cleanup(st, sl)
            except (agent_archive.Hold, FlowError) as exc:
                pending["hold"] = str(exc)
                raise FlowError(f"cleanup pending for {sl['id']}: {exc}; retry-cleanup", save=True)
    pending.pop("hold", None)
    held = []
    archived = []
    for aid, record in st.get("agents", {}).items():
        early = record["role"] in agent_archive.EARLY and scout_finished(record)
        if only and aid != only:
            continue
        if not (release_all or record.get("dispatch") in closing or (early and not pending)):
            continue
        if record.get("archived_at") and not pending:
            continue
        if retry and pending:
            # A crash can leave later children completely unobserved.
            record.setdefault("release_update", record["registered_update"])
        try:
            agent_client(ctx, st).archive(aid, record, lambda: save_state(ctx.run_dir, st), confirm)
            record.pop("hold", None)
            archived.append(aid)
        except agent_archive.Hold as exc:
            if only and "release_update" not in record:
                # Never authorize a future retry based solely on a failed identity lookup.
                raise FlowError(f"{aid} retained: {exc}; retry finish-agent")
            record["hold"] = str(exc)
            held.append(f"{aid}: {exc}")
        save_state(ctx.run_dir, st)
    if held:
        raise FlowError("retained; retry-cleanup: " + ", ".join(held), save=True)
    for sl in slices:
        if not sl.get("cleaned_at"):
            try:
                cleanup_slice(ctx, st, sl)
            except (agent_archive.Hold, FlowError) as exc:
                pending["hold"] = str(exc)
                raise FlowError(f"cleanup pending for {sl['id']}: {exc}; retry-cleanup", save=True)
            save_state(ctx.run_dir, st)
    if verified:
        st["state"] = "COMPLETED"
    st.pop("pending_cleanup", None)
    return f"confirmed {len(archived)} child archives; task {st['state']}"


def check_cleanup_checkout(repo, wt, branch, head):
    if wt.is_symlink() or wt.resolve() != wt:
        raise FlowError("checkout path changed")
    if not branch or not head or not SHA_RE.fullmatch(head):
        raise FlowError("missing cleanup authorization")
    _verify_new_worktree(Path(repo), wt, branch, head)
    if git_out(wt, "symbolic-ref", "HEAD") != "refs/heads/" + branch:
        raise FlowError("checkout branch changed")
    if git_out(repo, "rev-parse", "--verify", "refs/heads/" + branch) != head:
        raise FlowError("cleanup branch head changed")
    # Lowercase tags mark assume-unchanged entries, S marks skip-worktree.
    # Accept only ordinary cached entries, without clearing any index flags.
    entries = git_bytes(wt, "ls-files", "-v", "-z")
    if any(not entry.startswith(b"H ") for entry in entries.split(b"\0") if entry):
        raise FlowError("cleanup refused: hidden or ambiguous index entries (inspect git ls-files -v)")
    if git_bytes(wt, "-c", "core.fsmonitor=false", "status", "--porcelain=v1",
                 "-z", "-uall", "--ignore-submodules=none"):
        raise FlowError("cleanup refused: staged, unstaged or untracked work in slice")


def ignored_fingerprints(wt):
    # Git can delete ignored outputs even without --force. Keep one digest per
    # entry so moving a changed file out of the checkout is sufficient to resume.
    paths = git_bytes(wt, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")
    result = set()
    for rel in paths.split(b"\0"):
        if not rel:
            continue
        try:
            info = (wt / os.fsdecode(rel)).lstat()
        except OSError:
            raise FlowError("cannot verify ignored entry during cleanup") from None
        metadata = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        result.add(sha256_bytes(rel + b"\0" + repr(metadata).encode("ascii")))
    return result


def recover_prior_archive(ctx, st, sl):
    """The unpublished ledger wrote its pin after child cleanup, before the archive call."""
    if (sl.get("backend") != "paseo" or "cleanup_head" not in sl or "cleanup_ignored" in sl
            or "removal_started" in sl or "cleanup_backup" in sl or "archived" in sl):
        return
    wt = Path(sl["worktree"])
    if wt.exists() or wt.is_symlink():
        return  # An old failed archive still needs all ordinary checkout checks.
    head = sl["cleanup_head"]
    receipts = st.get("verifications")
    verification = receipts[-1] if isinstance(receipts, list) and receipts else None
    if (st["state"] != "MERGED_PENDING_VERIFY" or sl["state"] != "INTEGRATED"
            or not isinstance(head, str) or not SHA_RE.fullmatch(head) or head != sl.get("approved_head_sha")
            or not isinstance(verification, dict) or type(verification.get("exit_code")) is not int
            or verification["exit_code"] != 0 or "integrity_failure" in verification
            or not st.get("agent_service") or not st.get("agents") or not st.get("task_token")):
        raise FlowError("unverified pre-upgrade archive")
    agent_client(ctx, st).confirm_workspace_absent(sl, wt)
    try:
        if wt.resolve() != wt:
            raise FlowError("checkout path changed")
        wt.lstat()
    except FileNotFoundError:
        pass
    except (OSError, RuntimeError):
        raise FlowError("cannot confirm checkout absence") from None
    else:
        raise FlowError("checkout reappeared")
    repo, branch = Path(st["repo_root"]), sl["branch"]
    ref = "refs/heads/" + branch
    worktrees = worktree_branches(repo, strict=True)
    if (wt in worktrees or any(name == branch for name, _ in worktrees.values())
            or git_raw(repo, "symbolic-ref", "-q", ref).returncode != 1
            or (branch in list_branches(repo) and git_out(repo, "show-ref", "--verify", "--hash", ref) != head)):
        raise FlowError("checkout or branch changed since prior archive")
    sl.update(removal_started=True, archived=True)


def check_slice_cleanup(st, sl, *, authorize=False, removing=False):
    wt = Path(sl["worktree"])
    if "cleanup_head" not in sl and "cleanup_ignored" not in sl and "removal_started" not in sl:
        if sl["state"] != "INTEGRATED" or st.get("pending_cleanup", {}).get("command") != "verify-integration":
            raise FlowError(f"missing cleanup authorization; preserve work and retry-cleanup --legacy-backup {sl['id']} <branch>")
        # A synthesized pin must never be mistaken for an original pre-archive checkpoint.
        sl.update(cleanup_head=sl.get("approved_head_sha"), cleanup_ignored=[])
    head = sl.get("cleanup_head")
    if sl.get("cleanup_backup") and preserved_head(st, sl["cleanup_backup"]) != head:
        raise FlowError("preserved branch changed during cleanup")
    if not head or (sl["state"] == "INTEGRATED" and head != sl.get("approved_head_sha")):
        raise FlowError("missing or mismatched cleanup authorization")
    if not removing and sl.get("removal_started") and not wt.exists() and not wt.is_symlink():
        return  # removal may have completed before the receipt was saved
    check_cleanup_checkout(st["repo_root"], wt, sl["branch"], head)
    current = ignored_fingerprints(wt)
    if authorize:
        sl["cleanup_ignored"] = sorted(current)
    elif not current.issubset(sl.get("cleanup_ignored", [])):  # no older baseline authorizes ignored files
        raise FlowError("ignored work changed or unverified; preserve new or changed files outside the checkout")


def guarded_remove(ctx, st, sl, wt):
    client = agent_client(ctx, st)
    workspace = sl.get("workspace_id")
    client.guard_workspace(workspace, wt)
    check_slice_cleanup(st, sl)
    recovering = sl.get("removal_started", False)
    if not recovering:
        sl["removal_started"] = True
        save_state(ctx.run_dir, st)
    if workspace and not sl.get("archived"):
        client.archive_workspace(workspace, wt, recovering=recovering,
                                 before_remove=lambda: check_slice_cleanup(st, sl, removing=True))
        sl["archived"] = True
        save_state(ctx.run_dir, st)


def cleanup_slice(ctx: Ctx, st: Dict[str, Any], sl: Dict[str, Any]) -> List[str]:
    repo = st["repo_root"]
    notes: List[str] = []
    wt = Path(sl["worktree"]) if sl.get("worktree") else None
    guarded = guarded_cleanup(st, sl.get("workspace_id"))
    if guarded:
        guarded_remove(ctx, st, sl, wt)
    elif sl.get("backend") == "paseo" and sl.get("workspace_id") and not sl.get("archived"):
        try:
            run_paseo(ctx, ["workspace", "archive", sl["workspace_id"]])
            sl["archived"] = True
        except FlowError as exc:
            notes.append(f"paseo workspace archive failed ({exc}); falling back to git worktree remove")
    if wt is not None and wt.exists():
        if sl.get("backend") == "paseo":
            if guarded:
                raise FlowError("Paseo checkout remains or was recreated")
            notes.append("worktree directory still present after paseo archive; forcing git worktree remove")
        if guarded:
            check_slice_cleanup(st, sl, removing=True)
            git_bytes(repo, "worktree", "remove", str(wt))
        else:
            git_raw(repo, "worktree", "remove", "--force", str(wt))
    if wt is not None and wt.exists():
        raise FlowError(f"cleanup failed: worktree directory {wt} still exists")
    git_raw(repo, "worktree", "prune")
    if sl.get("branch") and branch_exists(repo, sl["branch"]):
        if guarded:
            if any(name == sl["branch"] for name, _ in worktree_branches(Path(repo), strict=True).values()):
                raise FlowError("branch is checked out elsewhere")
            res = git_raw(repo, "update-ref", "-d", "refs/heads/" + sl["branch"], sl["cleanup_head"])
        else:
            res = git_raw(repo, "branch", "-D", sl["branch"])
        if res.returncode != 0 or branch_exists(repo, sl["branch"]):
            raise FlowError(f"cleanup failed: could not delete branch {sl['branch']}: {decode(res.stderr).strip()}")
    sl["cleaned_at"] = now_iso()
    sl["cleanup_notes"] = notes
    return notes


# --------------------------------------------------------------------------------------------
# Subcommands
# --------------------------------------------------------------------------------------------


def resolve_init_repo(run_dir: Path, repo: str) -> Path:
    repo_in = Path(repo).expanduser().resolve()
    repo_root = Path(git_out(repo_in, "rev-parse", "--show-toplevel")).resolve()
    run_dir = run_dir.resolve()
    if run_dir == repo_root or repo_root in run_dir.parents:
        raise FlowError("run directory must live outside the repository (it would perturb the main snapshot)")
    return repo_root


def cmd_init(ctx: Ctx, args: argparse.Namespace) -> Dict[str, Any]:
    state_path = ctx.run_dir / "state.json"
    _assert_not_symlink(state_path, "ledger file")
    if state_path.exists():
        raise FlowError(f"ledger already exists at {ctx.run_dir}; refusing to reset gates (resume with status)")
    repo_root = resolve_init_repo(ctx.run_dir, args.repo)
    worktree_branches(repo_root, strict=True)
    snap = compute_repo_snapshot(repo_root)
    st: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "level": "pending",
        "run_dir": str(ctx.run_dir),
        "task_token": str(uuid.uuid4()),
        "coordinator_id": os.environ.get("PASEO_AGENT_ID"),
        "review_policy": "2+2",
        "dispatch_policy": evidence.POLICY_VERSION if policy_enabled() else None,
        "rejected_heads": [],
        "created_at": now_iso(),
        "repo_root": str(repo_root),
        "paseo_home": ctx.paseo_home,
        "initial_base_sha": snap["head_sha"],
        "expected_main_head_sha": snap["head_sha"],
        "main_diff_hash": snap["diff_hash"],
        "main_initially_clean": snap["is_clean"],
        "state": "INIT",
        "gear": None,
        "aligned_slices": [],
        "alignment_epoch": 0,
        "slices": {},
        "slice_archive": [],
        "overrides": [],
        "events": [],
    }
    if st["coordinator_id"]:
        # Bind even before the first dispatch. Offline init can still triage locally.
        with contextlib.suppress(agent_archive.Hold):
            st["agent_service"] = agent_archive.local_service(ctx, st)
    return st


def guard_delivery(st, args):
    # Never let a later slice or a retry of cleanup complete a single-reviewed
    # delivery after escalation. Preserve the original ledger and checkouts.
    if st["state"] == "DELIVERY_BLOCKED":
        raise FlowError("delivery blocked; preserve evidence and rebuild the full task from initial_base_sha under L3")
    if args.command != "triage" or not args.re_triage or st["state"] == "COMPLETED":
        return
    leaving_primary = st.get("level") == "L2" and args.gear != 1
    if args.risk != "ordinary" or args.level == "L3" or leaving_primary:
        block_single_review(st, args.risk_reason or "risk escalation", args.risk)


def block_single_review(st, reason, risk="unknown"):
    if any(s["state"] == "INTEGRATED" and set(s.get("merged_lenses", ())) != {"A", "B"}
           for s in st["slices"].values()):
        st["escalation"] = dict(at=now_iso(), from_state=st["state"], prior_risk=st.get("risk"), reason=reason)
        st.update(state="DELIVERY_BLOCKED", level="L3", risk=dict(level=risk, reason=reason))
        raise FlowError("single-review integration blocked; rebuild full L3 diff from initial_base_sha", save=True)


def route_task(st, a, slices):
    prior = st.get("level")
    if a.level == "L2":
        if (prior != "pending" or st["state"] != "INIT" or a.re_triage or st.get("slices")
                or st.get("overrides") or st.get("review_policy") != "2+2" or not st.get("task_token")
                or not st.get("agent_service") or a.gear != 1 or a.risk != "ordinary"):
            raise FlowError("L2 requires a fresh coordinator ledger and explicit ordinary Gear 1")
        bind_verification(st, a)
        freeze_budget(st, slices)
        st["level"] = "L2"
        return
    if a.verify_cmd is not None or a.verify_entry:
        raise FlowError("bind verification at triage only for L2")
    protected = (prior in ("L2", "L3") or a.level == "L3" or a.risk != "ordinary"
                 or (st.get("risk") or {}).get("level") == "high")
    if a.gear == 1 and (protected or st.get("gear") in (2, 3)):
        raise FlowError("protected work requires Gear 2 production or Gear 3 exploration")
    if protected:
        st["level"] = "L3"
    elif prior == "pending":
        st["level"] = "compat"


def cmd_triage(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    if st["state"] == "COMPLETED":
        raise FlowError("task already COMPLETED; start a new task id")
    if st["state"] != "INIT" and not a.re_triage:
        raise FlowError(f"triage already recorded (state {st['state']}); pass --re-triage to re-route")
    symptom = non_empty(a.symptom, "--symptom")
    root = non_empty(a.root, "--root")
    justified = (a.same_site_justified or "").strip()
    if symptom == root and not justified:
        raise FlowError("symptom site equals root site (plaster-patch risk); provide --same-site-justified <reason>")
    if a.gear == 1:
        slices = [validate_id(s) for s in parse_csv(a.slices or "main-fix")]
        if not slices:
            raise FlowError("--slices must list at least one slice id")
        _reject_closed_slice_ids(st, slices)
    else:
        slices = []
    route_task(st, a, slices)
    if st.get("level") == "L2":
        check_primary_owner(ctx, st)
    if st["state"] != "INIT":
        invalidate_credentials(st, "re-triage")
    else:
        bump_epoch(st)
    reason = (a.risk_reason or "").strip()
    if a.risk != "unknown":
        non_empty(reason, "--risk-reason")
    st["risk"] = {"level": a.risk, "reason": reason}
    st["gear"] = a.gear
    st["triage"] = {
        "symptom": symptom, "root": root, "gear": a.gear, "lenses": parse_csv(a.lenses),
        "summary": (a.summary or "").strip(), "same_site_justified": justified, "at": now_iso(),
        "re_triage": bool(a.re_triage),
    }
    if a.gear == 1:
        st["aligned_slices"] = slices
        st["state"] = "EXECUTION_READY"
    else:
        st["aligned_slices"] = []
        st["state"] = "TRIAGED"
    return f"triaged as Gear {a.gear}; task state {st['state']}"


def cmd_record_explore(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    require_gear_state(st, {2: ("TRIAGED",), 3: ("TRIAGED",)}, "record-explore")
    models = parse_csv(a.author_models)
    ids = parse_csv(a.author_agent_ids) if a.author_agent_ids is not None else [st.get("coordinator_id")]
    if not models or len(ids) != len(models):
        raise FlowError("--author-models and --author-agent-ids must identify each design author")
    authors = [actor(ctx, st, aid, "Explorer", model) for aid, model in zip(ids, models)]
    if len({x["session"] for x in authors}) != len(authors):
        raise FlowError("duplicate design session")
    families = sorted({x["family"] for x in authors})
    st["explore"] = {"models": models, "families": families, "authors": authors,
                     "summary": non_empty(a.summary, "--summary"), "at": now_iso()}
    st["state"] = "EXPLORED" if st["gear"] == 2 else "RECON_DONE"
    return f"explore recorded (families: {', '.join(families)}); task state {st['state']}"


def cmd_record_redteam(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    require_gear_state(st, {2: ("EXPLORED", "FALSIFIED"), 3: ("RECON_DONE", "PREMORTEM_DONE")}, "record-redteam")
    authors = st.get("explore", {}).get("authors")
    if not authors:
        raise FlowError("require record-explore with verified authors; re-triage historical discovery")
    model = non_empty(a.model, "--model")
    challenger = actor(ctx, st, a.agent_id, "Red-Team", model)
    fallback = authorize(ctx, st, a, [challenger], authors)
    rt = st.setdefault("redteam", {"entries": []})
    rt["entries"].append({"model": model, "family": challenger["family"], "identity": challenger,
                          "summary": non_empty(a.summary, "--summary"), "fallback": fallback, "at": now_iso()})
    st["state"] = "FALSIFIED" if st["gear"] == 2 else "PREMORTEM_DONE"
    return f"red-team coverage complete; task state {st['state']}"


def freeze_budget(st, slices):
    if st.get("review_policy"):
        st.setdefault("review_budget", 4 * len(set(slices)))


def bind_verification(st, a):
    cmd = non_empty(a.verify_cmd, "--verify-cmd")
    base, repo = st["initial_base_sha"], st["repo_root"]
    entries = {}
    # Also catch direct script arguments. Indirect dependencies must be declared.
    try:
        words = shlex.split(cmd)
    except ValueError as exc:
        raise FlowError(f"invalid --verify-cmd: {exc}")
    paths = set(a.verify_entry)
    paths.update(w for w in words if (w.startswith("./") or w.endswith((".sh", ".py", ".js")))
                 and not Path(w).is_absolute() and ".." not in Path(w).parts and (Path(repo) / w).is_file())
    for raw in sorted(paths):
        p = Path(non_empty(raw, "--verify-entry"))
        if p.is_absolute() or ".." in p.parts or not p.parts:
            raise FlowError("verification entry must be a repository-relative file")
        path = p.as_posix()
        meta = git_bytes(repo, "ls-tree", "-z", base, "--", ":(literal)" + path)
        if not meta.startswith((b"100644 ", b"100755 ")):
            raise FlowError(f"verification entry {path!r} must be a regular file at initial BASE_SHA")
        entries[path] = sha256_bytes(git_bytes(repo, "cat-file", "blob", f"{base}:{path}"))
    plan = {"cmd": cmd, "entries": entries, "base": base}
    if st.setdefault("verification_plan", plan) != plan:
        raise FlowError("verification plan already fixed; justify corrections at verify-integration")


def require_discovery_receipt(st):
    """Archived scouts need historical proof. A pre-policy family flag is not a receipt."""
    if st.get("gear") not in (2, 3):
        return
    entries = st.get("redteam", {}).get("entries", [])
    if not entries and st.get("overrides") and st.get("level") != "L3":
        return  # Explicit routing skip. authorize() forbids fallback for the entire run.
    authors = st.get("explore", {}).get("authors", [])
    people = st.get("participants", {})
    challenge = entries[-1].get("identity") if entries else None
    if (not authors or not challenge or any(item.get("single_family_host") for item in entries)
            or people.get(challenge["agent_id"]) != dict(challenge, role="Red-Team")
            or any(people.get(person["agent_id"]) != participant_entry(st, person, "Explorer") for person in authors)
            or challenge["session"] in {person["session"] for person in authors}):
        raise FlowError("unverified historical discovery; re-triage and register independent sessions")


def cmd_align(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    _reject_closed_slice_ids(st, parse_csv(a.slices))
    if a.user_override is not None and st.get("level") in ("L2", "L3"):
        raise FlowError("managed risk levels prohibit --user-override")
    if a.verify_cmd is not None or a.verify_entry or a.slices is None:
        rerouted = st["gear"] == 1 and st.get("review_budget") and a.slices is None
        if not st.get("review_policy") or (st["gear"] != 2 and not rerouted):
            raise FlowError("verification binding requires a new Gear 2 task")
        bind_verification(st, a)
        if a.slices is None:
            require_gear_state(st, {1: ("EXECUTION_READY",), 2: ("ALIGNED", "EXECUTION_READY")}, "align --verify-cmd")
            return "verification plan bound; alignment unchanged"
    override = None
    if a.user_override is not None:
        override = non_empty(a.user_override, "--user-override")
    normal = {2: ("FALSIFIED", "ALIGNED"), 3: ("PREMORTEM_DONE",)}
    if st["state"] in normal.get(st["gear"], ()):
        require_discovery_receipt(st)
    relaxed = {2: ("TRIAGED", "EXPLORED", "FALSIFIED"), 3: ("TRIAGED", "RECON_DONE", "PREMORTEM_DONE")}
    try:
        require_gear_state(st, normal, "align")
    except FlowError:
        if not override:
            raise
        require_gear_state(st, relaxed, "align (with --user-override)")
        st["overrides"].append({"cmd": "align", "from_state": st["state"], "reason": override, "at": now_iso()})
    slices = [validate_id(s) for s in parse_csv(a.slices)]
    if not slices:
        raise FlowError("--slices must list at least one slice id")
    if st["gear"] == 3:
        st["spike"] = {
            "hypothesis": non_empty(a.spike_hypothesis, "--spike-hypothesis"),
            "samples": non_empty(a.spike_samples, "--spike-samples"),
            "go_criteria": non_empty(a.go_criteria, "--go-criteria"),
        }
        st["state"] = "EXECUTION_READY"
    else:
        freeze_budget(st, slices)
        if st.get("review_policy") and (a.summary or "").strip():
            st.setdefault("initial_card", a.summary.strip())
        st["state"] = "ALIGNED"
    st["aligned_slices"] = slices
    st["alignment"] = {"summary": (a.summary or "").strip(), "auto_authorized": bool(a.auto_authorized), "at": now_iso()}
    clear_prereview(st)
    bump_epoch(st)
    warning = "; verification UNBOUND: align --verify-cmd <cmd>" if (
        st.get("review_budget") and not st.get("verification_plan")) else ""
    return f"aligned slices {', '.join(slices)}; task state {st['state']}{warning}"


def cmd_record_prereview(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    require_gear_state(st, {2: ("ALIGNED",)}, "record-prereview")
    require_discovery_receipt(st)
    m1 = non_empty(a.reviewer_a_model, "--reviewer-a-model")
    m2 = non_empty(a.reviewer_b_model, "--reviewer-b-model")
    planned = parse_csv(a.planned_worker_models)
    if not planned:
        raise FlowError("--planned-worker-models must list at least one model")
    if a.blockers < 0:
        raise FlowError("--blockers must be >= 0")
    if a.blockers != 0:
        raise FlowError(f"pre-review reports {a.blockers} open blocker(s); resolve them and re-run record-prereview")
    workers = [{"model": m, "family": dispatch_family(m)} for m in planned]
    reviewers = [actor(ctx, st, a.reviewer_a_agent_id, "Reviewer", m1),
                 actor(ctx, st, a.reviewer_b_agent_id, "Reviewer", m2)]
    if reviewers[0]["session"] == reviewers[1]["session"]:
        raise FlowError("independent pre-review sessions required for A and B")
    fallback = authorize(ctx, st, a, reviewers, workers, planned=True)
    st["prereview"] = {
        "reviewer_a": m1, "reviewer_b": m2, "planned_workers": planned, "blockers": 0,
        "identities": reviewers, "fallback": fallback, "at": now_iso(),
    }
    st["prereview_reviewer_families"] = sorted({r["family"] for r in reviewers})
    st["state"] = "EXECUTION_READY"
    return "pre-review passed; task state EXECUTION_READY"


def _apply_dirty_patch(repo: Path, wt: Path) -> bool:
    wt_resolved = wt.resolve()
    diff = git_bytes(repo, "diff", "--binary", "--no-ext-diff", "--no-color", "HEAD")
    if diff:
        res = git_raw(wt, "apply", "--binary", "--whitespace=nowarn", "-", input_bytes=diff)
        if res.returncode != 0:
            raise FlowError(f"failed to apply main-repo tracked changes into worktree: {decode(res.stderr).strip()}")
    others = git_bytes(repo, "ls-files", "--others", "--exclude-standard", "-z")
    for rel in sorted(p for p in others.split(b"\0") if p):
        rel_str = os.fsdecode(rel)
        rel_path = Path(rel_str)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise FlowError(f"untracked path {rel_str!r} escapes worktree {wt_resolved}")
        cur = wt
        for part in rel_path.parts[:-1]:
            cur = cur / part
            _assert_not_symlink(cur, "worktree directory")
            if cur.exists() and not cur.is_dir():
                raise FlowError(f"untracked destination parent {cur} is not a directory")
            cur.mkdir(exist_ok=True)
            cur_resolved = cur.resolve()
            if wt_resolved != cur_resolved and wt_resolved not in cur_resolved.parents:
                raise FlowError(f"untracked destination directory {cur} escapes worktree {wt_resolved}")
        src = repo / rel_path
        dst = wt / rel_path
        dst_parent_resolved = dst.parent.resolve()
        if wt_resolved != dst_parent_resolved and wt_resolved not in dst_parent_resolved.parents:
            raise FlowError(f"untracked destination {dst} escapes worktree {wt_resolved}")
        _assert_not_symlink(dst, "worktree destination")
        if src.is_symlink():
            target = os.readlink(str(src))
            try:
                os.symlink(target, str(dst))
            except OSError as exc:
                raise FlowError(f"failed to replicate untracked symlink {rel_str!r}: {exc}") from exc
        elif src.is_file():
            shutil.copy2(str(src), str(dst))
    git_bytes(wt, "add", "-A")
    if git_bytes(wt, "status", "--porcelain=v1", "-z", "-uall") == b"":
        return False
    res = git_raw(wt, *identity_args(wt), "commit", "--no-verify", "-q", "-m",
                  "chore(flow): replicate uncommitted working-tree state")
    if res.returncode != 0:
        raise FlowError(f"failed to commit dirty patch: {decode(res.stderr).strip() or decode(res.stdout).strip()}")
    return True


def _apply_slice_dirty_state(
    repo: Path, wt: Path, base: str, is_clean: bool, notes: List[str]
) -> Tuple[str, Optional[str], bool]:
    if is_clean:
        notes.append("--apply-dirty-patch ignored: main repository is clean")
        return base, None, False
    if not _apply_dirty_patch(repo, wt):
        return base, None, False
    slice_base = git_out(wt, "rev-parse", "HEAD")
    return slice_base, diff_sha(wt, base, slice_base), True


def _verify_new_worktree(repo: Path, wt: Path, branch: str, base: str) -> None:
    if not wt.is_dir():
        raise FlowError(f"worktree directory {wt} does not exist after creation")
    top = Path(git_out(wt, "rev-parse", "--show-toplevel")).resolve()
    if top != wt.resolve():
        raise FlowError(f"{wt} is not the top-level of a git worktree (found {top})")
    if git_common_dir(wt) != git_common_dir(repo):
        raise FlowError(f"{wt} is not a worktree of {repo}")
    actual = git_out(wt, "rev-parse", "--abbrev-ref", "HEAD")
    if actual != branch:
        raise FlowError(f"worktree is on branch {actual!r} instead of requested {branch!r} (silent rename trap)")
    head = git_out(wt, "rev-parse", "HEAD")
    if head != base:
        raise FlowError(f"worktree HEAD {head} does not match requested base {base} (base ignored)")


def worktree_branches(repo: Path, strict: bool = False) -> Dict[Path, Tuple[Optional[str], Optional[str]]]:
    """Map every registered worktree path to ``(branch_name, head_oid)`` (branch None if detached).

    Parses ``git worktree list --porcelain -z`` so paths containing newlines are handled; with
    ``strict=True`` a failing listing aborts instead of silently yielding an empty (unprotected) map.
    """
    res = git_raw(repo, "worktree", "list", "--porcelain", "-z", c_locale=True)
    mapping: Dict[Path, Tuple[Optional[str], Optional[str]]] = {}
    if res.returncode != 0 or not res.stdout.endswith(b"\0"):
        if strict:
            detail = decode(res.stderr).strip()
            if not res.returncode or "unknown switch `z'" in detail or "unknown option `z'" in detail:
                detail = (
                    "NUL-delimited worktree listing required. Upgrade Git or switch PATH and retry "
                    "the same command. Do not bypass the Gatekeeper. " + detail
                )
            raise FlowError(f"git worktree list --porcelain -z failed in {repo}: {detail}")
        return mapping
    current: Optional[Path] = None
    branch: Optional[str] = None
    head: Optional[str] = None
    for field in res.stdout.split(b"\0") + [b""]:
        if field.startswith(b"worktree "):
            current, branch, head = Path(os.fsdecode(field[len(b"worktree "):])).resolve(), None, None
        elif current is not None and field.startswith(b"HEAD "):
            head = decode(field[len(b"HEAD "):]).strip()
        elif current is not None and field.startswith(b"branch refs/heads/"):
            branch = os.fsdecode(field[len(b"branch refs/heads/"):])
        elif not field and current is not None:
            mapping[current] = (branch, head)
            current, branch, head = None, None, None
    return mapping


def _rollback_isolation(
    ctx: Ctx,
    repo: Path,
    ws_id: Optional[str],
    wt: Optional[Path],
    before_branches: "set[str]",
    before_worktrees: "set[Path]",
    main_branch: Optional[str],
    *, st: Dict[str, Any],
) -> Optional[str]:
    """Undo ONLY what this isolate call provably created; return a note about anything left untouched.

    Nothing is archived, removed, or deleted unless ``owned_wt`` -- a resolved path absent from the
    pre-call worktree set -- is known. The branch bound to ``owned_wt`` is deleted with a CAS
    ``update-ref -d <ref> <oid>`` so a concurrently advanced ref survives.
    """
    owned_wt: Optional[Path] = None
    if wt is not None and wt.resolve() not in before_worktrees:
        owned_wt = wt.resolve()
    if owned_wt is None:
        return f"unverified workspace_id={ws_id} left untouched" if ws_id else None
    owned_branch, owned_oid = worktree_branches(repo).get(owned_wt, (None, None))
    if not (owned_branch and owned_oid and SHA_RE.match(owned_oid)
            and owned_branch not in before_branches and owned_branch != main_branch):
        owned_branch = None
    guarded = guarded_cleanup(st, ws_id)
    if guarded:
        def check_rollback():
            check_cleanup_checkout(repo, owned_wt, owned_branch, st["expected_main_head_sha"])
            if ignored_fingerprints(owned_wt):
                raise FlowError("failed creation cannot authorize removal of ignored work")

        try:
            client = agent_client(ctx, st)
            client.guard_workspace(ws_id, owned_wt)
            check_rollback()
            if ws_id:
                client.archive_workspace(ws_id, owned_wt, before_remove=check_rollback)
            else:
                git_bytes(repo, "worktree", "remove", str(owned_wt))
        except (agent_archive.Hold, FlowError) as exc:
            return f"rollback retained {owned_wt}: {exc}"
    elif ws_id:
        with contextlib.suppress(FlowError):
            run_paseo(ctx, ["workspace", "archive", ws_id])
    if not guarded and owned_wt.exists():
        git_raw(repo, "worktree", "remove", "--force", str(owned_wt))
    git_raw(repo, "worktree", "prune")
    try:
        after: Optional[Dict[Path, Tuple[Optional[str], Optional[str]]]] = worktree_branches(repo, strict=True)
    except FlowError:
        after = None
    if (
        after is None
        or owned_wt.exists()
        or owned_wt in after
        or (owned_branch is not None and owned_branch in [b for b, _ in after.values()])
    ):
        # Never delete a branch that may still be checked out (e.g. locked worktree, failed listing).
        return f"rollback cleanup incomplete: worktree {owned_wt} or branch {owned_branch!r} still active"
    if owned_branch:
        git_raw(repo, "update-ref", "-d", f"refs/heads/{owned_branch}", str(owned_oid))
    return None


def _check_isolation_route(st: Dict[str, Any], sid: str, kind: str, override: Optional[str]) -> None:
    gear, tstate = st.get("gear"), st["state"]
    if kind == "probe":
        if not (gear == 2 and tstate in ("EXPLORED", "FALSIFIED")):
            raise FlowError("probe slices are only allowed in Gear 2 EXPLORED or FALSIFIED")
    elif kind == "spike":
        if not (gear == 3 and tstate == "EXECUTION_READY"):
            raise FlowError("spike slices are only allowed in Gear 3 EXECUTION_READY")
        if sid not in st["aligned_slices"]:
            raise FlowError(f"slice {sid!r} is not in aligned_slices {st['aligned_slices']}")
    else:
        if gear not in (1, 2):
            raise FlowError("production slices are only allowed in Gear 1 or Gear 2")
        if tstate == "EXECUTION_READY" and sid in st["aligned_slices"]:
            pass
        elif override and (tstate == "EXECUTION_READY" or (gear == 2 and tstate in ("TRIAGED", "EXPLORED", "FALSIFIED", "ALIGNED"))):
            st["overrides"].append({"cmd": "isolate", "slice": sid, "from_state": tstate, "reason": override, "at": now_iso()})
        elif tstate != "EXECUTION_READY":
            raise FlowError(f"production slices require task state EXECUTION_READY (current {tstate})")
        else:
            raise FlowError(f"slice {sid!r} is not in aligned_slices {st['aligned_slices']}")


def cmd_isolate(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sid = validate_id(a.slice)
    kind, gear = a.kind, st.get("gear")
    override = None
    if a.user_override is not None:
        override = non_empty(a.user_override, "--user-override")
    if override and st.get("level") in ("L2", "L3"):
        raise FlowError("managed risk levels prohibit --user-override")
    _check_isolation_route(st, sid, kind, override)
    if kind != "probe":
        require_discovery_receipt(st)

    prev = st["slices"].get(sid)
    if kind == "production" and gear == 2:
        freeze_budget(st, st["aligned_slices"] or [sid])
    inherited = (0, 0)
    if prev:
        if prev["state"] != "DISCARDED":
            raise FlowError(f"slice {sid!r} already exists in state {prev['state']}; discard-slice it first")
        if prev.get("epoch") == st.get("alignment_epoch"):
            if prev.get("capped"):
                raise FlowError(
                    f"slice {sid!r} hit its round cap/escalation in this alignment epoch; "
                    "re-triage or re-align before re-isolating (round caps cannot be reset by discard)"
                )
            inherited = (int(prev.get("review_rounds", 0)), int(prev.get("verify_fail_rounds", 0)))

    branch = non_empty(a.branch, "--branch")
    if not git_ok(st["repo_root"], "check-ref-format", "--branch", branch):
        raise FlowError(f"invalid branch name {branch!r}")
    snap = verify_main(st)
    repo = Path(st["repo_root"])
    if branch_exists(repo, branch):
        raise FlowError(
            f"branch refs/heads/{branch} already exists; refusing (Paseo would silently rename the branch "
            "or ignore --base). Choose a fresh branch name"
        )
    base = st["expected_main_head_sha"]
    if not SHA_RE.match(base):
        raise FlowError(f"expected_main_head_sha {base!r} is not a 40-hex SHA")

    before = set(list_branches(repo))
    before_worktrees = set(worktree_branches(repo, strict=True))
    head_ref = git_raw(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    main_branch = decode(head_ref.stdout).strip() if head_ref.returncode == 0 else None
    used = a.backend
    notes: List[str] = []
    created_ws_id: Optional[str] = None
    created_wt: Optional[Path] = None
    proj_id: Optional[str] = None
    try:
        if a.backend in ("paseo", "auto"):
            try:
                if st.get("agents"):
                    agent_client(ctx, st)  # validate the bound home before creating a workspace
                proj_id, created_ws_id, created_wt = paseo_create_worktree(ctx, repo, branch, base, a.background)
                used = "paseo"
                if created_wt.resolve() in before_worktrees:
                    foreign = created_wt
                    created_wt, created_ws_id = None, None  # not ours: never archive/remove/delete-branch
                    raise FlowError(
                        f"paseo returned pre-existing worktree {foreign} instead of a new one; refusing to adopt it"
                    )
            except PaseoUnavailable as exc:
                if a.backend == "paseo":
                    raise FlowError(f"--backend paseo failed hard: {exc}")
                notes.append(f"auto backend fell back to git worktree: {exc}")
                used = "git"
        if used == "git":
            candidate_wt = Path(a.worktree_dir).expanduser() if a.worktree_dir else ctx.run_dir / "worktrees" / sid
            candidate_wt = candidate_wt.resolve()
            if candidate_wt.exists() and (not candidate_wt.is_dir() or any(candidate_wt.iterdir())):
                raise FlowError(f"worktree directory {candidate_wt} already exists and is not empty")
            candidate_wt.parent.mkdir(parents=True, exist_ok=True)
            res = git_raw(repo, "worktree", "add", "-b", branch, str(candidate_wt), base)
            if res.returncode != 0:
                raise FlowError(f"git worktree add failed: {decode(res.stderr).strip()}")
            created_wt = candidate_wt
        assert created_wt is not None
        wt = created_wt.resolve()
        _verify_new_worktree(repo, wt, branch, base)
        slice_base, dirty_sha, has_dirty = (
            _apply_slice_dirty_state(repo, wt, base, snap["is_clean"], notes)
            if a.apply_dirty_patch else (base, None, False)
        )
    except FlowError as exc:
        created_ws_id = created_ws_id or getattr(exc, "workspace_id", None)
        created_wt = created_wt or getattr(exc, "worktree", None)
        note = _rollback_isolation(ctx, repo, created_ws_id, created_wt, before, before_worktrees, main_branch, st=st)
        if note:
            raise FlowError(f"{exc}; {note}", code=exc.code, save=exc.save) from exc
        raise
    ws_id = created_ws_id

    if prev:
        st["slice_archive"].append(prev)
    sl: Dict[str, Any] = {
        "dispatch_id": str(uuid.uuid4()), "id": sid, "kind": kind, "branch": branch, "backend": used, "worktree": str(wt),
        "workspace_id": ws_id, "project_id": proj_id, "base_sha": base, "slice_base": slice_base,
        "has_dirty_patch": has_dirty, "dirty_patch_sha": dirty_sha, "epoch": st.get("alignment_epoch"),
        "state": "ISOLATED", "worker_model": None, "worker_family": None, "worker_agent_id": None,
        "author_families": [], "review_rounds": inherited[0], "verify_fail_rounds": inherited[1],
        "wt_head_sha": None, "last_rejected_wt_head_sha": None, "approved_head_sha": None,
        "open_blockers": 0, "active_lenses": {}, "lens_passes": {}, "reviews": [], "verify_failures": [],
        "capped": False, "created_at": now_iso(), "notes": notes, "history": [],
    }
    if kind == "production" and gear == 2 and st.get("review_policy"):
        sl.update(cap_reason=None, extended=False)
        if prev and "extended" in prev and prev.get("epoch") == sl["epoch"]:
            sl.update(extended=prev["extended"], author_families=prev["author_families"][:],
                      author_ids=prev.get("author_ids", [])[:], authors=prev.get("authors", [])[:])
    set_slice_state(sl, "ISOLATED", f"backend={used}")
    st["slices"][sid] = sl
    if kind == "production" and sid not in st["aligned_slices"]:
        st["aligned_slices"].append(sid)
    if kind == "production" and override and st["state"] != "EXECUTION_READY":
        notes.append(f"user override skipped checkpoints from {st['state']}")
        st["state"] = "EXECUTION_READY"
    extra = f" ({'; '.join(notes)})" if notes else ""
    return f"slice {sid} isolated via {used} at {wt} on {branch} (base {slice_base[:12]}){extra}"


def cmd_assign_worker(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["state"] not in WORK_STATES:
        raise FlowError(
            f"assign-worker is only legal in {'/'.join(WORK_STATES)} (slice is {sl['state']}); "
            "round caps and escalations cannot be reset by re-assigning"
        )
    model = non_empty(a.model, "--model")
    provider = (a.provider or "").strip()
    if provider and "/" in model and model.split("/", 1)[0] != provider:
        raise FlowError("provider conflicts with worker model")
    full = f"{provider}/{model}" if provider and "/" not in model else model
    if sl["kind"] != "probe":
        require_discovery_receipt(st)
    if sl.get("worker_identity"):
        check_worker(ctx, st, sl)
    elif sl["author_families"]:
        authors_of(sl)  # Reassignment cannot cover up unidentified historical authors.
    owner = actor(ctx, st, a.agent_id, "Worker", full, sl=sl)
    fam = owner["family"]
    reviewers = []
    if st.get("gear") == 2 and sl["kind"] == "production" and (
            st.get("level") == "L3" or st.get("prereview") or not st.get("overrides")):
        reviewers = st.get("prereview", {}).get("identities", [])
        if len(reviewers) != 2:
            raise FlowError("verified dual pre-review required; re-triage unverified legacy approvals")
        for reviewer in reviewers:
            confirm_actor(ctx, st, reviewer, "Reviewer")
    authorize(ctx, st, a, [owner], reviewers, worker=True)
    sl["worker_model"] = full
    sl["worker_family"] = fam
    sl["worker_agent_id"] = owner["agent_id"]
    sl["worker_identity"] = owner
    if owner["agent_id"] not in sl.setdefault("author_ids", []):
        sl["author_ids"].append(owner["agent_id"])
        sl.setdefault("authors", []).append(owner)
    if fam not in sl["author_families"]:
        sl["author_families"].append(fam)
    if sl["state"] == "ISOLATED":
        set_slice_state(sl, "IMPLEMENTING", f"worker {full}")
    return f"worker {full} (family {fam}) assigned to {sl['id']}; slice state {sl['state']}"


def _hash_regular_file(path: Path) -> str:
    st_mode = path.stat().st_mode
    exec_bit = 1 if (st_mode & 0o111) else 0
    fh = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 18), b""):
            fh.update(chunk)
    return f"{exec_bit}:{fh.hexdigest()}"


def _assert_contained_no_symlinks(wt_root: Path, candidate: Path, label: str) -> Path:
    if candidate.is_symlink():
        raise FlowError(f"HARD GATE #6: refusing symlinked frozen path {label!r}")
    resolved = candidate.resolve()
    try:
        rel_parts = resolved.relative_to(wt_root).parts
    except ValueError as exc:
        raise FlowError(f"HARD GATE #6: frozen path {label!r} escapes worktree {wt_root}") from exc
    cur = wt_root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise FlowError(f"HARD GATE #6: refusing symlink inside frozen path {label!r}")
    return resolved


def compute_harness_manifest(wt: Path, rel_paths: List[str]) -> Tuple[str, Dict[str, str]]:
    wt_root = wt.resolve()
    if not rel_paths:
        raise FlowError("--paths must name at least one harness file or directory")
    entries: Dict[str, str] = {}
    for raw in sorted(set(rel_paths)):
        p = Path(raw)
        if p.is_absolute() or ".." in p.parts:
            raise FlowError(f"HARD GATE #6: frozen path must be relative to worktree: {raw!r}")
        target = _assert_contained_no_symlinks(wt_root, wt_root / p, raw)
        if not target.exists():
            raise FlowError(f"HARD GATE #6: frozen path missing in worktree: {raw!r}")
        if target.is_file():
            entries[target.relative_to(wt_root).as_posix()] = _hash_regular_file(target)
        elif target.is_dir():
            for child in sorted(target.rglob("*")):
                if ".git" in child.parts or "__pycache__" in child.parts:
                    continue
                if child.is_symlink():
                    raise FlowError(f"HARD GATE #6: refusing symlink inside frozen directory: {raw!r}")
                if child.is_file():
                    entries[child.relative_to(wt_root).as_posix()] = _hash_regular_file(child)
    if not entries:
        raise FlowError("HARD GATE #6: frozen paths resolved to 0 files")
    canonical = "\n".join(f"{k}={v}" for k, v in sorted(entries.items()))
    return sha256_bytes(canonical.encode("utf-8")), entries


def verify_harness_untampered(sl: Dict[str, Any], wt: Path) -> None:
    lock = sl.get("harness_lock")
    if not lock:
        return
    paths = list(lock.get("paths") or [])
    digest, _ = compute_harness_manifest(wt, paths)
    if digest != lock.get("manifest_sha256"):
        raise FlowError(
            "HARD GATE #6: frozen harness tampered in worktree "
            f"(expected {str(lock.get('manifest_sha256'))[:12]}, got {digest[:12]})"
        )
    committed_diff = git_bytes(wt, "diff", "--binary", f"{sl['slice_base']}..HEAD", "--", *paths)
    if committed_diff != b"":
        raise FlowError("HARD GATE #6: commits between slice_base and HEAD modified locked harness paths")


def verify_locked_harness_for_gate(sl: Dict[str, Any], wt: Path, head_sha: str) -> None:
    lock = sl.get("harness_lock")
    if not lock:
        return
    verify_harness_untampered(sl, wt)
    cycles = list(sl.get("cycles") or [])
    if not any(c.get("verdict") == "BASELINE" for c in cycles):
        raise FlowError("HARD GATE #6: autoresearch slice requires at least one recorded BASELINE cycle receipt")
    matching = [
        c for c in cycles
        if c.get("overall_status") == "pass"
        and c.get("git_dirty") is False
        and isinstance(c.get("git_commit"), str)
        and len(c["git_commit"]) >= 7
        and head_sha.startswith(c["git_commit"])
    ]
    if not matching:
        raise FlowError(
            f"HARD GATE #6: no clean passing cycle receipt (git_dirty=false) matches HEAD {head_sha[:12]}"
        )
    if lock.get("require_full_verify") and not any(
        c.get("tier") == "full" or c.get("full_claim_eligible") is True for c in matching
    ):
        raise FlowError("HARD GATE #6: --require-full-verify requires a passing clean 'full' tier receipt on HEAD")
    if lock.get("require_formal_spec") and not any(c.get("formal_spec_gate") == "pass" for c in matching):
        raise FlowError("HARD GATE #6: --require-formal-spec requires gates.formal_spec=='pass' on HEAD receipt")


def cmd_lock_harness(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["kind"] != "production":
        raise FlowError(f"lock-harness requires production slice (got {sl['kind']!r})")
    if sl["state"] not in ("ISOLATED", "IMPLEMENTING"):
        raise FlowError(f"lock-harness requires ISOLATED or IMPLEMENTING (slice is {sl['state']})")
    if sl.get("harness_lock"):
        raise FlowError(f"harness is already locked for slice {sl['id']}; re-locking is forbidden")
    max_cycles = int(a.max_cycles)
    if max_cycles < 1 or max_cycles > 200:
        raise FlowError("--max-cycles must be in 1..200")
    paths = parse_csv(non_empty(a.paths, "--paths"))
    wt = Path(sl["worktree"])
    if not wt.is_dir():
        raise FlowError(f"slice worktree {wt} is missing")
    if git_bytes(wt, "status", "--porcelain=v1", "-z", "-uall", "--", *paths) != b"":
        raise FlowError("HARD GATE #6: harness paths have uncommitted or untracked changes; commit harness first")
    if git_bytes(wt, "diff", "--binary", f"{sl['slice_base']}..HEAD", "--", *paths) != b"":
        raise FlowError("HARD GATE #6: harness paths differ from slice_base; merge harness slice before locking")
    digest, entries = compute_harness_manifest(wt, paths)
    sl["harness_lock"] = {
        "paths": paths,
        "file_count": len(entries),
        "manifest_sha256": digest,
        "max_cycles": max_cycles,
        "require_full_verify": bool(a.require_full_verify),
        "require_formal_spec": bool(a.require_formal_spec),
        "locked_at": now_iso(),
    }
    sl.setdefault("cycles", [])
    sl["autoresearch_cycles"] = int(sl.get("autoresearch_cycles", 0))
    return f"harness locked for {sl['id']} ({len(entries)} file(s), sha256={digest[:12]}, max_cycles={max_cycles})"


def _load_cycle_receipt(wt: Path, receipt_arg: str) -> Tuple[str, Dict[str, Any]]:
    raw = Path(non_empty(receipt_arg, "--receipt"))
    cand = raw if raw.is_absolute() else (wt / raw)
    _assert_not_symlink(cand, "cycle receipt")
    if not cand.is_file():
        raise FlowError(f"cycle receipt not found: {cand}")
    try:
        data = json.loads(cand.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise FlowError(f"invalid JSON in cycle receipt {cand}: {exc}") from exc
    if not isinstance(data, dict):
        raise FlowError(f"cycle receipt root must be a JSON object: {cand}")
    for req in ("git_commit", "git_dirty", "overall_status", "gates", "metrics"):
        if req not in data:
            raise FlowError(f"cycle receipt {cand} missing required field {req!r}")
    if not isinstance(data["git_dirty"], bool) or not isinstance(data["gates"], dict):
        raise FlowError(f"cycle receipt {cand} has malformed 'git_dirty' or 'gates'")
    return str(cand), data


def cmd_record_cycle(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    lock = sl.get("harness_lock")
    if not lock:
        raise FlowError(f"record-cycle requires lock-harness first on slice {sl['id']}")
    if sl["state"] not in ("ISOLATED", "IMPLEMENTING", "CHANGES_REQUESTED"):
        raise FlowError(f"record-cycle is not legal in slice state {sl['state']}")
    wt = Path(sl["worktree"])
    if not wt.is_dir():
        raise FlowError(f"slice worktree {wt} is missing")
    verify_harness_untampered(sl, wt)

    used = int(sl.get("autoresearch_cycles", 0))
    cap = int(lock.get("max_cycles", 30))
    if a.verdict != "BASELINE" and used >= cap:
        raise FlowError(
            f"autoresearch cycle budget ({cap}) exhausted on {sl['id']}; "
            "enter-review with best clean commit or discard-slice"
        )
    rec_path, rec = _load_cycle_receipt(wt, a.receipt)
    tier = (a.tier or str(rec.get("tier") or "probe")).strip().lower()
    if tier not in ("mock", "probe", "full"):
        raise FlowError(f"invalid cycle tier {tier!r}")
    if a.verdict in ("BASELINE", "KEEP") and rec.get("overall_status") != "pass":
        raise FlowError(f"verdict {a.verdict} requires receipt overall_status=='pass'")

    gates = rec.get("gates") or {}
    entry = {
        "verdict": a.verdict,
        "tier": tier,
        "receipt": rec_path,
        "git_commit": str(rec["git_commit"]).strip(),
        "git_dirty": bool(rec["git_dirty"]),
        "overall_status": str(rec["overall_status"]).strip().lower(),
        "full_claim_eligible": bool(rec.get("full_claim_eligible", tier == "full" and rec["overall_status"] == "pass")),
        "formal_spec_gate": str(gates.get("formal_spec") or ""),
        "hypothesis": (a.hypothesis or "").strip(),
        "at": now_iso(),
    }
    sl.setdefault("cycles", []).append(entry)
    if a.verdict != "BASELINE":
        used += 1
        sl["autoresearch_cycles"] = used
    return f"cycle {a.verdict} ({tier}) recorded for {sl['id']} [{used}/{cap}]"


def cmd_record_verify_fail(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["state"] not in ("IMPLEMENTING", "CHANGES_REQUESTED"):
        raise FlowError(f"record-verify-fail requires IMPLEMENTING or CHANGES_REQUESTED (slice is {sl['state']})")
    summary = non_empty(a.summary, "--summary")
    sl["verify_fail_rounds"] = int(sl.get("verify_fail_rounds", 0)) + 1
    sl["verify_failures"].append({"summary": summary, "at": now_iso()})
    msg = maybe_hit_cap(st, sl, sl["verify_fail_rounds"], "build/test failure")
    return f"verify failure #{sl['verify_fail_rounds']} recorded for {sl['id']}" + (f"; {msg}" if msg else "")


def _allowed_lenses(st: Dict[str, Any], sl: Dict[str, Any]) -> Tuple[str, ...]:
    if sl["kind"] in ("spike", "probe"):
        return ("audit", "default")
    return ("A", "B") if st.get("gear") == 2 else ("default",)


def review_slots(st):
    # Reserve a possible rejection while both lenses are open under the ledger lock.
    pending = sum(s["kind"] == "production" and s["state"] == "IN_REVIEW"
                  for s in st["slices"].values())
    return st["review_budget"] - len(st["rejected_heads"]) - pending


def _check_review_slot(st: Dict[str, Any], head: str) -> None:
    if head in st["rejected_heads"] or any(
        r["verdict"] == "BLOCKING" and r["wt_head_sha"] == head
        for s in st["slice_archive"] + list(st["slices"].values()) for r in s["reviews"]
    ):
        raise FlowError("cannot resubmit a previously rejected HEAD")
    if any(s["state"] == "IN_REVIEW" and s["wt_head_sha"] == head for s in st["slices"].values()):
        raise FlowError("HEAD already under review")
    if st.get("review_budget") and review_slots(st) <= 0:
        raise FlowError("task review budget exhausted or reserved by pending reviews")


def cmd_enter_review(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    lens = a.lens
    allowed = _allowed_lenses(st, sl)
    if lens not in allowed:
        raise FlowError(f"lens {lens!r} not allowed for this slice (allowed: {', '.join(allowed)})")
    if sl["state"] in ("IMPLEMENTING", "CHANGES_REQUESTED"):
        fresh = True
    elif (
        sl["state"] == "IN_REVIEW" and sl["kind"] == "production" and st.get("gear") == 2
        and lens not in sl["active_lenses"] and lens not in sl["lens_passes"]
    ):
        fresh = False
    else:
        raise FlowError(f"enter-review is not legal for slice state {sl['state']} with lens {lens}")
    if not sl.get("worker_family"):
        raise FlowError("assign-worker must be recorded before review")
    reviewer = non_empty(a.reviewer_model, "--reviewer-model")
    person = actor(ctx, st, a.reviewer_agent_id, "Reviewer", reviewer, sl=sl)
    rev_fam = person["family"]
    if sl.setdefault("lens_history", {}).setdefault(person["session"], lens) != lens:
        raise FlowError("independent sessions required for distinct review lenses")
    if fresh:
        fallback = authorize(ctx, st, a, [person], check_worker(ctx, st, sl))
    else:
        fallback = check_lenses(ctx, st, sl, a, newcomer=person)
    verify_main(st)
    wt = Path(sl["worktree"])
    if not wt.is_dir():
        raise FlowError(f"slice worktree {wt} is missing")
    if not wt_is_clean(wt):
        raise FlowError("HARD GATE #3: slice worktree has uncommitted changes; commit before review")
    if git_out(wt, "rev-parse", "--abbrev-ref", "HEAD") != sl["branch"]:
        raise FlowError(f"HARD GATE #3: slice worktree is not on branch {sl['branch']}")
    if not is_ancestor(wt, sl["slice_base"], "HEAD"):
        raise FlowError("HARD GATE #3: slice_base is not an ancestor of HEAD (history rewritten; use mark-rebased)")
    count = int(git_out(wt, "rev-list", "--count", f"{sl['slice_base']}..HEAD"))
    if count <= 0:
        raise FlowError("HARD GATE #3: no commits on top of slice_base; nothing to review")
    head = git_out(wt, "rev-parse", "HEAD")
    verify_locked_harness_for_gate(sl, wt, head)
    if fresh and st.get("review_policy") and sl["kind"] == "production":
        _check_review_slot(st, head)
    if head == sl.get("last_rejected_wt_head_sha"):
        raise FlowError("HARD GATE #3: HEAD equals the last rejected commit; zero-fix re-submission is blocked")
    if not fresh and head != sl.get("wt_head_sha"):
        raise FlowError("second lens must review the same wt_head_sha as the first lens")
    if fresh:
        sl["active_lenses"] = {}
        sl["lens_passes"] = {}
        sl["review_identities"] = {}
    sl["review_identities"][lens] = person
    sl["wt_head_sha"] = head
    sl["active_lenses"][lens] = {
        "reviewer_model": reviewer, "family": rev_fam, "agent_id": person["agent_id"],
        "wt_head_sha": head, "fallback": fallback, "at": now_iso(),
    }
    if sl["state"] != "IN_REVIEW":
        set_slice_state(sl, "IN_REVIEW", f"lens {lens} by {reviewer}")
    return f"slice {sl['id']} IN_REVIEW (lens {lens}, reviewer family {rev_fam}, head {head[:12]})"


def cmd_reopen_review(ctx, st, a):
    sl = get_slice(st, validate_id(a.slice))
    if sl["state"] not in ("IN_REVIEW", "REVIEW_PASSED", "SPIKE_AUDITED"):
        raise FlowError("reopen-review requires an open or approved review")
    reason = non_empty(a.reason, "--reason")
    sl.setdefault("withdrawn_reviews", []).append({
        "at": now_iso(), "reason": reason, "head": sl["wt_head_sha"],
        "lenses": sl.get("review_identities", {}), "passes": sl["lens_passes"],
    })
    sl.update(active_lenses={}, lens_passes={}, review_identities={}, approved_head_sha=None, wt_head_sha=None)
    set_slice_state(sl, "IMPLEMENTING", reason)
    return "approval withdrawn; obtain fresh review on every lens"


def production_rejection(st, sl, recurrence):
    rounds = sl["review_rounds"]
    if recurrence:
        reason = "recurrence"
    elif rounds >= (4 if sl["extended"] else 2):
        reason = "review"
    elif len(st["rejected_heads"]) >= st["review_budget"]:
        reason = "budget"
    else:
        return ""
    sl.update(capped=True, cap_reason=reason)
    set_slice_state(sl, "ROUND_CAP_REACHED", reason)
    actions = "re-triage | discard"
    if reason == "review" and rounds == 2 and review_slots(st) > 0:
        actions += " | extend"
    return f"ROUND_CAP_REACHED ({reason}): use resolve-dispute ({actions})"


def cmd_record_review(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    lens = a.lens
    if sl["state"] != "IN_REVIEW":
        raise FlowError(f"record-review requires IN_REVIEW (slice is {sl['state']})")
    if lens not in sl["active_lenses"]:
        raise FlowError(f"no active review for lens {lens!r} (active: {', '.join(sl['active_lenses']) or 'none'})")
    verify_main(st)
    wt = Path(sl["worktree"])
    if git_out(wt, "rev-parse", "HEAD") != sl["wt_head_sha"]:
        raise FlowError("HARD GATE: slice HEAD moved during review; the review no longer applies")
    if not wt_is_clean(wt):
        raise FlowError("HARD GATE: slice worktree has uncommitted changes during review")
    if a.blockers < 0:
        raise FlowError("--blockers must be >= 0")
    if a.recurrence and ("cap_reason" not in sl or a.verdict != "BLOCKING"):
        raise FlowError("--recurrence requires a Gear 2 production rejection")
    entry = {
        "lens": lens, "verdict": a.verdict, "blockers": a.blockers, "wt_head_sha": sl["wt_head_sha"],
        "reviewer": sl["active_lenses"][lens], "counterexample": (a.counterexample or "").strip(),
        "summary": (a.summary or "").strip(), "at": now_iso(),
    }
    if a.verdict == "BLOCKING":
        if a.blockers < 1:
            raise FlowError("BLOCKING verdict requires --blockers >= 1")
        if not entry["counterexample"]:
            raise FlowError("BLOCKING verdict requires a non-empty --counterexample")
        if "cap_reason" in sl:
            if set(sl["active_lenses"]) | set(sl["lens_passes"]) != {"A", "B"}:
                raise FlowError("collect both lenses on this HEAD before recording BLOCKING")
            non_empty(a.summary, "--summary (both lens conclusions and evidence)")
            entry.update(recurrence=a.recurrence, reviewers=sl["active_lenses"])
        if st.get("review_budget") and sl["kind"] == "production":
            st["rejected_heads"].append(sl["wt_head_sha"])
        sl["reviews"].append(entry)
        sl["last_rejected_wt_head_sha"] = sl["wt_head_sha"]
        sl["lens_passes"] = {}
        sl["active_lenses"] = {}
        sl["open_blockers"] = a.blockers
        sl["review_rounds"] = int(sl.get("review_rounds", 0)) + 1
        msg = (production_rejection(st, sl, a.recurrence) if "cap_reason" in sl
               else maybe_hit_cap(st, sl, sl["review_rounds"], "blocking review"))
        if not msg:
            set_slice_state(sl, "CHANGES_REQUESTED", f"lens {lens} BLOCKING")
            msg = "CHANGES_REQUESTED"
        return f"review round {sl['review_rounds']} BLOCKING for {sl['id']}: {msg}"
    if a.blockers != 0:
        raise FlowError("PASS verdict requires --blockers 0")
    check_lenses(ctx, st, sl, a)
    sl["reviews"].append(entry)
    sl["active_lenses"].pop(lens, None)
    sl["lens_passes"][lens] = sl["wt_head_sha"]
    head = sl["wt_head_sha"]
    if sl["kind"] in ("spike", "probe"):
        sl["active_lenses"] = {}
        set_slice_state(sl, "SPIKE_AUDITED", f"lens {lens} PASS")
        return f"{sl['kind']} {sl['id']} audited (evidence only, never mergeable)"
    if st.get("gear") == 2:
        if sl["lens_passes"].get("A") == head and sl["lens_passes"].get("B") == head:
            sl["approved_head_sha"] = head
            sl["open_blockers"] = 0
            sl["active_lenses"] = {}
            set_slice_state(sl, "REVIEW_PASSED", "lenses A+B PASS")
            return f"slice {sl['id']} REVIEW_PASSED (A+B) approved_head_sha={head}"
        waiting = [x for x in ("A", "B") if sl["lens_passes"].get(x) != head]
        return f"lens {lens} PASS recorded; still awaiting lens {', '.join(waiting)} on {head[:12]}"
    sl["approved_head_sha"] = head
    sl["open_blockers"] = 0
    sl["active_lenses"] = {}
    set_slice_state(sl, "REVIEW_PASSED", f"lens {lens} PASS")
    return f"slice {sl['id']} REVIEW_PASSED approved_head_sha={head}"


def independent_report(ctx, st, a, head, authors, *, sl=None):
    model = non_empty(a.reviewer_model, "--reviewer-model")
    reviewer = non_empty(a.reviewer_agent_id, "--reviewer-agent-id")
    if a.head != head or not a.acceptance_intact:
        raise FlowError("require --head matching the reviewed commit and --acceptance-intact")
    person = actor(ctx, st, reviewer, "Reviewer", model, sl=sl)
    owners = [owner for s in authors for owner in authors_of(s)]
    if not owners:
        raise FlowError("independent report requires verified authors")
    fallback = authorize(ctx, st, a, [person], owners)
    try:
        path = Path(non_empty(a.report, "--report")).expanduser().resolve()
        if not path.is_file():
            raise FlowError("--report must point to a local review file")
        data = path.read_bytes()
    except (OSError, RuntimeError) as exc:
        raise FlowError(f"cannot read --report: {exc}")
    if not re.search(rb"(?<![a-fA-F0-9])" + head.encode() + rb"(?![a-fA-F0-9])", data):
        raise FlowError("--report must contain the full reviewed HEAD")
    return {"head": head, "reviewer_model": model, "reviewer_agent_id": reviewer, "identity": person, "fallback": fallback,
            "report": str(path), "report_sha256": sha256_bytes(data), "acceptance_intact": True}


def extend_review(ctx, st, sl, a, decision):
    if (sl.get("cap_reason") != "review" or sl["review_rounds"] != 2 or sl["extended"]
            or review_slots(st) <= 0):
        raise FlowError("extend requires the second production rejection and remaining task budget")
    wt, head = Path(sl["worktree"]), sl["last_rejected_wt_head_sha"]
    if (not wt_is_clean(wt) or git_out(wt, "rev-parse", "HEAD") != head
            or git_out(wt, "rev-parse", "--abbrev-ref", "HEAD") != sl["branch"]):
        raise FlowError("extend requires a clean worktree on the rejected branch and HEAD")
    checks = {key: getattr(a, key) for key in REVIEW_CHECKS}
    if not all(checks.values()):
        raise FlowError("extend requires all affirmative review checks")
    decision.update(independent_report(ctx, st, a, head, [sl], sl=sl), checks=checks, remaining=review_slots(st),
                    replay=non_empty(a.replay, "--replay"), next_step=non_empty(a.next_step, "--next-step"))
    sl.update(extended=True, capped=False, cap_reason=None)
    set_slice_state(sl, "CHANGES_REQUESTED", "coordinator extended review ceiling to four")
    return f"slice {sl['id']} CHANGES_REQUESTED; fresh fix and both PASS verdicts required"


def cmd_resolve_dispute(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["state"] != "ROUND_CAP_REACHED":
        raise FlowError(f"resolve-dispute requires ROUND_CAP_REACHED (slice is {sl['state']})")
    reason = non_empty(a.reason, "--reason")
    sl.setdefault("disputes", []).append({"action": a.action, "reason": reason, "at": now_iso()})
    if a.action == "extend":
        return extend_review(ctx, st, sl, a, sl["disputes"][-1])
    if a.action == "user-escalate" and sl.get("cap_reason") in ("review", "recurrence", "budget"):
        raise FlowError("production rejections cannot be reset by user-escalate")
    if a.action == "re-triage":
        invalidate_credentials(st, f"dispute re-triage: {reason}")
        st["state"] = "TRIAGED"
        return f"slice {sl['id']} SUPERSEDED; task returned to TRIAGED (discard superseded slices)"
    if a.action == "discard":
        request_cleanup(ctx, st, sl)
        set_slice_state(sl, "DISCARDED", reason)
        return f"slice {sl['id']} DISCARDED (worktree and branch removed)"
    set_slice_state(sl, "AWAITING_USER_RULING", reason)
    return f"slice {sl['id']} AWAITING_USER_RULING (user may: triage --re-triage | discard-slice | reset-rounds)"


def cmd_reset_rounds(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["state"] != "AWAITING_USER_RULING":
        raise FlowError(f"reset-rounds requires AWAITING_USER_RULING (slice is {sl['state']})")
    reason = non_empty(a.reason, "--reason")
    if "cap_reason" in sl:
        if sl["cap_reason"] != "verify":
            raise FlowError("only verification failures can be reset")
        sl["cap_reason"] = None
    else:
        sl["review_rounds"] = min(int(sl.get("review_rounds", 0)), ROUND_CAP - 1)
    sl["verify_fail_rounds"] = min(int(sl.get("verify_fail_rounds", 0)), ROUND_CAP - 1)
    sl["capped"] = False
    sl.setdefault("user_rulings", []).append({"reason": reason, "at": now_iso()})
    set_slice_state(sl, "CHANGES_REQUESTED", f"user ruling: {reason}")
    return f"slice {sl['id']} granted one more round (CHANGES_REQUESTED); a fresh fix + enter-review + PASS is required"


def _abort_and_restore(target: Path, target_head: str, op: str) -> None:
    res = git_raw(target, op, "--abort")
    if res.returncode != 0:
        git_raw(target, "reset", "--merge")
    if git_out(target, "rev-parse", "HEAD") != target_head or not wt_is_clean(target):
        raise FlowError(f"CRITICAL: could not restore {target} to {target_head} after aborted {op}", code=EXIT_CONFLICT, save=True)


def _integration_head(st: Dict[str, Any], sl: Dict[str, Any]) -> str:
    if sl["kind"] != "production":
        raise FlowError(f"HARD GATE #5: {sl['kind']} slices are evidence-only and can never be merged")
    if sl["state"] != "REVIEW_PASSED" or int(sl.get("open_blockers", 0)) != 0 or not sl.get("approved_head_sha"):
        raise FlowError(f"HARD GATE #5: slice must be REVIEW_PASSED with 0 open blockers (state {sl['state']})")
    if st["state"] != "EXECUTION_READY":
        raise FlowError(f"integrate requires task state EXECUTION_READY (current {st['state']})")
    if st.get("review_budget") and not st.get("verification_plan"):
        raise FlowError("verification UNBOUND: bind with align --verify-cmd <cmd> before integration")
    approved = sl["approved_head_sha"]
    return approved


def cmd_integrate(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    approved = _integration_head(st, sl)
    check_lenses(ctx, st, sl, a)
    snap = verify_main(st)
    repo = Path(st["repo_root"])
    wt = Path(sl["worktree"])
    if not wt.is_dir() or not wt_is_clean(wt):
        raise FlowError("HARD GATE #5: slice worktree missing or dirty")
    if git_out(wt, "rev-parse", "HEAD") != approved:
        raise FlowError("HARD GATE #5: slice HEAD differs from approved_head_sha (unreviewed commits)")
    if git_out(repo, "rev-parse", f"refs/heads/{sl['branch']}") != approved:
        raise FlowError("HARD GATE #5: branch ref differs from approved_head_sha (unreviewed commits)")
    verify_locked_harness_for_gate(sl, wt, approved)

    if a.into_worktree:
        target = Path(a.into_worktree).expanduser().resolve()
        if not target.is_dir():
            raise FlowError(f"--into-worktree {target} does not exist")
        top = Path(git_out(target, "rev-parse", "--show-toplevel")).resolve()
        if target != top:
            raise FlowError(f"--into-worktree must be a worktree top-level directory (got subdirectory of {top})")
        if top == repo.resolve():
            raise FlowError("--into-worktree must be a separate clean worktree, not the main repository")
        if any(Path(s["worktree"]).resolve() == top for s in st["slices"].values() if s.get("worktree")):
            raise FlowError("--into-worktree must not be a slice worktree")
        if git_common_dir(target) != git_common_dir(repo):
            raise FlowError(f"--into-worktree {target} is not a worktree of {repo}")
        if not wt_is_clean(target):
            raise FlowError(f"--into-worktree {target} is not clean")
        prev_target = st.get("integration_target")
        if prev_target and prev_target != str(target):
            raise FlowError(f"integration target already fixed to {prev_target}")
        expected = st.get("integration_head_sha") or st["expected_main_head_sha"]
        if git_out(target, "rev-parse", "HEAD") != expected:
            raise FlowError(f"--into-worktree HEAD must equal {expected}")
        in_place = False
    else:
        if sl.get("has_dirty_patch") or not snap["is_clean"]:
            raise FlowError(
                "main repository has uncommitted user changes; refusing in-place merge. "
                "Pass --into-worktree <clean_wt_path>"
            )
        prev_target = st.get("integration_target")
        if prev_target and prev_target != str(repo):
            raise FlowError(f"integration target already fixed to {prev_target}; pass --into-worktree")
        target = repo
        in_place = True

    target_head = git_out(target, "rev-parse", "HEAD")
    ident = identity_args(target)
    if not sl.get("has_dirty_patch"):
        if is_ancestor(target, target_head, approved):
            res = git_raw(target, "merge", "--ff-only", approved)
            if res.returncode != 0:
                raise FlowError(f"fast-forward merge failed: {decode(res.stderr).strip()}")
            how = "fast-forward"
        else:
            res = git_raw(target, *ident, "merge", "--no-commit", "--no-ff", approved)
            if res.returncode != 0:
                _abort_and_restore(target, target_head, "merge")
                sl["required_rebase_target"] = target_head
                sl["rebase_target_path"] = str(target)
                set_slice_state(sl, "NEEDS_REBASE", f"merge conflict onto {target_head[:12]}")
                raise FlowError(
                    f"merge conflict: aborted cleanly; slice {sl['id']} -> NEEDS_REBASE onto {target_head}",
                    code=EXIT_CONFLICT, save=True,
                )
            res = git_raw(target, *ident, "commit", "--no-verify", "-q", "-m",
                          f"Merge gatekeeper slice {sl['id']} ({sl['branch']}) at {approved[:12]}")
            if res.returncode != 0:
                _abort_and_restore(target, target_head, "merge")
                raise FlowError(f"merge commit failed: {decode(res.stderr).strip() or decode(res.stdout).strip()}")
            how = "merge"
    else:
        res = git_raw(target, *ident, "cherry-pick", f"{sl['slice_base']}..{approved}")
        if res.returncode != 0:
            _abort_and_restore(target, target_head, "cherry-pick")
            sl["required_rebase_target"] = target_head
            sl["rebase_target_path"] = str(target)
            set_slice_state(sl, "NEEDS_REBASE", f"cherry-pick conflict onto {target_head[:12]}")
            raise FlowError(
                f"cherry-pick conflict: aborted cleanly; slice {sl['id']} -> NEEDS_REBASE onto {target_head}",
                code=EXIT_CONFLICT, save=True,
            )
        how = "cherry-pick"

    new_head = git_out(target, "rev-parse", "HEAD")
    if in_place:
        after = compute_repo_snapshot(repo)
        st["expected_main_head_sha"] = after["head_sha"]
        st["main_diff_hash"] = after["diff_hash"]
    else:
        st["integration_head_sha"] = new_head
    st["integration_target"] = str(target)
    sl["integrated_sha"] = new_head
    sl["merged_lenses"] = sorted(sl["lens_passes"])
    set_slice_state(sl, "INTEGRATED", f"{how} into {target}")
    if st["aligned_slices"] and all(st["slices"].get(i, {}).get("state") == "INTEGRATED" for i in st["aligned_slices"]):
        st["state"] = "MERGED_PENDING_VERIFY"
    return f"slice {sl['id']} INTEGRATED via {how} (target HEAD {new_head[:12]}); task state {st['state']}"


def current_rebase_target(st: Dict[str, Any], sl: Dict[str, Any]) -> str:
    """Latest HEAD of the integration target the slice must sit on (read live, never a stale record)."""
    path = sl.get("rebase_target_path") or st.get("integration_target") or st["repo_root"]
    if path == st["repo_root"]:
        return st["expected_main_head_sha"]
    target = Path(path)
    if not target.is_dir():
        raise FlowError(f"integration worktree {target} is missing")
    if not compute_repo_snapshot(target)["is_clean"]:
        raise FlowError(f"integration worktree {target} is not clean")
    head = git_out(target, "rev-parse", "HEAD")
    expected = st.get("integration_head_sha") or st["expected_main_head_sha"]
    if head != expected:
        raise FlowError(f"integration worktree HEAD {head} drifted from the ledger ({expected})")
    return head


def cmd_mark_rebased(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["state"] != "NEEDS_REBASE":
        raise FlowError(f"mark-rebased requires NEEDS_REBASE (slice is {sl['state']})")
    verify_main(st)
    wt = Path(sl["worktree"])
    target = current_rebase_target(st, sl)
    res = git_raw(wt, "rev-parse", "--verify", f"{a.new_slice_base}^{{commit}}")
    if res.returncode != 0:
        raise FlowError(f"unknown commit {a.new_slice_base!r}")
    new_base = decode(res.stdout).strip()
    if not sl.get("has_dirty_patch"):
        if new_base != target:
            raise FlowError(f"--new-slice-base must equal the rebase target {target}")
        if not is_ancestor(wt, new_base, "HEAD"):
            raise FlowError("new slice base is not an ancestor of the slice HEAD; rebase first")
    else:
        parent = git_out(wt, "rev-parse", f"{new_base}^")
        if parent != target:
            raise FlowError(f"dirty-patch base parent must equal the rebase target {target}")
        if diff_sha(wt, target, new_base) != sl.get("dirty_patch_sha"):
            raise FlowError("dirty-patch base content differs from the recorded dirty patch (hidden edits blocked)")
        if not is_ancestor(wt, new_base, "HEAD"):
            raise FlowError("new slice base is not an ancestor of the slice HEAD; rebase first")
    check_worker(ctx, st, sl)
    sl["review_identities"] = {}
    sl["slice_base"] = new_base
    sl["approved_head_sha"] = None
    sl["lens_passes"] = {}
    sl["active_lenses"] = {}
    sl["wt_head_sha"] = None
    set_slice_state(sl, "IMPLEMENTING", f"rebased onto {new_base[:12]}")
    return f"slice {sl['id']} rebased onto {new_base[:12]}; full independent review required again"


def _verify_integration_integrity(st: Dict[str, Any], target: str, phase: str) -> None:
    try:
        verify_main(st)
        if target != st["repo_root"]:
            if not Path(target).is_dir():
                raise FlowError(f"integration worktree {target} is missing")
            if git_out(target, "rev-parse", "HEAD") != st.get("integration_head_sha"):
                raise FlowError("integration worktree HEAD drifted from the recorded integration commit")
            if not compute_repo_snapshot(target)["is_clean"]:
                raise FlowError("integration worktree has uncommitted or untracked changes")
    except FlowError as exc:
        raise FlowError(f"verify-integration integrity check failed {phase}: {exc}")


def cmd_verify_integration(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    if st["state"] != "MERGED_PENDING_VERIFY":
        raise FlowError(f"verify-integration requires MERGED_PENDING_VERIFY (current {st['state']})")
    require_scout_evidence(st)
    cmd = non_empty(a.cmd, "--cmd")
    target = st.get("integration_target") or st["repo_root"]
    _verify_integration_integrity(st, target, "before --cmd")
    # Already merged decisions are receipts, not new dispatches. A changed
    # verification plan below always needs a newly authorized independent report.
    authors = [s for s in st["slices"].values() if s["state"] == "INTEGRATED"]
    for completed in authors:
        check_lenses(ctx, st, completed, a, merged=True)
    record = {"cmd": cmd, "at": now_iso()}
    plan = st.get("verification_plan")
    if plan:
        entries = {}
        for path in plan["entries"]:
            file = _assert_contained_no_symlinks(Path(target), Path(target) / path, path)
            try:
                entries[path] = sha256_bytes(file.read_bytes()) if file.is_file() else None
            except OSError as exc:
                raise FlowError(f"cannot read verification entry {path!r}: {exc}")
        head = git_out(target, "rev-parse", "HEAD")
        record.update(head=head, entries=entries)
        if cmd != plan["cmd"] or entries != plan["entries"]:
            record["equivalent"] = non_empty(a.equivalent, "command or entry changed; --equivalent")
            record.update(independent_report(ctx, st, a, head, authors))
    res = subprocess.run(cmd, shell=True, cwd=target, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = decode(res.stdout)
    if output:
        print(output[-4000:], end="" if output.endswith("\n") else "\n")
    record["exit_code"] = res.returncode
    st.setdefault("verifications", []).append(record)
    if res.returncode != 0:
        raise FlowError(f"verification command exited {res.returncode}; task stays MERGED_PENDING_VERIFY",
                        code=EXIT_VERIFY_FAILED, save=True)
    try:
        _verify_integration_integrity(st, target, "after --cmd")
    except FlowError as exc:
        record["integrity_failure"] = str(exc)
        raise FlowError(f"{exc}; task stays MERGED_PENDING_VERIFY", code=EXIT_VERIFY_FAILED, save=True)
    cleaned = []
    for sl in st["slices"].values():
        if sl["state"] == "INTEGRATED" and not sl.get("cleaned_at"):
            request_cleanup(ctx, st, sl)
            cleaned.append(sl["id"])
    if not ctx.cleanup_slices and not st.get("agents"):
        st["state"] = "COMPLETED"
    leftovers = [s["id"] for s in st["slices"].values()
                 if not s.get("cleaned_at") and s["state"] not in ("DISCARDED", "INTEGRATED")]
    tail = f"; WARNING uncleaned slices remain: {', '.join(leftovers)} (discard-slice them)" if leftovers else ""
    return f"verification passed; cleaned {', '.join(cleaned) or 'nothing'}; task COMPLETED{tail}"


def default_prod_slice_id(st: Dict[str, Any], spike_id: str) -> str:
    """Deterministic, <= 64-char, collision-free default production slice id for a 'go' spike."""
    taken = set(st.get("slices", {})) | {s.get("id") for s in st.get("slice_archive", [])}
    plain = f"{spike_id}-prod"
    if len(plain) <= 64 and plain not in taken:
        return validate_id(plain)
    stem = spike_id[:51].rstrip("-_.") or "slice"
    for salt in range(1000):
        seed = spike_id if salt == 0 else f"{spike_id}#{salt}"
        cand = f"{stem}-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:6]}-prod"
        if cand not in taken:
            return validate_id(cand)
    raise FlowError(f"could not derive a free default production slice id for {spike_id!r}; pass --slices")


def cmd_decide_spike(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["kind"] != "spike" or sl["state"] != "SPIKE_AUDITED":
        raise FlowError(f"decide-spike requires a SPIKE_AUDITED spike slice (kind {sl['kind']}, state {sl['state']})")
    if st.get("gear") != 3 or st["state"] != "EXECUTION_READY":
        raise FlowError(f"decide-spike requires Gear 3 EXECUTION_READY (current gear {st.get('gear')} {st['state']})")
    summary = non_empty(a.summary, "--summary")
    others = [s["id"] for s in st["slices"].values()
              if s is not sl and s["state"] not in TERMINAL_SLICE_STATES]
    if others:
        raise FlowError(f"decide or discard other active slices first: {', '.join(others)}")
    new_slices: List[str] = []
    if a.decision == "go":
        check_lenses(ctx, st, sl, a)
        new_slices = [validate_id(s) for s in parse_csv(a.slices)] or [default_prod_slice_id(st, sl["id"])]
        if sl["id"] in new_slices:
            raise FlowError(f"slice {sl['id']!r} is already SPIKE_CLOSED; choose a distinct production slice id")
        _reject_closed_slice_ids(st, new_slices)
    if a.decision == "kill":
        require_scout_evidence(st)
    request_cleanup(ctx, st, sl)
    sl["spike_decision"] = {"decision": a.decision, "summary": summary, "at": now_iso()}
    set_slice_state(sl, "SPIKE_CLOSED", a.decision)
    st.setdefault("spike", {})["decision"] = a.decision
    if a.decision == "go":
        st["gear"] = 2
        freeze_budget(st, new_slices)
        st["state"] = "ALIGNED"
        st["aligned_slices"] = new_slices
        clear_prereview(st)
        bump_epoch(st)
    elif a.decision == "pivot":
        st["state"] = "PREMORTEM_DONE"
        st["aligned_slices"] = []
    else:
        st["state"] = "DISCARDED"
        st["aligned_slices"] = []
    return f"spike {sl['id']} closed ({a.decision}); task gear {st['gear']} state {st['state']}"


def cmd_discard_slice(ctx: Ctx, st: Dict[str, Any], a: argparse.Namespace) -> str:
    sl = get_slice(st, validate_id(a.slice))
    if sl["state"] in TERMINAL_SLICE_STATES:
        raise FlowError(f"slice {sl['id']} is already {sl['state']}")
    reason = non_empty(a.reason, "--reason")
    request_cleanup(ctx, st, sl)
    sl["discard_reason"] = reason
    set_slice_state(sl, "DISCARDED", reason)
    return f"slice {sl['id']} DISCARDED (worktree and branch removed)"


# --------------------------------------------------------------------------------------------
# Status rendering
# --------------------------------------------------------------------------------------------


def next_commands(st: Dict[str, Any]) -> List[str]:
    if st["state"] == "DELIVERY_BLOCKED":
        return ["Preserve evidence. Rebuild full L3 diff from initial_base_sha."]
    if st.get("pending_cleanup"):
        return ["retry-cleanup"]
    s, gear = st["state"], st.get("gear")
    task_next = {
        "INIT": ["triage --symptom <site> --root <site> --level <L2|L3> --gear <1|2|3> "
                 "--risk <ordinary|high|unknown> --risk-reason <basis> [--verify-cmd <L2 suite>]"],
        "TRIAGED": ["record-explore --author-models <csv> --summary <text>"],
        "EXPLORED": ["record-redteam --agent-id <id> --model <m> --summary <text>", "isolate --kind probe ..."],
        "FALSIFIED": ["align --slices <csv>", "record-redteam --agent-id <id> --model <m> --summary <text>", "isolate --kind probe ..."],
        "RECON_DONE": ["record-redteam --agent-id <id> --model <m> --summary <text>"],
        "PREMORTEM_DONE": ["align --slices <csv> --spike-hypothesis <h> --spike-samples <s> --go-criteria <g>"],
        "ALIGNED": ["record-prereview --reviewer-a-agent-id <a> --reviewer-b-agent-id <b> --reviewer-a-model <m1> --reviewer-b-model <m2> --planned-worker-models <csv> --blockers 0"],
        "MERGED_PENDING_VERIFY": ["verify-integration --cmd <shell_cmd>"],
    }
    out = list(task_next.get(s, []))
    if any(r.get("hold") for r in st.get("agents", {}).values()):
        out.append("retry-cleanup")
    if gear in (1, 2) and st.get("review_budget") and not st.get("verification_plan") and s in ("ALIGNED", "EXECUTION_READY"):
        out.insert(0, "align --verify-cmd <cmd> [--verify-entry <path> ...]")
    if s == "EXECUTION_READY":
        kind = "spike" if gear == 3 else "production"
        for sid in st.get("aligned_slices", []):
            sl = st["slices"].get(sid)
            if not sl or sl["state"] == "DISCARDED":
                out.append(f"isolate --slice {sid} --branch <branch> --kind {kind}")
    if s not in ("INIT", "COMPLETED"):
        out.append("triage --re-triage ...")
    per_state = {
        "ISOLATED": ["assign-worker"],
        "IMPLEMENTING": ["enter-review", "record-verify-fail", "assign-worker"],
        "CHANGES_REQUESTED": ["enter-review", "record-verify-fail", "assign-worker"],
        "IN_REVIEW": ["record-review", "enter-review (second lens)", "reopen-review"],
        "REVIEW_PASSED": ["integrate", "reopen-review"],
        "NEEDS_REBASE": ["mark-rebased"],
        "ROUND_CAP_REACHED": ["resolve-dispute"],
        "AWAITING_USER_RULING": ["reset-rounds", "discard-slice"],
        "SPIKE_AUDITED": ["decide-spike", "discard-slice"],
        "SUPERSEDED": ["discard-slice"],
        "MUST_ESCALATE_GEAR2": ["discard-slice"],
    }
    for sid, sl in sorted(st.get("slices", {}).items()):
        if sl["state"] in ("ISOLATED", "IMPLEMENTING") and sl["kind"] == "production" and not sl.get("harness_lock"):
            out.append(f"lock-harness --slice {sid} --paths <csv>")
        if sl["state"] in ("ISOLATED", "IMPLEMENTING", "CHANGES_REQUESTED") and sl.get("harness_lock"):
            out.append(f"record-cycle --slice {sid} --verdict <BASELINE|KEEP|DISCARD|CAUGHT|CRASH> --receipt <json>")
        for c in per_state.get(sl["state"], []):
            if sl["kind"] == "probe" and c == "decide-spike":
                continue
            out.append(f"{c} --slice {sid}")
    return out


def status_payload(st: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "state": st["state"],
        "gear": st.get("gear"),
        "dispatch_policy": st.get("dispatch_policy"),
        "level": st.get("level"), "escalation": st.get("escalation"),
        "initial_base_sha": st.get("initial_base_sha"),
        "risk": st.get("risk"),
        "degradations": st.get("degradations", []),
        "participants": st.get("participants", {}),
        "repo_root": st["repo_root"],
        "task_token": st.get("task_token"),
        "alignment_epoch": st.get("alignment_epoch"),
        "coordinator_id": st.get("coordinator_id"),
        "agent_service": st.get("agent_service"),
        "agents": st.get("agents", {}),
        "unregistered_ids": st.get("unregistered_ids", {}),
        "pending_cleanup": st.get("pending_cleanup"),
        "expected_main_head_sha": st["expected_main_head_sha"],
        "aligned_slices": st.get("aligned_slices", []),
        "verification_plan": st.get("verification_plan"),
        "review_budget": st.get("review_budget"),
        "rejected_heads": st.get("rejected_heads"),
        "slices": {
            sid: {k: sl.get(k) for k in ("kind", "state", "branch", "worktree", "backend", "dispatch_id", "workspace_id", "review_rounds",
                                         "verify_fail_rounds", "autoresearch_cycles", "harness_lock",
                                         "approved_head_sha", "cleanup_head", "cap_reason", "extended")}
            for sid, sl in st.get("slices", {}).items()
        },
        "next": next_commands(st),
    }


def render_status(st: Dict[str, Any]) -> str:
    lines = [
        "# Gatekeeper status",
        "",
        f"- Task state: **{st['state']}** (gear {st.get('gear')})",
        f"- Risk route: {st.get('level', 'legacy')}",
        f"- Repository: `{st['repo_root']}`",
        f"- Expected main HEAD: `{st['expected_main_head_sha']}`",
        f"- Aligned slices: {', '.join(st.get('aligned_slices', [])) or '-'}",
        f"- Updated: {st.get('updated_at', '-')}",
        "",
        "## Slices",
        "",
        "| id | kind | state | branch | review/verify rounds | worktree |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    if st.get("review_budget"):
        bound = "bound" if st.get("verification_plan") else "UNBOUND"
        lines.insert(6, f"- Rejected HEADs: {len(st['rejected_heads'])}/{st['review_budget']}, verification {bound}")
    for sid, sl in sorted(st.get("slices", {}).items()):
        lines.append(
            f"| {sid} | {sl['kind']} | {sl['state']} | `{sl['branch']}` | "
            f"{sl.get('review_rounds', 0)}/{sl.get('verify_fail_rounds', 0)} | `{sl.get('worktree')}` |"
        )
    if st.get("agents") or st.get("pending_cleanup"):
        lines += ["", "## Paseo child cleanup", ""]
        for aid, record in st.get("agents", {}).items():
            result = record.get("hold") or record.get("archived_at") or "retained"
            lines.append(f"- {record['role']} {aid} ({record.get('slice', 'task')}): {result}")
        if st.get("pending_cleanup"):
            lines.append(f"- Cleanup pending: {st['pending_cleanup']['command']}")
            if st["pending_cleanup"].get("hold"):
                lines.append(f"- Retained: {st['pending_cleanup']['hold']}")
    if st.get("risk"):
        lines += ["", f"Risk: {st['risk']['level']}"]
    if st.get("degradations"):
        lines += ["", "## Same-family decisions (see status --json for evidence)", ""]
        for item in st["degradations"]:
            lines.append(f"- {item['at']} {item['command']} ({item['risk']['level']}): {item['exhausted']} exhausted")
    lines += ["", "## Next legal commands", ""]
    lines += [f"- `{c}`" for c in next_commands(st)] or ["- (none)"]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------


def report_args(parser):
    parser.add_argument("--disclosure")
    for key in ("head", "reviewer-model", "reviewer-agent-id", "report"):
        parser.add_argument("--" + key)
    parser.add_argument("--acceptance-intact", action="store_true")


def _add_integration_commands(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser("resolve-dispute")
    s.add_argument("--slice", required=True)
    s.add_argument("--action", choices=("re-triage", "discard", "user-escalate", "extend"), required=True)
    report_args(s)
    s.add_argument("--replay")
    s.add_argument("--next-step")
    for key in REVIEW_CHECKS:
        if key != "acceptance_intact":
            s.add_argument("--" + key.replace("_", "-"), action="store_true")
    s.add_argument("--reason", required=True)

    s = sub.add_parser("reset-rounds")
    s.add_argument("--slice", required=True)
    s.add_argument("--reason", required=True)

    s = sub.add_parser("integrate")
    s.add_argument("--slice", required=True)
    s.add_argument("--into-worktree")

    s = sub.add_parser("mark-rebased")
    s.add_argument("--slice", required=True)
    s.add_argument("--new-slice-base", required=True)

    s = sub.add_parser("verify-integration")
    s.add_argument("--cmd", required=True)
    report_args(s)
    s.add_argument("--equivalent")


def _add_discovery_commands(sub):
    s = sub.add_parser("triage")
    s.add_argument("--symptom", required=True)
    s.add_argument("--root", required=True)
    s.add_argument("--gear", type=int, choices=(1, 2, 3), required=True)
    s.add_argument("--lenses")
    s.add_argument("--slices")
    s.add_argument("--summary")
    s.add_argument("--same-site-justified")
    s.add_argument("--re-triage", action="store_true")
    s.add_argument("--risk", choices=("unknown", "ordinary", "high"), default="unknown")
    s.add_argument("--risk-reason")
    s.add_argument("--level", choices=("L2", "L3"))
    s.add_argument("--verify-cmd")
    s.add_argument("--verify-entry", action="append", default=[])

    s = sub.add_parser("record-explore")
    s.add_argument("--author-models", required=True)
    s.add_argument("--author-agent-ids")
    s.add_argument("--summary", required=True)

    s = sub.add_parser("record-redteam")
    s.add_argument("--agent-id")
    s.add_argument("--model", required=True)
    s.add_argument("--summary", required=True)
    s.add_argument("--single-family-host", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--disclosure")

    s = sub.add_parser("align")
    s.add_argument("--slices")
    s.add_argument("--verify-cmd")
    s.add_argument("--verify-entry", action="append", default=[])
    s.add_argument("--summary")
    s.add_argument("--auto-authorized", action="store_true")
    s.add_argument("--spike-hypothesis")
    s.add_argument("--spike-samples")
    s.add_argument("--go-criteria")
    s.add_argument("--user-override", help="non-empty reason; may only bypass routing/checkpoint order")

    s = sub.add_parser("record-prereview")
    s.add_argument("--reviewer-a-agent-id")
    s.add_argument("--reviewer-b-agent-id")
    s.add_argument("--reviewer-a-model", required=True)
    s.add_argument("--reviewer-b-model", required=True)
    s.add_argument("--planned-worker-models", required=True)
    s.add_argument("--blockers", type=int, required=True)
    s.add_argument("--single-family-host", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--disclosure")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="flow.py", description="paseo-engineering gatekeeper state machine")
    p.add_argument("--run-dir", help="ledger directory")
    p.add_argument("--task-id", help="task id (ledger at ${PASEO_HOME:-~/.paseo}/runs/<task-id>)")
    p.add_argument("--paseo-home", help="Paseo home; passed as --home to every paseo CLI call")
    sub = p.add_subparsers(dest="command")
    sub.required = True

    s = sub.add_parser("init")
    s.add_argument("--repo", required=True)

    s = sub.add_parser("register-agent")
    s.add_argument("--agent-id", required=True)
    s.add_argument("--server-id", required=True)
    s.add_argument("--role", choices=agent_archive.ROLES, required=True)
    s.add_argument("--slice")

    s = sub.add_parser("finish-agent")
    s.add_argument("--agent-id", required=True)
    s.add_argument("--evidence", required=True)
    s.add_argument("--no-reuse", action="store_true")

    s = sub.add_parser("retry-cleanup")
    s.add_argument("--confirm-update", nargs=2, metavar=("UUID", "UPDATED_AT"))
    s.add_argument("--legacy-backup", nargs=2, metavar=("SLICE", "BRANCH"))

    _add_discovery_commands(sub)
    s = sub.add_parser("isolate")
    s.add_argument("--slice", required=True)
    s.add_argument("--branch", required=True)
    s.add_argument("--kind", choices=KINDS, default="production")
    s.add_argument("--backend", choices=("auto", "paseo", "git"), default="auto")
    s.add_argument("--worktree-dir")
    bg = s.add_mutually_exclusive_group()
    bg.add_argument("--background", dest="background", action="store_true")
    bg.add_argument("--no-background", dest="background", action="store_false")
    s.set_defaults(background=False)
    s.add_argument("--apply-dirty-patch", action="store_true")
    s.add_argument("--user-override", help="non-empty reason; may only bypass routing/checkpoint order")

    s = sub.add_parser("assign-worker")
    s.add_argument("--disclosure")
    s.add_argument("--slice", required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--agent-id")
    s.add_argument("--provider")

    s = sub.add_parser("record-verify-fail")
    s.add_argument("--slice", required=True)
    s.add_argument("--summary", required=True)

    s = sub.add_parser("enter-review")
    s.add_argument("--slice", required=True)
    s.add_argument("--reviewer-model", required=True)
    s.add_argument("--lens", choices=LENSES, default="default")
    s.add_argument("--reviewer-agent-id")
    s.add_argument("--single-family-host", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--disclosure")

    s = sub.add_parser("reopen-review")
    s.add_argument("--slice", required=True)
    s.add_argument("--reason", required=True)

    s = sub.add_parser("record-review")
    s.add_argument("--slice", required=True)
    s.add_argument("--verdict", choices=("PASS", "BLOCKING"), required=True)
    s.add_argument("--blockers", type=int, required=True)
    s.add_argument("--lens", choices=LENSES, default="default")
    s.add_argument("--counterexample")
    s.add_argument("--recurrence", action="store_true")
    s.add_argument("--summary")

    _add_integration_commands(sub)
    s = sub.add_parser("decide-spike")
    s.add_argument("--slice", required=True)
    s.add_argument("--decision", choices=("go", "pivot", "kill"), required=True)
    s.add_argument("--summary", required=True)
    s.add_argument("--slices", help="fresh production slice ids for go (default: <slice>-prod)")

    s = sub.add_parser("discard-slice")
    s.add_argument("--slice", required=True)
    s.add_argument("--reason", required=True)

    s = sub.add_parser("lock-harness")
    s.add_argument("--slice", required=True)
    s.add_argument("--paths", required=True, help="comma-separated frozen harness files/dirs inside worktree")
    s.add_argument("--max-cycles", type=int, default=30)
    s.add_argument("--require-full-verify", action="store_true")
    s.add_argument("--require-formal-spec", action="store_true")

    s = sub.add_parser("record-cycle")
    s.add_argument("--slice", required=True)
    s.add_argument("--verdict", choices=("BASELINE", "KEEP", "DISCARD", "CAUGHT", "CRASH"), required=True)
    s.add_argument("--receipt", required=True)
    s.add_argument("--tier", choices=("mock", "probe", "full"))
    s.add_argument("--hypothesis")

    s = sub.add_parser("with-bench-lock")
    s.add_argument("--timeout", type=int, help="optional wall-clock timeout in seconds")
    s.add_argument("bench_cmd", nargs=argparse.REMAINDER, help="command to run exclusively (after '--')")

    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true")
    return p


HANDLERS = {
    "register-agent": cmd_register_agent,
    "finish-agent": cmd_finish_agent,
    "retry-cleanup": cmd_retry_cleanup,
    "triage": cmd_triage,
    "record-explore": cmd_record_explore,
    "record-redteam": cmd_record_redteam,
    "align": cmd_align,
    "record-prereview": cmd_record_prereview,
    "isolate": cmd_isolate,
    "assign-worker": cmd_assign_worker,
    "lock-harness": cmd_lock_harness,
    "record-cycle": cmd_record_cycle,
    "record-verify-fail": cmd_record_verify_fail,
    "enter-review": cmd_enter_review,
    "record-review": cmd_record_review,
    "reopen-review": cmd_reopen_review,
    "resolve-dispute": cmd_resolve_dispute,
    "reset-rounds": cmd_reset_rounds,
    "integrate": cmd_integrate,
    "mark-rebased": cmd_mark_rebased,
    "verify-integration": cmd_verify_integration,
    "decide-spike": cmd_decide_spike,
    "discard-slice": cmd_discard_slice,
}


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    try:
        if args.command == "with-bench-lock":
            return cmd_with_bench_lock(args)
        run_dir = resolve_run_dir(args)
        ctx = Ctx(run_dir, args.paseo_home)
        if args.command == "init":
            resolve_init_repo(run_dir, args.repo)  # validate before creating anything on disk
        if args.command == "status":
            _assert_not_symlink(run_dir / ".lock", "ledger lock")
            st = load_state(run_dir)  # atomic snapshot, never create a directory or lock
            if args.json:
                print(json.dumps(status_payload(st), indent=2, ensure_ascii=False))
            else:
                print(render_status(st), end="")
            return 0
        with ledger_lock(run_dir):
            if args.command == "init":
                st = cmd_init(ctx, args)
                log_event(st, "init", f"repo={st['repo_root']} head={st['expected_main_head_sha']}")
                save_state(run_dir, st)
                print(f"[flow] OK: ledger initialised at {run_dir} (head {st['expected_main_head_sha'][:12]}, "
                      f"clean={st['main_initially_clean']})")
                return 0
            st = load_state(run_dir)
            if not ctx.paseo_home:
                ctx.paseo_home = st.get("paseo_home")
            try:
                # Universal entry gate: every ledger-mutating command re-verifies the main repo snapshot
                # (HEAD + tracked/staged/untracked content) before anything else, leaving the ledger untouched
                # on mismatch.
                verify_main(st)
                if "primary_identity" in st or st.get("level") == "L2":
                    check_primary_owner(ctx, st)
                elif st.get("agents"):
                    agent_archive.check_coordinator(ctx, st)
                guard_delivery(st, args)
                if st.get("pending_cleanup") and args.command not in ("retry-cleanup", "finish-agent"):
                    raise FlowError("cleanup pending; run retry-cleanup")
                if getattr(args, "single_family_host", False):
                    raise FlowError("--single-family-host REJECTED: provider availability is not quota evidence")
                msg = HANDLERS[args.command](ctx, st, args)
                if ctx.cleanup_slices or (st.get("agents") and args.command == "verify-integration"):
                    st["pending_cleanup"] = {"command": args.command, "slices": ctx.cleanup_slices}
                    log_event(st, args.command, "gates passed; cleanup pending")
                    save_state(ctx.run_dir, st)
                    msg += "; " + drain_agents(ctx, st)
            except agent_archive.Hold as exc:
                raise FlowError(str(exc)) from None
            except FlowError as exc:
                if exc.save:
                    log_event(st, args.command, f"FAILED: {exc}")
                    save_state(run_dir, st)
                raise
            log_event(st, args.command, msg)
            save_state(run_dir, st)
            print(f"[flow] OK: {msg}")
            return 0
    except FlowError as exc:
        print(f"[flow] REJECTED: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
