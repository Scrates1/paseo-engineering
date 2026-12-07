#!/usr/bin/env python3
"""Universal config-driven & auto-discovering release engine (stdlib only, Python 3.8+).

Supports:
- `inspect`: Auto-detects project ecosystems, distribution shapes, workspace manifests, version files, workflows, and update-notifier eligibility.
- `prepare`: Atomically updates multi-stack version files (`raw`, `json`, `toml`, `yaml`, `xml`, `properties`, `regex`, `glob`), preserves file modes/BOM/CRLF/JSON indentation, handles Flutter `+build` metadata, syncs root lockfiles (`Cargo.lock`, `uv.lock`, `package-lock.json`), and updates/promotes `CHANGELOG.md`.
- `verify`: Enforces path containment, version parity, Go `v2+` module rules, lockfile parity, tag/prefix rules (`-alpha.N`, `-beta.N`, `-rc.N`), and placeholder-free `CHANGELOG.md`; emits release notes, `$GITHUB_ENV`, `$GITHUB_OUTPUT`, and optional static `version.json`.
- `emit-manifest`: Emits a deterministic `version.json` for static CDN / GitHub Pages update checks with double-lock pre-release protection.
"""

from __future__ import annotations

import argparse
import datetime
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
BUILD_META_RE = re.compile(r"^[0-9A-Za-z.-]+$")
TARGET_VERSION_RE = re.compile(
    r"^(\d+\.\d+\.\d+)(?:-(alpha|beta|rc)\.([1-9]\d*))?(?:\+([0-9A-Za-z.-]+))?$"
)
PEP440_PRE_NORM_RE = re.compile(
    r"^(\d+\.\d+\.\d+)(a|b|rc)([1-9]\d*)(?:\+([0-9A-Za-z.-]+))?$"
)
RELEASE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)(?:-(alpha|beta|rc)\.([1-9]\d*))?$")

_PEP440_TAG_TO_SEMVER = {"a": "alpha", "b": "beta", "rc": "rc"}
_SEMVER_TO_PEP440_TAG = {"alpha": "a", "beta": "b", "rc": "rc"}
_PRE_TO_NPM_DIST_TAG = {"alpha": "alpha", "beta": "beta", "rc": "next"}

_OS_ARCH_SUFFIX_LOOKAHEAD = (
    r"(?!-(?:linux|darwin|macos|osx|windows|win32|win64|freebsd|netbsd|openbsd|"
    r"android|ios|amd64|arm64|x86_64|aarch64|386|i686|armv7|s390x|ppc64le|riscv64|"
    r"universal|musl|gnu|msvc)(?:[-._]|$))"
)
_ARCHIVE_EXT_LOOKAHEAD = (
    r"(?!\.(?:zip|tar|gz|tgz|xz|bz2|zst|7z|sha256|sha512|sig|asc|pem|"
    r"msi|exe|dmg|pkg|deb|rpm|apk|ipa|whl|jar|war|AppImage)\b)"
)
EXTRACTED_VER_RE = re.compile(
    r"(?<![0-9.])\d+\.\d+\.\d+"
    rf"(?:{_OS_ARCH_SUFFIX_LOOKAHEAD}-[0-9A-Za-z-]+(?:{_ARCHIVE_EXT_LOOKAHEAD}\.[0-9A-Za-z-]+)*"
    r"|(?:rc|a|b|alpha|beta|dev|post)\d+)?"
    rf"(?:\+[0-9A-Za-z-]+(?:{_ARCHIVE_EXT_LOOKAHEAD}\.[0-9A-Za-z-]+)*)?"
    r"(?!(?:\.\d|[0-9A-Za-z]))"
)

CHANGELOG_PLACEHOLDER = "TODO: Summarize user-facing changes before merging this release PR."
PLACEHOLDER_PATTERNS = [
    re.compile(r"\bTODO\b", re.IGNORECASE),
    re.compile(r"\bTBD\b", re.IGNORECASE),
    re.compile(r"Fill in release notes", re.IGNORECASE),
]

INSPECT_SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "target",
    "dist",
    "build",
    "vendor",
    ".gradle",
    "bin",
    "obj",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
}

STDIO_PROTOCOL_PACKAGES = {
    "@modelcontextprotocol/sdk",
    "fastmcp",
    "mcp",
    "vscode-languageserver",
    "vscode-jsonrpc",
    "pygls",
    "lsprotocol",
    "tower-lsp",
    "lsp-server",
}


# ---------------------------------------------------------------------------
# Path Containment, BOM & Mode-Preserving Atomic File I/O
# ---------------------------------------------------------------------------

def _split_bom(text: str) -> tuple[str, str]:
    if text.startswith("\ufeff"):
        return "\ufeff", text[1:]
    return "", text


