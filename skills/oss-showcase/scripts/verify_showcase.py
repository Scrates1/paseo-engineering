#!/usr/bin/env python3
"""Deterministic verifier for OSS bilingual READMEs, interactive docs/index.html, and showcase hygiene (stdlib only, Python 3.8+)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

SUPPORTED_MERMAID_TYPES = (
    "flowchart",
    "graph",
    "sequenceDiagram",
    "stateDiagram-v2",
    "stateDiagram",
    "classDiagram",
    "erDiagram",
    "xychart-beta",
)

FENCED_BLOCK_RE = re.compile(r"(`{3,}|~{3,})[^\n]*\n[\s\S]*?\1", re.MULTILINE)
MERMAID_BLOCK_RE = re.compile(r"(`{3,})mermaid[ \t]*\r?\n([\s\S]*?)\1", re.MULTILINE)
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
HTML_ATTR_PATH_RE = re.compile(r"""\b(?:src|poster)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
DATA_I18N_RE = re.compile(r"""\bdata-i18n\s*=\s*["']([A-Za-z0-9_.-]+)["']""")
SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>([\s\S]*?)</script>", re.IGNORECASE)
STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>([\s\S]*?)</style>", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"(?:\bTODO\s*:|\bFIXME\s*:|Lorem ipsum)", re.IGNORECASE)
UNQUOTED_MERMAID_PAREN_RE = re.compile(r"""\b[A-Za-z0-9_-]+\[(?!")[^\]\n]*\([^\]\n]*\)(?<!")\]""")

ABS_HOME_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:Users|home|data)/[A-Za-z0-9._-]+/")
PRIVATE_IPV4_RE = re.compile(
    r"(^|[^0-9])("
    r"10\.(?:\d{1,3}\.){2}\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r")([^0-9]|$)"
)
SECRET_TOKEN_RE = re.compile(
    r"\b(?:gh" + r"[pousr]_[A-Za-z0-9_]{20,}|gl" + r"pat-[A-Za-z0-9_-]{12,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,})\b"
)

EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "data:", "javascript:", "tel:", "#")
LARGE_MEDIA_BYTES = 256 * 1024


def _is_external_or_anchor(raw_target: str) -> bool:
    trimmed = raw_target.strip()
    if not trimmed:
        return True
    return trimmed.lower().startswith(EXTERNAL_SCHEMES)


def _clean_rel_target(raw_target: str) -> str:
    trimmed = raw_target.strip()
    # Handle optional Markdown link titles: path/to/file "Title"
    if " " in trimmed and (trimmed.endswith('"') or trimmed.endswith("'")):
        trimmed = trimmed.split(" ", 1)[0].strip()
    trimmed = trimmed.split("#", 1)[0].split("?", 1)[0].strip()
    return trimmed


