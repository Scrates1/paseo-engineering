#!/usr/bin/env python3
"""Cross-platform non-destructive installer for the paseo-engineering skill & Paseo profiles."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import runpy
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
RETIRED_PROFILES = {"paseo_eng_redteam_claude", "paseo_eng_worker_claude"}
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


def _validate_boundaries(prompt: str) -> None:
    """Only unambiguous, non-nested pairs can delimit replaceable text."""
    pair = r"<!-- paseo-(engineering|shared):start -->(.*?)<!-- paseo-\1:end -->"
    fragment = r"paseo[\W_]*(?:engineering|shared)"
    orphan = rf"<!--\s*{fragment}|{fragment}[\W_]*(?:start|end)\s*-->"
    # Each historical engineering template has one skill reference, even
    # before installation. Two bodies can survive losing both inner markers.
    skill = r"\{\{SKILL_PATH(?::paseo-engineering)?\}\}|paseo-engineering[/\\]SKILL\.md"
    pos = 0
    for block in re.finditer(pair, prompt, re.S):
        if re.search(orphan, prompt[pos:block.start()], re.I):
            raise ValueError("Unpaired managed prompt marker")
        body = block.group(2)
        if (re.search(rf"<!--|-->|{fragment}[\W_]*(?:start|end)", body, re.I)
                or len(re.findall(skill, body, re.I)) > 1):
            raise ValueError("Ambiguous managed prompt boundaries")
        pos = block.end()
    if re.search(orphan, prompt[pos:], re.I):
        raise ValueError("Unpaired managed prompt marker")


def _legacy_rule(sentence: str) -> bool:
    """Recognize complete old directives, preserving scoped user instructions."""
    text = " ".join(sentence.split())
    return bool(re.fullmatch(
        r"(?:the )?(?:coordinator|primary session) (?:never|must not|cannot) "
        r"(?:directly )?writes? (?:production|business) code(?: or resolves conflicts manually)?"
        r"|Gear 1 uses an isolated Git worktree \[Worker\] and an independent \[Reviewer\]", text, re.I)
        or re.fullmatch(
            r"(?:协调官|主会话)(?:严禁|禁止|不得|不能|禁)(?:直接)?(?:编写|写)(?:业务|生产)代码(?:或手工解(?:合并)?冲突)?"
            r"|Gear1由独立Gitworktree\[Worker\]实施并由独立\[Reviewer\]审查", text.replace(" ", "")))


def _rule_candidates(text: str):
    """Read Markdown layout for comparison only. Keep soft wraps within rules."""
    text = re.sub(r"\*{2,}|[_`]+", "", text)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    text = re.sub(r"(?m)^[ \t]*(?:>[ \t]*)+", "", text)
    # A new item or heading ends the previous instruction even without a period.
    marker = r"(?:[-+*•]|#{1,6}|\d+[.)])(?=[ \t])|[（(]\d+[）)]|[一二三四五六七八九十\d]+[、．）]"
    text = re.sub(rf"(?m)^[ \t]*(?:{marker})[ \t]*(?:\[[ xX]\][ \t]+)?", "\n\n", text)
    text = text.replace("*", "")
    for sentence in re.split(r"[.。!?！？;；]|\n\s*\n|<!-- paseo-shared:(?:start|end) -->", text):
        # A rule may follow an unpunctuated line. Preserve comma-led qualifications
        # and all trailing text so a wrapped local condition stays part of the rule.
        for start in re.finditer(r"\A|(?<![,，:：])\n", sentence):
            yield sentence[start.end():]


def validate_prompt(prompt: str) -> None:
    _validate_boundaries(prompt)
    rest = BLOCK_RE.sub("\n\n", prompt)
    if any(_legacy_rule(sentence) for sentence in _rule_candidates(rest)):
        raise ValueError("Conflicting coordinator instructions outside the standalone block")
    # Fleet and outside text are owned elsewhere. Require the actual localized
    # body in shared instructions, allowing path expansion.
    for lang in ("en", "zh-CN"):
        tpl = REPO_ROOT / "profiles" / f"paseo-profiles.{lang}.json"
        body = json.loads(tpl.read_text(encoding="utf-8"))["appendSystemPromptTemplate"]
        before, after = body[len(BLOCK_START):-len(BLOCK_END)].strip().split("{{SKILL_PATH}}")
        path = r"(?:[^\r\n<>]*?paseo-engineering[/\\]SKILL\.md|\{\{SKILL_PATH:paseo-engineering\}\})"
        rest = re.sub(re.escape(before) + path + re.escape(after), "", rest)
    shared = re.findall(r"<!-- paseo-shared:start -->(.*?)<!-- paseo-shared:end -->", rest, re.S)
    if any(re.search(r"paseo-engineering[/\\]SKILL\.md|SKILL_PATH:paseo-engineering|select_roles\.py",
                     block) for block in shared):
        raise ValueError("Fleet engineering instructions are stale. Sync the matching bundle")


def upsert_system_prompt(existing: str | None, managed_block: str) -> str:
    if not existing or not existing.strip():
        return managed_block
    validate_prompt(existing)
    first = BLOCK_RE.search(existing)
    if first:
        return BLOCK_RE.sub(lambda m: managed_block if m.start() == first.start() else "", existing)
    return managed_block + "\n\n" + existing


def upsert_profiles(existing: list[dict] | None, managed: list[dict]) -> list[dict]:
    current = list(existing) if isinstance(existing, list) else []
    managed_by_id = {p["id"]: p for p in managed}
    seen: set[str] = set()
    merged: list[dict] = []
    for item in current:
        pid = item.get("id") if isinstance(item, dict) else None
        if pid in RETIRED_PROFILES:
            # Standalone upgrade only. Fleet owns its own ID migrations.
            continue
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


def update_paseo_config(paseo_home: Path, skill_md_path: Path, lang: str, dry_run: bool,
                        prompt_only: bool = False) -> tuple[bool, bool]:
    """Update Paseo config.json non-destructively; returns (updated, ok)."""
    cfg_path = paseo_home / "config.json"
    if cfg_path.is_symlink():
        print(f"Error: {cfg_path} is a symlink; refusing to modify symlinked config.json.", file=sys.stderr)
        return False, False
    if not cfg_path.exists():
        if prompt_only:
            raise ValueError("A prompt-only update requires an existing Paseo configuration")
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

    daemon = data.get("daemon")
    if daemon is None:
        daemon = {}
        data["daemon"] = daemon
    daemon["appendSystemPrompt"] = upsert_system_prompt(daemon.get("appendSystemPrompt"), managed_block)
    if not prompt_only:
        daemon["agentProfiles"] = upsert_profiles(daemon.get("agentProfiles"), managed_profiles)

    if dry_run:
        action = "prompt only" if prompt_only else f"prompt and {len(managed_profiles)} profiles"
        print(f"[dry-run] Update engineering {action} in {cfg_path} (lang={lang})")
        return False, True
    serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if data == json.loads(original_raw_text):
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
    if cfg_path.is_symlink() or cfg_path.read_text(encoding="utf-8") != original_raw_text:
        raise ValueError("Paseo configuration changed, preserving concurrent edits")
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


def fleet_ownership(home: Path) -> tuple[set[str], bool]:
    """Protect the immutable release, discovery targets and effective role overrides."""
    marker = home / "shared-config" / "installed.json"
    if marker.is_symlink() or marker.parent.is_symlink():
        raise ValueError("Refusing symlinked Fleet manifest")
    if not marker.exists():
        return set(), False
    record = json.loads(marker.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or not isinstance(record.get("skills"), list):
        raise ValueError("Unrecognized Fleet manifest. Repair Fleet before installing")
    targets = record.get("managed_skill_targets", {})
    profiles = record.get("managed_profile_ids", [])
    if not isinstance(targets, dict) or not isinstance(profiles, list):
        raise ValueError("Invalid Fleet ownership data")
    skills = set()
    for names in [record["skills"], *targets.values()]:
        if not isinstance(names, list) or not all(isinstance(s, str) for s in names):
            raise ValueError("Invalid Fleet skill list")
        skills.update(names)
    owns_profiles = any(isinstance(pid, str) and pid.startswith("paseo_eng_") for pid in profiles)
    return skills, SKILL_NAME in skills or owns_profiles


def _validator() -> dict:
    """Execute only the repository validator. Treat all installed files as data."""
    validator = REPO_ROOT / "skills" / SKILL_NAME / "scripts" / "review_evidence.py"
    if validator.is_symlink() or not validator.is_file() or validator.resolve() != validator:
        raise ValueError("Missing or symlinked review policy validator")
    return runpy.run_path(str(validator))


def review_policy(skill: Path) -> dict:
    return _validator()["policy"](skill / "review-policy.json")


def role_routes(skill: Path) -> dict:
    return _validator()["role_routes"](skill / "role-routes.json")


def _review_files(skill: Path) -> dict:
    root = skill.resolve(strict=True)
    files = {}
    for rel in ("SKILL.md", "references/child-ledger.md", "references/mode-deep-solve.md",
                "scripts/flow.py", "scripts/review_evidence.py",
                "scripts/agent_archive.py", "scripts/select_roles.py", "scripts/quota_cache.py", "scripts/quota_status.py",
                "scripts/deepseek_quota.py", "scripts/worker_assessment.py"):
        path = root / rel
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Missing or redirected review file at {path}")
        files[rel] = path.read_bytes()
    return files


def verify_review_entries(user_home: Path, paseo_home: Path, fleet_managed: bool) -> None:
    source = REPO_ROOT / "skills" / SKILL_NAME
    policy, routes, files = review_policy(source), role_routes(source), _review_files(source)
    if fleet_managed:
        # A private Fleet overlay may reorder or replace the upstream candidates.
        routes = role_routes(paseo_home / "skills" / SKILL_NAME)
    for root in (paseo_home, user_home / ".gemini/config", user_home / ".codex", user_home / ".agents"):
        entry = root / "skills" / SKILL_NAME
        if review_policy(entry) != policy:
            raise ValueError(f"Review policy differs from source at {entry}")
        if role_routes(entry) != routes:
            raise ValueError(f"Role routes differ from the selected installation at {entry}")
        for rel, contents in _review_files(entry).items():
            if contents != files[rel]:
                raise ValueError(f"Stale review implementation at {entry / rel}")


def check_installed(user_home: Path, paseo_home: Path, lang: str, prompt_only: bool) -> None:
    skill = paseo_home / "skills" / SKILL_NAME
    verify_review_entries(user_home, paseo_home, SKILL_NAME in fleet_ownership(paseo_home)[0])
    cfg = paseo_home / "config.json"
    if cfg.is_symlink() or not cfg.is_file():
        raise ValueError("Missing or symlinked Paseo config")
    daemon = json.loads(cfg.read_text(encoding="utf-8"))["daemon"]
    tpl = json.loads((REPO_ROOT / "profiles" / f"paseo-profiles.{lang}.json").read_text(encoding="utf-8"))
    block = tpl["appendSystemPromptTemplate"].replace("{{SKILL_PATH}}", str(skill / "SKILL.md"))
    prompt = daemon.get("appendSystemPrompt", "")
    if upsert_system_prompt(prompt, block) != prompt:
        raise ValueError("Engineering prompt is missing or stale")
    if not prompt_only and upsert_profiles(daemon.get("agentProfiles"), tpl["agentProfiles"]) != daemon.get("agentProfiles"):
        raise ValueError("Standalone profiles differ from source")
    print("OK: review policy, role routes, four skill entries and engineering prompt match the selected source")
    if prompt_only:
        print("Profile ownership remains with Fleet or the user. Verify shared prompt and overrides in Fleet.")


def install_selected(args, user_home: Path, paseo_home: Path, lang: str, selected_skills: list[str]) -> int:
    protected, preserve_profiles = fleet_ownership(paseo_home)
    if args.check:
        check_installed(user_home, paseo_home, lang, args.prompt_only or preserve_profiles)
        return 0
    if SKILL_NAME in selected_skills:
        policy = review_policy(REPO_ROOT / "skills" / SKILL_NAME)
        print(f"Review policy {json.dumps(policy, sort_keys=True)}")
        if args.prompt_only or SKILL_NAME in protected:
            verify_review_entries(user_home, paseo_home, SKILL_NAME in protected)
        else:
            source = REPO_ROOT / "skills" / SKILL_NAME
            role_routes(source)
            _review_files(source)
        if not args.no_paseo_config and not args.dry_run and (paseo_home / "config.json").exists():
            # Reject an incompatible prompt before changing any skill entry.
            _, ok = update_paseo_config(paseo_home, paseo_home / "skills" / SKILL_NAME / "SKILL.md",
                                         lang, True, args.prompt_only or preserve_profiles)
            if not ok:
                return 1
    for skill_name in selected_skills:
        if args.prompt_only or skill_name in protected:
            print(f"Preserve existing skill {skill_name}")
            continue
        src_skill = REPO_ROOT / "skills" / skill_name
        if not (src_skill / "SKILL.md").is_file():
            raise ValueError(f"Skill source missing at {src_skill}")
        canonical_dst = paseo_home / "skills" / skill_name
        discovery_targets = [
            user_home / ".gemini" / "config" / "skills" / skill_name,
            user_home / ".codex" / "skills" / skill_name,
            user_home / ".agents" / "skills" / skill_name,
        ]
        for target in [canonical_dst, *discovery_targets]:
            if _resolve_through_existing_ancestor(target.parent) != target.parent:
                raise ValueError(f"Refusing redirected skill parent {target.parent}")
            if (target / ".paseo-fleet-managed").exists():
                raise ValueError(f"Untracked Fleet copy at {target}")
            if target.is_symlink() and (paseo_home / "shared-config" / "releases") in target.resolve().parents:
                raise ValueError(f"Untracked Fleet link at {target}")
        copy_skill_tree(src_skill, canonical_dst, args.dry_run)
        for target in discovery_targets:
            link_or_copy(canonical_dst, target, args.copy or os.name == "nt", args.dry_run)

    if not args.no_paseo_config and SKILL_NAME in selected_skills:
        primary_skill_md = paseo_home / "skills" / SKILL_NAME / "SKILL.md"
        updated, ok = update_paseo_config(paseo_home, primary_skill_md, lang, args.dry_run,
                                          args.prompt_only or preserve_profiles)
        if not ok:
            return 1
        if updated:
            try_reload_paseo(user_home, paseo_home, args.dry_run, args.no_reload)
    return 0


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
    parser.add_argument("--prompt-only", action="store_true", help="Update just the engineering prompt for an installed skill")
    parser.add_argument("--check", action="store_true", help="Verify role routes, review files, four entries and engineering block")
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

    if args.prompt_only and (args.no_paseo_config or SKILL_NAME not in selected_skills):
        parser.error("--prompt-only requires the engineering skill and Paseo config")
    try:
        return install_selected(args, user_home, paseo_home, lang, selected_skills)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
