#!/usr/bin/env python3
"""Cross-platform non-destructive installer for the paseo-engineering skill & Paseo profiles."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_NAME = "paseo-engineering"
SKILL_NAMES = (
    "paseo-engineering",
    "autoresearch-loop",
    "formal-spec-guard",
    "repo-hardening",
    "oss-showcase",
    "release-engineering",
)
REPO_ROOT = Path(__file__).resolve().parent.parent
BLOCK_START = "<!-- paseo-engineering:start -->"
BLOCK_END = "<!-- paseo-engineering:end -->"
BLOCK_RE = re.compile(
    re.escape(BLOCK_START) + r".*?" + re.escape(BLOCK_END),
    re.DOTALL,
)


IGNORE_BUILD_ARTIFACTS = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")


def _resolve_through_existing_ancestor(path: Path) -> Path:
    """Resolve the deepest existing ancestor plus any not-yet-created trailing segments."""
    cur = Path(os.path.abspath(str(path)))
    trailing: list[str] = []
    while not cur.exists() and not cur.is_symlink():
        parent = cur.parent
        if parent == cur:
            break
        trailing.append(cur.name)
        cur = parent
    resolved = cur.resolve()
    for part in reversed(trailing):
        resolved = resolved / part
    return resolved


def make_scripts_executable(dst: Path) -> None:
    """Ensure installed helper scripts (scripts/*.py) are executable on POSIX hosts."""
    if os.name == "nt":
        return
    scripts_dir = dst / "scripts"
    if not scripts_dir.is_dir():
        return
    for script in scripts_dir.glob("*.py"):
        if script.is_file() and not script.is_symlink():
            script.chmod(0o755)


def copy_skill_tree(src: Path, dst: Path, dry_run: bool) -> None:
    if not dst.is_symlink() and _resolve_through_existing_ancestor(src) == _resolve_through_existing_ancestor(dst):
        print(f"Skill already at canonical path {dst}; skipping self-copy.")
        return
    if dry_run:
        print(f"[dry-run] Copy skill {src} -> {dst}")
        return
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=IGNORE_BUILD_ARTIFACTS)
    make_scripts_executable(dst)
    print(f"Installed skill files to {dst}")


def link_or_copy(src: Path, dst: Path, copy_mode: bool, dry_run: bool) -> None:
    # Check parent overlap without following an existing dst leaf symlink, even if dst.parent doesn't exist yet
    dst_non_symlink = _resolve_through_existing_ancestor(dst.parent) / dst.name
    if dst_non_symlink == _resolve_through_existing_ancestor(src):
        print(f"Skipping discovery target identical to canonical path: {dst}")
        return
    if dry_run:
        action = "Copy" if copy_mode else "Symlink"
        print(f"[dry-run] {action} {dst} -> {src}")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)

    if not copy_mode:
        try:
            dst.symlink_to(src, target_is_directory=True)
            print(f"Linked {dst} -> {src}")
            return
        except OSError:
            pass
    shutil.copytree(src, dst, ignore=IGNORE_BUILD_ARTIFACTS)
    make_scripts_executable(dst)
    print(f"Copied {dst} <- {src}")


def upsert_system_prompt(existing: str | None, managed_block: str) -> str:
    if not existing or not existing.strip():
        return managed_block
    if BLOCK_RE.search(existing):
        return BLOCK_RE.sub(lambda _: managed_block, existing, count=1)
    # Clean up any malformed/unclosed marker remnants before prepending
    cleaned = existing.replace(BLOCK_START, "").replace(BLOCK_END, "").strip()
    if not cleaned:
        return managed_block
    return managed_block + "\n\n" + cleaned


def upsert_profiles(existing: list[dict] | None, managed: list[dict]) -> list[dict]:
    current = list(existing) if isinstance(existing, list) else []
    managed_by_id = {p["id"]: p for p in managed}
    seen: set[str] = set()
    merged: list[dict] = []
    for item in current:
        pid = item.get("id") if isinstance(item, dict) else None
        if pid in managed_by_id:
            if pid not in seen:
                merged.append(managed_by_id[pid])
                seen.add(pid)
        else:
            merged.append(item)
    for p in managed:
        if p["id"] not in seen:
            merged.append(p)
            seen.add(p["id"])
    return merged


def write_file_atomic_mode(path: Path, content: str, mode: int) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to overwrite symlinked target: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def update_paseo_config(paseo_home: Path, skill_md_path: Path, lang: str, dry_run: bool) -> tuple[bool, bool]:
    """Update Paseo config.json non-destructively; returns (updated, ok)."""
    cfg_path = paseo_home / "config.json"
    if cfg_path.is_symlink():
        print(f"Error: {cfg_path} is a symlink; refusing to modify symlinked config.json.", file=sys.stderr)
        return False, False
    if not cfg_path.exists():
        print(f"Paseo config not found at {cfg_path}; skipping config.json update (skill files still installed).")
        return False, True
    if not cfg_path.is_file():
        print(f"Error: {cfg_path} is not a regular file; leaving config untouched.", file=sys.stderr)
        return False, False

    try:
        original_raw_text = cfg_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Error: failed to read {cfg_path} ({exc}); leaving config untouched.", file=sys.stderr)
        return False, False

    try:
        data = json.loads(original_raw_text)
    except json.JSONDecodeError as exc:
        print(f"Error: {cfg_path} is not valid JSON ({exc}); leaving config untouched.", file=sys.stderr)
        return False, False

    if not isinstance(data, dict):
        print(
            f"Error: {cfg_path} root must be a JSON object, got {type(data).__name__}; leaving config untouched.",
            file=sys.stderr,
        )
        return False, False

    raw_daemon = data.get("daemon")
    if raw_daemon is not None and not isinstance(raw_daemon, dict):
        print(
            f"Error: {cfg_path} 'daemon' field must be a JSON object, got {type(raw_daemon).__name__}; leaving config untouched.",
            file=sys.stderr,
        )
        return False, False

    if isinstance(raw_daemon, dict):
        raw_prompt = raw_daemon.get("appendSystemPrompt")
        if raw_prompt is not None and not isinstance(raw_prompt, str):
            print(
                f"Error: {cfg_path} 'daemon.appendSystemPrompt' must be a string; leaving config untouched.",
                file=sys.stderr,
            )
            return False, False
        raw_profiles = raw_daemon.get("agentProfiles")
        if raw_profiles is not None and not isinstance(raw_profiles, list):
            print(
                f"Error: {cfg_path} 'daemon.agentProfiles' must be a JSON array; leaving config untouched.",
                file=sys.stderr,
            )
            return False, False

    profile_file = REPO_ROOT / "profiles" / (
        "paseo-profiles.zh-CN.json" if lang == "zh-CN" else "paseo-profiles.en.json"
    )
    tpl = json.loads(profile_file.read_text(encoding="utf-8"))
    managed_block = tpl["appendSystemPromptTemplate"].replace("{{SKILL_PATH}}", str(skill_md_path))
    managed_profiles = tpl["agentProfiles"]

    if dry_run:
        print(f"[dry-run] Non-destructively upsert prompt block & {len(managed_profiles)} profiles in {cfg_path} (lang={lang})")
        return False, True

    daemon = data.get("daemon")
    if daemon is None:
        daemon = {}
        data["daemon"] = daemon
    daemon["appendSystemPrompt"] = upsert_system_prompt(daemon.get("appendSystemPrompt"), managed_block)
    daemon["agentProfiles"] = upsert_profiles(daemon.get("agentProfiles"), managed_profiles)

    serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if serialized == original_raw_text:
        (paseo_home / "runs").mkdir(parents=True, exist_ok=True)
        print(f"Paseo config at {cfg_path} is already up to date; skipping backup and rewrite.")
        return False, True

    st_mode = cfg_path.stat().st_mode & 0o777
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    base_bak_name = f"config.json.before-{SKILL_NAME}-{stamp}"
    bak_path = paseo_home / f"{base_bak_name}.bak"
    bak_idx = 1
    while bak_path.exists() or bak_path.is_symlink():
        bak_path = paseo_home / f"{base_bak_name}-{bak_idx}.bak"
        bak_idx += 1

    write_file_atomic_mode(bak_path, original_raw_text, st_mode)
    write_file_atomic_mode(cfg_path, serialized, st_mode)
    (paseo_home / "runs").mkdir(parents=True, exist_ok=True)
    print(f"Updated {cfg_path} (backup saved to {bak_path})")
    return True, True


def try_reload_paseo(user_home: Path, paseo_home: Path, dry_run: bool, skip_reload: bool) -> None:
    if dry_run or skip_reload:
        return
    paseo_bin = shutil.which("paseo")
    if not paseo_bin:
        paseo_bin = shutil.which("paseo", path=str(user_home / ".local" / "bin"))
    if not paseo_bin:
        print("Note: 'paseo' CLI not on PATH; run 'paseo reload' manually if a Paseo daemon is active.")
        return
    try:
        res = subprocess.run(
            [paseo_bin, "--home", str(paseo_home), "reload"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        print(f"Note: failed to invoke 'paseo reload': {exc}")
        return
    if res.returncode == 0:
        print("Reloaded Paseo daemon configuration live.")
    else:
        print(f"Note: 'paseo reload' exited with {res.returncode}: {res.stderr.strip() or res.stdout.strip()}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install paseo-engineering and companion skills globally across Paseo, Antigravity, Codex, and .agents.")
    parser.add_argument("--lang", choices=["en", "zh", "zh-CN"], default="en", help="Paseo system prompt & profile language edition (default: en; skills use the single canonical track)")
    parser.add_argument(
        "--skills",
        default=",".join(SKILL_NAMES),
        help=f"Comma-separated skills to install (default: {', '.join(SKILL_NAMES)})",
    )
    parser.add_argument("--home", type=Path, default=Path.home(), help="Target user home directory (default: ~)")
    parser.add_argument("--paseo-home", type=Path, default=None, help="Override Paseo home directory (default: <home>/.paseo)")
    parser.add_argument("--copy", action="store_true", help="Copy directories instead of creating symlinks")
    parser.add_argument("--no-paseo-config", action="store_true", help="Do not modify Paseo config.json")
    parser.add_argument("--no-reload", action="store_true", help="Do not invoke 'paseo reload'")
    parser.add_argument("--dry-run", action="store_true", help="Print planned operations without writing files")
    args = parser.parse_args(argv)

    lang = "zh-CN" if args.lang in ("zh", "zh-CN") else "en"
    selected_skills = [s.strip() for s in args.skills.split(",") if s.strip()]
    if not selected_skills:
        print("Error: --skills resolved to an empty skill list.", file=sys.stderr)
        return 1
    unknown_skills = [s for s in selected_skills if s not in SKILL_NAMES]
    if unknown_skills:
        print(
            f"Error: unknown skill(s) {', '.join(unknown_skills)}. Supported: {', '.join(SKILL_NAMES)}",
            file=sys.stderr,
        )
        return 1

    user_home = _resolve_through_existing_ancestor(args.home.expanduser())
    raw_paseo_home = args.paseo_home.expanduser() if args.paseo_home else (user_home / ".paseo")
    paseo_home = _resolve_through_existing_ancestor(raw_paseo_home)

    for skill_name in selected_skills:
        src_skill = REPO_ROOT / "skills" / skill_name
        if not (src_skill / "SKILL.md").is_file():
            print(f"Error: skill source missing at {src_skill}", file=sys.stderr)
            return 1

        canonical_dst = paseo_home / "skills" / skill_name
        copy_skill_tree(src_skill, canonical_dst, args.dry_run)

        discovery_targets = [
            user_home / ".gemini" / "config" / "skills" / skill_name,
            user_home / ".codex" / "skills" / skill_name,
            user_home / ".agents" / "skills" / skill_name,
        ]
        for target in discovery_targets:
            link_or_copy(canonical_dst, target, args.copy or os.name == "nt", args.dry_run)

    if not args.no_paseo_config and SKILL_NAME in selected_skills:
        primary_skill_md = paseo_home / "skills" / SKILL_NAME / "SKILL.md"
        updated, ok = update_paseo_config(paseo_home, primary_skill_md, lang, args.dry_run)
        if not ok:
            return 1
        if updated:
            try_reload_paseo(user_home, paseo_home, args.dry_run, args.no_reload)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
