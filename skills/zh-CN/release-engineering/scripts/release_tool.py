#!/usr/bin/env python3
"""Config-driven release preparation and metadata/changelog verifier (stdlib only, Python 3.8+)."""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
RELEASE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)(?:-rc\.([1-9]\d*))?$")
CHANGELOG_PLACEHOLDER = "TODO: Summarize user-facing changes before merging this release PR."
PLACEHOLDER_PATTERNS = [
    re.compile(r"\bTODO\b", re.IGNORECASE),
    re.compile(r"\bTBD\b", re.IGNORECASE),
    re.compile(r"Fill in release notes", re.IGNORECASE),
]


def parse_release_tag(tag: str, project_name: str = "Release") -> dict[str, Any]:
    trimmed = (tag or "").strip()
    match = RELEASE_TAG_RE.match(trimmed)
    if not match:
        raise ValueError(
            f"Invalid release tag '{trimmed}'. Expected 'vX.Y.Z' (stable) or 'vX.Y.Z-rc.N' (pre-release, N >= 1)."
        )
    base_version = match.group(1)
    rc_number = int(match.group(2)) if match.group(2) else None
    is_prerelease = rc_number is not None
    release_version = f"{base_version}-rc.{rc_number}" if is_prerelease else base_version
    title = (
        f"{project_name} {release_version} (Pre-release)"
        if is_prerelease
        else f"{project_name} {release_version}"
    )
    return {
        "tag": trimmed,
        "baseVersion": base_version,
        "rcNumber": rc_number,
        "isPrerelease": is_prerelease,
        "releaseVersion": release_version,
        "title": title,
    }


def extract_changelog_section(changelog_text: str, base_version: str) -> dict[str, str] | None:
    lines = changelog_text.replace("\r\n", "\n").split("\n")
    heading_re = re.compile(rf"^##\s+{re.escape(base_version)}\s+-\s+(\d{{4}}-\d{{2}}-\d{{2}})\s*$")
    start_idx = -1
    heading = ""
    date_str = ""
    for idx, line in enumerate(lines):
        match = heading_re.match(line)
        if match:
            start_idx = idx
            heading = line.strip()
            date_str = match.group(1)
            break
    if start_idx == -1:
        return None

    end_idx = len(lines)
    for idx in range(start_idx + 1, len(lines)):
        if re.match(r"^##\s+", lines[idx]):
            end_idx = idx
            break
    body = "\n".join(lines[start_idx + 1 : end_idx]).strip()
    return {"heading": heading, "date": date_str, "body": body}


def validate_changelog_body(body: str) -> list[str]:
    errors: list[str] = []
    trimmed = (body or "").strip()
    if not trimmed:
        return ["CHANGELOG.md section for this version is empty."]
    if not re.search(r"^\s*[-*]\s+\S+", trimmed, re.MULTILINE):
        errors.append("CHANGELOG.md section must contain at least one bullet point describing changes.")
    for pattern in PLACEHOLDER_PATTERNS:
        if pattern.search(trimmed):
            errors.append(f"CHANGELOG.md section still contains placeholder text matching {pattern.pattern}.")
            break
    return errors


def format_release_notes(
    *,
    base_version: str,
    release_version: str,
    is_prerelease: bool,
    changelog_body: str,
    archive_prefix: str = "",
    repo_slug: str = "",
) -> str:
    parts: list[str] = []
    if is_prerelease:
        parts.extend([
            "> [!WARNING]",
            f"> This is a **pre-release candidate** (`v{release_version}`) for validation before `v{base_version}`. Stable auto-update checks ignore pre-releases.",
            "",
        ])
    parts.extend([f"## What's Changed in {release_version}", "", changelog_body.strip(), ""])
    verify_lines: list[str] = []
    if archive_prefix:
        verify_lines.append(
            f"- Verify the downloaded archive against `{archive_prefix}-{release_version}.zip.sha256`."
        )
    if repo_slug:
        verify_lines.append(
            f"- Full release history: [CHANGELOG.md](https://github.com/{repo_slug}/blob/v{release_version}/CHANGELOG.md)."
        )
    if verify_lines:
        parts.extend(["## Verification", "", *verify_lines, ""])
    return "\n".join(parts)


