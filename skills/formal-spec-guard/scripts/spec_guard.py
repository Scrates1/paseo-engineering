#!/usr/bin/env python3
"""Deterministic TLA+ / everystate formal verification & trace conformance gate.

Zero external dependencies (Python 3.8+ standard library only).
Enforces:
  1. Clean safety (-workers auto) & liveness (single-worker) model checking with
     minimum distinct-state floors (blocks vacuous 0-state Init specs).
  2. Exact-property broken-mutation checks (exit code + status + violated property
     name, blocking accidental TypeOK false-positives).
  3. Runtime trace conformance (everystate conform) with ignored == 0, minimum step
     counts, 100% required-action coverage, and optional PID-isolated temp traces.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

EXIT_GATE = 2
EXIT_TOOL_MISSING = 127


class SpecGuardError(Exception):
    """Raised when a formal verification contract or input check fails."""

    def __init__(self, message: str, code: int = EXIT_GATE) -> None:
        super().__init__(message)
        self.code = code


def write_text_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    if path.is_symlink():
        raise SpecGuardError(f"refusing to overwrite symlinked file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def find_everystate(explicit: Optional[str] = None) -> Optional[str]:
    if explicit:
        cand = Path(explicit).expanduser()
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand.resolve())
        found = shutil.which(explicit)
        return found
    found = shutil.which("everystate")
    if found:
        return found
    home = Path.home()
    for rel in (".local/bin/everystate", ".cargo/bin/everystate"):
        cand = home / rel
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def require_everystate(explicit: Optional[str] = None) -> str:
    binary = find_everystate(explicit)
    if not binary:
        raise SpecGuardError(
            "everystate binary not found on PATH (checked PATH, ~/.local/bin, ~/.cargo/bin)",
            code=EXIT_TOOL_MISSING,
        )
    return binary


def resolve_contained_file(repo_root: Path, rel_or_abs: str, label: str) -> Path:
    root = repo_root.resolve()
    raw = Path(rel_or_abs)
    cand = raw if raw.is_absolute() else (root / raw)
    if cand.is_symlink():
        raise SpecGuardError(f"refusing symlinked {label}: {rel_or_abs}")
    resolved = cand.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise SpecGuardError(f"{label} escapes repository root ({root}): {rel_or_abs}") from exc
    if not resolved.is_file():
        raise SpecGuardError(f"{label} not found: {rel_or_abs}")
    return resolved


def parse_last_json_line(output: str) -> Dict[str, Any]:
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{") and ln.endswith("}"):
            try:
                parsed = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return {}


def run_everystate_cmd(cmd: Sequence[str], cwd: Path, timeout_sec: int) -> Tuple[int, str, Dict[str, Any]]:
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1, timeout_sec),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SpecGuardError(f"command timed out after {timeout_sec}s: {' '.join(cmd)}") from exc
    except OSError as exc:
        raise SpecGuardError(f"failed to execute {' '.join(cmd)}: {exc}") from exc
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
    payload = parse_last_json_line(combined)
    return proc.returncode, combined, payload


def verify_clean_entry(
    binary: str,
    repo_root: Path,
    entry: Dict[str, Any],
    timeout_sec: int,
) -> Dict[str, Any]:
    label = str(entry.get("label") or entry.get("config") or "clean-spec")
    spec_path = resolve_contained_file(repo_root, str(entry["spec"]), "TLA+ spec")
    cfg_path = resolve_contained_file(repo_root, str(entry["config"]), "TLA+ config")
    mode = str(entry.get("mode") or "safety").strip().lower()
    if mode not in ("safety", "liveness"):
        raise SpecGuardError(f"invalid mode {mode!r} in {label}; expected 'safety' or 'liveness'")
    min_distinct = int(entry.get("minDistinctStates", 1))

    cmd: List[str] = [binary, "-json"]
    # everystate liveness checking requires single-worker mode; safety can fan out across cores.
    if mode == "safety":
        cmd.extend(["-workers", "auto"])
    cmd.extend(["-config", str(cfg_path), str(spec_path)])

    t0 = time.monotonic()
    rc, raw_out, payload = run_everystate_cmd(cmd, repo_root, timeout_sec)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if rc != 0:
        raise SpecGuardError(f"clean spec [{label}] failed with exit {rc}: {raw_out.strip()}")
    distinct = int(payload.get("distinct", 0) or 0)
    if distinct < min_distinct:
        raise SpecGuardError(
            f"clean spec [{label}] explored only {distinct} distinct state(s) "
            f"(minimum {min_distinct}); check Init predicate for vacuous pass"
        )
    return {
        "label": label,
        "mode": mode,
        "status": "pass",
        "distinct": distinct,
        "depth": payload.get("depth"),
        "elapsedMs": elapsed_ms,
    }


def verify_mutation_entry(
    binary: str,
    repo_root: Path,
    entry: Dict[str, Any],
    timeout_sec: int,
) -> Dict[str, Any]:
    label = str(entry.get("label") or entry.get("config") or "broken-mutation")
    spec_path = resolve_contained_file(repo_root, str(entry["spec"]), "TLA+ spec")
    cfg_path = resolve_contained_file(repo_root, str(entry["config"]), "broken TLA+ config")
    want_rc = int(entry.get("expectedExitCode", 12))
    want_status = str(entry.get("expectedStatus", "invariant")).strip()
    want_prop = str(entry.get("expectedProperty") or "").strip()
    if want_status in ("invariant", "liveness") and not want_prop:
        raise SpecGuardError(
            f"broken mutation [{label}] with expectedStatus={want_status!r} must declare 'expectedProperty' "
            "to prevent accidental TypeOK false-positives"
        )

    cmd = [binary, "-json", "-config", str(cfg_path), str(spec_path)]
    t0 = time.monotonic()
    rc, raw_out, payload = run_everystate_cmd(cmd, repo_root, timeout_sec)
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    got_status = str(payload.get("status") or "")
    got_prop = str(payload.get("name") or "")
    if rc != want_rc or got_status != want_status:
        raise SpecGuardError(
            f"broken mutation [{label}] expected rc={want_rc} status={want_status!r}, "
            f"got rc={rc} status={got_status!r} ({raw_out.strip()})"
        )
    if want_prop and got_prop != want_prop:
        raise SpecGuardError(
            f"broken mutation [{label}] caught WRONG property {got_prop!r} "
            f"(expected {want_prop!r}); target invariant may still be vacuous"
        )
    return {
        "label": label,
        "status": "caught",
        "exitCode": rc,
        "violationStatus": got_status,
        "violatedProperty": got_prop,
        "depth": payload.get("depth"),
        "elapsedMs": elapsed_ms,
    }


def parse_trace_file(trace_path: Path) -> Tuple[int, List[str]]:
    if trace_path.is_symlink() or not trace_path.is_file():
        raise SpecGuardError(f"trace file missing or symlinked: {trace_path}")
    raw_lines = [ln.strip() for ln in trace_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if len(raw_lines) < 2:
        raise SpecGuardError(
            f"trace {trace_path} has {len(raw_lines)} line(s); need initial state plus >= 1 transition"
        )
    actions: List[str] = []
    for idx, ln in enumerate(raw_lines, start=1):
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError as exc:
            raise SpecGuardError(f"invalid JSON at {trace_path}:{idx}: {exc}") from exc
        if not isinstance(obj, dict) or not isinstance(obj.get("state"), dict):
            raise SpecGuardError(f"line {idx} in {trace_path} must be an object containing a 'state' object")
        act = obj.get("action")
        if isinstance(act, str) and act.strip():
            actions.append(act.strip())
    return len(raw_lines), actions


def verify_trace_conformance(
    binary: str,
    repo_root: Path,
    *,
    spec_rel: str,
    cfg_rel: str,
    trace_path: Path,
    required_actions: Sequence[str],
    timeout_sec: int,
) -> Dict[str, Any]:
    spec_path = resolve_contained_file(repo_root, spec_rel, "TLA+ spec")
    cfg_path = resolve_contained_file(repo_root, cfg_rel, "TLA+ config")
    line_count, seen_actions = parse_trace_file(trace_path)

    missing_actions = [a for a in required_actions if a not in seen_actions]
    if missing_actions:
        raise SpecGuardError(
            f"trace {trace_path} missing required action(s): {', '.join(missing_actions)} "
            f"(observed: {', '.join(sorted(set(seen_actions))) or 'none'})"
        )

    cmd = [binary, "conform", "-json", "-config", str(cfg_path), "-trace", str(trace_path), str(spec_path)]
    t0 = time.monotonic()
    rc, raw_out, payload = run_everystate_cmd(cmd, repo_root, timeout_sec)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    got_status = str(payload.get("status") or "")
    if rc != 0 or got_status != "conforms":
        raise SpecGuardError(
            f"trace conformance failed (rc={rc}, status={got_status!r}): {raw_out.strip()}"
        )
    ignored = int(payload.get("ignored", 0) or 0)
    if ignored != 0:
        raise SpecGuardError(
            f"trace conformance ignored {ignored} step(s); every emitted step must map cleanly to the spec"
        )
    candidates = int(payload.get("candidates", 1) or 0)
    if candidates < 1:
        raise SpecGuardError("trace conformance finished with 0 matching state candidates")
    return {
        "status": "conforms",
        "traceLines": line_count,
        "observedActions": sorted(set(seen_actions)),
        "ignored": ignored,
        "candidates": candidates,
        "elapsedMs": elapsed_ms,
    }


def run_trace_producer_with_temp(
    producer_cmd: str,
    repo_root: Path,
    timeout_sec: int,
) -> Tuple[Path, str]:
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"spec-guard-{os.getpid()}-"))
    trace_file = tmp_dir / "trace.jsonl"
    env = dict(os.environ)
    env["SPEC_GUARD_TRACE_PATH"] = str(trace_file)
    try:
        proc = subprocess.run(
            producer_cmd,
            shell=True,
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1, timeout_sec),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise SpecGuardError(f"trace producer timed out after {timeout_sec}s: {producer_cmd}") from exc
    if proc.returncode != 0:
        out = (proc.stderr or proc.stdout or "").strip()
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise SpecGuardError(f"trace producer failed (exit {proc.returncode}): {out}")
    return trace_file, str(tmp_dir)


def load_manifest(manifest_path: Path) -> Dict[str, Any]:
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise SpecGuardError(f"manifest missing or symlinked: {manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpecGuardError(f"invalid JSON in {manifest_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SpecGuardError(f"manifest root must be a JSON object: {manifest_path}")
    specs = data.get("specs")
    mutations = data.get("brokenMutations")
    if not isinstance(specs, list) or not specs:
        raise SpecGuardError("manifest must contain a non-empty 'specs' array")
    if not isinstance(mutations, list) or not mutations:
        raise SpecGuardError(
            "manifest must contain a non-empty 'brokenMutations' array (never trust a spec without mutation guards)"
        )
    return data


def cmd_doctor(args: argparse.Namespace) -> int:
    binary = find_everystate(args.everystate)
    if not binary:
        payload = {
            "ok": False,
            "everystate": None,
            "hint": "Install everystate onto PATH or ~/.local/bin before running formal-spec-guard.",
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"[spec-guard] MISSING: {payload['hint']}", file=sys.stderr)
        return EXIT_TOOL_MISSING
    rc, out, _ = run_everystate_cmd([binary, "--version"], Path.cwd(), 5)
    version = out.strip().splitlines()[0] if out.strip() else ("unknown" if rc != 0 else "everystate")
    payload = {"ok": True, "everystate": binary, "version": version}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"[spec-guard] OK: {binary} ({version})")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo).expanduser().resolve()
    manifest_path = resolve_contained_file(repo_root, args.manifest, "spec-guard manifest")
    manifest = load_manifest(manifest_path)
    binary = require_everystate(args.everystate)
    timeout_sec = int(args.timeout)

    spec_results = [verify_clean_entry(binary, repo_root, item, timeout_sec) for item in manifest["specs"]]
    mut_results = [verify_mutation_entry(binary, repo_root, item, timeout_sec) for item in manifest["brokenMutations"]]

    trace_results: List[Dict[str, Any]] = []
    for tr in manifest.get("traces") or []:
        cleanup_dir: Optional[str] = None
        try:
            if tr.get("producerCmd"):
                trace_path, cleanup_dir = run_trace_producer_with_temp(str(tr["producerCmd"]), repo_root, timeout_sec)
            else:
                trace_path = resolve_contained_file(repo_root, str(tr["trace"]), "trace JSONL")
            res = verify_trace_conformance(
                binary,
                repo_root,
                spec_rel=str(tr["spec"]),
                cfg_rel=str(tr["config"]),
                trace_path=trace_path,
                required_actions=list(tr.get("requiredActions") or []),
                timeout_sec=timeout_sec,
            )
            res["label"] = str(tr.get("label") or tr["spec"])
            trace_results.append(res)
        finally:
            if cleanup_dir:
                shutil.rmtree(cleanup_dir, ignore_errors=True)

    summary = {"ok": True, "specs": spec_results, "brokenMutations": mut_results, "traces": trace_results}
    if args.out:
        out_path = (repo_root / args.out) if not Path(args.out).is_absolute() else Path(args.out)
        write_text_atomic(out_path, json.dumps(summary, indent=2) + "\n")
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"[spec-guard] PASS: {len(spec_results)} spec(s), "
            f"{len(mut_results)} broken mutation(s) caught, {len(trace_results)} trace(s) conformed."
        )
    return 0


def cmd_verify_trace(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo).expanduser().resolve()
    binary = require_everystate(args.everystate)
    required = [x.strip() for x in (args.required_actions or "").split(",") if x.strip()]
    cleanup_dir: Optional[str] = None
    try:
        if args.producer_cmd:
            trace_path, cleanup_dir = run_trace_producer_with_temp(args.producer_cmd, repo_root, args.timeout)
        else:
            if not args.trace:
                raise SpecGuardError("pass either --trace <path> or --producer-cmd <cmd>")
            trace_path = resolve_contained_file(repo_root, args.trace, "trace JSONL")
        res = verify_trace_conformance(
            binary,
            repo_root,
            spec_rel=args.spec,
            cfg_rel=args.config,
            trace_path=trace_path,
            required_actions=required,
            timeout_sec=args.timeout,
        )
    finally:
        if cleanup_dir:
            shutil.rmtree(cleanup_dir, ignore_errors=True)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"[spec-guard] CONFORMS: {res['traceLines']} line(s), "
            f"actions={','.join(res['observedActions'])}, ignored=0"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="spec_guard.py", description="TLA+ / everystate formal verification gate")
    p.add_argument("--everystate", help="explicit path to everystate binary")
    sub = p.add_subparsers(dest="command")
    sub.required = True

    s = sub.add_parser("doctor", help="check everystate binary availability")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("verify", help="verify clean specs, exact-property broken mutations, and optional traces")
    s.add_argument("--repo", default=".")
    s.add_argument("--manifest", default="specs/spec-guard.json")
    s.add_argument("--timeout", type=int, default=30)
    s.add_argument("--out", help="optional path to write JSON verification receipt")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("verify-trace", help="verify runtime JSONL trace conformance with action coverage")
    s.add_argument("--repo", default=".")
    s.add_argument("--spec", required=True)
    s.add_argument("--config", required=True)
    s.add_argument("--trace", help="path to existing trace.jsonl inside repo")
    s.add_argument("--producer-cmd", help="command that writes trace to $SPEC_GUARD_TRACE_PATH")
    s.add_argument("--required-actions", help="comma-separated TLA+ action names required in trace")
    s.add_argument("--timeout", type=int, default=30)
    s.add_argument("--json", action="store_true")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "doctor":
            return cmd_doctor(args)
        if args.command == "verify":
            return cmd_verify(args)
        return cmd_verify_trace(args)
    except SpecGuardError as exc:
        print(f"[spec-guard] REJECTED: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
