#!/usr/bin/env python3
"""Bounded Autoresearch cycle runner, calibrator, interleaved A/B verifier & safe rollback engine.

Zero external dependencies (Python 3.8+ standard library only).
Key guarantees:
  1. Single shared monotonic cycle wall-clock budget (no 4x stage timeout multiplication)
     with process-group + Linux /proc job-tag orphan cleanup.
  2. Atomic fallback receipt emission on every failure, timeout, or post-output crash
     (exit != 0 overrides stdout JSON so crashing binaries never pass; stale latest.md
     is always overwritten).
  3. Strict tier isolation ('mock' | 'probe' | 'full') and frozen-harness SHA-256 check.
  4. Host-wide advisory benchmark mutex (~/.paseo/locks/heavy-bench.lock).
  5. Safe 'decide' rollback: archives failed diff patch + appends negative finding to
     docs/autoresearch-history.md BEFORE cleaning only editablePaths (tracked + untracked).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

EXIT_GATE = 2
TIERS = ("mock", "probe", "full")
VERDICTS = ("KEEP", "DISCARD", "CAUGHT")


class AutoresearchError(Exception):
    """Raised when a harness rule, frozen-path lock, or guard metric is violated."""

    def __init__(self, message: str, code: int = EXIT_GATE) -> None:
        super().__init__(message)
        self.code = code


def now_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")


def write_text_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    if path.is_symlink():
        raise AutoresearchError(f"refusing to overwrite symlinked file: {path}")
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


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def resolve_inside_repo(repo_root: Path, rel_path: str) -> Path:
    root = repo_root.resolve()
    cand = root / rel_path
    if cand.is_symlink():
        raise AutoresearchError(f"refusing symlinked path inside harness: {rel_path}")
    resolved = cand.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise AutoresearchError(f"path escapes repository root ({root}): {rel_path}") from exc
    return resolved


def compute_paths_manifest(repo_root: Path, rel_paths: Sequence[str]) -> Tuple[str, Dict[str, str]]:
    root = repo_root.resolve()
    entries: Dict[str, str] = {}
    for raw in sorted(set(p.strip() for p in rel_paths if p.strip())):
        target = resolve_inside_repo(root, raw)
        if not target.exists():
            raise AutoresearchError(f"frozen path does not exist: {raw}")
        if target.is_file():
            rel = target.relative_to(root).as_posix()
            entries[rel] = sha256_file(target)
        elif target.is_dir():
            for child in sorted(target.rglob("*")):
                if ".git" in child.parts or "__pycache__" in child.parts:
                    continue
                if child.is_symlink():
                    raise AutoresearchError(f"refusing symlink inside frozen directory: {child}")
                if child.is_file():
                    rel = child.relative_to(root).as_posix()
                    entries[rel] = sha256_file(child)
    if not entries:
        raise AutoresearchError("frozen paths resolved to 0 files")
    canonical = "\n".join(f"{k}:{v}" for k, v in sorted(entries.items()))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return digest, entries


@contextlib.contextmanager
def host_bench_lock(paseo_home: Optional[str] = None) -> Iterator[None]:
    base = Path(paseo_home or os.environ.get("PASEO_HOME") or (Path.home() / ".paseo")).expanduser()
    lock_dir = base / "locks"
    if lock_dir.is_symlink():
        raise AutoresearchError(f"refusing symlinked lock directory: {lock_dir}")
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / "heavy-bench.lock"
    if lock_file.is_symlink():
        raise AutoresearchError(f"refusing symlinked benchmark lock file: {lock_file}")
    if fcntl is None and msvcrt is None:  # pragma: no cover
        yield
        return
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(lock_file), flags, 0o600)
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


def _find_tagged_linux_pids(job_id: str) -> List[int]:
    proc_root = Path("/proc")
    if os.name == "nt" or not proc_root.is_dir():
        return []
    needle = f"AUTORESEARCH_JOB_ID={job_id}".encode("utf-8")
    my_uid = os.getuid()
    my_pid = os.getpid()
    pids: List[int] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            if entry.stat().st_uid != my_uid:
                continue
            raw_env = (entry / "environ").read_bytes()
        except OSError:
            continue
        if needle in raw_env.split(b"\x00"):
            pids.append(pid)
    return pids


def _terminate_job_processes(proc: Any, job_id: str) -> None:
    if os.name == "nt":  # pragma: no cover
        with contextlib.suppress(OSError):
            proc.kill()
        return
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    for pid in _find_tagged_linux_pids(job_id):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _find_tagged_linux_pids(job_id):
            return
        time.sleep(0.05)
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    for pid in _find_tagged_linux_pids(job_id):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def run_bounded_stage(
    cmd: str,
    cwd: Path,
    budget_sec: float,
    job_id: str,
) -> Tuple[int, str, bool]:
    if budget_sec <= 0.2:
        return 124, "cycle wall-clock budget exhausted before stage start", True
    env = dict(os.environ)
    env["AUTORESEARCH_JOB_ID"] = job_id
    popen_kwargs: Dict[str, Any] = {
        "shell": True,
        "cwd": str(cwd),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kwargs)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=budget_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        _terminate_job_processes(proc, job_id)
        out, err = proc.communicate()
    finally:
        if os.name != "nt" and _find_tagged_linux_pids(job_id):
            _terminate_job_processes(proc, job_id)
    combined = "\n".join(part for part in (out, err) if part)
    rc = 124 if timed_out else int(proc.returncode or 0)
    return rc, combined, timed_out


def git_info(repo_root: Path) -> Tuple[str, bool]:
    rev_proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    commit = rev_proc.stdout.strip() if rev_proc.returncode == 0 else "nogit"
    st_proc = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    dirty = bool(st_proc.stdout.strip()) if st_proc.returncode == 0 else False
    return commit, dirty


def parse_bench_json(output: str) -> Dict[str, Any]:
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{") and ln.endswith("}"):
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
    try:
        obj = json.loads(output.strip())
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    raise AutoresearchError("benchmark command did not emit a valid JSON object on stdout")


def load_config(repo_root: Path, config_rel: str) -> Dict[str, Any]:
    cfg_path = resolve_inside_repo(repo_root, config_rel)
    if not cfg_path.is_file():
        raise AutoresearchError(f"autoresearch config not found: {config_rel}")
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AutoresearchError(f"invalid JSON in {config_rel}: {exc}") from exc
    if not isinstance(cfg, dict):
        raise AutoresearchError(f"{config_rel} root must be a JSON object")
    return cfg


def write_receipt_pair(repo_root: Path, receipt_rel: str, payload: Dict[str, Any]) -> Path:
    receipt_path = resolve_inside_repo(repo_root, receipt_rel)
    latest_path = resolve_inside_repo(repo_root, "results/latest.md")
    write_text_atomic(receipt_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")

    tier = payload["tier"]
    claim_note = (
        "ELIGIBLE (full end-to-end tier)"
        if payload["full_claim_eligible"]
        else f"NOT ELIGIBLE ({tier} tier — never report as full end-to-end throughput)"
    )
    gates = payload["gates"]
    md_lines = [
        f"# Latest Autoresearch Cycle (`{payload['timestamp']}`)",
        "",
        f"- **Overall Status**: **{payload['overall_status'].upper()}**"
        + (f" (`{payload['fail_reason']}`)" if payload.get("fail_reason") else ""),
        f"- **Tier**: `{tier}` — Full-claim status: **{claim_note}**",
        f"- **Git Commit**: `{payload['git_commit']}` (dirty: `{payload['git_dirty']}`)",
        f"- **Timed Out**: `{payload['timed_out']}` (`{payload['elapsed_ms']} ms` / cap `{payload['timeout_sec'] * 1000} ms`)",
        f"- **Gates**: build=`{gates['build']}`, formal_spec=`{gates['formal_spec']}`, "
        f"test=`{gates['test']}`, benchmark=`{gates['benchmark']}`",
        f"- **Receipt**: `{receipt_rel}`",
    ]
    write_text_atomic(latest_path, "\n".join(md_lines) + "\n")
    return receipt_path


def _select_bench_cmd(cfg: Dict[str, Any], tier: str) -> str:
    key_map = {"mock": "mockBenchCmd", "probe": "probeBenchCmd", "full": "fullBenchCmd"}
    cmd = str(cfg.get(key_map[tier]) or cfg.get("benchCmd") or "").strip()
    if not cmd and tier != "mock":
        raise AutoresearchError(f"no benchmark command configured for tier={tier!r} in autoresearch config")
    return cmd


def _verify_frozen_lock_if_set(repo_root: Path, cfg: Dict[str, Any]) -> Optional[str]:
    frozen_paths = cfg.get("frozenPaths") or []
    if not frozen_paths:
        return None
    digest, _ = compute_paths_manifest(repo_root, frozen_paths)
    expected = cfg.get("expectedFrozenSha256")
    if expected and digest != expected:
        raise AutoresearchError(
            f"frozen harness tampered: expected SHA-256 {expected[:16]}..., got {digest[:16]}..."
        )
    return digest


def cmd_run(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo).expanduser().resolve()
    cfg = load_config(repo_root, args.config)
    tier = args.tier
    cap_sec = int(args.timeout or cfg.get("cycleTimeoutSec", 60))
    if cap_sec < 1 or cap_sec > 600:
        raise AutoresearchError(f"cycle timeout must be in 1..600s (got {cap_sec})")

    stamp = now_stamp()
    job_id = f"ar-{stamp}-{os.getpid()}"
    receipt_rel = f"results/cycle-{stamp}.json"
    t0 = time.monotonic()
    deadline = t0 + cap_sec
    git_commit, git_dirty = git_info(repo_root)

    gates = {"build": "not_run", "formal_spec": "not_run", "test": "not_run", "benchmark": "not_run"}
    payload: Dict[str, Any] = {
        "timestamp": stamp,
        "label": args.label,
        "tier": tier,
        "git_commit": git_commit,
        "git_dirty": git_dirty,
        "overall_status": "fail",
        "timed_out": False,
        "fail_reason": "",
        "timeout_sec": cap_sec,
        "elapsed_ms": 0,
        "gates": gates,
        "full_claim_eligible": False,
        "unvalidated": [] if tier == "full" else ["end_to_end_full_tier"],
        "metrics": {},
        "probe_metrics": {},
        "full_metrics": {},
        "frozen_manifest_sha256": None,
    }

    try:
        payload["frozen_manifest_sha256"] = _verify_frozen_lock_if_set(repo_root, cfg)
        if args.require_clean and git_dirty:
            raise AutoresearchError("working tree is dirty (--require-clean requires committed candidate)")

        stage_plan = [
            ("build", str(cfg.get("buildCmd") or "").strip(), True),
            ("formal_spec", str(cfg.get("specCmd") or "").strip(), False),
            ("test", str(cfg.get("testCmd") or "").strip(), True),
        ]
        for gate_name, cmd_str, mandatory in stage_plan:
            if not cmd_str:
                if mandatory:
                    raise AutoresearchError(f"mandatory '{gate_name}' command missing in {args.config} (vacuous pass blocked)")
                gates[gate_name] = "skipped"
                continue
            rc, out, to_flag = run_bounded_stage(cmd_str, repo_root, deadline - time.monotonic(), job_id)
            if rc != 0:
                gates[gate_name] = "timeout" if to_flag else "fail"
                payload["timed_out"] = to_flag
                payload["fail_reason"] = f"{gate_name}_timeout" if to_flag else f"{gate_name}_failed"
                payload["stage_error_tail"] = out.strip()[-600:]
                return EXIT_GATE
            gates[gate_name] = "pass"

        bench_cmd = _select_bench_cmd(cfg, tier)
        if not bench_cmd:
            gates["benchmark"] = "skipped"
        else:
            with host_bench_lock(args.paseo_home):
                rc, out, to_flag = run_bounded_stage(bench_cmd, repo_root, deadline - time.monotonic(), job_id)
            if rc != 0:
                # Anti-spoofing: even if stdout had valid JSON before crashing on teardown (e.g. SIGSEGV 139),
                # non-zero exit strictly forces failure and strips full_claim_eligible.
                gates["benchmark"] = "timeout" if to_flag else "crash"
                payload["timed_out"] = to_flag
                payload["fail_reason"] = "benchmark_timeout" if to_flag else f"benchmark_exit_{rc}"
                payload["stage_error_tail"] = out.strip()[-600:]
                return EXIT_GATE
            metrics = parse_bench_json(out)
            gates["benchmark"] = "pass"
            payload["metrics"] = metrics
            if tier == "full":
                payload["full_metrics"] = metrics
                payload["full_claim_eligible"] = True
            elif tier == "probe":
                payload["probe_metrics"] = metrics

        post_digest = _verify_frozen_lock_if_set(repo_root, cfg)
        if post_digest != payload["frozen_manifest_sha256"]:
            raise AutoresearchError("frozen harness changed during cycle execution")
        payload["overall_status"] = "pass"
        return 0
    except AutoresearchError as exc:
        payload["fail_reason"] = str(exc)
        return exc.code
    finally:
        payload["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
        write_receipt_pair(repo_root, receipt_rel, payload)
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            status_up = payload["overall_status"].upper()
            print(f"[autoresearch] {status_up} ({tier}): {receipt_rel} ({payload['elapsed_ms']} ms)")


def cmd_calibrate(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo).expanduser().resolve()
    cfg = load_config(repo_root, args.config)
    tier = args.tier
    bench_cmd = _select_bench_cmd(cfg, tier)
    metric_key = args.metric or str((cfg.get("coEqualMetrics") or [""])[0]).strip()
    if not metric_key:
        raise AutoresearchError("specify --metric <key> or configure 'coEqualMetrics' in autoresearch config")
    trials = max(3, int(args.trials))
    frozen_sha = _verify_frozen_lock_if_set(repo_root, cfg)

    samples: List[float] = []
    durations_ms: List[int] = []
    with host_bench_lock(args.paseo_home):
        for idx in range(trials):
            t0 = time.monotonic()
            rc, out, to_flag = run_bounded_stage(bench_cmd, repo_root, float(args.timeout), f"cal-{idx}-{os.getpid()}")
            dt_ms = int((time.monotonic() - t0) * 1000)
            if rc != 0:
                raise AutoresearchError(f"calibration trial #{idx + 1} failed (rc={rc}, timeout={to_flag})")
            data = parse_bench_json(out)
            if metric_key not in data:
                raise AutoresearchError(f"metric {metric_key!r} missing from benchmark JSON output")
            samples.append(float(data[metric_key]))
            durations_ms.append(dt_ms)

    med = statistics.median(samples)
    spread_pct = ((max(samples) - min(samples)) / abs(med) * 100.0) if med != 0 else 0.0
    noise_floor_pct = round(max(2.0, 2.0 * spread_pct), 2)
    thermal_drift = len(samples) >= 3 and med != 0 and ((samples[0] - samples[-1]) / abs(med) * 100.0) > 6.0
    short_trial_warn = min(durations_ms) < 250

    report = {
        "timestamp": now_stamp(),
        "tier": tier,
        "metric": metric_key,
        "trials": trials,
        "samples": samples,
        "median": med,
        "spreadPct": round(spread_pct, 3),
        "recommendedNoiseFloorPct": noise_floor_pct,
        "minTrialDurationMs": min(durations_ms),
        "shortTrialTimerHazard": short_trial_warn,
        "thermalDriftWarning": thermal_drift,
        "frozenManifestSha256": frozen_sha,
    }
    cal_path = resolve_inside_repo(repo_root, "results/calibration.json")
    write_text_atomic(cal_path, json.dumps(report, indent=2) + "\n")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[autoresearch] CALIBRATED {metric_key}: median={med}, spread={report['spreadPct']}%, "
            f"noiseFloor={noise_floor_pct}%, thermalDrift={thermal_drift}"
        )
    return 0


def _check_guard_metrics(cfg: Dict[str, Any], metrics: Dict[str, Any]) -> Optional[str]:
    guards = cfg.get("guardMetrics") or {}
    if not isinstance(guards, dict):
        return None
    for key, rule in guards.items():
        if key not in metrics:
            return f"guard metric {key!r} missing from receipt"
        val = metrics[key]
        if isinstance(rule, dict):
            if "min" in rule and float(val) < float(rule["min"]):
                return f"guard metric {key}={val} fell below min {rule['min']}"
            if "max" in rule and float(val) > float(rule["max"]):
                return f"guard metric {key}={val} exceeded max {rule['max']}"
            if "equals" in rule and val != rule["equals"]:
                return f"guard metric {key}={val!r} != expected {rule['equals']!r}"
    return None


def _archive_and_clean_editable(repo_root: Path, editable_paths: Sequence[str], stamp: str) -> Optional[str]:
    targets = [p.strip() for p in editable_paths if p.strip()]
    if not targets:
        raise AutoresearchError("editablePaths must be configured in autoresearch.json for safe rollback")
    for rel in targets:
        resolve_inside_repo(repo_root, rel)

    diff_proc = subprocess.run(
        ["git", "diff", "HEAD", "--"] + targets,
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    patch_rel: Optional[str] = None
    if diff_proc.stdout.strip():
        patch_rel = f"results/discarded-{stamp}.patch"
        write_text_atomic(resolve_inside_repo(repo_root, patch_rel), diff_proc.stdout)

    subprocess.run(["git", "checkout", "--"] + targets, cwd=str(repo_root), check=True)
    subprocess.run(["git", "clean", "-fd", "--"] + targets, cwd=str(repo_root), check=True)
    return patch_rel


def _append_history_entry(repo_root: Path, history_rel: str, line: str) -> None:
    hist_path = resolve_inside_repo(repo_root, history_rel)
    existing = hist_path.read_text(encoding="utf-8") if hist_path.is_file() else "# Autoresearch History\n\n"
    if not existing.endswith("\n"):
        existing += "\n"
    write_text_atomic(hist_path, existing + line + "\n")


def cmd_decide(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo).expanduser().resolve()
    cfg = load_config(repo_root, args.config)
    _verify_frozen_lock_if_set(repo_root, cfg)

    receipt_path = resolve_inside_repo(repo_root, args.receipt)
    if not receipt_path.is_file():
        raise AutoresearchError(f"receipt not found: {args.receipt}")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    verdict = args.verdict
    lesson = args.lesson.strip()
    if verdict == "KEEP":
        if receipt.get("overall_status") != "pass":
            raise AutoresearchError("cannot KEEP a cycle whose overall_status is not 'pass'")
        guard_err = _check_guard_metrics(cfg, receipt.get("metrics") or {})
        if guard_err:
            verdict = "CAUGHT"
            lesson = f"[AUTO-DOWNGRADED: {guard_err}] {lesson}"

    stamp = str(receipt.get("timestamp") or now_stamp())
    history_rel = str(cfg.get("historyFile") or "docs/autoresearch-history.md")
    patch_rel: Optional[str] = None
    if verdict in ("DISCARD", "CAUGHT"):
        editable = cfg.get("editablePaths") or []
        # Archive diff + log negative finding BEFORE cleaning editablePaths so evidence is never lost.
        patch_rel = _archive_and_clean_editable(repo_root, editable, stamp)

    patch_note = f" (patch: `{patch_rel}`)" if patch_rel else ""
    entry_line = (
        f"- **{verdict}** [`{stamp}`] (`{args.receipt}`{patch_note}) — "
        f"*Hypothesis*: {args.hypothesis.strip()} | *Finding*: {lesson}"
    )
    _append_history_entry(repo_root, history_rel, entry_line)

    out = {"verdict": verdict, "receipt": args.receipt, "archivedPatch": patch_rel, "historyFile": history_rel}
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"[autoresearch] DECIDED {verdict}: logged to {history_rel}" + (f", reverted editablePaths" if verdict != "KEEP" else ""))
    return 0


def cmd_ab(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo).expanduser().resolve()
    pairs = max(2, int(args.pairs))
    metric = args.metric.strip()
    det_key = (args.determinism_key or "").strip()

    a_vals: List[float] = []
    b_vals: List[float] = []
    det_values: List[Any] = []
    order: List[str] = []

    with host_bench_lock(args.paseo_home):
        for idx in range(pairs):
            for arm_label, cmd_str, sink in (("A", args.cmd_a, a_vals), ("B", args.cmd_b, b_vals)):
                order.append(f"{arm_label}{idx + 1}")
                rc, out, to_flag = run_bounded_stage(cmd_str, repo_root, float(args.timeout), f"ab-{arm_label}{idx + 1}-{os.getpid()}")
                if rc != 0:
                    raise AutoresearchError(f"A/B arm {arm_label}{idx + 1} failed (rc={rc}, timeout={to_flag})")
                obj = parse_bench_json(out)
                if metric not in obj:
                    raise AutoresearchError(f"metric {metric!r} missing in {arm_label}{idx + 1}")
                sink.append(float(obj[metric]))
                if det_key:
                    det_values.append(obj.get(det_key))

    deterministic = (len(set(json.dumps(v, sort_keys=True) for v in det_values)) <= 1) if det_key else True
    med_a = statistics.median(a_vals)
    med_b = statistics.median(b_vals)
    higher_better = not args.lower_is_better
    raw_delta_pct = ((med_b - med_a) / abs(med_a) * 100.0) if med_a != 0 else 0.0
    gain_pct = raw_delta_pct if higher_better else -raw_delta_pct
    noise_floor = float(args.noise_floor_pct)
    decision = "LAND" if (deterministic and gain_pct >= noise_floor) else "REJECT_FOR_LANDING"

    stamp = now_stamp()
    report = {
        "timestamp": stamp,
        "interleavedOrder": order,
        "metric": metric,
        "higherIsBetter": higher_better,
        "armA": {"samples": a_vals, "median": med_a, "binarySha256": sha256_file(Path(args.bin_a)) if args.bin_a else None},
        "armB": {"samples": b_vals, "median": med_b, "binarySha256": sha256_file(Path(args.bin_b)) if args.bin_b else None},
        "gainPct": round(gain_pct, 3),
        "noiseFloorPct": noise_floor,
        "determinismMatch": deterministic,
        "decision": decision,
    }
    ab_rel = f"results/ab-{stamp}.json"
    write_text_atomic(resolve_inside_repo(repo_root, ab_rel), json.dumps(report, indent=2) + "\n")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"[autoresearch] A/B {decision}: gain={report['gainPct']}% (floor {noise_floor}%), receipt={ab_rel}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="autoresearch_tool.py", description="Bounded Autoresearch runner & safe rollback engine")
    p.add_argument("--paseo-home", help="override Paseo home directory for host benchmark mutex")
    sub = p.add_subparsers(dest="command")
    sub.required = True

    s = sub.add_parser("run", help="execute one bounded build -> spec -> test -> benchmark cycle")
    s.add_argument("--repo", default=".")
    s.add_argument("--config", default="autoresearch.json")
    s.add_argument("--tier", choices=TIERS, default="probe")
    s.add_argument("--label", default="cycle")
    s.add_argument("--timeout", type=int, help="override cycle wall-clock timeout seconds (1..600)")
    s.add_argument("--require-clean", action="store_true", help="require committed clean git tree before running")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("calibrate", help="measure baseline spread, noise floor, and thermal drift")
    s.add_argument("--repo", default=".")
    s.add_argument("--config", default="autoresearch.json")
    s.add_argument("--tier", choices=TIERS, default="probe")
    s.add_argument("--metric", help="primary metric key to calibrate")
    s.add_argument("--trials", type=int, default=3)
    s.add_argument("--timeout", type=int, default=120)
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("decide", help="enforce guard metrics, log history, and safely revert editablePaths on DISCARD/CAUGHT")
    s.add_argument("--repo", default=".")
    s.add_argument("--config", default="autoresearch.json")
    s.add_argument("--receipt", required=True)
    s.add_argument("--verdict", choices=VERDICTS, required=True)
    s.add_argument("--hypothesis", required=True)
    s.add_argument("--lesson", required=True)
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("ab", help="interleaved A1/B1/A2/B2 drift-proof A/B benchmark verification")
    s.add_argument("--repo", default=".")
    s.add_argument("--cmd-a", required=True)
    s.add_argument("--cmd-b", required=True)
    s.add_argument("--bin-a", help="optional baseline binary path for SHA-256 provenance")
    s.add_argument("--bin-b", help="optional candidate binary path for SHA-256 provenance")
    s.add_argument("--metric", required=True)
    s.add_argument("--lower-is-better", action="store_true")
    s.add_argument("--determinism-key", help="optional JSON key that must match across all A and B runs")
    s.add_argument("--noise-floor-pct", type=float, default=2.0)
    s.add_argument("--pairs", type=int, default=2)
    s.add_argument("--timeout", type=int, default=120)
    s.add_argument("--json", action="store_true")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return cmd_run(args)
        if args.command == "calibrate":
            return cmd_calibrate(args)
        if args.command == "decide":
            return cmd_decide(args)
        return cmd_ab(args)
    except AutoresearchError as exc:
        print(f"[autoresearch] REJECTED: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