def _find_matching_brace(text: str, open_idx: int) -> int:
    """Return index of matching '}' for '{' at open_idx, skipping JS strings and comments."""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "*":
            end_c = text.find("*/", i + 2)
            i = n if end_c == -1 else end_c + 2
            continue
        if ch in ('"', "'", "`"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _extract_top_level_object_keys(obj_body: str) -> list[str]:
    """Extract top-level property keys from inside '{ ... }' of a flat JS dictionary."""
    keys: list[str] = []
    depth = 0
    i = 0
    n = len(obj_body)
    key_re = re.compile(r"""^\s*(?:["']([A-Za-z0-9_.-]+)["']|([A-Za-z_$][A-Za-z0-9_$-]*))\s*:""")
    at_prop_start = True

    while i < n:
        ch = obj_body[i]
        nxt = obj_body[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            nl = obj_body.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "*":
            end_c = obj_body.find("*/", i + 2)
            i = n if end_c == -1 else end_c + 2
            continue
        if depth == 0 and at_prop_start:
            if ch in " \t\r\n,":
                i += 1
                continue
            m = key_re.match(obj_body[i:])
            if m:
                key = m.group(1) or m.group(2)
                if key:
                    keys.append(key)
                i += m.end()
                at_prop_start = False
                continue
        if ch in ('"', "'", "`"):
            quote = ch
            i += 1
            while i < n:
                if obj_body[i] == "\\":
                    i += 2
                    continue
                if obj_body[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch in "{[(":
            depth += 1
        elif ch in "}])":
            depth = max(0, depth - 1)
        elif depth == 0 and ch == ",":
            at_prop_start = True
        i += 1
    return keys


def extract_i18n_locale_keys(script_text: str) -> dict[str, set[str]] | None:
    match = re.search(r"\bI18N\s*=\s*\{", script_text)
    if not match:
        return None
    open_brace = script_text.find("{", match.start())
    close_brace = _find_matching_brace(script_text, open_brace)
    if close_brace == -1:
        return None
    outer = script_text[open_brace + 1 : close_brace]
    locales: dict[str, set[str]] = {}
    for loc_match in re.finditer(r"""(?:^|[,{\s])(["']?(?:en|zh(?:-CN)?)["']?)\s*:\s*\{""", outer):
        raw_loc = loc_match.group(1).strip("\"'")
        loc_open = outer.find("{", loc_match.start(1))
        loc_close = _find_matching_brace(outer, loc_open)
        if loc_close == -1:
            continue
        norm_loc = "zh" if raw_loc.startswith("zh") else raw_loc
        locales[norm_loc] = set(_extract_top_level_object_keys(outer[loc_open + 1 : loc_close]))
    return locales if locales else None


def _check_privacy_text(rel_path: str, text: str, errors: list[dict[str, str]]) -> None:
    if ABS_HOME_PATH_RE.search(text):
        errors.append({
            "rule": "privacy_home_path",
            "path": rel_path,
            "message": "Found hardcoded absolute user home path (use $HOME or ~ instead).",
        })
    if PRIVATE_IPV4_RE.search(text):
        errors.append({
            "rule": "privacy_private_ipv4",
            "path": rel_path,
            "message": "Found RFC 1918 private IPv4 address (use RFC 5737 doc IPs like 203.0.113.10).",
        })
    if SECRET_TOKEN_RE.search(text):
        errors.append({
            "rule": "privacy_secret_token",
            "path": rel_path,
            "message": "Found credential/API token pattern in showcase file.",
        })


def _verify_mermaid_blocks(rel_path: str, md_text: str, errors: list[dict[str, str]]) -> None:
    for match in MERMAID_BLOCK_RE.finditer(md_text):
        block = match.group(2)
        first_line = ""
        for line in block.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("%%"):
                continue
            first_line = stripped
            break
        if not first_line or not any(first_line.startswith(prefix) for prefix in SUPPORTED_MERMAID_TYPES):
            errors.append({
                "rule": "unsupported_mermaid_type",
                "path": rel_path,
                "message": f"Unsupported or empty Mermaid diagram header: '{first_line or '<empty>'}'.",
            })
        if UNQUOTED_MERMAID_PAREN_RE.search(block):
            errors.append({
                "rule": "unquoted_mermaid_label",
                "path": rel_path,
                "message": "Mermaid rectangular label contains parentheses without quotes; use id[\"Label (Detail)\"].",
            })


def _verify_readme_file(repo_root: Path, readme_path: Path, errors: list[dict[str, str]]) -> None:
    rel = str(readme_path.relative_to(repo_root)).replace("\\", "/")
    text = readme_path.read_text(encoding="utf-8")
    if not text.strip():
        errors.append({"rule": "empty_readme", "path": rel, "message": f"{rel} is empty."})
        return

    _check_privacy_text(rel, text, errors)
    _verify_mermaid_blocks(rel, text, errors)

    stripped = FENCED_BLOCK_RE.sub("", text)
    if PLACEHOLDER_RE.search(stripped):
        errors.append({
            "rule": "unfinished_placeholder",
            "path": rel,
            "message": f"{rel} contains unfinished TODO/FIXME/Lorem ipsum placeholder text.",
        })

    open_details = len(re.findall(r"<details\b", stripped, re.IGNORECASE))
    close_details = len(re.findall(r"</details\s*>", stripped, re.IGNORECASE))
    if open_details != close_details:
        errors.append({
            "rule": "unbalanced_details_tag",
            "path": rel,
            "message": f"{rel} has {open_details} <details> tag(s) vs {close_details} </details> tag(s).",
        })

    targets: list[str] = []
    for m in MD_LINK_RE.finditer(stripped):
        targets.append(m.group(1))
    for m in HTML_ATTR_PATH_RE.finditer(stripped):
        targets.append(m.group(1))

    for raw_target in targets:
        if _is_external_or_anchor(raw_target):
            continue
        clean = _clean_rel_target(raw_target)
        if not clean:
            continue
        resolved = (readme_path.parent / clean).resolve()
        if not resolved.exists():
            errors.append({
                "rule": "broken_relative_link",
                "path": rel,
                "message": f"Broken relative path '{raw_target}' in {rel}.",
            })


def _verify_docs_site(repo_root: Path, index_path: Path, errors: list[dict[str, str]]) -> None:
    rel = str(index_path.relative_to(repo_root)).replace("\\", "/")
    html = index_path.read_text(encoding="utf-8")
    _check_privacy_text(rel, html, errors)

    scripts = "\n".join(m.group(1) for m in SCRIPT_BLOCK_RE.finditer(html))
    styles = "\n".join(m.group(1) for m in STYLE_BLOCK_RE.finditer(html))
    html_no_script = SCRIPT_BLOCK_RE.sub("", html)

    if PLACEHOLDER_RE.search(html_no_script):
        errors.append({
            "rule": "unfinished_placeholder",
            "path": rel,
            "message": f"{rel} contains unfinished TODO/FIXME/Lorem ipsum placeholder text.",
        })

    # Verify relative src/poster assets inside static HTML
    for m in HTML_ATTR_PATH_RE.finditer(html_no_script):
        raw_target = m.group(1)
        if _is_external_or_anchor(raw_target) or "${" in raw_target:
            continue
        clean = _clean_rel_target(raw_target)
        if clean and not (index_path.parent / clean).resolve().exists():
            errors.append({
                "rule": "broken_asset_path",
                "path": rel,
                "message": f"Missing asset '{raw_target}' referenced in {rel}.",
            })

    # Verify localStorage calls are wrapped inside try/catch for sandboxed previews
    for ls_match in re.finditer(r"\blocalStorage\s*\.\s*(?:getItem|setItem|removeItem|clear)\b", scripts):
        window_start = max(0, ls_match.start() - 260)
        window_end = min(len(scripts), ls_match.end() + 260)
        window = scripts[window_start:window_end]
        if not re.search(r"\btry\s*\{", window) or not re.search(r"\bcatch\b", window):
            errors.append({
                "rule": "unguarded_local_storage",
                "path": rel,
                "message": "Direct localStorage call without try/catch breaks sandboxed HTML previews (<iframe sandbox>).",
            })
            break

    # Verify I18N dictionary parity and data-i18n coverage
    locales = extract_i18n_locale_keys(scripts)
    if locales and "en" in locales and "zh" in locales:
        en_keys = locales["en"]
        zh_keys = locales["zh"]
        missing_in_zh = sorted(en_keys - zh_keys)
        missing_in_en = sorted(zh_keys - en_keys)
        if missing_in_zh or missing_in_en:
            errors.append({
                "rule": "i18n_key_mismatch",
                "path": rel,
                "message": f"I18N key parity mismatch (missing in zh: {missing_in_zh}; missing in en: {missing_in_en}).",
            })

        dom_keys = {m.group(1) for m in DATA_I18N_RE.finditer(html_no_script)}
        missing_dom = sorted(dom_keys - (en_keys & zh_keys))
        if missing_dom:
            errors.append({
                "rule": "missing_data_i18n_key",
                "path": rel,
                "message": f"DOM data-i18n key(s) missing from I18N dictionary: {missing_dom}.",
            })

        # Verify Chinese optical typography guardrails when bilingual zh support exists
        if not re.search(r"font-synthesis\s*:\s*none", styles):
            errors.append({
                "rule": "missing_font_synthesis_none",
                "path": rel,
                "message": "Bilingual page is missing 'font-synthesis: none;' to prevent smeared synthetic CJK bold.",
            })
        if 'html[lang="zh-CN"]' not in styles and "html[lang='zh-CN']" not in styles:
            errors.append({
                "rule": "missing_zh_typography_rules",
                "path": rel,
                "message": "Bilingual page is missing dedicated html[lang=\"zh-CN\"] optical typography rules.",
            })
        zh_h1_match = re.search(r"""html\[lang=["']zh-CN["']\]\s*\.hero\s+h1\s*\{([^}]*)\}""", styles)
        if zh_h1_match and re.search(r"letter-spacing\s*:\s*-\d", zh_h1_match.group(1)):
            errors.append({
                "rule": "negative_zh_heading_letter_spacing",
                "path": rel,
                "message": "html[lang=\"zh-CN\"] .hero h1 uses negative letter-spacing, crushing CJK glyphs together.",
            })


def verify_repository_showcase(repo_root: Path, *, require_docs_site: bool = False) -> dict[str, Any]:
    root = repo_root.resolve()
    errors: list[dict[str, str]] = []
    checked_files: list[str] = []

    en_readme = root / "README.md"
    if not en_readme.is_file():
        errors.append({"rule": "missing_readme", "path": "README.md", "message": "Missing root README.md."})
    else:
        checked_files.append("README.md")
        _verify_readme_file(root, en_readme, errors)

    zh_candidates = [root / "README_zh.md", root / "README.zh-CN.md"]
    zh_readme = next((p for p in zh_candidates if p.is_file()), None)
    if zh_readme is not None:
        zh_rel = zh_readme.name
        checked_files.append(zh_rel)
        _verify_readme_file(root, zh_readme, errors)
        if en_readme.is_file():
            en_text = en_readme.read_text(encoding="utf-8")
            zh_text = zh_readme.read_text(encoding="utf-8")
            if zh_rel not in en_text:
                errors.append({
                    "rule": "missing_lang_switch_link",
                    "path": "README.md",
                    "message": f"README.md does not cross-link to {zh_rel}.",
                })
            if "README.md" not in zh_text:
                errors.append({
                    "rule": "missing_lang_switch_link",
                    "path": zh_rel,
                    "message": f"{zh_rel} does not cross-link back to README.md.",
                })

    docs_index = root / "docs" / "index.html"
    if docs_index.is_file():
        checked_files.append("docs/index.html")
        _verify_docs_site(root, docs_index, errors)
    elif require_docs_site:
        errors.append({
            "rule": "missing_docs_site",
            "path": "docs/index.html",
            "message": "docs/index.html is required when --require-docs-site is set.",
        })

    # Check release archive hygiene if large showcase media exists in docs/assets
    assets_dir = root / "docs" / "assets"
    gitattributes = root / ".gitattributes"
    if assets_dir.is_dir() and gitattributes.is_file():
        has_large_media = any(
            p.is_file() and p.stat().st_size >= LARGE_MEDIA_BYTES for p in assets_dir.rglob("*")
        )
        if has_large_media:
            ga_text = gitattributes.read_text(encoding="utf-8")
            has_ignore = any(
                "export-ignore" in line
                and not line.lstrip().startswith("#")
                and ("docs/assets" in line or "docs/" in line)
                for line in ga_text.splitlines()
            )
            if not has_ignore:
                errors.append({
                    "rule": "missing_assets_export_ignore",
                    "path": ".gitattributes",
                    "message": "docs/assets contains media >= 256 KB but .gitattributes lacks 'docs/assets export-ignore'.",
                })

    return {
        "ok": len(errors) == 0,
        "checkedFiles": checked_files,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify bilingual README integrity, interactive docs/index.html safeguards, CJK typography rules, and showcase hygiene."
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory (default: .)")
    parser.add_argument(
        "--require-docs-site",
        action="store_true",
        help="Require docs/index.html to exist (Tier 2 Flagship repositories)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    result = verify_repository_showcase(args.repo, require_docs_site=args.require_docs_site)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result["ok"]:
        joined = ", ".join(result["checkedFiles"]) or "none"
        print(f"Showcase checks passed ({joined}).")
    else:
        print("Showcase verification failed:", file=sys.stderr)
        for item in result["errors"]:
            print(f"  - [{item['rule']}] {item['path']}: {item['message']}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