def load_release_config(repo_root: Path, config_path: Path | None = None) -> dict[str, Any]:
    candidate = config_path if config_path is not None else repo_root / "release.config.json"
    if candidate.is_file():
        return json.loads(candidate.read_text(encoding="utf-8"))

    version_files: list[dict[str, Any]] = []
    if (repo_root / "VERSION").is_file():
        version_files.append({"path": "VERSION", "type": "raw"})
    if (repo_root / "package.json").is_file():
        version_files.append({"path": "package.json", "type": "json", "keys": ["version"]})
    if (repo_root / "package-lock.json").is_file():
        version_files.append({
            "path": "package-lock.json",
            "type": "json",
            "keys": ["version", "packages..version"],
        })
    if (repo_root / "pyproject.toml").is_file():
        version_files.append({
            "path": "pyproject.toml",
            "type": "regex",
            "pattern": r'(?m)^(\s*version\s*=\s*")\d+\.\d+\.\d+(")',
            "replacement": r"\g<1>{version}\g<2>",
            "count": 1,
        })
    if (repo_root / "Cargo.toml").is_file():
        version_files.append({
            "path": "Cargo.toml",
            "type": "regex",
            "pattern": r'(?m)^(\s*version\s*=\s*")\d+\.\d+\.\d+(")',
            "replacement": r"\g<1>{version}\g<2>",
            "count": 1,
        })
    return {
        "projectName": repo_root.name,
        "repoSlug": "",
        "archivePrefix": repo_root.name,
        "changelog": "CHANGELOG.md",
        "versionFiles": version_files,
    }


def _json_path_parts(dotted: str) -> list[str]:
    # "packages..version" -> ["packages", "", "version"] (supports npm lockfile root package key "")
    parts: list[str] = []
    idx = 0
    buf: list[str] = []
    while idx < len(dotted):
        if dotted[idx] == ".":
            parts.append("".join(buf))
            buf = []
            if idx + 1 < len(dotted) and dotted[idx + 1] == ".":
                parts.append("")
                idx += 2
                continue
        else:
            buf.append(dotted[idx])
        idx += 1
    parts.append("".join(buf))
    return parts


def _get_json_key(data: Any, dotted: str) -> Any:
    cursor = data
    for part in _json_path_parts(dotted):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def _set_json_key(data: Any, dotted: str, value: str) -> bool:
    parts = _json_path_parts(dotted)
    cursor = data
    for part in parts[:-1]:
        if not isinstance(cursor, dict) or part not in cursor:
            return False
        cursor = cursor[part]
    if not isinstance(cursor, dict) or parts[-1] not in cursor:
        return False
    cursor[parts[-1]] = value
    return True


def detect_primary_version(repo_root: Path, cfg: dict[str, Any]) -> str:
    for spec in cfg.get("versionFiles", []):
        rel = spec["path"]
        target = repo_root / rel
        if not target.is_file():
            continue
        kind = spec.get("type", "raw")
        if kind == "raw":
            return target.read_text(encoding="utf-8").strip()
        if kind == "json":
            data = json.loads(target.read_text(encoding="utf-8"))
            keys = spec.get("keys", ["version"])
            val = _get_json_key(data, keys[0])
            if isinstance(val, str):
                return val.strip()
        if kind == "regex":
            text = target.read_text(encoding="utf-8")
            m = re.search(spec["pattern"], text)
            if m:
                ver_m = re.search(r"\d+\.\d+\.\d+", m.group(0))
                if ver_m:
                    return ver_m.group(0)
    return ""