def _default_file_mode() -> int:
    cur_umask = os.umask(0)
    os.umask(cur_umask)
    return 0o666 & ~cur_umask


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    desired_mode: int | None = None
    if os.name != "nt":
        try:
            desired_mode = target.stat().st_mode & 0o777
        except OSError:
            desired_mode = _default_file_mode()

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if desired_mode is not None and os.name != "nt":
            os.chmod(tmp_name, desired_mode)
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_text_preserve_eol(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _write_text_preserve_eol(path: Path, content: str) -> None:
    _write_bytes_atomic(path, content.encode("utf-8"))


def _resolve_contained_path(repo_root: Path, rel_path: str, *, label: str = "path") -> Path:
    rel_str = str(rel_path or "").strip()
    if not rel_str:
        raise ValueError(f"Empty {label} in release configuration.")
    raw_p = Path(rel_str)
    if (
        raw_p.is_absolute()
        or rel_str.startswith(("/", "\\"))
        or (len(rel_str) >= 2 and rel_str[1] == ":")
    ):
        raise ValueError(f"Unsafe {label} '{rel_path}': must be a relative path inside repository.")
    if ".." in raw_p.parts:
        raise ValueError(f"Unsafe {label} '{rel_path}': parent directory traversal ('..') is forbidden.")

    root_real = Path(os.path.realpath(str(repo_root)))
    joined = root_real / raw_p
    candidate_real = Path(os.path.realpath(str(joined)))
    if candidate_real == root_real:
        raise ValueError(f"Unsafe {label} '{rel_path}': cannot target repository root directory.")
    try:
        candidate_real.relative_to(root_real)
    except ValueError:
        raise ValueError(
            f"Unsafe {label} '{rel_path}': resolves outside repository root."
        )
    return joined


# ---------------------------------------------------------------------------
# Version, Pre-Release Channel & Build Metadata Parsing
# ---------------------------------------------------------------------------

def normalize_canonical_version(raw: str) -> str:
    trimmed = (raw or "").strip()
    m_pep = PEP440_PRE_NORM_RE.match(trimmed)
    if m_pep:
        base = m_pep.group(1)
        sem_pre = _PEP440_TAG_TO_SEMVER[m_pep.group(2)]
        num = int(m_pep.group(3))
        bmeta = m_pep.group(4)
        suffix = f"+{bmeta}" if bmeta else ""
        return f"{base}-{sem_pre}.{num}{suffix}"
    return trimmed


def parse_target_version(raw: str) -> dict[str, Any]:
    norm = normalize_canonical_version(raw)
    match = TARGET_VERSION_RE.match(norm)
    if not match:
        raise ValueError(
            f"Invalid target version '{raw}'. Expected 'X.Y.Z' (stable) or "
            f"'X.Y.Z-(alpha|beta|rc).N' (pre-release, N >= 1), optionally with '+build'."
        )
    base_version = match.group(1)
    pre_type = match.group(2)
    pre_num = int(match.group(3)) if match.group(3) else None
    build_meta = match.group(4)
    is_prerelease = pre_type is not None and pre_num is not None
    release_version = f"{base_version}-{pre_type}.{pre_num}" if is_prerelease else base_version
    pep440_version = (
        f"{base_version}{_SEMVER_TO_PEP440_TAG[pre_type]}{pre_num}"
        if is_prerelease and pre_type is not None
        else base_version
    )
    npm_dist_tag = _PRE_TO_NPM_DIST_TAG[pre_type] if (is_prerelease and pre_type) else "latest"
    return {
        "baseVersion": base_version,
        "prereleaseType": pre_type,
        "prereleaseNumber": pre_num,
        "rcNumber": pre_num if pre_type == "rc" else None,
        "isPrerelease": is_prerelease,
        "releaseVersion": release_version,
        "pep440Version": pep440_version,
        "buildMetadata": build_meta,
        "npmDistTag": npm_dist_tag,
    }


def parse_release_tag(
    tag: str,
    project_name: str = "Release",
    *,
    tag_prefix: str = "",
) -> dict[str, Any]:
    trimmed = (tag or "").strip()
    prefix = (tag_prefix or "").strip()
    if prefix:
        if not trimmed.startswith(prefix):
            raise ValueError(
                f"Invalid release tag '{trimmed}'. Expected tag starting with prefix '{prefix}' (e.g. '{prefix}v1.0.0')."
            )
        unprefixed = trimmed[len(prefix) :]
    else:
        unprefixed = trimmed

    match = RELEASE_TAG_RE.match(unprefixed)
    if not match:
        expected_example = f"{prefix}vX.Y.Z" if prefix else "vX.Y.Z"
        raise ValueError(
            f"Invalid release tag '{trimmed}'. Expected '{expected_example}' (stable) or "
            f"'{expected_example}-(alpha|beta|rc).N' (pre-release, N >= 1)."
        )
    base_version = match.group(1)
    pre_type = match.group(2)
    pre_num = int(match.group(3)) if match.group(3) else None
    is_prerelease = pre_type is not None and pre_num is not None
    release_version = f"{base_version}-{pre_type}.{pre_num}" if is_prerelease else base_version
    pep440_version = (
        f"{base_version}{_SEMVER_TO_PEP440_TAG[pre_type]}{pre_num}"
        if is_prerelease and pre_type is not None
        else base_version
    )
    npm_dist_tag = _PRE_TO_NPM_DIST_TAG[pre_type] if (is_prerelease and pre_type) else "latest"
    title = (
        f"{project_name} {release_version} (Pre-release)"
        if is_prerelease
        else f"{project_name} {release_version}"
    )
    return {
        "tag": trimmed,
        "tagPrefix": prefix,
        "baseVersion": base_version,
        "prereleaseType": pre_type,
        "prereleaseNumber": pre_num,
        "rcNumber": pre_num if pre_type == "rc" else None,
        "isPrerelease": is_prerelease,
        "releaseVersion": release_version,
        "pep440Version": pep440_version,
        "npmDistTag": npm_dist_tag,
        "title": title,
    }


def _spec_uses_pep440(spec: dict[str, Any]) -> bool:
    if "pep440" in spec:
        return bool(spec["pep440"])
    if str(spec.get("format") or "").lower() == "pep440":
        return True
    rel = str(spec.get("path") or "")
    p = Path(rel)
    if p.name in ("pyproject.toml", "setup.py", "setup.cfg"):
        return True
    if p.suffix in (".py", ".pyi"):
        return True
    return False


def _spec_preserves_build_metadata(spec: dict[str, Any]) -> bool:
    if "preserveBuildMetadata" in spec:
        return bool(spec["preserveBuildMetadata"])
    rel = str(spec.get("path") or "")
    return Path(rel).name == "pubspec.yaml"


def _split_valid_build_metadata(raw_val: str) -> tuple[str, str | None, bool]:
    trimmed = (raw_val or "").strip()
    if "+" not in trimmed:
        return trimmed, None, True
    ver_part, build_part = trimmed.split("+", 1)
    if not build_part or not BUILD_META_RE.match(build_part):
        return trimmed, build_part, False
    return ver_part, build_part, True


def format_version_for_spec(canonical_version: str, spec: dict[str, Any]) -> str:
    parsed = parse_target_version(canonical_version)
    if parsed["isPrerelease"] and _spec_uses_pep440(spec):
        return parsed["pep440Version"]
    return parsed["releaseVersion"]


def _resolve_build_metadata_for_prepare(
    existing_raw_val: str | None,
    *,
    explicit_build: str | None,
    bump_build: bool,
) -> str | None:
    if explicit_build is not None:
        if not BUILD_META_RE.match(explicit_build):
            raise ValueError(f"Invalid build metadata '+{explicit_build}'. Expected [0-9A-Za-z.-]+.")
        return explicit_build

    existing_build: str | None = None
    if existing_raw_val:
        _, bpart, ok = _split_valid_build_metadata(existing_raw_val)
        if ok and bpart:
            existing_build = bpart

    if bump_build:
        if existing_build is None:
            return "1"
        if not existing_build.isdigit():
            raise ValueError(
                f"Cannot --bump-build non-numeric build metadata '+{existing_build}'; pass --build-number explicitly."
            )
        return str(int(existing_build) + 1)

    return existing_build


# ---------------------------------------------------------------------------
# Keep-a-Changelog Extraction & Smart Promotion
# ---------------------------------------------------------------------------

_CHANGELOG_REF_LINK_RE = re.compile(r"^\s*\[[^\]]+\]:\s*\S+.*$")


def extract_changelog_section(changelog_text: str, target_version: str) -> dict[str, str] | None:
    _, clean_text = _split_bom(changelog_text)
    lines = clean_text.replace("\r\n", "\n").split("\n")
    ver_esc = re.escape(target_version)
    heading_re = re.compile(
        rf"^##\s+(?:\[\s*v?{ver_esc}\s*\]|v?{ver_esc})\s*"
        rf"(?:[-–—]\s*(\d{{4}}-\d{{2}}-\d{{2}})|\(\s*(\d{{4}}-\d{{2}}-\d{{2}})\s*\))\s*$"
    )
    start_idx = -1
    heading = ""
    date_str = ""
    for idx, line in enumerate(lines):
        match = heading_re.match(line)
        if match:
            start_idx = idx
            heading = line.strip()
            date_str = match.group(1) or match.group(2) or ""
            break
    if start_idx == -1:
        return None

    end_idx = len(lines)
    for idx in range(start_idx + 1, len(lines)):
        if re.match(r"^##\s+", lines[idx]):
            end_idx = idx
            break

    section_lines = lines[start_idx + 1 : end_idx]
    while section_lines and (not section_lines[-1].strip() or _CHANGELOG_REF_LINK_RE.match(section_lines[-1])):
        section_lines.pop()

    body = "\n".join(section_lines).strip()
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


def _update_changelog_for_prepare(
    raw_cl: str,
    *,
    base_ver: str,
    effective_date: str,
    tag_prefix: str = "",
) -> tuple[str, bool]:
    """Insert or promote a changelog section, returning (new_text, needs_placeholder_fill)."""
    bom, body = _split_bom(raw_cl)
    eol = "\r\n" if "\r\n" in body else "\n"
    norm = body.replace("\r\n", "\n")

    uses_brackets = bool(re.search(r"(?m)^##\s+\[(?:Unreleased|v?\d+\.\d+\.\d+)\]", norm))
    uses_v_prefix = bool(re.search(r"(?m)^##\s+\[?v\d+\.\d+\.\d+\]?", norm))

    ver_label = f"v{base_ver}" if uses_v_prefix else base_ver
    ver_heading_tok = f"[{ver_label}]" if uses_brackets else ver_label
    unrel_heading = "## [Unreleased]" if uses_brackets else "## Unreleased"
    release_heading = f"## {ver_heading_tok} - {effective_date}"

    unrel_re = re.compile(r"(?m)^##\s+\[?Unreleased\]?[ \t]*$")
    m_unrel = unrel_re.search(norm)
    needs_placeholder = True

    if m_unrel:
        after_unrel_pos = m_unrel.end()
        next_h2 = re.search(r"(?m)^##\s+", norm[after_unrel_pos:])
        block_end = after_unrel_pos + next_h2.start() if next_h2 else len(norm)
        raw_unrel_block = norm[after_unrel_pos:block_end]

        # Separate real unreleased content from trailing reference link definitions if at EOF
        block_lines = raw_unrel_block.split("\n")
        footer_lines: list[str] = []
        if not next_h2:
            while block_lines and (
                not block_lines[-1].strip() or _CHANGELOG_REF_LINK_RE.match(block_lines[-1])
            ):
                footer_lines.insert(0, block_lines.pop())
        unrel_content = "\n".join(block_lines).strip()

        has_real_bullets = bool(unrel_content) and len(validate_changelog_body(unrel_content)) == 0
        if has_real_bullets:
            needs_placeholder = False
            replacement_mid = f"\n\n{release_heading}\n\n{unrel_content}\n\n"
        else:
            extra_existing = f"\n\n{unrel_content}" if unrel_content else ""
            replacement_mid = f"\n\n{release_heading}\n\n- {CHANGELOG_PLACEHOLDER}{extra_existing}\n\n"

        tail = norm[block_end:].lstrip("\n")
        if footer_lines and not tail:
            tail = "\n".join(f for f in footer_lines if f.strip()) + "\n"
        rebuilt = norm[: m_unrel.start()] + unrel_heading + replacement_mid + tail
    else:
        first_h2 = re.search(r"(?m)^##\s+", norm)
        stub_block = f"{unrel_heading}\n\n{release_heading}\n\n- {CHANGELOG_PLACEHOLDER}"
        if first_h2:
            prefix_part = norm[: first_h2.start()].rstrip()
            suffix_part = norm[first_h2.start() :]
            if prefix_part:
                rebuilt = f"{prefix_part}\n\n{stub_block}\n\n{suffix_part}"
            else:
                rebuilt = f"# Changelog\n\n{stub_block}\n\n{suffix_part}"
        elif re.match(r"^\s*#\s+", norm):
            rebuilt = f"{norm.rstrip()}\n\n{stub_block}\n"
        else:
            trimmed_rest = norm.lstrip()
            tail_part = f"\n\n{trimmed_rest}" if trimmed_rest else "\n"
            rebuilt = f"# Changelog\n\n{stub_block}{tail_part}"

    # Update Keep-a-Changelog [Unreleased]: https://.../compare/<prev>...HEAD footer link if present
    new_tag = f"{tag_prefix}v{base_ver}"
    footer_unrel_re = re.compile(
        r"(?m)^(\[\s*[Uu]nreleased\s*\]:\s*)(https?://[^\s]+/compare/)(.+?)(\.{2,3})HEAD([ \t]*)$"
    )
    m_foot = footer_unrel_re.search(rebuilt)
    if m_foot and f"[{ver_label}]:" not in rebuilt:
        prev_tag = m_foot.group(3)
        compare_base = m_foot.group(2)
        dots = m_foot.group(4)
        updated_foot = (
            f"{m_foot.group(1)}{compare_base}{new_tag}{dots}HEAD{m_foot.group(5)}\n"
            f"[{ver_label}]: {compare_base}{prev_tag}{dots}{new_tag}"
        )
        rebuilt = rebuilt[: m_foot.start()] + updated_foot + rebuilt[m_foot.end() :]

    if not rebuilt.endswith("\n"):
        rebuilt += "\n"
    if eol == "\r\n":
        rebuilt = rebuilt.replace("\n", "\r\n")
    return bom + rebuilt, needs_placeholder


def format_release_notes(
    *,
    base_version: str,
    release_version: str,
    is_prerelease: bool,
    changelog_body: str,
    archive_prefix: str = "",
    repo_slug: str = "",
    tag: str = "",
) -> str:
    effective_tag = tag or f"v{release_version}"
    parts: list[str] = []
    if is_prerelease:
        parts.extend([
            "> [!WARNING]",
            f"> This is a **pre-release candidate** (`{effective_tag}`) for validation before `v{base_version}`. Stable auto-update checks ignore pre-releases.",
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
            f"- Full release history: [CHANGELOG.md](https://github.com/{repo_slug}/blob/{effective_tag}/CHANGELOG.md)."
        )
    if verify_lines:
        parts.extend(["## Verification", "", *verify_lines, ""])
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Format Handlers: JSON, TOML, YAML, XML, Properties
# ---------------------------------------------------------------------------

def _json_path_parts(dotted: str) -> list[str]:
    # Supports "packages..version" -> ["packages", "", "version"] and "\." escaped literal dots
    parts: list[str] = []
    idx = 0
    buf: list[str] = []
    while idx < len(dotted):
        ch = dotted[idx]
        if ch == "\\" and idx + 1 < len(dotted) and dotted[idx + 1] in (".", "\\"):
            buf.append(dotted[idx + 1])
            idx += 2
            continue
        if ch == ".":
            parts.append("".join(buf))
            buf = []
            if idx + 1 < len(dotted) and dotted[idx + 1] == ".":
                parts.append("")
                idx += 2
                continue
        else:
            buf.append(ch)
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


def _dump_json_preserve_style(data: Any, original_raw: str) -> str:
    bom, body = _split_bom(original_raw)
    eol = "\r\n" if "\r\n" in body else "\n"
    norm = body.replace("\r\n", "\n")
    has_trailing_nl = norm.endswith("\n")

    m_indent = re.search(r'(?m)^([ \t]+)"', norm)
    if m_indent:
        ws = m_indent.group(1)
        indent: int | str | None = "\t" if ws.startswith("\t") else len(ws)
        serialized = json.dumps(data, ensure_ascii=False, indent=indent)
    elif "\n" not in norm.strip():
        sep_colon = ": " if '": ' in norm else ":"
        sep_comma = ", " if ", " in norm else ","
        serialized = json.dumps(data, ensure_ascii=False, separators=(sep_comma, sep_colon))
    else:
        serialized = json.dumps(data, ensure_ascii=False, indent=2)

    if has_trailing_nl:
        serialized += "\n"
    if eol == "\r\n":
        serialized = serialized.replace("\n", "\r\n")
    return bom + serialized


def _strip_toml_inline_comment(line: str) -> str:
    idx = 0
    n = len(line)
    in_quote: str | None = None
    while idx < n:
        if in_quote is not None:
            if in_quote in ('"', '"""') and line[idx] == "\\":
                idx += 2
                continue
            qlen = len(in_quote)
            if line[idx : idx + qlen] == in_quote:
                in_quote = None
                idx += qlen
                continue
            idx += 1
        else:
            if line[idx : idx + 3] in ('"""', "'''"):
                in_quote = line[idx : idx + 3]
                idx += 3
                continue
            ch = line[idx]
            if ch in ('"', "'"):
                in_quote = ch
                idx += 1
                continue
            if ch == "#":
                return line[:idx]
            idx += 1
    return line


def _normalize_toml_section_name(raw_header: str) -> str:
    segments: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    escaped = False
    for ch in raw_header.strip():
        if in_quote:
            if in_quote == '"' and ch == "\\" and not escaped:
                escaped = True
                continue
            if ch == in_quote and not escaped:
                in_quote = None
            else:
                buf.append(ch)
            escaped = False
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == ".":
                segments.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
    segments.append("".join(buf).strip())
    return ".".join(s for s in segments if s)


def _parse_toml_header(cleaned_line: str) -> tuple[str, bool] | None:
    s = cleaned_line.strip()
    if not (s.startswith("[") and s.endswith("]")):
        return None
    is_array = s.startswith("[[") and s.endswith("]]") and len(s) >= 5
    if s.startswith("[[") and not is_array:
        return None
    inner = s[2:-2] if is_array else s[1:-1]
    if not inner.strip():
        return None
    in_quote: str | None = None
    escaped = False
    for ch in inner:
        if in_quote:
            if in_quote == '"' and ch == "\\" and not escaped:
                escaped = True
                continue
            if ch == in_quote and not escaped:
                in_quote = None
            escaped = False
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch in ("[", "]"):
                return None
    if in_quote is not None:
        return None
    return _normalize_toml_section_name(inner), is_array


def _advance_toml_state(
    line: str,
    active_delim: str | None,
    bracket_depth: int,
) -> tuple[str | None, int]:
    idx = 0
    n = len(line)
    state = active_delim
    depth = bracket_depth
    while idx < n:
        if state is not None:
            if state == '"""' and line[idx] == "\\":
                idx += 2
                continue
            if line[idx : idx + 3] == state:
                state = None
                idx += 3
                continue
            idx += 1
        else:
            ch = line[idx]
            if ch == "#":
                break
            if line[idx : idx + 3] in ('"""', "'''"):
                state = line[idx : idx + 3]
                idx += 3
                continue
            if ch in ('"', "'"):
                quote = ch
                idx += 1
                while idx < n:
                    if quote == '"' and line[idx] == "\\":
                        idx += 2
                        continue
                    if line[idx] == quote:
                        idx += 1
                        break
                    idx += 1
                continue
            if ch in ("{", "["):
                depth += 1
            elif ch in ("}", "]") and depth > 0:
                depth -= 1
            idx += 1
    return state, depth


def _toml_read_or_update(
    raw_text: str,
    *,
    section: str,
    key: str = "version",
    new_value: str | None = None,
) -> tuple[str | None, str]:
    bom, body_text = _split_bom(raw_text)
    target_section = _normalize_toml_section_name(section) if section else ""
    key_pat = rf'(?:{re.escape(key)}|"{re.escape(key)}"|\'{re.escape(key)}\')'
    dq_line_re = re.compile(
        rf'^(?P<prefix>\s*{key_pat}\s*=\s*)"(?!"")(?P<val>(?:\\.|[^"\\\r\n])*)"(?P<suffix>\s*(?:#.*)?)$'
    )
    sq_line_re = re.compile(
        rf"^(?P<prefix>\s*{key_pat}\s*=\s*)'(?!'')(?P<val>[^'\r\n]*)'(?P<suffix>\s*(?:#.*)?)$"
    )

    lines = body_text.splitlines(keepends=True)
    current_section = ""
    section_seen = target_section == ""
    multiline_delim: str | None = None
    bracket_depth = 0
    matched_values: list[str] = []
    out_lines: list[str] = []

    for full_line in lines:
        if full_line.endswith("\r\n"):
            body, eol = full_line[:-2], "\r\n"
        elif full_line.endswith("\n"):
            body, eol = full_line[:-1], "\n"
        else:
            body, eol = full_line, ""

        if multiline_delim is not None or bracket_depth > 0:
            out_lines.append(full_line)
            multiline_delim, bracket_depth = _advance_toml_state(body, multiline_delim, bracket_depth)
            continue

        stripped_no_comment = _strip_toml_inline_comment(body).strip()
        hdr = _parse_toml_header(stripped_no_comment)
        if hdr is not None:
            current_section = hdr[0]
            if current_section == target_section:
                section_seen = True
            out_lines.append(full_line)
            continue

        if current_section == target_section:
            m_dq = dq_line_re.match(body)
            m_sq = sq_line_re.match(body) if not m_dq else None
            if m_dq or m_sq:
                m_kv = m_dq or m_sq
                assert m_kv is not None
                qchar = '"' if m_dq else "'"
                matched_values.append(m_kv.group("val").strip())
                if new_value is not None:
                    rebuilt = f"{m_kv.group('prefix')}{qchar}{new_value}{qchar}{m_kv.group('suffix')}{eol}"
                    out_lines.append(rebuilt)
                else:
                    out_lines.append(full_line)
                multiline_delim, bracket_depth = _advance_toml_state(body, multiline_delim, bracket_depth)
                continue

        out_lines.append(full_line)
        multiline_delim, bracket_depth = _advance_toml_state(body, multiline_delim, bracket_depth)

    if not section_seen:
        if new_value is not None:
            raise ValueError(f"TOML section '[{target_section}]' not found.")
        return None, raw_text
    if len(matched_values) > 1:
        raise ValueError(f"Duplicate key '{key}' in TOML section '[{target_section}]'.")
    if not matched_values:
        if new_value is not None:
            raise ValueError(f"Key '{key}' not found in TOML section '[{target_section}]'.")
        return None, raw_text
    return matched_values[0], bom + "".join(out_lines)


def _toml_project_has_dynamic_version(raw_text: str) -> bool:
    _, body_text = _split_bom(raw_text)
    current_section = ""
    multiline_delim: str | None = None
    bracket_depth = 0
    project_chunks: list[str] = []

    for full_line in body_text.splitlines():
        if multiline_delim is not None:
            multiline_delim, bracket_depth = _advance_toml_state(full_line, multiline_delim, bracket_depth)
            continue
        cleaned = _strip_toml_inline_comment(full_line)
        if bracket_depth == 0:
            hdr = _parse_toml_header(cleaned.strip())
            if hdr is not None:
                current_section = hdr[0]
                continue
        if current_section == "project":
            project_chunks.append(cleaned)
        multiline_delim, bracket_depth = _advance_toml_state(full_line, multiline_delim, bracket_depth)

    joined = "\n".join(project_chunks)
    m_dyn = re.search(r"(?:^|\n)\s*dynamic\s*=\s*\[([^\]]*)\]", joined)
    if not m_dyn:
        return False
    items = m_dyn.group(1)
    return bool(re.search(r"""['"]version['"]""", items))


def _yaml_read_or_update(
    raw_text: str,
    *,
    key: str = "version",
    section: str = "",
    new_value: str | None = None,
) -> tuple[str | None, str]:
    bom, body_text = _split_bom(raw_text)
    target_parts = [p.strip() for p in section.split(".") if p.strip()] if section else []
    key_pat = rf'(?:{re.escape(key)}|"{re.escape(key)}"|\'{re.escape(key)}\')'
    dq_re = re.compile(
        rf'^(?P<prefix>[ ]*{key_pat}\s*:\s*)"(?P<val>(?:\\.|[^"\\\r\n])*)"(?P<suffix>\s*(?:#.*)?)$'
    )
    sq_re = re.compile(
        rf"^(?P<prefix>[ ]*{key_pat}\s*:\s*)'(?P<val>[^'\r\n]*)'(?P<suffix>\s*(?:#.*)?)$"
    )
    uq_re = re.compile(
        rf"^(?P<prefix>[ ]*{key_pat}\s*:\s*)(?P<val>[^\"'\s#|>\[\{{](?:.*?\S)?)(?P<suffix>[ \t]+#.*|[ \t]*)$"
    )
    map_hdr_re = re.compile(
        r"""^[ ]*(?P<mkey>"[^"\r\n]+"|'[^'\r\n]+'|[A-Za-z0-9_./-]+)\s*:\s*(?:(?P<block>[|>][+-]?\d*)\s*)?(?:[ \t]+#.*|#.*)?$"""
    )

    lines = body_text.splitlines(keepends=True)
    stack: list[tuple[int, str]] = []
    block_indent: int | None = None
    in_sequence_at_indent: int | None = None
    matched_val: str | None = None
    out_lines: list[str] = []

    for full_line in lines:
        if full_line.endswith("\r\n"):
            body, eol = full_line[:-2], "\r\n"
        elif full_line.endswith("\n"):
            body, eol = full_line[:-1], "\n"
        else:
            body, eol = full_line, ""

        stripped = body.strip()
        if not stripped or stripped.startswith("#"):
            out_lines.append(full_line)
            continue
        if stripped in ("---", "..."):
            stack.clear()
            block_indent = None
            in_sequence_at_indent = None
            out_lines.append(full_line)
            continue

        indent = len(body) - len(body.lstrip(" "))
        if block_indent is not None:
            if indent > block_indent:
                out_lines.append(full_line)
                continue
            block_indent = None

        if in_sequence_at_indent is not None and indent <= in_sequence_at_indent:
            if not stripped.startswith("- ") and stripped != "-":
                in_sequence_at_indent = None

        while stack and stack[-1][0] >= indent:
            stack.pop()

        if stripped.startswith("- ") or stripped == "-":
            in_sequence_at_indent = indent
            out_lines.append(full_line)
            continue

        if in_sequence_at_indent is not None and indent > in_sequence_at_indent:
            out_lines.append(full_line)
            continue

        if not target_parts:
            in_scope = indent == 0 and len(stack) == 0
        else:
            in_scope = [k for _, k in stack] == target_parts and indent > stack[-1][0]

        if in_scope and matched_val is None:
            m_dq = dq_re.match(body)
            m_sq = sq_re.match(body) if not m_dq else None
            m_uq = uq_re.match(body) if (not m_dq and not m_sq) else None
            if m_dq:
                matched_val = m_dq.group("val").strip()
                if new_value is not None:
                    out_lines.append(f'{m_dq.group("prefix")}"{new_value}"{m_dq.group("suffix")}{eol}')
                else:
                    out_lines.append(full_line)
                continue
            if m_sq:
                matched_val = m_sq.group("val").strip()
                if new_value is not None:
                    out_lines.append(f"{m_sq.group('prefix')}'{new_value}'{m_sq.group('suffix')}{eol}")
                else:
                    out_lines.append(full_line)
                continue
            if m_uq:
                matched_val = m_uq.group("val").strip()
                if new_value is not None:
                    out_lines.append(f"{m_uq.group('prefix')}{new_value}{m_uq.group('suffix')}{eol}")
                else:
                    out_lines.append(full_line)
                continue

        m_hdr = map_hdr_re.match(body)
        if m_hdr:
            raw_mkey = m_hdr.group("mkey").strip()
            if len(raw_mkey) >= 2 and raw_mkey[0] == raw_mkey[-1] and raw_mkey[0] in ('"', "'"):
                raw_mkey = raw_mkey[1:-1]
            stack.append((indent, raw_mkey))
            if m_hdr.group("block"):
                block_indent = indent

        out_lines.append(full_line)

    if matched_val is None and new_value is not None:
        scope_desc = f"section '{section}'" if section else "top-level"
        raise ValueError(f"YAML key '{key}' not found in {scope_desc}.")
    return matched_val, bom + "".join(out_lines)


def _properties_line_continues(body: str) -> bool:
    trailing_backslashes = len(body) - len(body.rstrip("\\"))
    return (trailing_backslashes % 2) == 1


def _properties_read_or_update(
    raw_text: str,
    *,
    key: str = "version",
    new_value: str | None = None,
) -> tuple[str | None, str]:
    bom, body_text = _split_bom(raw_text)
    kv_re = re.compile(
        rf"^(?P<lead>[ \t]*{re.escape(key)})(?P<sep>[ \t]*[=:][ \t]*|[ \t]+)(?P<val>.*?)(?P<trail>[ \t]*)$"
    )
    lines = body_text.splitlines(keepends=True)
    in_continuation = False
    matched_val: str | None = None
    out_lines: list[str] = []

    for full_line in lines:
        if full_line.endswith("\r\n"):
            body, eol = full_line[:-2], "\r\n"
        elif full_line.endswith("\n"):
            body, eol = full_line[:-1], "\n"
        else:
            body, eol = full_line, ""

        if in_continuation:
            out_lines.append(full_line)
            in_continuation = _properties_line_continues(body)
            continue

        stripped = body.lstrip(" \t")
        if not stripped or stripped.startswith(("#", "!")):
            out_lines.append(full_line)
            continue

        m_kv = kv_re.match(body)
        if m_kv and matched_val is None and not _properties_line_continues(body):
            matched_val = m_kv.group("val").strip()
            if new_value is not None:
                out_lines.append(f"{m_kv.group('lead')}{m_kv.group('sep')}{new_value}{m_kv.group('trail')}{eol}")
            else:
                out_lines.append(full_line)
            continue

        out_lines.append(full_line)
        in_continuation = _properties_line_continues(body)

    if matched_val is None and new_value is not None:
        raise ValueError(f"Properties key '{key}' not found.")
    return matched_val, bom + "".join(out_lines)


def _xml_local_name(raw_tag: str) -> str:
    name = raw_tag.strip()
    if ":" in name:
        name = name.split(":", 1)[1]
    return name


def _xml_find_tag_end(text: str, start_idx: int) -> int:
    idx = start_idx + 1
    n = len(text)
    in_quote: str | None = None
    while idx < n:
        ch = text[idx]
        if in_quote:
            if ch == in_quote:
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == ">":
                return idx
        idx += 1
    return -1


def _xml_read_or_update(
    raw_text: str,
    *,
    tag: str = "",
    xpath: str = "",
    new_value: str | None = None,
) -> tuple[str | None, str]:
    bom, body = _split_bom(raw_text)
    ET.fromstring(body)

    xpath_parts = [p.strip() for p in xpath.strip("/").split("/") if p.strip()] if xpath else []
    target_tags = {tag} if tag else {"version", "Version"}
    excluded_containers = {
        "parent",
        "dependencies",
        "dependencyManagement",
        "build",
        "profiles",
        "reporting",
        "ItemGroup",
    }

    stack: list[tuple[str, int]] = []
    matches: list[tuple[int, int, str]] = []
    idx = 0
    n = len(body)

    while idx < n:
        lt = body.find("<", idx)
        if lt == -1:
            break
        if body.startswith("<!--", lt):
            end_comment = body.find("-->", lt + 4)
            if end_comment == -1:
                break
            idx = end_comment + 3
            continue
        if body.startswith("<![CDATA[", lt):
            end_cdata = body.find("]]>", lt + 9)
            if end_cdata == -1:
                break
            idx = end_cdata + 3
            continue
        if body.startswith("<?", lt):
            end_pi = body.find("?>", lt + 2)
            if end_pi == -1:
                break
            idx = end_pi + 2
            continue
        if body.startswith("<!", lt):
            end_decl = _xml_find_tag_end(body, lt)
            if end_decl == -1:
                break
            idx = end_decl + 1
            continue

        gt = _xml_find_tag_end(body, lt)
        if gt == -1:
            break
        inner = body[lt + 1 : gt].strip()
        if not inner:
            idx = gt + 1
            continue

        if inner.startswith("/"):
            close_name = _xml_local_name(inner[1:].split()[0])
            if stack and stack[-1][0] == close_name:
                path_names = [name for name, _ in stack]
                _, content_start = stack.pop()
                is_match = False
                if xpath_parts:
                    is_match = path_names == xpath_parts
                elif close_name in target_tags:
                    if path_names == ["project", close_name]:
                        is_match = True
                    elif path_names == ["Project", "PropertyGroup", close_name]:
                        is_match = True
                    elif len(path_names) == 2 and path_names[0] not in excluded_containers:
                        is_match = True
                if is_match:
                    raw_inner = body[content_start:lt]
                    if "<" not in raw_inner:
                        matches.append((content_start, lt, raw_inner))
        elif not inner.endswith("/"):
            open_token = inner.split()[0].rstrip("/")
            open_name = _xml_local_name(open_token)
            stack.append((open_name, gt + 1))

        idx = gt + 1

    if not matches:
        if new_value is not None:
            desc = xpath if xpath else (tag or "version/Version")
            raise ValueError(f"XML version element '{desc}' not found at project scope.")
        return None, raw_text

    first_start, first_end, first_raw = matches[0]
    val = first_raw.strip()
    if new_value is None:
        return val, raw_text

    m_ws = re.match(r"^(\s*)(.*?)(\s*)$", first_raw, re.DOTALL)
    lead_ws = m_ws.group(1) if m_ws else ""
    trail_ws = m_ws.group(3) if m_ws else ""
    updated_body = body[:first_start] + lead_ws + new_value + trail_ws + body[first_end:]
    ET.fromstring(updated_body)
    return val, bom + updated_body


def _extract_regex_match_versions(match: re.Match[str]) -> list[str]:
    group_dict = match.groupdict()
    if "version" in group_dict and group_dict["version"] is not None:
        return [group_dict["version"].strip()]
    return [xm.group(0) for xm in EXTRACTED_VER_RE.finditer(match.group(0))]


# ---------------------------------------------------------------------------
# Spec Expansion (`glob`), Lockfile Sync/Verify & Go Module Checks
# ---------------------------------------------------------------------------

def _expand_version_file_specs(repo_root: Path, raw_specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    root_real = Path(os.path.realpath(str(repo_root)))

    for spec in raw_specs:
        if not isinstance(spec, dict):
            raise ValueError("Each entry in versionFiles must be a JSON object.")
        if "glob" in spec and spec["glob"] is not None:
            pattern = str(spec["glob"]).strip()
            if not pattern:
                raise ValueError("Empty versionFiles.glob pattern.")
            if (
                Path(pattern).is_absolute()
                or pattern.startswith(("/", "\\"))
                or (len(pattern) >= 2 and pattern[1] == ":")
                or ".." in Path(pattern).parts
            ):
                raise ValueError(f"Unsafe versionFiles.glob '{pattern}': must be a relative pattern without '..'.")
            excludes = [str(x).strip() for x in (spec.get("exclude") or []) if str(x).strip()]
            matched_rels: list[str] = []
            for candidate in sorted(root_real.glob(pattern)):
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                rel_posix = candidate.relative_to(root_real).as_posix()
                _resolve_contained_path(root_real, rel_posix, label="versionFiles.glob")
                rel_parts = rel_posix.split("/")
                if any(seg in INSPECT_SKIP_DIRS for seg in rel_parts[:-1]):
                    continue
                if any(fnmatch.fnmatch(rel_posix, ex) or rel_posix == ex for ex in excludes):
                    continue
                matched_rels.append(rel_posix)

            if not matched_rels and not bool(spec.get("allowEmpty", False)):
                raise ValueError(f"versionFiles glob '{pattern}' matched 0 files in repository.")

            for rel_posix in matched_rels:
                item = {k: v for k, v in spec.items() if k not in ("glob", "exclude", "allowEmpty")}
                item["path"] = rel_posix
                expanded.append(item)
        else:
            rel = str(spec.get("path") or "").strip()
            _resolve_contained_path(root_real, rel, label="versionFiles.path")
            item = dict(spec)
            item["path"] = Path(rel).as_posix()
            expanded.append(item)
    return expanded


def _norm_pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def _collect_managed_lockfile_targets(
    repo_root: Path,
    expanded_specs: list[dict[str, Any]],
    *,
    canonical_release_ver: str,
    prerelease_mode: str,
    base_ver: str,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Return (cargo_pkg_versions, uv_pkg_versions, npm_pkg_dir_versions)."""
    cargo_targets: dict[str, str] = {}
    uv_targets: dict[str, str] = {}
    npm_dir_targets: dict[str, str] = {}
    updates_cargo_workspace_ver = False
    cargo_workspace_expected = ""

    for spec in expanded_specs:
        rel = spec["path"]
        p = Path(rel)
        expected = (
            format_version_for_spec(canonical_release_ver, spec)
            if prerelease_mode == "manifest"
            else base_ver
        )
        target_file = _resolve_contained_path(repo_root, rel)
        if not target_file.is_file():
            continue

        if p.name == "Cargo.toml" and spec.get("type") == "toml":
            try:
                raw = _read_text_preserve_eol(target_file)
            except (OSError, UnicodeDecodeError):
                continue
            sec = str(spec.get("section") or "")
            if sec == "package":
                pkg_name, _ = _toml_read_or_update(raw, section="package", key="name")
                if pkg_name:
                    cargo_targets[pkg_name] = expected
            elif sec == "workspace.package":
                updates_cargo_workspace_ver = True
                cargo_workspace_expected = expected

        elif p.name == "pyproject.toml" and spec.get("type") == "toml":
            try:
                raw = _read_text_preserve_eol(target_file)
            except (OSError, UnicodeDecodeError):
                continue
            sec = str(spec.get("section") or "project")
            pkg_name, _ = _toml_read_or_update(raw, section=sec, key="name")
            if pkg_name:
                uv_targets[_norm_pep503(pkg_name)] = expected

        elif p.name == "package.json" and spec.get("type") == "json":
            if "version" in spec.get("keys", ["version"]):
                parent_rel = "" if p.parent == Path(".") else p.parent.as_posix()
                npm_dir_targets[parent_rel] = expected

    if updates_cargo_workspace_ver:
        for fpath in _walk_repo_bounded(repo_root, max_depth=4):
            if fpath.name != "Cargo.toml":
                continue
            try:
                raw = _read_text_preserve_eol(fpath)
            except (OSError, UnicodeDecodeError):
                continue
            if re.search(r"(?m)^\s*version\s*\.\s*workspace\s*=\s*true\b", raw):
                pkg_name, _ = _toml_read_or_update(raw, section="package", key="name")
                if pkg_name and pkg_name not in cargo_targets:
                    cargo_targets[pkg_name] = cargo_workspace_expected

    return cargo_targets, uv_targets, npm_dir_targets


def _sync_or_verify_lockfile_packages(
    raw_text: str,
    *,
    targets: dict[str, str],
    mode: str,
    update: bool,
) -> tuple[list[str], str, bool]:
    """Scan [[package]] blocks in Cargo.lock (mode='cargo') or uv.lock (mode='uv')."""
    bom, body = _split_bom(raw_text)
    lines = body.splitlines(keepends=True)
    blocks: list[list[str]] = []
    cur: list[str] = []
    for ln in lines:
        if re.match(r"^\s*\[\[package\]\]\s*$", ln):
            if cur:
                blocks.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        blocks.append(cur)

    name_re = re.compile(r'^\s*name\s*=\s*"([^"\r\n]+)"\s*$')
    ver_re = re.compile(r'^(?P<pre>\s*version\s*=\s*")(?P<val>[^"\r\n]+)(?P<post>"\s*)$')
    src_re = re.compile(r"^\s*source\s*=\s*(?P<sval>.+?)\s*$")

    errors: list[str] = []
    changed = False
    out_chunks: list[str] = []
    lock_label = "Cargo.lock" if mode == "cargo" else "uv.lock"

    for blk in blocks:
        if not blk or not re.match(r"^\s*\[\[package\]\]\s*$", blk[0]):
            out_chunks.extend(blk)
            continue

        pkg_name: str | None = None
        pkg_ver: str | None = None
        ver_idx = -1
        source_val: str | None = None

        for idx, full_ln in enumerate(blk):
            clean_ln = full_ln.rstrip("\r\n")
            m_n = name_re.match(clean_ln)
            if m_n and pkg_name is None:
                pkg_name = m_n.group(1)
                continue
            m_v = ver_re.match(clean_ln)
            if m_v and pkg_ver is None:
                pkg_ver = m_v.group("val")
                ver_idx = idx
                continue
            m_s = src_re.match(clean_ln)
            if m_s and source_val is None:
                source_val = m_s.group("sval")

        lookup_key = _norm_pep503(pkg_name) if (mode == "uv" and pkg_name) else (pkg_name or "")
        is_local = False
        if mode == "cargo":
            is_local = source_val is None
        else:
            is_local = source_val is None or any(
                tok in source_val for tok in ("editable", "virtual", "directory")
            )

        if pkg_name and is_local and lookup_key in targets and ver_idx >= 0 and pkg_ver is not None:
            expected_ver = targets[lookup_key]
            if pkg_ver != expected_ver:
                if update:
                    orig_ln = blk[ver_idx]
                    eol = "\r\n" if orig_ln.endswith("\r\n") else ("\n" if orig_ln.endswith("\n") else "")
                    m_v = ver_re.match(orig_ln.rstrip("\r\n"))
                    assert m_v is not None
                    blk[ver_idx] = f"{m_v.group('pre')}{expected_ver}{m_v.group('post')}{eol}"
                    changed = True
                else:
                    errors.append(
                        f"{lock_label} package '{pkg_name}' version is '{pkg_ver}', expected '{expected_ver}'."
                    )
        out_chunks.extend(blk)

    return errors, bom + "".join(out_chunks), changed


def _sync_or_verify_package_lock(
    repo_root: Path,
    npm_dir_targets: dict[str, str],
    *,
    update: bool,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    touched: list[str] = []
    if not npm_dir_targets:
        return errors, touched

    root_lock = repo_root / "package-lock.json"
    if root_lock.is_file() and not root_lock.is_symlink():
        try:
            raw = _read_text_preserve_eol(root_lock)
            _, clean_json = _split_bom(raw)
            data = json.loads(clean_json)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return [f"package-lock.json parse error: {exc}"], touched

        changed = False
        if "" in npm_dir_targets:
            exp_root = npm_dir_targets[""]
            if isinstance(data.get("version"), str) and data["version"] != exp_root:
                if update:
                    data["version"] = exp_root
                    changed = True
                else:
                    errors.append(
                        f"package-lock.json [version] is '{data['version']}', expected '{exp_root}'."
                    )
            pkgs_obj = data.get("packages")
            if isinstance(pkgs_obj, dict) and isinstance(pkgs_obj.get(""), dict):
                root_entry = pkgs_obj[""]
                if isinstance(root_entry.get("version"), str) and root_entry["version"] != exp_root:
                    if update:
                        root_entry["version"] = exp_root
                        changed = True
                    else:
                        errors.append(
                            f"package-lock.json [packages..version] is '{root_entry['version']}', expected '{exp_root}'."
                        )

        pkgs_map = data.get("packages")
        if isinstance(pkgs_map, dict):
            for subdir, exp_ver in sorted(npm_dir_targets.items()):
                if not subdir:
                    continue
                entry = pkgs_map.get(subdir)
                if isinstance(entry, dict) and isinstance(entry.get("version"), str):
                    if entry["version"] != exp_ver:
                        if update:
                            entry["version"] = exp_ver
                            changed = True
                        else:
                            errors.append(
                                f"package-lock.json [packages.{subdir}.version] is '{entry['version']}', expected '{exp_ver}'."
                            )

        if update and changed:
            _write_text_preserve_eol(root_lock, _dump_json_preserve_style(data, raw))
            touched.append("package-lock.json")

    return errors, touched


def _verify_go_module_major_path(
    repo_root: Path,
    *,
    effective_prefix: str,
    base_version: str,
) -> list[str]:
    if effective_prefix == "":
        go_mod_rel = "go.mod"
    elif effective_prefix.endswith("/"):
        go_mod_rel = f"{effective_prefix.rstrip('/')}/go.mod"
    else:
        return []

    try:
        go_mod_path = _resolve_contained_path(repo_root, go_mod_rel, label="go.mod")
    except ValueError as exc:
        return [str(exc)]

    if not go_mod_path.is_file():
        return []

    try:
        raw = _read_text_preserve_eol(go_mod_path)
    except (OSError, UnicodeDecodeError) as exc:
        return [f"{go_mod_rel} read error: {exc}"]

    _, body = _split_bom(raw)
    cleaned_lines = [ln.split("//", 1)[0] for ln in body.splitlines()]
    m_mod = re.search(r'(?m)^\s*module\s+(?:"([^"]+)"|(\S+))', "\n".join(cleaned_lines))
    if not m_mod:
        return []
    mod_path = (m_mod.group(1) or m_mod.group(2) or "").strip()
    major = int(base_version.split(".", 1)[0])

    if mod_path.startswith("gopkg.in/"):
        if not mod_path.endswith(f".v{major}"):
            return [
                f"{go_mod_rel} module path '{mod_path}' must end with '.v{major}' for v{major} releases."
            ]
        return []

    if major >= 2 and not mod_path.endswith(f"/v{major}"):
        return [
            f"{go_mod_rel} module path '{mod_path}' must end with '/v{major}' for Go v{major}+ releases "
            f"(Go Semantic Import Versioning)."
        ]
    if major in (0, 1) and re.search(r"/v[01]$", mod_path):
        return [
            f"{go_mod_rel} module path '{mod_path}' must not end with '/v0' or '/v1' for Go v{major} releases."
        ]
    return []


# ---------------------------------------------------------------------------
# Configuration Loading, Auto-Discovery & Inspection
# ---------------------------------------------------------------------------

def _detect_toml_sections_for_file(path: Path, candidate_sections: tuple[str, ...]) -> list[str]:
    try:
        raw = _read_text_preserve_eol(path)
    except (OSError, UnicodeDecodeError):
        return []
    found: list[str] = []
    is_pyproject = path.name == "pyproject.toml"
    has_dyn = _toml_project_has_dynamic_version(raw) if is_pyproject else False
    for sec in candidate_sections:
        if is_pyproject and sec == "project" and has_dyn:
            val, _ = _toml_read_or_update(raw, section="project", key="version")
            if val is None:
                continue
        val, _ = _toml_read_or_update(raw, section=sec, key="version")
        if val is not None and EXTRACTED_VER_RE.search(val):
            found.append(sec)
    return found


def _infer_git_repo_slug(repo_root: Path) -> str:
    if not (repo_root / ".git").exists():
        return ""
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root), "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
            check=False,
        )
        url = (res.stdout or "").strip()
        m = re.search(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$", url)
        return m.group(1) if m else ""
    except OSError:
        return ""


def load_release_config(repo_root: Path, config_path: Path | None = None) -> dict[str, Any]:
    candidate = config_path if config_path is not None else repo_root / "release.config.json"
    if candidate.is_file():
        return json.loads(candidate.read_text(encoding="utf-8-sig"))

    version_files: list[dict[str, Any]] = []
    if (repo_root / "VERSION").is_file():
        version_files.append({"path": "VERSION", "type": "raw"})
    if (repo_root / "package.json").is_file():
        try:
            pkg_data = json.loads((repo_root / "package.json").read_text(encoding="utf-8-sig"))
            if isinstance(pkg_data.get("version"), str):
                version_files.append({"path": "package.json", "type": "json", "keys": ["version"]})
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    if (repo_root / "package-lock.json").is_file():
        try:
            lock_data = json.loads((repo_root / "package-lock.json").read_text(encoding="utf-8-sig"))
            keys: list[str] = []
            if isinstance(_get_json_key(lock_data, "version"), str):
                keys.append("version")
            if isinstance(_get_json_key(lock_data, "packages..version"), str):
                keys.append("packages..version")
            if keys:
                version_files.append({"path": "package-lock.json", "type": "json", "keys": keys})
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    if (repo_root / "pyproject.toml").is_file():
        for sec in _detect_toml_sections_for_file(repo_root / "pyproject.toml", ("project", "tool.poetry")):
            version_files.append({
                "path": "pyproject.toml",
                "type": "toml",
                "section": sec,
                "key": "version",
                "pep440": True,
            })
    if (repo_root / "Cargo.toml").is_file():
        for sec in _detect_toml_sections_for_file(repo_root / "Cargo.toml", ("package", "workspace.package")):
            version_files.append({
                "path": "Cargo.toml",
                "type": "toml",
                "section": sec,
                "key": "version",
            })
    if (repo_root / "Chart.yaml").is_file():
        try:
            val, _ = _yaml_read_or_update(_read_text_preserve_eol(repo_root / "Chart.yaml"), key="version")
            if val:
                version_files.append({"path": "Chart.yaml", "type": "yaml", "key": "version"})
        except (OSError, UnicodeDecodeError):
            pass
    if (repo_root / "pubspec.yaml").is_file():
        try:
            val, _ = _yaml_read_or_update(_read_text_preserve_eol(repo_root / "pubspec.yaml"), key="version")
            if val:
                version_files.append({
                    "path": "pubspec.yaml",
                    "type": "yaml",
                    "key": "version",
                    "preserveBuildMetadata": True,
                })
        except (OSError, UnicodeDecodeError):
            pass
    if (repo_root / "gradle.properties").is_file():
        try:
            gp_raw = _read_text_preserve_eol(repo_root / "gradle.properties")
            for gp_key in ("version", "VERSION_NAME"):
                val, _ = _properties_read_or_update(gp_raw, key=gp_key)
                if val and not val.startswith("$") and EXTRACTED_VER_RE.search(val):
                    version_files.append({"path": "gradle.properties", "type": "properties", "key": gp_key})
        except (OSError, UnicodeDecodeError):
            pass
    for gradle_file in ("build.gradle", "build.gradle.kts"):
        if (repo_root / gradle_file).is_file():
            try:
                g_raw = _read_text_preserve_eol(repo_root / gradle_file)
                g_pat = r'(?m)^(version\s*=\s*["\'])\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(["\'])'
                if len(list(re.finditer(g_pat, g_raw))) == 1:
                    version_files.append({
                        "path": gradle_file,
                        "type": "regex",
                        "pattern": g_pat,
                        "replacement": r"\g<1>{version}\g<2>",
                        "count": 1,
                    })
            except (OSError, UnicodeDecodeError):
                pass
    if (repo_root / "pom.xml").is_file():
        try:
            val, _ = _xml_read_or_update(_read_text_preserve_eol(repo_root / "pom.xml"), tag="version")
            if val and not val.startswith("${"):
                version_files.append({"path": "pom.xml", "type": "xml", "tag": "version"})
        except (OSError, UnicodeDecodeError, ET.ParseError):
            pass
    if (repo_root / "Directory.Build.props").is_file():
        try:
            val, _ = _xml_read_or_update(
                _read_text_preserve_eol(repo_root / "Directory.Build.props"), tag="Version"
            )
            if val and not val.startswith("$("):
                version_files.append({"path": "Directory.Build.props", "type": "xml", "tag": "Version"})
        except (OSError, UnicodeDecodeError, ET.ParseError):
            pass

    cfg: dict[str, Any] = {
        "projectName": repo_root.name,
        "repoSlug": _infer_git_repo_slug(repo_root),
        "archivePrefix": repo_root.name,
        "changelog": "CHANGELOG.md",
        "prereleaseMode": "tag-only",
        "tagPrefix": "",
        "versionFiles": version_files,
    }
    if not version_files and (repo_root / "go.mod").is_file():
        cfg["versionSource"] = "git-tag"
    return cfg


def _is_tag_only_version_source(repo_root: Path, cfg: dict[str, Any]) -> bool:
    if str(cfg.get("versionSource") or "").strip().lower() == "git-tag":
        return True
    if bool(cfg.get("allowEmptyVersionFiles", False)):
        return True
    return False


def _read_spec_values(repo_root: Path, spec: dict[str, Any]) -> list[str]:
    target = _resolve_contained_path(repo_root, str(spec["path"]), label="versionFiles.path")
    if not target.is_file():
        return []
    kind = spec.get("type", "raw")
    raw_text = _read_text_preserve_eol(target)
    _, no_bom = _split_bom(raw_text)
    if kind == "raw":
        val = no_bom.strip()
        return [val] if val else []
    if kind == "json":
        data = json.loads(no_bom)
        out: list[str] = []
        for key in spec.get("keys", ["version"]):
            val = _get_json_key(data, key)
            if isinstance(val, str):
                out.append(val.strip())
        return out
    if kind == "toml":
        val, _ = _toml_read_or_update(
            raw_text,
            section=str(spec.get("section") or ""),
            key=str(spec.get("key") or "version"),
        )
        return [val] if val is not None else []
    if kind == "yaml":
        val, _ = _yaml_read_or_update(
            raw_text,
            key=str(spec.get("key") or "version"),
            section=str(spec.get("section") or ""),
        )
        return [val] if val is not None else []
    if kind == "properties":
        val, _ = _properties_read_or_update(
            raw_text,
            key=str(spec.get("key") or "version"),
        )
        return [val] if val is not None else []
    if kind == "xml":
        val, _ = _xml_read_or_update(
            raw_text,
            tag=str(spec.get("tag") or ""),
            xpath=str(spec.get("xpath") or ""),
        )
        return [val] if val is not None else []
    if kind == "regex":
        matches = list(re.finditer(spec["pattern"], no_bom))
        out_vers: list[str] = []
        for m in matches:
            out_vers.extend(_extract_regex_match_versions(m))
        return out_vers
    return []


def detect_primary_version(repo_root: Path, cfg: dict[str, Any]) -> str:
    prerelease_mode = str(cfg.get("prereleaseMode") or "tag-only").strip()
    try:
        expanded_specs = _expand_version_file_specs(repo_root, cfg.get("versionFiles", []))
    except ValueError:
        return ""
    for spec in expanded_specs:
        try:
            vals = _read_spec_values(repo_root, spec)
        except (OSError, UnicodeDecodeError, ValueError, ET.ParseError, re.error):
            continue
        if vals:
            first = vals[0].strip()
            if _spec_preserves_build_metadata(spec):
                ver_part, _, ok = _split_valid_build_metadata(first)
                if ok:
                    first = ver_part
            if prerelease_mode == "manifest":
                return normalize_canonical_version(first)
            return first
    return ""


def _walk_repo_bounded(repo_root: Path, max_depth: int = 4) -> list[Path]:
    discovered: list[Path] = []

    def _recurse(cur: Path, depth: int) -> None:
        try:
            entries = sorted(cur.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name in INSPECT_SKIP_DIRS or entry.name.startswith("."):
                    if entry.name != ".github":
                        continue
                if depth < max_depth:
                    _recurse(entry, depth + 1)
            elif entry.is_file():
                discovered.append(entry)

    _recurse(repo_root, 0)
    return discovered


def _parse_pnpm_workspace_globs(raw_yaml: str) -> list[str]:
    _, body = _split_bom(raw_yaml)
    globs: list[str] = []
    in_packages = False
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^packages\s*:\s*(?:#.*)?$", stripped):
            in_packages = True
            continue
        if in_packages:
            if not line.startswith((" ", "\t", "-")):
                break
            m_item = re.match(r"^\s*-\s*(.+?)\s*(?:#.*)?$", line)
            if m_item:
                tok = m_item.group(1).strip().strip("'\"")
                if tok and not tok.startswith("!"):
                    globs.append(tok.rstrip("/"))
    return globs


def _detect_stdio_protocol_server(
    pkg_data: dict[str, Any],
    rel_map: dict[str, Path],
) -> bool:
    all_deps: set[str] = set()
    for dep_field in ("dependencies", "devDependencies", "peerDependencies"):
        d = pkg_data.get(dep_field)
        if isinstance(d, dict):
            all_deps.update(str(k).lower() for k in d.keys())
    if all_deps & STDIO_PROTOCOL_PACKAGES:
        return True
    pkg_name = str(pkg_data.get("name") or "").lower()
    if any(tok in pkg_name for tok in ("mcp-server", "lsp-server", "-mcp", "mcp-")):
        return True

    for manifest_name in ("pyproject.toml", "Cargo.toml"):
        if manifest_name in rel_map:
            try:
                txt = _read_text_preserve_eol(rel_map[manifest_name]).lower()
            except (OSError, UnicodeDecodeError):
                continue
            if any(
                re.search(rf'(?<![a-z0-9_-]){re.escape(pkg)}(?![a-z0-9_-])', txt)
                for pkg in ("fastmcp", "modelcontextprotocol", "pygls", "lsprotocol", "tower-lsp", "lsp-server")
            ):
                return True
    return False


def inspect_repository(repo_root: Path) -> dict[str, Any]:
    repo_root = repo_root.resolve()
    all_files = _walk_repo_bounded(repo_root, max_depth=4)
    rel_map = {p.relative_to(repo_root).as_posix(): p for p in all_files}

    ecosystems: list[str] = []
    shapes: list[str] = []

    has_pkg_json = "package.json" in rel_map or "plugin/package.json" in rel_map
    has_pyproject = "pyproject.toml" in rel_map or "setup.py" in rel_map or "setup.cfg" in rel_map
    has_cargo = "Cargo.toml" in rel_map or "src-tauri/Cargo.toml" in rel_map
    has_go = "go.mod" in rel_map
    has_maven_gradle = any(
        k in rel_map for k in ("pom.xml", "build.gradle", "build.gradle.kts", "gradle.properties")
    )
    csproj_files = [k for k in rel_map if k.endswith(".csproj") and "/" not in k]
    has_dotnet = bool(csproj_files) or "Directory.Build.props" in rel_map or any(
        k.endswith(".sln") and "/" not in k for k in rel_map
    )
    has_docker = any(
        Path(k).name in ("Dockerfile", "Containerfile", "docker-compose.yml", "compose.yaml", "compose.yml")
        for k in rel_map
    )
    has_tauri = "tauri.conf.json" in rel_map or "src-tauri/tauri.conf.json" in rel_map
    has_helm = "Chart.yaml" in rel_map or any(
        k.startswith("charts/") and k.endswith("/Chart.yaml") for k in rel_map
    )
    has_flutter = "pubspec.yaml" in rel_map
    has_plugin_manifest = any(
        Path(k).name in ("paseo-plugin.json", "plugin.json") for k in rel_map
    )

    pkg_data: dict[str, Any] = {}
    if "package.json" in rel_map:
        try:
            pkg_data = json.loads(rel_map["package.json"].read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError):
            pkg_data = {}

    has_electron = (
        has_tauri
        or any(k.startswith("electron-builder") for k in rel_map)
        or "electron" in (pkg_data.get("devDependencies") or {})
        or "electron" in (pkg_data.get("dependencies") or {})
    )

    if has_pkg_json:
        ecosystems.append("npm")
    if has_pyproject:
        ecosystems.append("pypi")
    if has_cargo:
        ecosystems.append("cargo")
    if has_go:
        ecosystems.append("go")
    if has_maven_gradle:
        ecosystems.append("maven_gradle")
    if has_dotnet:
        ecosystems.append("dotnet")
    if has_docker:
        ecosystems.append("docker")
    if has_electron:
        ecosystems.append("tauri_electron")
    if has_helm:
        ecosystems.append("helm")
    if has_flutter:
        ecosystems.append("flutter")

    has_cargo_workspace = False
    if "Cargo.toml" in rel_map:
        try:
            cargo_raw = _read_text_preserve_eol(rel_map["Cargo.toml"])
            if re.search(r"(?m)^\s*\[workspace\]", cargo_raw):
                has_cargo_workspace = True
        except (OSError, UnicodeDecodeError):
            pass

    has_uv_workspace = False
    if "pyproject.toml" in rel_map:
        try:
            py_ws_raw = _read_text_preserve_eol(rel_map["pyproject.toml"])
            if re.search(r"(?m)^\s*\[tool\.uv\.workspace\]", py_ws_raw):
                has_uv_workspace = True
        except (OSError, UnicodeDecodeError):
            pass

    is_monorepo = (
        "pnpm-workspace.yaml" in rel_map
        or "turbo.json" in rel_map
        or "nx.json" in rel_map
        or bool(pkg_data.get("workspaces"))
        or has_cargo_workspace
        or has_uv_workspace
        or sum(1 for k in rel_map if Path(k).name == "go.mod") > 1
    )
    if is_monorepo:
        ecosystems.append("monorepo")

    gitattributes_text = ""
    if (repo_root / ".gitattributes").is_file():
        try:
            gitattributes_text = _read_text_preserve_eol(repo_root / ".gitattributes")
        except (OSError, UnicodeDecodeError):
            gitattributes_text = ""

    has_archive = (
        "export-ignore" in gitattributes_text
        or has_plugin_manifest
        or ".goreleaser.yaml" in rel_map
        or ".goreleaser.yml" in rel_map
        or "VERSION" in rel_map
    )
    if has_archive:
        ecosystems.append("archive")

    has_cli_entry = False
    if pkg_data.get("bin"):
        has_cli_entry = True
    if "pyproject.toml" in rel_map:
        try:
            py_raw = _read_text_preserve_eol(rel_map["pyproject.toml"])
            if re.search(r"(?m)^\s*\[(?:project\.scripts|tool\.poetry\.scripts)\]", py_raw):
                has_cli_entry = True
        except (OSError, UnicodeDecodeError):
            pass
    if any(k.startswith("cmd/") and k.endswith("/main.go") for k in rel_map) or "src/main.rs" in rel_map:
        has_cli_entry = True

    is_stdio_server = _detect_stdio_protocol_server(pkg_data, rel_map)

    if has_electron or has_flutter:
        project_role = "desktop"
        shapes.append("desktop_app")
    elif has_plugin_manifest or (
        isinstance(pkg_data.get("engines"), dict) and "vscode" in pkg_data.get("engines", {})
    ):
        project_role = "plugin"
        shapes.append("plugin_archive")
    elif has_cli_entry:
        project_role = "cli"
        shapes.append("cli_binary")
    elif has_docker or has_helm:
        project_role = "service"
        shapes.append("container_service")
    else:
        project_role = "library"
        if any(e in ecosystems for e in ("npm", "pypi", "cargo", "go", "maven_gradle", "dotnet")):
            shapes.append("registry_library")
        elif has_archive:
            shapes.append("plugin_archive")

    if is_monorepo and "monorepo" not in shapes:
        shapes.append("monorepo")
    if has_docker and "container_service" not in shapes:
        shapes.append("container_service")

    # Candidate versionFiles discovery
    base_cfg = load_release_config(repo_root, config_path=repo_root / "__nonexistent__.json")
    discovered_specs: list[dict[str, Any]] = list(base_cfg.get("versionFiles", []))
    seen_paths = {s["path"] for s in discovered_specs}

    for extra_pkg in ("plugin/package.json",):
        if extra_pkg in rel_map and extra_pkg not in seen_paths:
            try:
                d = json.loads(rel_map[extra_pkg].read_text(encoding="utf-8-sig"))
                if isinstance(d.get("version"), str):
                    discovered_specs.append({"path": extra_pkg, "type": "json", "keys": ["version"]})
                    seen_paths.add(extra_pkg)
            except (OSError, UnicodeDecodeError, ValueError):
                pass

    # Workspace member manifest discovery (npm/pnpm, Cargo, uv)
    ws_globs: list[str] = []
    raw_ws = pkg_data.get("workspaces")
    if isinstance(raw_ws, list):
        ws_globs.extend(str(x).rstrip("/") for x in raw_ws if isinstance(x, str) and not x.startswith("!"))
    elif isinstance(raw_ws, dict) and isinstance(raw_ws.get("packages"), list):
        ws_globs.extend(
            str(x).rstrip("/") for x in raw_ws["packages"] if isinstance(x, str) and not x.startswith("!")
        )
    if "pnpm-workspace.yaml" in rel_map:
        try:
            ws_globs.extend(_parse_pnpm_workspace_globs(_read_text_preserve_eol(rel_map["pnpm-workspace.yaml"])))
        except (OSError, UnicodeDecodeError):
            pass

    for ws_pat in ws_globs:
        pkg_glob = f"{ws_pat}/package.json"
        for rel_k, fpath in sorted(rel_map.items()):
            if rel_k in seen_paths or Path(rel_k).name != "package.json":
                continue
            if fnmatch.fnmatch(rel_k, pkg_glob):
                try:
                    d = json.loads(fpath.read_text(encoding="utf-8-sig"))
                    if isinstance(d.get("version"), str):
                        discovered_specs.append({"path": rel_k, "type": "json", "keys": ["version"]})
                        seen_paths.add(rel_k)
                except (OSError, UnicodeDecodeError, ValueError):
                    pass

    if has_cargo_workspace:
        for rel_k, fpath in sorted(rel_map.items()):
            if rel_k in seen_paths or rel_k == "Cargo.toml" or fpath.name != "Cargo.toml":
                continue
            for sec in _detect_toml_sections_for_file(fpath, ("package",)):
                discovered_specs.append({"path": rel_k, "type": "toml", "section": sec, "key": "version"})
                seen_paths.add(rel_k)

    if has_uv_workspace:
        for rel_k, fpath in sorted(rel_map.items()):
            if rel_k in seen_paths or rel_k == "pyproject.toml" or fpath.name != "pyproject.toml":
                continue
            for sec in _detect_toml_sections_for_file(fpath, ("project",)):
                discovered_specs.append({
                    "path": rel_k,
                    "type": "toml",
                    "section": sec,
                    "key": "version",
                    "pep440": True,
                })
                seen_paths.add(rel_k)

    for tauri_rel in ("tauri.conf.json", "src-tauri/tauri.conf.json"):
        if tauri_rel in rel_map and tauri_rel not in seen_paths:
            try:
                td = json.loads(rel_map[tauri_rel].read_text(encoding="utf-8-sig"))
                if isinstance(td.get("version"), str):
                    discovered_specs.append({"path": tauri_rel, "type": "json", "keys": ["version"]})
                    seen_paths.add(tauri_rel)
                elif isinstance(_get_json_key(td, "package.version"), str):
                    discovered_specs.append({"path": tauri_rel, "type": "json", "keys": ["package.version"]})
                    seen_paths.add(tauri_rel)
            except (OSError, UnicodeDecodeError, ValueError):
                pass

    if "src-tauri/Cargo.toml" in rel_map and "src-tauri/Cargo.toml" not in seen_paths:
        for sec in _detect_toml_sections_for_file(rel_map["src-tauri/Cargo.toml"], ("package",)):
            discovered_specs.append({
                "path": "src-tauri/Cargo.toml",
                "type": "toml",
                "section": sec,
                "key": "version",
            })
            seen_paths.add("src-tauri/Cargo.toml")

    for csproj_rel in csproj_files:
        if csproj_rel not in seen_paths:
            try:
                v, _ = _xml_read_or_update(_read_text_preserve_eol(rel_map[csproj_rel]), tag="Version")
                if v and not v.startswith("$("):
                    discovered_specs.append({"path": csproj_rel, "type": "xml", "tag": "Version"})
                    seen_paths.add(csproj_rel)
            except (OSError, UnicodeDecodeError, ET.ParseError):
                pass

    const_patterns = [
        (
            (".py",),
            {"version.py", "_version.py", "__about__.py", "__init__.py"},
            r'(?m)^(__version__\s*=\s*["\'])\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+|(?:a|b|rc)\d+)?(["\'])',
            r"\g<1>{version}\g<2>",
            True,
        ),
        (
            (".ts", ".js"),
            {"version.ts", "_version.ts", "version.js", "_version.js"},
            r'(?m)^((?:export\s+)?const\s+[A-Z0-9_]*VERSION[A-Z0-9_]*\s*(?::\s*string\s*)?=\s*["\'])\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(["\'])',
            r"\g<1>{version}\g<2>",
            False,
        ),
        (
            (".go",),
            {"version.go", "_version.go"},
            r'(?m)^(\s*(?:const|var)\s+(?:Version|VERSION)\s*(?:string\s*)?=\s*")\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(")',
            r"\g<1>{version}\g<2>",
            False,
        ),
        (
            (".rs",),
            {"version.rs", "_version.rs"},
            r'(?m)^(\s*(?:pub(?:\([^)]+\))?\s+)?const\s+[A-Z0-9_]*VERSION[A-Z0-9_]*\s*:\s*&(?:\'static\s+)?str\s*=\s*")\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(")',
            r"\g<1>{version}\g<2>",
            False,
        ),
    ]

    for rel_key, fpath in sorted(rel_map.items()):
        if rel_key in seen_paths:
            continue
        parts = rel_key.split("/")
        if any(seg in ("tests", "test", "fixtures", "examples") for seg in parts[:-1]):
            continue
        for suffixes, allowed_names, pat, repl, is_pep440 in const_patterns:
            if fpath.suffix in suffixes and fpath.name in allowed_names:
                try:
                    txt = _read_text_preserve_eol(fpath)
                except (OSError, UnicodeDecodeError):
                    continue
                if len(list(re.finditer(pat, txt))) == 1:
                    entry: dict[str, Any] = {
                        "path": rel_key,
                        "type": "regex",
                        "pattern": pat,
                        "replacement": repl,
                        "count": 1,
                    }
                    if is_pep440:
                        entry["pep440"] = True
                    discovered_specs.append(entry)
                    seen_paths.add(rel_key)
                break

    wf_files = sorted(
        k for k in rel_map if k.startswith(".github/workflows/") and (k.endswith(".yml") or k.endswith(".yaml"))
    )
    has_release_wf = False
    uses_release_tool = False
    has_slsa = False
    has_oidc = False
    unpinned_actions = 0
    uses_re = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)", re.MULTILINE)
    sha_pin_re = re.compile(r"@[0-9a-f]{40}$")

    for wf_rel in wf_files:
        try:
            wf_txt = _read_text_preserve_eol(rel_map[wf_rel])
        except (OSError, UnicodeDecodeError):
            continue
        if "gh release create" in wf_txt or re.search(r"tags:\s*\[?\s*['\"]?v\*", wf_txt):
            has_release_wf = True
        if "release_tool.py" in wf_txt:
            uses_release_tool = True
        if "attest-build-provenance" in wf_txt:
            has_slsa = True
        if "id-token: write" in wf_txt:
            has_oidc = True
        for m_use in uses_re.finditer(wf_txt):
            ref = m_use.group(1).strip().strip("'\"")
            if ref.startswith("./") or ref.startswith("docker://"):
                continue
            if not sha_pin_re.search(ref):
                unpinned_actions += 1

    if project_role == "library":
        notifier_rec = {
            "recommended": False,
            "eligibility": "ineligible",
            "transport": None,
            "reason": "Libraries and SDKs must never perform runtime update probes or write notices to host stdout/stderr.",
        }
    elif is_stdio_server:
        notifier_rec = {
            "recommended": False,
            "eligibility": "ineligible",
            "transport": None,
            "reason": "Stdio protocol servers (MCP/LSP) must never perform background update probes or emit unexpected notices.",
        }
    elif has_tauri:
        notifier_rec = {
            "recommended": True,
            "eligibility": "eligible_or_delegated",
            "transport": "static-manifest",
            "reason": "Desktop apps may delegate to Tauri native updater (stable-only feed) or check a static HTTPS version.json manifest.",
        }
    else:
        transport = "static-manifest" if project_role in ("desktop",) else "git-ls-remote"
        notifier_rec = {
            "recommended": True,
            "eligibility": "eligible",
            "transport": transport,
            "reason": f"Interactive {project_role} surface benefits from non-intrusive stable-only update notifications via {transport}.",
        }

    recommended_prerelease_mode = (
        "manifest"
        if project_role == "library" and any(e in ecosystems for e in ("npm", "pypi", "cargo"))
        else "tag-only"
    )

    suggested_cfg: dict[str, Any] = {
        "projectName": pkg_data.get("name") or repo_root.name,
        "repoSlug": _infer_git_repo_slug(repo_root),
        "archivePrefix": repo_root.name,
        "changelog": "CHANGELOG.md",
        "prereleaseMode": "tag-only",
        "tagPrefix": "",
        "versionFiles": discovered_specs,
    }
    if not discovered_specs and has_go:
        suggested_cfg["versionSource"] = "git-tag"

    existing_cfg_path = repo_root / "release.config.json"
    active_cfg = load_release_config(repo_root) if existing_cfg_path.is_file() else suggested_cfg
    detected_ver = detect_primary_version(repo_root, active_cfg)

    return {
        "repo": str(repo_root),
        "hasReleaseConfig": existing_cfg_path.is_file(),
        "detectedPrimaryVersion": detected_ver,
        "ecosystems": ecosystems,
        "distributionShapes": shapes,
        "projectRole": project_role,
        "isStdioProtocolServer": is_stdio_server,
        "recommendedPrereleaseMode": recommended_prerelease_mode,
        "versionFiles": discovered_specs,
        "workflows": {
            "files": wf_files,
            "hasReleaseWorkflow": has_release_wf,
            "usesReleaseTool": uses_release_tool,
            "hasSlsaProvenance": has_slsa,
            "hasOidcTrustedPublishing": has_oidc,
            "unpinnedActionCount": unpinned_actions,
        },
        "updateNotifier": notifier_rec,
        "suggestedConfig": suggested_cfg,
    }


# ---------------------------------------------------------------------------
# Verification, Preparation & Static Manifest Emission
# ---------------------------------------------------------------------------

def verify_release_metadata(
    repo_root: Path,
    *,
    tag: str = "",
    config_path: Path | None = None,
    tag_prefix: str | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    try:
        cfg = load_release_config(repo_root, config_path)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return {
            "ok": False,
            "errors": [f"Failed to load release configuration: {exc}"],
            "version": "",
            "buildMetadata": "",
            "releaseInfo": None,
            "changelog": None,
            "config": {},
        }

    project_name = str(cfg.get("projectName") or repo_root.name)
    prerelease_mode = str(cfg.get("prereleaseMode") or "tag-only").strip()
    effective_prefix = tag_prefix if tag_prefix is not None else str(cfg.get("tagPrefix") or "")
    changelog_rel = str(cfg.get("changelog") or "CHANGELOG.md")

    if prerelease_mode not in ("tag-only", "manifest"):
        errors.append(
            f"Invalid prereleaseMode '{prerelease_mode}' in config. Expected 'tag-only' or 'manifest'."
        )

    release_info: dict[str, Any] | None = None
    if tag:
        try:
            release_info = parse_release_tag(tag, project_name=project_name, tag_prefix=effective_prefix)
        except ValueError as exc:
            errors.append(str(exc))

    raw_specs = cfg.get("versionFiles", [])
    expanded_specs: list[dict[str, Any]] = []
    try:
        expanded_specs = _expand_version_file_specs(repo_root, raw_specs)
    except ValueError as exc:
        errors.append(str(exc))

    tag_only_source = _is_tag_only_version_source(repo_root, cfg)
    if not expanded_specs and not errors:
        if not tag_only_source:
            errors.append(
                "No version files configured or auto-detected "
                "(add VERSION, package.json, release.config.json, or '\"versionSource\": \"git-tag\"')."
            )
        elif not tag:
            errors.append("Tag-driven repository (versionSource='git-tag') requires --tag vX.Y.Z to verify.")

    primary_version = ""
    primary_parsed: dict[str, Any] | None = None
    detected_build_metadata = ""

    if expanded_specs:
        primary_version = detect_primary_version(repo_root, {**cfg, "versionFiles": expanded_specs})
        if prerelease_mode == "manifest":
            try:
                primary_parsed = parse_target_version(primary_version)
                if primary_parsed["buildMetadata"] is not None:
                    errors.append(
                        f"Primary version must not carry unconfigured '+build' metadata, found '{primary_version}'."
                    )
                    primary_parsed = None
            except ValueError:
                errors.append(
                    f"Primary version must match X.Y.Z or X.Y.Z-(alpha|beta|rc).N in manifest mode, found '{primary_version}'."
                )
        else:
            if not SEMVER_RE.match(primary_version):
                errors.append(f"Primary version must match X.Y.Z, found '{primary_version}'.")
            else:
                primary_parsed = parse_target_version(primary_version)
    elif tag_only_source and release_info:
        primary_version = (
            release_info["releaseVersion"]
            if prerelease_mode == "manifest"
            else release_info["baseVersion"]
        )
        primary_parsed = parse_target_version(primary_version)

    if release_info and primary_parsed and expanded_specs:
        if prerelease_mode == "manifest":
            if release_info["releaseVersion"] != primary_parsed["releaseVersion"]:
                errors.append(
                    f"Tag '{release_info['tag']}' targets release version '{release_info['releaseVersion']}', "
                    f"but repository manifest version is '{primary_parsed['releaseVersion']}'."
                )
        else:
            if release_info["baseVersion"] != primary_parsed["baseVersion"]:
                errors.append(
                    f"Tag '{release_info['tag']}' targets base version '{release_info['baseVersion']}', "
                    f"but repository version is '{primary_version}'."
                )

    if primary_parsed and expanded_specs:
        for spec in expanded_specs:
            rel = spec["path"]
            try:
                target = _resolve_contained_path(repo_root, rel, label="versionFiles.path")
            except ValueError as exc:
                errors.append(str(exc))
                continue
            if not target.is_file():
                errors.append(f"Configured version file is missing: {rel}")
                continue
            expected_for_file = (
                format_version_for_spec(primary_parsed["releaseVersion"], spec)
                if prerelease_mode == "manifest"
                else primary_parsed["baseVersion"]
            )
            allows_build_meta = _spec_preserves_build_metadata(spec)
            kind = spec.get("type", "raw")

            def _check_actual(actual_val: Any, field_label: str) -> None:
                nonlocal detected_build_metadata
                if not isinstance(actual_val, str):
                    errors.append(f"{field_label} is '{actual_val}', expected '{expected_for_file}'.")
                    return
                cmp_val = actual_val
                if allows_build_meta and "+" in actual_val:
                    vpart, bpart, valid_b = _split_valid_build_metadata(actual_val)
                    if not valid_b:
                        errors.append(f"{field_label} has invalid '+build' metadata in '{actual_val}'.")
                        return
                    cmp_val = vpart
                    if bpart and not detected_build_metadata:
                        detected_build_metadata = bpart
                if cmp_val != expected_for_file:
                    errors.append(f"{field_label} is '{actual_val}', expected '{expected_for_file}'.")

            try:
                raw_text = _read_text_preserve_eol(target)
                _, no_bom = _split_bom(raw_text)
                if kind == "raw":
                    _check_actual(no_bom.strip(), f"{rel} version")
                elif kind == "json":
                    data = json.loads(no_bom)
                    for key in spec.get("keys", ["version"]):
                        _check_actual(_get_json_key(data, key), f"{rel} [{key}]")
                elif kind == "toml":
                    sec = str(spec.get("section") or "")
                    k = str(spec.get("key") or "version")
                    actual, _ = _toml_read_or_update(raw_text, section=sec, key=k)
                    _check_actual(actual, f"{rel} [{sec}.{k}]")
                elif kind == "yaml":
                    sec = str(spec.get("section") or "")
                    k = str(spec.get("key") or "version")
                    actual, _ = _yaml_read_or_update(raw_text, key=k, section=sec)
                    label = f"{sec}.{k}" if sec else k
                    _check_actual(actual, f"{rel} [{label}]")
                elif kind == "properties":
                    k = str(spec.get("key") or "version")
                    actual, _ = _properties_read_or_update(raw_text, key=k)
                    _check_actual(actual, f"{rel} [{k}]")
                elif kind == "xml":
                    tname = str(spec.get("tag") or "")
                    xp = str(spec.get("xpath") or "")
                    actual, _ = _xml_read_or_update(raw_text, tag=tname, xpath=xp)
                    label = xp or tname or "version"
                    _check_actual(actual, f"{rel} <{label}>")
                elif kind == "regex":
                    matches = list(re.finditer(spec["pattern"], no_bom))
                    expected_count = spec.get("count")
                    if expected_count is not None and len(matches) != expected_count:
                        errors.append(f"{rel} expected {expected_count} match(es) for pattern, found {len(matches)}.")
                    elif not matches:
                        errors.append(f"{rel} did not match configured version pattern.")
                    for m in matches:
                        found_vers = _extract_regex_match_versions(m)
                        if not found_vers:
                            errors.append(
                                f"{rel} contains out-of-sync version in '{m.group(0)}' (expected '{expected_for_file}')."
                            )
                        else:
                            for fv in found_vers:
                                _check_actual(fv, f"{rel} pattern match '{m.group(0)}'")
                else:
                    errors.append(f"Unsupported versionFiles type '{kind}' for {rel}.")
            except (OSError, UnicodeDecodeError, ValueError, ET.ParseError, re.error) as exc:
                errors.append(f"{rel} parse error: {exc}")

    # Go Semantic Import Versioning (v2+ module path) check
    if primary_parsed and cfg.get("checkGoModuleMajor", True) is not False:
        target_base = release_info["baseVersion"] if release_info else primary_parsed["baseVersion"]
        errors.extend(
            _verify_go_module_major_path(
                repo_root,
                effective_prefix=effective_prefix,
                base_version=target_base,
            )
        )

    # Lockfile drift verification (Cargo.lock, uv.lock, package-lock.json)
    if primary_parsed and expanded_specs and cfg.get("checkLockfiles", True) is not False:
        cargo_t, uv_t, npm_t = _collect_managed_lockfile_targets(
            repo_root,
            expanded_specs,
            canonical_release_ver=primary_parsed["releaseVersion"],
            prerelease_mode=prerelease_mode,
            base_ver=primary_parsed["baseVersion"],
        )
        cargo_lock = repo_root / "Cargo.lock"
        if cargo_t and cargo_lock.is_file() and not cargo_lock.is_symlink():
            try:
                c_errs, _, _ = _sync_or_verify_lockfile_packages(
                    _read_text_preserve_eol(cargo_lock),
                    targets=cargo_t,
                    mode="cargo",
                    update=False,
                )
                errors.extend(c_errs)
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"Cargo.lock read error: {exc}")

        uv_lock = repo_root / "uv.lock"
        if uv_t and uv_lock.is_file() and not uv_lock.is_symlink():
            try:
                u_errs, _, _ = _sync_or_verify_lockfile_packages(
                    _read_text_preserve_eol(uv_lock),
                    targets=uv_t,
                    mode="uv",
                    update=False,
                )
                errors.extend(u_errs)
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"uv.lock read error: {exc}")

        if npm_t:
            n_errs, _ = _sync_or_verify_package_lock(repo_root, npm_t, update=False)
            errors.extend(n_errs)

    changelog_section: dict[str, str] | None = None
    try:
        changelog_path = _resolve_contained_path(repo_root, changelog_rel, label="changelog")
    except ValueError as exc:
        errors.append(str(exc))
        changelog_path = None

    if changelog_path is not None:
        if not changelog_path.is_file():
            errors.append(f"Missing changelog file: {changelog_rel}")
        elif primary_parsed:
            try:
                cl_raw = _read_text_preserve_eol(changelog_path)
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"Failed to read {changelog_rel}: {exc}")
                cl_raw = ""
            if cl_raw:
                effective_is_pre = (
                    bool(release_info["isPrerelease"])
                    if release_info
                    else bool(primary_parsed["isPrerelease"])
                )
                effective_rel_ver = (
                    release_info["releaseVersion"]
                    if release_info
                    else primary_parsed["releaseVersion"]
                )
                base_ver = release_info["baseVersion"] if release_info else primary_parsed["baseVersion"]

                if effective_is_pre:
                    changelog_section = extract_changelog_section(cl_raw, effective_rel_ver) or extract_changelog_section(
                        cl_raw, base_ver
                    )
                else:
                    changelog_section = extract_changelog_section(cl_raw, base_ver)

                if changelog_section is None:
                    errors.append(f"{changelog_rel} is missing a '## {base_ver} - YYYY-MM-DD' section.")
                else:
                    errors.extend(validate_changelog_body(changelog_section["body"]))

    effective_info = release_info or (
        parse_release_tag(
            f"{effective_prefix}v{primary_parsed['releaseVersion']}",
            project_name=project_name,
            tag_prefix=effective_prefix,
        )
        if primary_parsed
        else None
    )

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "version": primary_version,
        "buildMetadata": detected_build_metadata,
        "releaseInfo": effective_info,
        "changelog": changelog_section,
        "config": {
            "projectName": project_name,
            "repoSlug": str(cfg.get("repoSlug") or ""),
            "archivePrefix": str(cfg.get("archivePrefix") or ""),
            "changelog": changelog_rel,
            "prereleaseMode": prerelease_mode,
            "tagPrefix": effective_prefix,
        },
    }


def prepare_release_files(
    repo_root: Path,
    target_version: str,
    *,
    date_str: str | None = None,
    config_path: Path | None = None,
    build_number: str | None = None,
    bump_build: bool = False,
) -> dict[str, Any]:
    cfg = load_release_config(repo_root, config_path)
    prerelease_mode = str(cfg.get("prereleaseMode") or "tag-only").strip()
    tag_prefix = str(cfg.get("tagPrefix") or "")

    parsed_ver = parse_target_version(target_version)
    if prerelease_mode != "manifest" and parsed_ver["isPrerelease"]:
        raise ValueError(
            f"Target version '{target_version}' must match X.Y.Z when prereleaseMode is 'tag-only' "
            f"(set '\"prereleaseMode\": \"manifest\"' in release.config.json to stamp pre-release versions into manifests)."
        )

    explicit_build = build_number if build_number is not None else parsed_ver["buildMetadata"]
    if explicit_build is not None and bump_build:
        raise ValueError("Cannot combine explicit '+build' / --build-number with --bump-build.")

    effective_date = date_str or datetime.date.today().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", effective_date):
        raise ValueError(f"Release date '{effective_date}' must match YYYY-MM-DD.")

    expanded_specs = _expand_version_file_specs(repo_root, cfg.get("versionFiles", []))
    tag_only_source = _is_tag_only_version_source(repo_root, cfg)
    if not expanded_specs and not tag_only_source:
        raise ValueError("No version files configured or auto-detected.")

    updated_files: list[str] = []
    for spec in expanded_specs:
        rel = spec["path"]
        target = _resolve_contained_path(repo_root, rel, label="versionFiles.path")
        if not target.is_file():
            raise FileNotFoundError(f"Configured version file not found: {rel}")

        file_ver = format_version_for_spec(parsed_ver["releaseVersion"], spec)
        if _spec_preserves_build_metadata(spec):
            existing_vals = _read_spec_values(repo_root, spec)
            resolved_build = _resolve_build_metadata_for_prepare(
                existing_vals[0] if existing_vals else None,
                explicit_build=explicit_build,
                bump_build=bump_build,
            )
            if resolved_build:
                file_ver = f"{file_ver}+{resolved_build}"

        kind = spec.get("type", "raw")
        if kind == "raw":
            raw_existing = _read_text_preserve_eol(target)
            bom, body = _split_bom(raw_existing)
            eol = "\r\n" if "\r\n" in body else "\n"
            _write_text_preserve_eol(target, f"{bom}{file_ver}{eol}")
        elif kind == "json":
            raw_text = _read_text_preserve_eol(target)
            _, no_bom = _split_bom(raw_text)
            data = json.loads(no_bom)
            for key in spec.get("keys", ["version"]):
                if not _set_json_key(data, key, file_ver):
                    raise ValueError(f"Key '{key}' not found in {rel}")
            _write_text_preserve_eol(target, _dump_json_preserve_style(data, raw_text))
        elif kind == "toml":
            raw_text = _read_text_preserve_eol(target)
            _, updated_text = _toml_read_or_update(
                raw_text,
                section=str(spec.get("section") or ""),
                key=str(spec.get("key") or "version"),
                new_value=file_ver,
            )
            _write_text_preserve_eol(target, updated_text)
        elif kind == "yaml":
            raw_text = _read_text_preserve_eol(target)
            _, updated_text = _yaml_read_or_update(
                raw_text,
                key=str(spec.get("key") or "version"),
                section=str(spec.get("section") or ""),
                new_value=file_ver,
            )
            _write_text_preserve_eol(target, updated_text)
        elif kind == "properties":
            raw_text = _read_text_preserve_eol(target)
            _, updated_text = _properties_read_or_update(
                raw_text,
                key=str(spec.get("key") or "version"),
                new_value=file_ver,
            )
            _write_text_preserve_eol(target, updated_text)
        elif kind == "xml":
            raw_text = _read_text_preserve_eol(target)
            _, updated_text = _xml_read_or_update(
                raw_text,
                tag=str(spec.get("tag") or ""),
                xpath=str(spec.get("xpath") or ""),
                new_value=file_ver,
            )
            _write_text_preserve_eol(target, updated_text)
        elif kind == "regex":
            raw_text = _read_text_preserve_eol(target)
            bom, body = _split_bom(raw_text)
            pattern = re.compile(spec["pattern"])
            matches = list(pattern.finditer(body))
            expected_count = spec.get("count")
            if expected_count is not None and len(matches) != expected_count:
                raise ValueError(f"Expected {expected_count} match(es) in {rel}, found {len(matches)}.")
            if not matches:
                raise ValueError(f"Pattern did not match in {rel}.")
            replacement = spec["replacement"].replace("{version}", file_ver)
            updated_body = pattern.sub(replacement, body)
            _write_text_preserve_eol(target, bom + updated_body)
        else:
            raise ValueError(f"Unsupported versionFiles type '{kind}' for {rel}.")
        updated_files.append(rel)

    # Sync root lockfiles (Cargo.lock, uv.lock, package-lock.json) unless disabled
    if expanded_specs and cfg.get("syncLockfiles", True) is not False:
        cargo_t, uv_t, npm_t = _collect_managed_lockfile_targets(
            repo_root,
            expanded_specs,
            canonical_release_ver=parsed_ver["releaseVersion"],
            prerelease_mode=prerelease_mode,
            base_ver=parsed_ver["baseVersion"],
        )
        cargo_lock = repo_root / "Cargo.lock"
        if cargo_t and cargo_lock.is_file() and not cargo_lock.is_symlink():
            _, new_cargo_lock, changed = _sync_or_verify_lockfile_packages(
                _read_text_preserve_eol(cargo_lock),
                targets=cargo_t,
                mode="cargo",
                update=True,
            )
            if changed:
                _write_text_preserve_eol(cargo_lock, new_cargo_lock)
                updated_files.append("Cargo.lock")

        uv_lock = repo_root / "uv.lock"
        if uv_t and uv_lock.is_file() and not uv_lock.is_symlink():
            _, new_uv_lock, changed = _sync_or_verify_lockfile_packages(
                _read_text_preserve_eol(uv_lock),
                targets=uv_t,
                mode="uv",
                update=True,
            )
            if changed:
                _write_text_preserve_eol(uv_lock, new_uv_lock)
                updated_files.append("uv.lock")

        if npm_t:
            _, npm_touched = _sync_or_verify_package_lock(repo_root, npm_t, update=True)
            updated_files.extend(npm_touched)

    base_ver = parsed_ver["baseVersion"]
    rel_ver = parsed_ver["releaseVersion"]
    changelog_rel = str(cfg.get("changelog") or "CHANGELOG.md")
    changelog_path = _resolve_contained_path(repo_root, changelog_rel, label="changelog")
    changelog_created = False

    if changelog_path.is_file():
        raw_cl = _read_text_preserve_eol(changelog_path)
        has_section = (
            extract_changelog_section(raw_cl, base_ver) is not None
            or extract_changelog_section(raw_cl, rel_ver) is not None
        )
        if not has_section:
            new_cl, needs_placeholder = _update_changelog_for_prepare(
                raw_cl,
                base_ver=base_ver,
                effective_date=effective_date,
                tag_prefix=tag_prefix,
            )
            _write_text_preserve_eol(changelog_path, new_cl)
            updated_files.append(changelog_rel)
            changelog_created = needs_placeholder
    else:
        _write_text_preserve_eol(
            changelog_path,
            f"# Changelog\n\n## Unreleased\n\n## {base_ver} - {effective_date}\n\n- {CHANGELOG_PLACEHOLDER}\n",
        )
        updated_files.append(changelog_rel)
        changelog_created = True

    deduped_files = list(dict.fromkeys(updated_files))
    return {"updatedFiles": deduped_files, "changelogCreated": changelog_created}


def build_version_manifest(
    verify_result: dict[str, Any],
    *,
    allow_prerelease: bool = False,
    published_at: str = "",
) -> dict[str, Any]:
    if not verify_result.get("ok"):
        raise ValueError("Cannot emit version.json when release metadata verification failed.")
    info = verify_result.get("releaseInfo")
    if not info:
        raise ValueError("Missing releaseInfo in verification result.")

    if info["isPrerelease"] and not allow_prerelease:
        raise ValueError(
            f"Refusing to emit static version.json for pre-release tag '{info['tag']}' "
            "(prevents overwriting production stable update feeds; pass --allow-prerelease-manifest only for isolated preview feeds)."
        )

    cfg = verify_result["config"]
    repo_slug = cfg.get("repoSlug") or ""
    release_url = (
        f"https://github.com/{repo_slug}/releases/tag/{info['tag']}"
        if repo_slug
        else ""
    )
    ts = (
        published_at.strip()
        if published_at and published_at.strip()
        else datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    )
    cl_date = (verify_result.get("changelog") or {}).get("date") or ts[:10]

    if info["isPrerelease"]:
        return {
            "schemaVersion": 1,
            "project": cfg["projectName"],
            "channel": "prerelease",
            "version": info["releaseVersion"],
            "latestStable": None,
            "latestPrerelease": info["releaseVersion"],
            "tag": info["tag"],
            "releaseDate": cl_date,
            "publishedAt": ts,
            "releaseUrl": release_url,
        }

    return {
        "schemaVersion": 1,
        "project": cfg["projectName"],
        "channel": "stable",
        "version": info["releaseVersion"],
        "latestStable": info["releaseVersion"],
        "tag": info["tag"],
        "releaseDate": cl_date,
        "publishedAt": ts,
        "releaseUrl": release_url,
    }


def _write_json_atomic(target: Path, payload: dict[str, Any]) -> None:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _write_bytes_atomic(target, serialized.encode("utf-8"))


def _sanitize_env_val(val: Any) -> str:
    return str(val or "").replace("\r", " ").replace("\n", " ").strip()


def _git_current_branch(repo_root: Path) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo_root), "symbolic-ref", "--quiet", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0:
        return res.stdout.strip()
    return ""


def _git_output(repo_root: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, text=True, check=True)
    return res.stdout.strip()


# ---------------------------------------------------------------------------
# CLI Subcommand Handlers
# ---------------------------------------------------------------------------

def cmd_inspect(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    report = inspect_repository(repo_root)
    if args.prerelease_mode:
        report["suggestedConfig"]["prereleaseMode"] = args.prerelease_mode

    if args.write_config:
        out_path = args.config.resolve() if args.config else (repo_root / "release.config.json")
        if out_path.exists() and not args.force:
            print(
                f"Refusing to overwrite existing {out_path} (pass --force to overwrite).",
                file=sys.stderr,
            )
            return 1
        _write_json_atomic(out_path, report["suggestedConfig"])
        report["writtenConfigPath"] = str(out_path)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Repository: {report['repo']}")
        print(f"Project Role: {report['projectRole']} (shapes: {', '.join(report['distributionShapes']) or 'none'})")
        print(f"Ecosystems: {', '.join(report['ecosystems']) or 'none'}")
        print(f"Detected Version: {report['detectedPrimaryVersion'] or '(none)'}")
        print(f"Recommended prereleaseMode: {report['recommendedPrereleaseMode']}")
        print(f"Discovered Version Files ({len(report['versionFiles'])}):")
        for spec in report["versionFiles"]:
            print(f"  - {spec['path']} ({spec['type']})")
        un = report["updateNotifier"]
        print(f"Runtime Update Notifier: {un['eligibility']} (recommended={un['recommended']}, transport={un['transport']})")
        if report.get("writtenConfigPath"):
            print(f"Wrote starter config: {report['writtenConfigPath']}")
    return 0


def cmd_prepare(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    if (repo_root / ".git").exists():
        branch = _git_current_branch(repo_root)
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
        build_number=args.build_number,
        bump_build=bool(args.bump_build),
    )
    parsed = parse_target_version(args.version)
    print(f"Updated {len(res['updatedFiles'])} file(s) for v{parsed['releaseVersion']}:")
    for rel in res["updatedFiles"]:
        print(f"  - {rel}")
    if res["changelogCreated"]:
        print(f"\nNext: fill in release highlights under '## {parsed['baseVersion']}' in CHANGELOG.md, then run:")
        print(f"  python3 {Path(__file__).name} verify --repo {repo_root} --tag v{parsed['releaseVersion']}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    result = verify_release_metadata(
        repo_root,
        tag=args.tag or "",
        config_path=args.config,
        tag_prefix=args.tag_prefix,
    )
    if not result["ok"]:
        if args.json:
            print(json.dumps(result, indent=2), file=sys.stderr)
        else:
            print("Release metadata verification failed:", file=sys.stderr)
            for err in result["errors"]:
                print(f"  - {err}", file=sys.stderr)
        return 1

    info = result["releaseInfo"]
    if args.write_version_manifest:
        manifest = build_version_manifest(
            result,
            allow_prerelease=bool(args.allow_prerelease_manifest),
            published_at=args.published_at or "",
        )
        _write_json_atomic(Path(args.write_version_manifest), manifest)

    if args.write_notes:
        notes = format_release_notes(
            base_version=info["baseVersion"],
            release_version=info["releaseVersion"],
            is_prerelease=info["isPrerelease"],
            changelog_body=result["changelog"]["body"],
            archive_prefix=result["config"]["archivePrefix"],
            repo_slug=result["config"]["repoSlug"],
            tag=info["tag"],
        )
        notes_path = Path(args.write_notes)
        _write_text_preserve_eol(notes_path, notes)

    pre_channel = info.get("prereleaseType") or "stable"
    npm_dist_tag = info.get("npmDistTag") or ("next" if info["isPrerelease"] else "latest")
    build_meta = result.get("buildMetadata") or ""

    if args.github_env:
        env_path = Path(args.github_env)
        env_path.parent.mkdir(parents=True, exist_ok=True)
        env_lines = [
            f"BASE_VERSION={_sanitize_env_val(info['baseVersion'])}",
            f"RELEASE_VERSION={_sanitize_env_val(info['releaseVersion'])}",
            f"PEP440_VERSION={_sanitize_env_val(info['pep440Version'])}",
            f"RELEASE_TAG={_sanitize_env_val(info['tag'])}",
            f"TAG_PREFIX={_sanitize_env_val(info['tagPrefix'])}",
            f"PRERELEASE_MODE={_sanitize_env_val(result['config']['prereleaseMode'])}",
            f"IS_PRERELEASE={'true' if info['isPrerelease'] else 'false'}",
            f"PRERELEASE_CHANNEL={_sanitize_env_val(pre_channel)}",
            f"NPM_DIST_TAG={_sanitize_env_val(npm_dist_tag)}",
            f"RELEASE_TITLE={_sanitize_env_val(info['title'])}",
            f"BUILD_METADATA={_sanitize_env_val(build_meta)}",
            "",
        ]
        with open(env_path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(env_lines))

    if args.github_output:
        out_path = Path(args.github_output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_lines = [
            f"base_version={_sanitize_env_val(info['baseVersion'])}",
            f"release_version={_sanitize_env_val(info['releaseVersion'])}",
            f"pep440_version={_sanitize_env_val(info['pep440Version'])}",
            f"release_tag={_sanitize_env_val(info['tag'])}",
            f"tag_prefix={_sanitize_env_val(info['tagPrefix'])}",
            f"prerelease_mode={_sanitize_env_val(result['config']['prereleaseMode'])}",
            f"is_prerelease={'true' if info['isPrerelease'] else 'false'}",
            f"prerelease_channel={_sanitize_env_val(pre_channel)}",
            f"npm_dist_tag={_sanitize_env_val(npm_dist_tag)}",
            f"release_title={_sanitize_env_val(info['title'])}",
            f"build_metadata={_sanitize_env_val(build_meta)}",
            "",
        ]
        with open(out_path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(out_lines))

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        mode = "pre-release" if info["isPrerelease"] else "stable"
        print(f"Release metadata verified: {info['tag']} ({mode}, base version {info['baseVersion']}).")
    return 0


def cmd_emit_manifest(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    result = verify_release_metadata(
        repo_root,
        tag=args.tag or "",
        config_path=args.config,
        tag_prefix=args.tag_prefix,
    )
    if not result["ok"]:
        print("Release metadata verification failed:", file=sys.stderr)
        for err in result["errors"]:
            print(f"  - {err}", file=sys.stderr)
        return 1
    manifest = build_version_manifest(
        result,
        allow_prerelease=bool(args.allow_prerelease),
        published_at=args.published_at or "",
    )
    _write_json_atomic(Path(args.output), manifest)
    if args.json:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    else:
        print(f"Emitted {manifest['channel']} version manifest ({manifest['tag']}) -> {args.output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect, prepare, and verify universal multi-stack releases.")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_insp = sub.add_parser("inspect", help="Auto-detect project stacks, distribution shapes, and version files")
    p_insp.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_insp.add_argument("--config", type=Path, default=None, help="Output path when --write-config is used")
    p_insp.add_argument("--write-config", action="store_true", help="Write starter release.config.json")
    p_insp.add_argument("--force", action="store_true", help="Overwrite existing release.config.json")
    p_insp.add_argument(
        "--prerelease-mode",
        choices=("tag-only", "manifest"),
        default=None,
        help="Override suggested prereleaseMode when generating config",
    )
    p_insp.add_argument("--json", action="store_true", help="Emit JSON inspection report")

    p_prep = sub.add_parser("prepare", help="Bump version files and add CHANGELOG.md stub on a release branch")
    p_prep.add_argument(
        "version",
        help="Target semantic version (X.Y.Z, or X.Y.Z-(alpha|beta|rc).N in manifest mode, optional +build)",
    )
    p_prep.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_prep.add_argument("--config", type=Path, default=None, help="Optional path to release.config.json")
    p_prep.add_argument("--date", default=None, help="Release date YYYY-MM-DD (default: today)")
    p_prep.add_argument("--build-number", default=None, help="Explicit +build metadata for mobile/Flutter pubspec.yaml")
    p_prep.add_argument("--bump-build", action="store_true", help="Increment integer +build metadata by 1")
    p_prep.add_argument("--allow-main", action="store_true", help="Allow running directly on main/master")
    p_prep.add_argument("--allow-dirty", action="store_true", help="Allow running with uncommitted changes")

    p_ver = sub.add_parser("verify", help="Verify version alignment, tag format, lockfiles, and CHANGELOG.md")
    p_ver.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_ver.add_argument("--config", type=Path, default=None, help="Optional path to release.config.json")
    p_ver.add_argument("--tag", default="", help="Expected release tag (vX.Y.Z, vX.Y.Z-(alpha|beta|rc).N, or prefixed)")
    p_ver.add_argument("--tag-prefix", default=None, help="Optional monorepo tag prefix (e.g. 'sdk/' or 'cli-')")
    p_ver.add_argument("--write-notes", default="", help="Write extracted Release notes to FILE")
    p_ver.add_argument("--github-env", default="", help="Append release metadata variables to GITHUB_ENV file")
    p_ver.add_argument("--github-output", default="", help="Append step outputs to GITHUB_OUTPUT file")
    p_ver.add_argument("--write-version-manifest", default="", help="Write static version.json manifest to FILE")
    p_ver.add_argument(
        "--allow-prerelease-manifest",
        action="store_true",
        help="Allow writing a prerelease-channel version.json (latestStable remains null)",
    )
    p_ver.add_argument("--published-at", default="", help="Explicit ISO-8601 timestamp for version.json")
    p_ver.add_argument("--json", action="store_true", help="Emit JSON output")

    p_emit = sub.add_parser("emit-manifest", help="Emit deterministic static version.json for update checks")
    p_emit.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_emit.add_argument("--config", type=Path, default=None, help="Optional path to release.config.json")
    p_emit.add_argument("--tag", default="", help="Expected release tag (vX.Y.Z or vX.Y.Z-(alpha|beta|rc).N)")
    p_emit.add_argument("--tag-prefix", default=None, help="Optional monorepo tag prefix")
    p_emit.add_argument("--output", required=True, help="Output file path for version.json")
    p_emit.add_argument(
        "--allow-prerelease",
        action="store_true",
        help="Allow emitting prerelease-channel manifest (latestStable remains null)",
    )
    p_emit.add_argument("--published-at", default="", help="Explicit ISO-8601 timestamp for version.json")
    p_emit.add_argument("--json", action="store_true", help="Print emitted JSON to stdout")

    args = parser.parse_args(argv)
    try:
        if args.subcommand == "inspect":
            return cmd_inspect(args)
        if args.subcommand == "prepare":
            return cmd_prepare(args)
        if args.subcommand == "emit-manifest":
            return cmd_emit_manifest(args)
        return cmd_verify(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
