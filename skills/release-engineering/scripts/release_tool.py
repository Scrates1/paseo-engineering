#!/usr/bin/env python3
"""Universal config-driven & auto-discovering release engine (stdlib only, Python 3.8+).

Supports:
- `inspect`: Auto-detects project ecosystems, distribution shapes, version files, workflows, and update-notifier eligibility.
- `prepare`: Updates multi-stack version files (`raw`, `json`, `toml`, `yaml`, `xml`, `regex`) with `tag-only` or `manifest` (SemVer + PEP 440) pre-release modes and inserts a `CHANGELOG.md` stub.
- `verify`: Validates version parity, tag/prefix rules, and placeholder-free `CHANGELOG.md`; emits release notes, `$GITHUB_ENV`, and optional static `version.json`.
- `emit-manifest`: Emits a deterministic `version.json` for static CDN / GitHub Pages update checks with double-lock RC protection.
"""

from __future__ import annotations

import argparse
import datetime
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
TARGET_VERSION_RE = re.compile(r"^(\d+\.\d+\.\d+)(?:-rc\.([1-9]\d*))?$")
PEP440_RC_NORM_RE = re.compile(r"^(\d+\.\d+\.\d+)rc([1-9]\d*)$")
RELEASE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)(?:-rc\.([1-9]\d*))?$")
EXTRACTED_VER_RE = re.compile(
    r"(?<![0-9.])\d+\.\d+\.\d+(?:-(?:rc|alpha|beta|pre|dev)(?:\.[0-9A-Za-z]+)*|(?:rc|a|b)\d+)?(?!(?:\.\d|[0-9A-Za-z]))"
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


def _strip_prefix(text: str, prefix: str) -> str:
    if prefix and text.startswith(prefix):
        return text[len(prefix) :]
    return text


def _read_text_preserve_eol(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _write_text_preserve_eol(path: Path, content: str) -> None:
    path.write_bytes(content.encode("utf-8"))


def normalize_canonical_version(raw: str) -> str:
    trimmed = (raw or "").strip()
    m_pep = PEP440_RC_NORM_RE.match(trimmed)
    if m_pep:
        return f"{m_pep.group(1)}-rc.{int(m_pep.group(2))}"
    return trimmed


def parse_target_version(raw: str) -> dict[str, Any]:
    norm = normalize_canonical_version(raw)
    match = TARGET_VERSION_RE.match(norm)
    if not match:
        raise ValueError(
            f"Invalid target version '{raw}'. Expected 'X.Y.Z' (stable) or 'X.Y.Z-rc.N' (pre-release, N >= 1)."
        )
    base_version = match.group(1)
    rc_number = int(match.group(2)) if match.group(2) else None
    is_prerelease = rc_number is not None
    release_version = f"{base_version}-rc.{rc_number}" if is_prerelease else base_version
    pep440_version = f"{base_version}rc{rc_number}" if is_prerelease else base_version
    return {
        "baseVersion": base_version,
        "rcNumber": rc_number,
        "isPrerelease": is_prerelease,
        "releaseVersion": release_version,
        "pep440Version": pep440_version,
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
            f"Invalid release tag '{trimmed}'. Expected '{expected_example}' (stable) or '{expected_example}-rc.N' (pre-release, N >= 1)."
        )
    base_version = match.group(1)
    rc_number = int(match.group(2)) if match.group(2) else None
    is_prerelease = rc_number is not None
    release_version = f"{base_version}-rc.{rc_number}" if is_prerelease else base_version
    pep440_version = f"{base_version}rc{rc_number}" if is_prerelease else base_version
    title = (
        f"{project_name} {release_version} (Pre-release)"
        if is_prerelease
        else f"{project_name} {release_version}"
    )
    return {
        "tag": trimmed,
        "tagPrefix": prefix,
        "baseVersion": base_version,
        "rcNumber": rc_number,
        "isPrerelease": is_prerelease,
        "releaseVersion": release_version,
        "pep440Version": pep440_version,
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


def format_version_for_spec(canonical_version: str, spec: dict[str, Any]) -> str:
    parsed = parse_target_version(canonical_version)
    if parsed["isPrerelease"] and _spec_uses_pep440(spec):
        return parsed["pep440Version"]
    return parsed["releaseVersion"]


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
# Format Handlers: JSON, TOML (section-scoped), YAML (indent-scoped), XML
# ---------------------------------------------------------------------------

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


def _strip_toml_inline_comment(line: str) -> str:
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(line):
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
            elif ch == "#":
                return line[:idx]
    return line


def _normalize_toml_section_name(raw_header: str) -> str:
    segments: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    for ch in raw_header.strip():
        if in_quote:
            if ch == in_quote:
                in_quote = None
            else:
                buf.append(ch)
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


def _advance_toml_multiline_state(line: str, active_delim: str | None) -> str | None:
    idx = 0
    n = len(line)
    state = active_delim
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
            idx += 1
    return state


def _toml_read_or_update(
    raw_text: str,
    *,
    section: str,
    key: str = "version",
    new_value: str | None = None,
) -> tuple[str | None, str]:
    target_section = _normalize_toml_section_name(section) if section else ""
    key_pat = rf'(?:{re.escape(key)}|"{re.escape(key)}"|\'{re.escape(key)}\')'
    line_re = re.compile(
        rf'^(?P<prefix>\s*{key_pat}\s*=\s*)(?P<quote>"(?!"")|\'(?!\'\'))(?P<val>[^"\'\r\n]*)(?P=quote)(?P<suffix>\s*(?:#.*)?)$'
    )
    header_re = re.compile(r"^\s*(?:\[\[([^\[\]]+)\]\]|\[([^\[\]]+)\])\s*$")

    lines = raw_text.splitlines(keepends=True)
    current_section = ""
    section_seen = target_section == ""
    multiline_delim: str | None = None
    matched_values: list[str] = []
    out_lines: list[str] = []

    for full_line in lines:
        if full_line.endswith("\r\n"):
            body, eol = full_line[:-2], "\r\n"
        elif full_line.endswith("\n"):
            body, eol = full_line[:-1], "\n"
        else:
            body, eol = full_line, ""

        if multiline_delim is not None:
            out_lines.append(full_line)
            multiline_delim = _advance_toml_multiline_state(body, multiline_delim)
            continue

        stripped_no_comment = _strip_toml_inline_comment(body).strip()
        m_hdr = header_re.match(stripped_no_comment)
        if m_hdr:
            raw_sec = m_hdr.group(1) if m_hdr.group(1) is not None else m_hdr.group(2)
            current_section = _normalize_toml_section_name(raw_sec or "")
            if current_section == target_section:
                section_seen = True
            out_lines.append(full_line)
            continue

        if current_section == target_section:
            m_kv = line_re.match(body)
            if m_kv:
                matched_values.append(m_kv.group("val").strip())
                if new_value is not None:
                    rebuilt = (
                        f"{m_kv.group('prefix')}{m_kv.group('quote')}{new_value}"
                        f"{m_kv.group('quote')}{m_kv.group('suffix')}{eol}"
                    )
                    out_lines.append(rebuilt)
                else:
                    out_lines.append(full_line)
                multiline_delim = _advance_toml_multiline_state(body, multiline_delim)
                continue

        out_lines.append(full_line)
        multiline_delim = _advance_toml_multiline_state(body, multiline_delim)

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
    return matched_values[0], "".join(out_lines)


def _toml_project_has_dynamic_version(raw_text: str) -> bool:
    header_re = re.compile(r"^\s*(?:\[\[([^\[\]]+)\]\]|\[([^\[\]]+)\])\s*$")
    current_section = ""
    multiline_delim: str | None = None
    project_chunks: list[str] = []

    for full_line in raw_text.splitlines():
        if multiline_delim is not None:
            multiline_delim = _advance_toml_multiline_state(full_line, multiline_delim)
            continue
        cleaned = _strip_toml_inline_comment(full_line)
        m_hdr = header_re.match(cleaned.strip())
        if m_hdr:
            raw_sec = m_hdr.group(1) if m_hdr.group(1) is not None else m_hdr.group(2)
            current_section = _normalize_toml_section_name(raw_sec or "")
            continue
        if current_section == "project":
            project_chunks.append(cleaned)
        multiline_delim = _advance_toml_multiline_state(full_line, multiline_delim)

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
    target_parts = [p.strip() for p in section.split(".") if p.strip()] if section else []
    dq_re = re.compile(
        rf'^(?P<prefix>[ ]*{re.escape(key)}\s*:\s*)"(?P<val>[^"\r\n]*)"(?P<suffix>\s*(?:#.*)?)$'
    )
    sq_re = re.compile(
        rf"^(?P<prefix>[ ]*{re.escape(key)}\s*:\s*)'(?P<val>[^'\r\n]*)'(?P<suffix>\s*(?:#.*)?)$"
    )
    uq_re = re.compile(
        rf"^(?P<prefix>[ ]*{re.escape(key)}\s*:\s*)(?P<val>[^\"'\s#|>\[\{{][^\r\n#]*?)(?P<suffix>\s+#.*|\s*)$"
    )
    map_hdr_re = re.compile(
        r"^[ ]*(?P<mkey>[A-Za-z0-9_.-]+)\s*:\s*(?:(?P<block>[|>][+-]?\d*)\s*)?(?:#.*)?$"
    )

    lines = raw_text.splitlines(keepends=True)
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
        if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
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

        in_scope = False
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
            stack.append((indent, m_hdr.group("mkey")))
            if m_hdr.group("block"):
                block_indent = indent

        out_lines.append(full_line)

    if matched_val is None and new_value is not None:
        scope_desc = f"section '{section}'" if section else "top-level"
        raise ValueError(f"YAML key '{key}' not found in {scope_desc}.")
    return matched_val, "".join(out_lines)


def _xml_local_name(raw_tag: str) -> str:
    name = raw_tag.strip()
    if ":" in name:
        name = name.split(":", 1)[1]
    return name


def _xml_find_tag_End(text: str, start_idx: int) -> int:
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
    has_bom = raw_text.startswith("\ufeff")
    body = raw_text[1:] if has_bom else raw_text
    # Validate well-formedness upfront
    ET.fromstring(body)

    xpath_parts = [p.strip() for p in xpath.strip("/").split("/") if p.strip()] if xpath else []
    target_tags = {tag} if tag else {"version", "Version"}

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
            end_decl = _xml_find_tag_End(body, lt)
            if end_decl == -1:
                break
            idx = end_decl + 1
            continue

        gt = _xml_find_tag_End(body, lt)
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
                    elif (
                        len(path_names) == 2
                        and path_names[0] not in ("parent", "dependencies", "ItemGroup")
                    ):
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
    return val, ("\ufeff" + updated_body if has_bom else updated_body)


# ---------------------------------------------------------------------------
# Configuration Loading, Auto-Discovery & Inspection
# ---------------------------------------------------------------------------

def _detect_toml_sections_for_file(path: Path, candidate_sections: tuple[str, ...]) -> list[str]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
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


def load_release_config(repo_root: Path, config_path: Path | None = None) -> dict[str, Any]:
    candidate = config_path if config_path is not None else repo_root / "release.config.json"
    if candidate.is_file():
        return json.loads(candidate.read_text(encoding="utf-8"))

    version_files: list[dict[str, Any]] = []
    if (repo_root / "VERSION").is_file():
        version_files.append({"path": "VERSION", "type": "raw"})
    if (repo_root / "package.json").is_file():
        try:
            pkg_data = json.loads((repo_root / "package.json").read_text(encoding="utf-8"))
            if isinstance(pkg_data.get("version"), str):
                version_files.append({"path": "package.json", "type": "json", "keys": ["version"]})
        except (OSError, ValueError):
            pass
    if (repo_root / "package-lock.json").is_file():
        try:
            lock_data = json.loads((repo_root / "package-lock.json").read_text(encoding="utf-8"))
            keys: list[str] = []
            if isinstance(_get_json_key(lock_data, "version"), str):
                keys.append("version")
            if isinstance(_get_json_key(lock_data, "packages..version"), str):
                keys.append("packages..version")
            if keys:
                version_files.append({"path": "package-lock.json", "type": "json", "keys": keys})
        except (OSError, ValueError):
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
        val, _ = _yaml_read_or_update((repo_root / "Chart.yaml").read_text(encoding="utf-8"), key="version")
        if val:
            version_files.append({"path": "Chart.yaml", "type": "yaml", "key": "version"})
    if (repo_root / "pubspec.yaml").is_file():
        val, _ = _yaml_read_or_update((repo_root / "pubspec.yaml").read_text(encoding="utf-8"), key="version")
        if val:
            version_files.append({"path": "pubspec.yaml", "type": "yaml", "key": "version"})
    if (repo_root / "pom.xml").is_file():
        try:
            val, _ = _xml_read_or_update((repo_root / "pom.xml").read_text(encoding="utf-8"), tag="version")
            if val and not val.startswith("${"):
                version_files.append({"path": "pom.xml", "type": "xml", "tag": "version"})
        except ET.ParseError:
            pass
    if (repo_root / "Directory.Build.props").is_file():
        try:
            val, _ = _xml_read_or_update(
                (repo_root / "Directory.Build.props").read_text(encoding="utf-8"), tag="Version"
            )
            if val and not val.startswith("$("):
                version_files.append({"path": "Directory.Build.props", "type": "xml", "tag": "Version"})
        except ET.ParseError:
            pass

    return {
        "projectName": repo_root.name,
        "repoSlug": _infer_git_repo_slug(repo_root),
        "archivePrefix": repo_root.name,
        "changelog": "CHANGELOG.md",
        "prereleaseMode": "tag-only",
        "tagPrefix": "",
        "versionFiles": version_files,
    }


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


def _read_spec_values(repo_root: Path, spec: dict[str, Any]) -> list[str]:
    rel = spec["path"]
    target = repo_root / rel
    if not target.is_file():
        return []
    kind = spec.get("type", "raw")
    raw_text = target.read_text(encoding="utf-8")
    if kind == "raw":
        val = raw_text.strip()
        return [val] if val else []
    if kind == "json":
        data = json.loads(raw_text)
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
    if kind == "xml":
        val, _ = _xml_read_or_update(
            raw_text,
            tag=str(spec.get("tag") or ""),
            xpath=str(spec.get("xpath") or ""),
        )
        return [val] if val is not None else []
    if kind == "regex":
        matches = list(re.finditer(spec["pattern"], raw_text))
        out_vers: list[str] = []
        for m in matches:
            found = [xm.group(0) for xm in EXTRACTED_VER_RE.finditer(m.group(0))]
            out_vers.extend(found)
        return out_vers
    return []


def detect_primary_version(repo_root: Path, cfg: dict[str, Any]) -> str:
    prerelease_mode = str(cfg.get("prereleaseMode") or "tag-only").strip()
    for spec in cfg.get("versionFiles", []):
        vals = _read_spec_values(repo_root, spec)
        if vals:
            first = vals[0].strip()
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
        k in rel_map for k in ("pom.xml", "build.gradle", "build.gradle.kts")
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
            pkg_data = json.loads(rel_map["package.json"].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pkg_data = {}

    has_electron = has_tauri or any(
        k.startswith("electron-builder") for k in rel_map
    ) or "electron" in (pkg_data.get("devDependencies") or {}) or "electron" in (pkg_data.get("dependencies") or {})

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

    is_monorepo = (
        "pnpm-workspace.yaml" in rel_map
        or "turbo.json" in rel_map
        or "nx.json" in rel_map
        or bool(pkg_data.get("workspaces"))
        or sum(1 for k in rel_map if Path(k).name == "go.mod") > 1
    )
    if "Cargo.toml" in rel_map:
        try:
            cargo_raw = rel_map["Cargo.toml"].read_text(encoding="utf-8")
            if re.search(r"(?m)^\s*\[workspace\]", cargo_raw):
                is_monorepo = True
        except OSError:
            pass
    if is_monorepo:
        ecosystems.append("monorepo")

    gitattributes_text = ""
    if (repo_root / ".gitattributes").is_file():
        try:
            gitattributes_text = (repo_root / ".gitattributes").read_text(encoding="utf-8")
        except OSError:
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

    # Classify projectRole & canonical distribution shapes
    has_cli_entry = False
    if pkg_data.get("bin"):
        has_cli_entry = True
    if "pyproject.toml" in rel_map:
        try:
            py_raw = rel_map["pyproject.toml"].read_text(encoding="utf-8")
            if re.search(r"(?m)^\s*\[(?:project\.scripts|tool\.poetry\.scripts)\]", py_raw):
                has_cli_entry = True
        except OSError:
            pass
    if any(k.startswith("cmd/") and k.endswith("/main.go") for k in rel_map) or "src/main.rs" in rel_map:
        has_cli_entry = True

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
                d = json.loads(rel_map[extra_pkg].read_text(encoding="utf-8"))
                if isinstance(d.get("version"), str):
                    discovered_specs.append({"path": extra_pkg, "type": "json", "keys": ["version"]})
                    seen_paths.add(extra_pkg)
            except (OSError, ValueError):
                pass

    for tauri_rel in ("tauri.conf.json", "src-tauri/tauri.conf.json"):
        if tauri_rel in rel_map and tauri_rel not in seen_paths:
            try:
                td = json.loads(rel_map[tauri_rel].read_text(encoding="utf-8"))
                if isinstance(td.get("version"), str):
                    discovered_specs.append({"path": tauri_rel, "type": "json", "keys": ["version"]})
                    seen_paths.add(tauri_rel)
                elif isinstance(_get_json_key(td, "package.version"), str):
                    discovered_specs.append({"path": tauri_rel, "type": "json", "keys": ["package.version"]})
                    seen_paths.add(tauri_rel)
            except (OSError, ValueError):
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
                v, _ = _xml_read_or_update(rel_map[csproj_rel].read_text(encoding="utf-8"), tag="Version")
                if v and not v.startswith("$("):
                    discovered_specs.append({"path": csproj_rel, "type": "xml", "tag": "Version"})
                    seen_paths.add(csproj_rel)
            except ET.ParseError:
                pass

    # Discover compile-time source version constants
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
                    txt = fpath.read_text(encoding="utf-8")
                except OSError:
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

    # Inspect workflows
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
            wf_txt = rel_map[wf_rel].read_text(encoding="utf-8")
        except OSError:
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

    # Update-notifier eligibility recommendation
    if project_role == "library":
        notifier_rec = {
            "recommended": False,
            "eligibility": "ineligible",
            "transport": None,
            "reason": "Libraries and SDKs must never perform runtime update probes or write notices to host stdout/stderr.",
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
    cfg = load_release_config(repo_root, config_path)
    errors: list[str] = []
    project_name = str(cfg.get("projectName") or repo_root.name)
    prerelease_mode = str(cfg.get("prereleaseMode") or "tag-only").strip()
    effective_prefix = tag_prefix if tag_prefix is not None else str(cfg.get("tagPrefix") or "")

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

    version_files = cfg.get("versionFiles", [])
    if not version_files:
        errors.append("No version files configured or auto-detected (add VERSION, package.json, or release.config.json).")

    primary_version = detect_primary_version(repo_root, cfg)
    primary_parsed: dict[str, Any] | None = None

    if prerelease_mode == "manifest":
        try:
            primary_parsed = parse_target_version(primary_version)
        except ValueError:
            errors.append(
                f"Primary version must match X.Y.Z or X.Y.Z-rc.N in manifest mode, found '{primary_version}'."
            )
    else:
        if not SEMVER_RE.match(primary_version):
            errors.append(f"Primary version must match X.Y.Z, found '{primary_version}'.")
        else:
            primary_parsed = parse_target_version(primary_version)

    if release_info and primary_parsed:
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

    if primary_parsed:
        for spec in version_files:
            rel = spec["path"]
            target = repo_root / rel
            if not target.is_file():
                errors.append(f"Configured version file is missing: {rel}")
                continue
            expected_for_file = (
                format_version_for_spec(primary_parsed["releaseVersion"], spec)
                if prerelease_mode == "manifest"
                else primary_parsed["baseVersion"]
            )
            kind = spec.get("type", "raw")
            if kind == "raw":
                actual = target.read_text(encoding="utf-8").strip()
                if actual != expected_for_file:
                    errors.append(f"{rel} version '{actual}' does not match '{expected_for_file}'.")
            elif kind == "json":
                data = json.loads(target.read_text(encoding="utf-8"))
                for key in spec.get("keys", ["version"]):
                    actual = _get_json_key(data, key)
                    if actual != expected_for_file:
                        errors.append(f"{rel} [{key}] is '{actual}', expected '{expected_for_file}'.")
            elif kind == "toml":
                sec = str(spec.get("section") or "")
                k = str(spec.get("key") or "version")
                actual, _ = _toml_read_or_update(target.read_text(encoding="utf-8"), section=sec, key=k)
                if actual != expected_for_file:
                    errors.append(f"{rel} [{sec}.{k}] is '{actual}', expected '{expected_for_file}'.")
            elif kind == "yaml":
                sec = str(spec.get("section") or "")
                k = str(spec.get("key") or "version")
                actual, _ = _yaml_read_or_update(target.read_text(encoding="utf-8"), key=k, section=sec)
                label = f"{sec}.{k}" if sec else k
                if actual != expected_for_file:
                    errors.append(f"{rel} [{label}] is '{actual}', expected '{expected_for_file}'.")
            elif kind == "xml":
                tname = str(spec.get("tag") or "")
                xp = str(spec.get("xpath") or "")
                try:
                    actual, _ = _xml_read_or_update(target.read_text(encoding="utf-8"), tag=tname, xpath=xp)
                except ET.ParseError as exc:
                    errors.append(f"{rel} XML parse error: {exc}")
                    continue
                label = xp or tname or "version"
                if actual != expected_for_file:
                    errors.append(f"{rel} <{label}> is '{actual}', expected '{expected_for_file}'.")
            elif kind == "regex":
                text = target.read_text(encoding="utf-8")
                matches = list(re.finditer(spec["pattern"], text))
                expected_count = spec.get("count")
                if expected_count is not None and len(matches) != expected_count:
                    errors.append(f"{rel} expected {expected_count} match(es) for pattern, found {len(matches)}.")
                elif not matches:
                    errors.append(f"{rel} did not match configured version pattern.")
                for m in matches:
                    found_vers = [xm.group(0) for xm in EXTRACTED_VER_RE.finditer(m.group(0))]
                    if not found_vers or any(v != expected_for_file for v in found_vers):
                        errors.append(
                            f"{rel} contains out-of-sync version in '{m.group(0)}' (expected '{expected_for_file}')."
                        )
            else:
                errors.append(f"Unsupported versionFiles type '{kind}' for {rel}.")

    changelog_rel = str(cfg.get("changelog") or "CHANGELOG.md")
    changelog_path = repo_root / changelog_rel
    changelog_section: dict[str, str] | None = None
    if not changelog_path.is_file():
        errors.append(f"Missing changelog file: {changelog_rel}")
    elif primary_parsed:
        cl_raw = changelog_path.read_text(encoding="utf-8")
        effective_is_pre = bool(release_info["isPrerelease"]) if release_info else bool(primary_parsed["isPrerelease"])
        effective_rel_ver = release_info["releaseVersion"] if release_info else primary_parsed["releaseVersion"]
        base_ver = primary_parsed["baseVersion"]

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
) -> dict[str, Any]:
    cfg = load_release_config(repo_root, config_path)
    prerelease_mode = str(cfg.get("prereleaseMode") or "tag-only").strip()

    if prerelease_mode == "manifest":
        parsed_ver = parse_target_version(target_version)
    else:
        if not SEMVER_RE.match(target_version):
            raise ValueError(
                f"Target version '{target_version}' must match X.Y.Z when prereleaseMode is 'tag-only' "
                f"(set '\"prereleaseMode\": \"manifest\"' in release.config.json to stamp RC versions into manifests)."
            )
        parsed_ver = parse_target_version(target_version)

    effective_date = date_str or datetime.date.today().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", effective_date):
        raise ValueError(f"Release date '{effective_date}' must match YYYY-MM-DD.")

    version_files = cfg.get("versionFiles", [])
    if not version_files:
        raise ValueError("No version files configured or auto-detected.")

    updated_files: list[str] = []
    for spec in version_files:
        rel = spec["path"]
        target = repo_root / rel
        if not target.is_file():
            raise FileNotFoundError(f"Configured version file not found: {rel}")
        file_ver = format_version_for_spec(parsed_ver["releaseVersion"], spec)
        kind = spec.get("type", "raw")
        if kind == "raw":
            raw_existing = _read_text_preserve_eol(target)
            eol = "\r\n" if "\r\n" in raw_existing else "\n"
            _write_text_preserve_eol(target, f"{file_ver}{eol}")
        elif kind == "json":
            raw_text = _read_text_preserve_eol(target)
            eol = "\r\n" if "\r\n" in raw_text else "\n"
            data = json.loads(raw_text)
            for key in spec.get("keys", ["version"]):
                if not _set_json_key(data, key, file_ver):
                    raise ValueError(f"Key '{key}' not found in {rel}")
            serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            if eol == "\r\n":
                serialized = serialized.replace("\n", "\r\n")
            _write_text_preserve_eol(target, serialized)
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
            pattern = re.compile(spec["pattern"])
            matches = list(pattern.finditer(raw_text))
            expected_count = spec.get("count")
            if expected_count is not None and len(matches) != expected_count:
                raise ValueError(f"Expected {expected_count} match(es) in {rel}, found {len(matches)}.")
            if not matches:
                raise ValueError(f"Pattern did not match in {rel}.")
            replacement = spec["replacement"].replace("{version}", file_ver)
            updated_text = pattern.sub(replacement, raw_text)
            _write_text_preserve_eol(target, updated_text)
        else:
            raise ValueError(f"Unsupported versionFiles type '{kind}' for {rel}.")
        updated_files.append(rel)

    base_ver = parsed_ver["baseVersion"]
    rel_ver = parsed_ver["releaseVersion"]
    changelog_rel = str(cfg.get("changelog") or "CHANGELOG.md")
    changelog_path = repo_root / changelog_rel
    changelog_created = False
    if changelog_path.is_file():
        raw_cl = _read_text_preserve_eol(changelog_path)
        has_section = (
            extract_changelog_section(raw_cl, base_ver) is not None
            or extract_changelog_section(raw_cl, rel_ver) is not None
        )
        if not has_section:
            eol = "\r\n" if "\r\n" in raw_cl else "\n"
            stub = f"## Unreleased{eol}{eol}## {base_ver} - {effective_date}{eol}{eol}- {CHANGELOG_PLACEHOLDER}"
            unreleased_re = re.compile(r"^## Unreleased\r?$", re.MULTILINE)
            if unreleased_re.search(raw_cl):
                new_cl = unreleased_re.sub(stub, raw_cl, count=1)
            else:
                new_cl = f"# Changelog{eol}{eol}{stub}{eol}{eol}{raw_cl.lstrip()}"
            _write_text_preserve_eol(changelog_path, new_cl)
            updated_files.append(changelog_rel)
            changelog_created = True
    else:
        changelog_path.write_text(
            f"# Changelog\n\n## Unreleased\n\n## {base_ver} - {effective_date}\n\n- {CHANGELOG_PLACEHOLDER}\n",
            encoding="utf-8",
        )
        updated_files.append(changelog_rel)
        changelog_created = True

    return {"updatedFiles": updated_files, "changelogCreated": changelog_created}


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
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _sanitize_env_val(val: Any) -> str:
    return str(val or "").replace("\r", " ").replace("\n", " ").strip()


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
        parsed = parse_target_version(args.version)
        print(f"\nNext: fill in release highlights under '## {parsed['baseVersion']}' in CHANGELOG.md, then run:")
        print(f"  python3 {Path(__file__).name} verify --repo {repo_root} --tag v{args.version}")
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
        Path(args.write_notes).write_text(notes, encoding="utf-8")

    if args.github_env:
        npm_dist_tag = "next" if info["isPrerelease"] else "latest"
        env_lines = [
            f"BASE_VERSION={_sanitize_env_val(info['baseVersion'])}",
            f"RELEASE_VERSION={_sanitize_env_val(info['releaseVersion'])}",
            f"PEP440_VERSION={_sanitize_env_val(info['pep440Version'])}",
            f"RELEASE_TAG={_sanitize_env_val(info['tag'])}",
            f"TAG_PREFIX={_sanitize_env_val(info['tagPrefix'])}",
            f"PRERELEASE_MODE={_sanitize_env_val(result['config']['prereleaseMode'])}",
            f"IS_PRERELEASE={'true' if info['isPrerelease'] else 'false'}",
            f"NPM_DIST_TAG={npm_dist_tag}",
            f"RELEASE_TITLE={_sanitize_env_val(info['title'])}",
            "",
        ]
        with open(args.github_env, "a", encoding="utf-8") as handle:
            handle.write("\n".join(env_lines))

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
    p_prep.add_argument("version", help="Target semantic version (X.Y.Z, or X.Y.Z-rc.N in manifest mode)")
    p_prep.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_prep.add_argument("--config", type=Path, default=None, help="Optional path to release.config.json")
    p_prep.add_argument("--date", default=None, help="Release date YYYY-MM-DD (default: today)")
    p_prep.add_argument("--allow-main", action="store_true", help="Allow running directly on main/master")
    p_prep.add_argument("--allow-dirty", action="store_true", help="Allow running with uncommitted changes")

    p_ver = sub.add_parser("verify", help="Verify version alignment, tag format, and CHANGELOG.md")
    p_ver.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_ver.add_argument("--config", type=Path, default=None, help="Optional path to release.config.json")
    p_ver.add_argument("--tag", default="", help="Expected release tag (vX.Y.Z, vX.Y.Z-rc.N, or prefixed)")
    p_ver.add_argument("--tag-prefix", default=None, help="Optional monorepo tag prefix (e.g. 'sdk/' or 'cli-')")
    p_ver.add_argument("--write-notes", default="", help="Write extracted GitHub Release notes to FILE")
    p_ver.add_argument("--github-env", default="", help="Append release metadata variables to GITHUB_ENV file")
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
    p_emit.add_argument("--tag", default="", help="Expected release tag (vX.Y.Z or vX.Y.Z-rc.N)")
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