def verify_release_metadata(
    repo_root: Path,
    *,
    tag: str = "",
    config_path: Path | None = None,
) -> dict[str, Any]:
    cfg = load_release_config(repo_root, config_path)
    errors: list[str] = []
    project_name = str(cfg.get("projectName") or repo_root.name)

    release_info: dict[str, Any] | None = None
    if tag:
        try:
            release_info = parse_release_tag(tag, project_name=project_name)
        except ValueError as exc:
            errors.append(str(exc))

    version_files = cfg.get("versionFiles", [])
    if not version_files:
        errors.append("No version files configured or auto-detected (add VERSION, package.json, or release.config.json).")

    primary_version = detect_primary_version(repo_root, cfg)
    if not SEMVER_RE.match(primary_version):
        errors.append(f"Primary version must match X.Y.Z, found '{primary_version}'.")

    if release_info and SEMVER_RE.match(primary_version) and release_info["baseVersion"] != primary_version:
        errors.append(
            f"Tag '{release_info['tag']}' targets base version '{release_info['baseVersion']}', but repository version is '{primary_version}'."
        )

    if SEMVER_RE.match(primary_version):
        for spec in version_files:
            rel = spec["path"]
            target = repo_root / rel
            if not target.is_file():
                errors.append(f"Configured version file is missing: {rel}")
                continue
            kind = spec.get("type", "raw")
            if kind == "raw":
                actual = target.read_text(encoding="utf-8").strip()
                if actual != primary_version:
                    errors.append(f"{rel} version '{actual}' does not match '{primary_version}'.")
            elif kind == "json":
                data = json.loads(target.read_text(encoding="utf-8"))
                for key in spec.get("keys", ["version"]):
                    actual = _get_json_key(data, key)
                    if actual != primary_version:
                        errors.append(f"{rel} [{key}] is '{actual}', expected '{primary_version}'.")
            elif kind == "regex":
                text = target.read_text(encoding="utf-8")
                matches = list(re.finditer(spec["pattern"], text))
                expected_count = spec.get("count")
                if expected_count is not None and len(matches) != expected_count:
                    errors.append(f"{rel} expected {expected_count} match(es) for pattern, found {len(matches)}.")
                elif not matches:
                    errors.append(f"{rel} did not match configured version pattern.")
                for m in matches:
                    found_vers = re.findall(r"\d+\.\d+\.\d+", m.group(0))
                    if not found_vers or any(v != primary_version for v in found_vers):
                        errors.append(
                            f"{rel} contains out-of-sync version in '{m.group(0)}' (expected '{primary_version}')."
                        )
            else:
                errors.append(f"Unsupported versionFiles type '{kind}' for {rel}.")

    changelog_rel = str(cfg.get("changelog") or "CHANGELOG.md")
    changelog_path = repo_root / changelog_rel
    changelog_section: dict[str, str] | None = None
    if not changelog_path.is_file():
        errors.append(f"Missing changelog file: {changelog_rel}")
    elif SEMVER_RE.match(primary_version):
        changelog_section = extract_changelog_section(
            changelog_path.read_text(encoding="utf-8"),
            primary_version,
        )
        if changelog_section is None:
            errors.append(f"{changelog_rel} is missing a '## {primary_version} - YYYY-MM-DD' section.")
        else:
            errors.extend(validate_changelog_body(changelog_section["body"]))

    effective_info = release_info or (
        parse_release_tag(f"v{primary_version}", project_name=project_name)
        if SEMVER_RE.match(primary_version)
        else None
    )

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "version": primary_version,
        "releaseInfo": effective_info,
        "changelog": changelog_section,
        "config": {
            "projectName": project_name,
            "repoSlug": str(cfg.get("repoSlug") or ""),
            "archivePrefix": str(cfg.get("archivePrefix") or ""),
            "changelog": changelog_rel,
        },
    }


def prepare_release_files(
    repo_root: Path,
    target_version: str,
    *,
    date_str: str | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    if not SEMVER_RE.match(target_version):
        raise ValueError(f"Target version '{target_version}' must match X.Y.Z.")
    effective_date = date_str or datetime.date.today().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", effective_date):
        raise ValueError(f"Release date '{effective_date}' must match YYYY-MM-DD.")

    cfg = load_release_config(repo_root, config_path)
    version_files = cfg.get("versionFiles", [])
    if not version_files:
        raise ValueError("No version files configured or auto-detected.")

    updated_files: list[str] = []
    for spec in version_files:
        rel = spec["path"]
        target = repo_root / rel
        if not target.is_file():
            raise FileNotFoundError(f"Configured version file not found: {rel}")
        kind = spec.get("type", "raw")
        if kind == "raw":
            target.write_text(f"{target_version}\n", encoding="utf-8")
        elif kind == "json":
            raw_text = target.read_text(encoding="utf-8")
            eol = "\r\n" if "\r\n" in raw_text else "\n"
            data = json.loads(raw_text)
            for key in spec.get("keys", ["version"]):
                if not _set_json_key(data, key, target_version):
                    raise ValueError(f"Key '{key}' not found in {rel}")
            serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            if eol == "\r\n":
                serialized = serialized.replace("\n", "\r\n")
            target.write_text(serialized, encoding="utf-8")
        elif kind == "regex":
            raw_text = target.read_text(encoding="utf-8")
            pattern = re.compile(spec["pattern"])
            matches = list(pattern.finditer(raw_text))
            expected_count = spec.get("count")
            if expected_count is not None and len(matches) != expected_count:
                raise ValueError(f"Expected {expected_count} match(es) in {rel}, found {len(matches)}.")
            if not matches:
                raise ValueError(f"Pattern did not match in {rel}.")
            replacement = spec["replacement"].replace("{version}", target_version)
            updated_text = pattern.sub(replacement, raw_text)
            target.write_text(updated_text, encoding="utf-8")
        else:
            raise ValueError(f"Unsupported versionFiles type '{kind}' for {rel}.")
        updated_files.append(rel)

    changelog_rel = str(cfg.get("changelog") or "CHANGELOG.md")
    changelog_path = repo_root / changelog_rel
    changelog_created = False
    if changelog_path.is_file():
        raw_cl = changelog_path.read_text(encoding="utf-8")
        if extract_changelog_section(raw_cl, target_version) is None:
            eol = "\r\n" if "\r\n" in raw_cl else "\n"
            stub = f"## Unreleased{eol}{eol}## {target_version} - {effective_date}{eol}{eol}- {CHANGELOG_PLACEHOLDER}"
            unreleased_re = re.compile(r"^## Unreleased$", re.MULTILINE)
            if unreleased_re.search(raw_cl):
                new_cl = unreleased_re.sub(stub, raw_cl, count=1)
            else:
                new_cl = f"# Changelog{eol}{eol}{stub}{eol}{eol}{raw_cl.lstrip()}"
            changelog_path.write_text(new_cl, encoding="utf-8")
            updated_files.append(changelog_rel)
            changelog_created = True
    else:
        changelog_path.write_text(
            f"# Changelog\n\n## Unreleased\n\n## {target_version} - {effective_date}\n\n- {CHANGELOG_PLACEHOLDER}\n",
            encoding="utf-8",
        )
        updated_files.append(changelog_rel)
        changelog_created = True

    return {"updatedFiles": updated_files, "changelogCreated": changelog_created}


def _git_output(repo_root: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, text=True, check=True)
    return res.stdout.strip()


def cmd_prepare(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    if (repo_root / ".git").exists():
        branch = _git_output(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
        if not args.allow_main and branch in ("main", "master"):
            print(
                f"Refusing to prepare a release directly on '{branch}'. Create a release branch first:\n"
                f"  git checkout -b release/v{args.version}",
                file=sys.stderr,
            )
            return 1
        dirty = _git_output(repo_root, "status", "--porcelain")
        if not args.allow_dirty and dirty:
            print("Working tree has uncommitted changes. Commit or stash first (or pass --allow-dirty).", file=sys.stderr)
            return 1

    res = prepare_release_files(
        repo_root,
        args.version,
        date_str=args.date,
        config_path=args.config,
    )
    print(f"Updated {len(res['updatedFiles'])} file(s) for v{args.version}:")
    for rel in res["updatedFiles"]:
        print(f"  - {rel}")
    if res["changelogCreated"]:
        print(f"\nNext: fill in release highlights under '## {args.version}' in CHANGELOG.md, then run:")
        print(f"  python3 {Path(__file__).name} verify --repo {repo_root} --tag v{args.version}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    result = verify_release_metadata(repo_root, tag=args.tag or "", config_path=args.config)
    if not result["ok"]:
        if args.json:
            print(json.dumps(result, indent=2), file=sys.stderr)
        else:
            print("Release metadata verification failed:", file=sys.stderr)
            for err in result["errors"]:
                print(f"  - {err}", file=sys.stderr)
        return 1

    info = result["releaseInfo"]
    if args.write_notes:
        notes = format_release_notes(
            base_version=info["baseVersion"],
            release_version=info["releaseVersion"],
            is_prerelease=info["isPrerelease"],
            changelog_body=result["changelog"]["body"],
            archive_prefix=result["config"]["archivePrefix"],
            repo_slug=result["config"]["repoSlug"],
        )
        Path(args.write_notes).write_text(notes, encoding="utf-8")

    if args.github_env:
        env_lines = [
            f"BASE_VERSION={info['baseVersion']}",
            f"RELEASE_VERSION={info['releaseVersion']}",
            f"IS_PRERELEASE={'true' if info['isPrerelease'] else 'false'}",
            f"RELEASE_TITLE={info['title']}",
            "",
        ]
        with open(args.github_env, "a", encoding="utf-8") as handle:
            handle.write("\n".join(env_lines))

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        mode = "pre-release" if info["isPrerelease"] else "stable"
        print(f"Release metadata verified: {info['tag']} ({mode}, base version {result['version']}).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare and verify standardized releases.")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_prep = sub.add_parser("prepare", help="Bump version files and add CHANGELOG.md stub on a release branch")
    p_prep.add_argument("version", help="Target semantic version (X.Y.Z)")
    p_prep.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_prep.add_argument("--config", type=Path, default=None, help="Optional path to release.config.json")
    p_prep.add_argument("--date", default=None, help="Release date YYYY-MM-DD (default: today)")
    p_prep.add_argument("--allow-main", action="store_true", help="Allow running directly on main/master")
    p_prep.add_argument("--allow-dirty", action="store_true", help="Allow running with uncommitted changes")

    p_ver = sub.add_parser("verify", help="Verify version alignment, tag format, and CHANGELOG.md")
    p_ver.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_ver.add_argument("--config", type=Path, default=None, help="Optional path to release.config.json")
    p_ver.add_argument("--tag", default="", help="Expected release tag (vX.Y.Z or vX.Y.Z-rc.N)")
    p_ver.add_argument("--write-notes", default="", help="Write extracted GitHub Release notes to FILE")
    p_ver.add_argument("--github-env", default="", help="Append BASE_VERSION/RELEASE_VERSION/IS_PRERELEASE/RELEASE_TITLE to FILE")
    p_ver.add_argument("--json", action="store_true", help="Emit JSON output")

    args = parser.parse_args(argv)
    try:
        if args.subcommand == "prepare":
            return cmd_prepare(args)
        return cmd_verify(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
