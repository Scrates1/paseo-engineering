#!/usr/bin/env python3
"""Deterministic verifier for OSS bilingual READMEs, interactive docs/index.html, and showcase hygiene (stdlib only, Python 3.8+)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.parse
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

FENCE_OPEN_RE = re.compile(r"^[ \t]{0,6}(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?(`{3,}|~{3,})(.*)$")
MD_TITLE_SUFFIX_RE = re.compile(r"""^(\S+)\s+(?:"[^"]*"|'[^']*')$""")
HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
HTML_OPEN_TAG_RE = re.compile(
    r"""<([A-Za-z][A-Za-z0-9:-]*)((?:(?:\s+|(?<=["']))[A-Za-z_:@][A-Za-z0-9_.:@-]*(?:\s*=\s*(?:"[^"]*"|'[^']*'|(?:(?!/>)[^<>"'\s])+))?)*)\s*/?>"""
)
HTML_TAG_ATTR_TOKEN_RE = re.compile(
    r"""\s*([A-Za-z_:@][A-Za-z0-9_.:@-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|((?:(?!/>)[^<>"'\s])+)))?"""
)
HTML_ATTR_PATH_RE = re.compile(r"""^\s*(?:src|poster)\s*=\s*(?:"([^"]*)"|'([^']*)')\s*$""", re.IGNORECASE)
HTML_HREF_RE = re.compile(r"""^\s*href\s*=\s*(?:"([^"]*)"|'([^']*)')\s*$""", re.IGNORECASE)
DATA_I18N_RE = re.compile(r"""\bdata-i18n\s*=\s*(?:"([A-Za-z0-9_.-]+)"|'([A-Za-z0-9_.-]+)')""")
MERMAID_BLOCK_DIRECTIVE_RE = re.compile(r"%%\{[\s\S]*?\}%%")
SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>([\s\S]*?)</script>", re.IGNORECASE)
STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>([\s\S]*?)</style>", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"(?:\bTODO\s*:|\bFIXME\s*:|Lorem ipsum)", re.IGNORECASE)
MERMAID_DIRECTIVE_RE = re.compile(r"^(?:style|classDef|linkStyle|click)\b")
MERMAID_NODE_ID_RE = re.compile(r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_-]+)([\[{(])")

ABS_HOME_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:Users|home|data)/[A-Za-z0-9._-]+/")
WIN_HOME_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]Users[\\/]"
    r"(?!Public\b|Default\b|All Users\b|RUNNER~1\b|runneradmin\b)"
    r"[A-Za-z0-9._-]+[\\/]"
)
PRIVATE_IPV4_RE = re.compile(
    r"(^|[^0-9])("
    r"10\.(?:\d{1,3}\.){2}\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r")([^0-9]|$)"
)
SECRET_TOKEN_RE = re.compile(
    r"\b(?:"
    + r"gh"
    + r"[pousr]_[A-Za-z0-9_]{20,}|"
    + r"github"
    + r"_pat_[A-Za-z0-9_]{20,}|"
    + r"gl"
    + r"pat-[A-Za-z0-9_-]{12,}|"
    + r"sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|"
    + r"AK"
    + r"IA[0-9A-Z]{16}"
    + r")\b"
)
PRIVATE_KEY_HEADER_RE = re.compile(
    r"-----BEG" + r"IN (?:RSA |DSA |EC |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----"
)

EXTERNAL_SCHEMES = ("http://", "https://", "//", "mailto:", "data:", "javascript:", "tel:", "#")
LARGE_MEDIA_BYTES = 256 * 1024

NOTES_PLACEHOLDER_RE = re.compile(
    r"(?:\b(?:TODO|FIXME|TBD)\s*[:—–-]|"
    r"(?:^|\n)[ \t]*(?:[-*][ \t]*)?(?:TODO|FIXME|TBD)[.!?]*[ \t]*(?:\n|$)|"
    r"\[\s*(?:TODO|TBD)\s*\]|"
    r"<[^>]*\b(?:TODO|TBD)\b[^>]*>|"
    r"Fill in release notes|"
    r"Lorem ipsum)",
    re.IGNORECASE,
)
NOTES_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
NOTES_BILINGUAL_HDR_RE = re.compile(r"^(#{2,3})[ \t]+(中文|English)[ \t]*$", re.IGNORECASE)
NOTES_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*)$")
NOTES_BULLET_RE = re.compile(r"^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+\S+")
NOTES_WARN_ALERT_RE = re.compile(r"^[ \t]*>[ \t]*\[!WARNING\][ \t]*$", re.IGNORECASE)
NOTES_MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)\r\n]+\)")
NOTES_URL_RE = re.compile(r"(?:https?|mailto):[^\s<>()，。！？；、）】」》]+", re.IGNORECASE)
NOTES_EN_SHELL_RE = re.compile(
    r"(?:^#{2,6}[ \t]+(?:What's Changed\b|Verification\b)|"
    r"This is a \*\*pre-release candidate\*\*|"
    r"Verify the downloaded archive against\b|"
    r"Full release history:)",
    re.IGNORECASE,
)
NOTES_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _read_text_safe(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _extract_target_url(raw_target: str) -> str:
    trimmed = raw_target.strip()
    if trimmed.startswith("<") and ">" in trimmed:
        return trimmed[1 : trimmed.find(">")].strip()
    m_title = MD_TITLE_SUFFIX_RE.match(trimmed)
    if m_title:
        return m_title.group(1).strip()
    return trimmed


def _is_external_or_anchor(raw_target: str) -> bool:
    url = _extract_target_url(raw_target)
    if not url:
        return True
    return url.lower().startswith(EXTERNAL_SCHEMES)


def _clean_rel_target(raw_target: str) -> str:
    trimmed = _extract_target_url(raw_target)
    trimmed = trimmed.split("#", 1)[0].split("?", 1)[0].strip()
    return urllib.parse.unquote(trimmed)


def _is_valid_repo_target(repo_root: Path, base_dir: Path, clean_target: str) -> bool:
    if (
        clean_target.startswith(("/", "\\"))
        or (len(clean_target) >= 2 and clean_target[1] == ":" and clean_target[0].isalpha())
    ):
        return False
    norm_candidate = Path(os.path.normpath(str(base_dir / clean_target)))
    try:
        rel_parts = norm_candidate.relative_to(repo_root).parts
    except ValueError:
        return False

    cur = repo_root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            try:
                cur.resolve().relative_to(repo_root)
            except (OSError, ValueError):
                return False

    try:
        resolved = (base_dir / clean_target).resolve()
        resolved.relative_to(repo_root)
    except (OSError, ValueError):
        return False
    return resolved.exists()


def _strip_blockquote_markers(line: str, max_depth: int | None = None) -> tuple[str, int]:
    depth = 0
    cur = line
    while max_depth is None or depth < max_depth:
        m_bq = re.match(r"^[ \t]{0,3}>[ \t]?", cur)
        if not m_bq:
            break
        depth += 1
        cur = cur[m_bq.end() :]
    return cur, depth


def _parse_markdown_fences(md_text: str) -> tuple[str, list[tuple[str, str]]]:
    """Scan CommonMark line-anchored fenced code blocks; returns (prose_without_fences, [(info, content)])."""
    prose_lines: list[str] = []
    fenced_blocks: list[tuple[str, str]] = []
    open_fence: tuple[str, int, str, int] | None = None
    block_lines: list[str] = []

    lines = md_text.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if open_fence is None:
            unquoted, bq_depth = _strip_blockquote_markers(line)
            m_open = FENCE_OPEN_RE.match(unquoted)
            if m_open:
                seq, rest = m_open.group(1), m_open.group(2)
                if not (seq[0] == "`" and "`" in rest):
                    open_fence = (seq[0], len(seq), rest.strip(), bq_depth)
                    block_lines = []
                    idx += 1
                    continue
            prose_lines.append(line)
            idx += 1
        else:
            f_char, f_len, info, open_bq = open_fence
            inner, line_bq = _strip_blockquote_markers(line, max_depth=open_bq)
            if line_bq < open_bq:
                fenced_blocks.append((info, "\n".join(block_lines)))
                open_fence = None
                block_lines = []
                continue
            if re.match(rf"^[ \t]{{0,6}}{re.escape(f_char)}{{{f_len},}}[ \t]*$", inner):
                fenced_blocks.append((info, "\n".join(block_lines)))
                open_fence = None
                block_lines = []
            else:
                block_lines.append(inner)
            idx += 1

    if open_fence is not None:
        fenced_blocks.append((open_fence[2], "\n".join(block_lines)))

    return "\n".join(prose_lines), fenced_blocks


def _strip_inline_code_and_html_comments(text: str, *, strip_comments: bool = True) -> str:
    """Remove inline backtick code spans (and optionally HTML comments) from non-fenced Markdown prose."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n:
            out.append(text[i : i + 2])
            i += 2
            continue
        if text[i] == "`":
            k = i
            while k < n and text[k] == "`":
                k += 1
            tick_len = k - i
            ticks = "`" * tick_len
            search_from = k
            closed_end = -1
            while True:
                pos = text.find(ticks, search_from)
                if pos == -1:
                    break
                before_ok = pos == 0 or text[pos - 1] != "`"
                after_idx = pos + tick_len
                after_ok = after_idx == n or text[after_idx] != "`"
                if before_ok and after_ok:
                    closed_end = after_idx
                    break
                while after_idx < n and text[after_idx] == "`":
                    after_idx += 1
                search_from = after_idx
            if closed_end != -1:
                out.append(" ")
                i = closed_end
                continue
            out.append(ticks)
            i = k
            continue
        if text.startswith("<!--", i):
            end_c = text.find("-->", i + 4)
            next_i = n if end_c == -1 else end_c + 3
            out.append(" " if strip_comments else text[i:next_i])
            i = next_i
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _extract_markdown_link_targets(text: str) -> list[str]:
    """Extract Markdown link and image destinations, including nested linked badges [![alt](img)](href)."""
    targets: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n:
            i += 2
            continue
        if text[i] != "[":
            i += 1
            continue
        depth = 1
        j = i + 1
        while j < n and depth > 0:
            if text[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if text[j] == "\n" and j + 1 < n and text[j + 1] == "\n":
                break
            if text[j] == "[":
                depth += 1
            elif text[j] == "]":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if depth != 0 or j + 1 >= n or text[j + 1] != "(":
            i += 1
            continue

        label_inner = text[i + 1 : j]
        if "[" in label_inner:
            targets.extend(_extract_markdown_link_targets(label_inner))

        k = j + 2
        while k < n and text[k] in " \t":
            k += 1
        dest_start = j + 2
        close_paren = -1
        if k < n and text[k] == "<":
            gt = k + 1
            while gt < n and text[gt] not in ">\r\n":
                if text[gt] == "\\" and gt + 1 < n:
                    gt += 2
                    continue
                gt += 1
            if gt < n and text[gt] == ">":
                p = gt + 1
                in_quote: str | None = None
                while p < n and text[p] not in "\r\n":
                    if text[p] == "\\" and p + 1 < n:
                        p += 2
                        continue
                    if in_quote:
                        if text[p] == in_quote:
                            in_quote = None
                    elif text[p] in ('"', "'"):
                        in_quote = text[p]
                    elif text[p] == ")":
                        close_paren = p
                        break
                    p += 1
        else:
            p = k
            paren_depth = 1
            in_quote = None
            while p < n and text[p] not in "\r\n":
                if text[p] == "\\" and p + 1 < n:
                    p += 2
                    continue
                if in_quote:
                    if text[p] == in_quote:
                        in_quote = None
                elif text[p] in ('"', "'") and p > k and text[p - 1] in " \t":
                    in_quote = text[p]
                elif text[p] == "(":
                    paren_depth += 1
                elif text[p] == ")":
                    paren_depth -= 1
                    if paren_depth == 0:
                        close_paren = p
                        break
                p += 1

        if close_paren == -1:
            i += 1
            continue
        raw_dest = text[dest_start:close_paren].strip()
        if raw_dest:
            targets.append(raw_dest)
        i = close_paren + 1
    return targets


_JS_REGEX_KEYWORDS = frozenset({
    "await", "case", "delete", "do", "else", "in", "instanceof",
    "new", "of", "return", "throw", "typeof", "void", "yield",
})
_JS_CTRL_PAREN_KEYWORDS = frozenset({"if", "while", "for", "with"})


def _js_prev_allows_regex(prev_tok: str) -> bool:
    return prev_tok in ("", "REGEX_OK", ")_ctrl") or prev_tok in _JS_REGEX_KEYWORDS


def _try_scan_showcase_js_regex(text: str, start: int, *, mask_strings: bool) -> tuple[int, str]:
    """Scan a JS /body/flags regex literal at start; returns (end_idx, emitted_text) or (-1, '')."""
    n = len(text)
    if start + 1 >= n or text[start + 1] in ("/", "*", "\n", "\r"):
        return -1, ""
    j = start + 1
    in_class = False
    while j < n:
        c = text[j]
        if c in ("\n", "\r"):
            return -1, ""
        if c == "\\":
            if j + 1 >= n or text[j + 1] in ("\n", "\r"):
                return -1, ""
            j += 2
            continue
        if c == "[":
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        elif c == "/" and not in_class:
            end = j + 1
            while end < n and (text[end].isalnum() or text[end] in ("_", "$")):
                end += 1
            if not mask_strings:
                return end, text[start:end]
            masked_lit = "/" + (" " * (j - start - 1)) + "/" + (" " * (end - j - 1))
            return end, masked_lit
        j += 1
    return -1, ""


def _scan_js_string_or_comment(text: str, start: int, *, mask_strings: bool) -> tuple[int, str, bool]:
    """Scan //, /* */, or quoted string at start; returns (end_idx, emitted, is_value_token)."""
    n = len(text)
    ch = text[start]
    nxt = text[start + 1] if start + 1 < n else ""
    if ch == "/" and nxt == "/":
        nl = text.find("\n", start + 2)
        end = n if nl == -1 else nl
        return end, " " * (end - start), False
    if ch == "/" and nxt == "*":
        end_c = text.find("*/", start + 2)
        end = n if end_c == -1 else end_c + 2
        return end, "".join("\n" if c == "\n" else " " for c in text[start:end]), False
    quote = ch
    buf = [quote]
    i = start + 1
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            if mask_strings:
                buf.append(" ")
                buf.append("\n" if text[i + 1] == "\n" else " ")
            else:
                buf.append(text[i : i + 2])
            i += 2
            continue
        if c == quote or c == "\n":
            buf.append(c)
            i += 1
            break
        buf.append(" " if mask_strings else c)
        i += 1
    return i, "".join(buf), True


def _step_js_template_literal(
    text: str,
    i: int,
    tpl_brace_stack: list[int],
    *,
    mask_strings: bool,
) -> tuple[int, str, bool]:
    """Advance inside a JS template string; returns (next_i, emitted, still_in_template)."""
    n = len(text)
    ch = text[i]
    if ch == "\\" and i + 1 < n:
        emitted = (" \n" if text[i + 1] == "\n" else "  ") if mask_strings else text[i : i + 2]
        return i + 2, emitted, True
    if ch == "`":
        return i + 1, "`", False
    if ch == "$" and i + 1 < n and text[i + 1] == "{":
        tpl_brace_stack.append(0)
        return i + 2, (" (" if mask_strings else "${"), False
    emitted = ("\n" if ch == "\n" else " ") if mask_strings else ch
    return i + 1, emitted, True


def _advance_js_punct_token(
    text: str,
    i: int,
    prev_tok: str,
    prev_prev_tok: str,
    paren_ctrl_stack: list[bool],
) -> tuple[int, str]:
    n = len(text)
    ch = text[i]
    nxt = text[i + 1] if i + 1 < n else ""
    if ch == "(":
        is_ctrl = prev_tok in _JS_CTRL_PAREN_KEYWORDS or (prev_tok == "await" and prev_prev_tok == "for")
        paren_ctrl_stack.append(is_ctrl)
        return i + 1, "REGEX_OK"
    if ch == ")":
        is_ctrl = paren_ctrl_stack.pop() if paren_ctrl_stack else False
        return i + 1, (")_ctrl" if is_ctrl else ")")
    if ch == "]":
        return i + 1, "]"
    if (ch == "+" and nxt == "+") or (ch == "-" and nxt == "-"):
        return i + 2, "POSTFIX"
    if ch == "?" and nxt == "." and not (i + 2 < n and text[i + 2].isdigit()):
        return i + 2, "."
    if ch == ".":
        if text[i : i + 3] == "...":
            return i + 3, "REGEX_OK"
        if nxt.isdigit():
            k = i + 2
            while k < n and (text[k].isalnum() or text[k] in ("_", ".")):
                k += 1
            return k, "VALUE"
        return i + 1, "."
    if ch == "!" and nxt != "=":
        is_postfix = not _js_prev_allows_regex(prev_tok) and prev_tok != "."
        return i + 1, ("POSTFIX" if is_postfix else "REGEX_OK")
    return i + 1, "REGEX_OK"


def _transform_js_lexemes(text: str, *, mask_strings: bool) -> str:
    """Strip JS // and /* */ comments while preserving exact 1-to-1 character offsets (optionally masking strings)."""
    out: list[str] = []
    i = 0
    n = len(text)
    tpl_brace_stack: list[int] = []
    paren_ctrl_stack: list[bool] = []
    in_template_str = False
    prev_tok = ""
    prev_prev_tok = ""

    while i < n:
        if in_template_str:
            next_i, piece, still_tpl = _step_js_template_literal(
                text, i, tpl_brace_stack, mask_strings=mask_strings
            )
            out.append(piece)
            if not still_tpl:
                in_template_str = False
                prev_prev_tok, prev_tok = prev_tok, ("REGEX_OK" if text[i] == "$" else "VALUE")
            i = next_i
            continue

        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in " \t\r\n":
            out.append(ch)
            i += 1
            continue
        if (ch == "/" and nxt in ("/", "*")) or ch in ('"', "'"):
            end_i, piece, is_val = _scan_js_string_or_comment(text, i, mask_strings=mask_strings)
            out.append(piece)
            if is_val:
                prev_prev_tok, prev_tok = prev_tok, "VALUE"
            i = end_i
            continue
        if ch == "/":
            if _js_prev_allows_regex(prev_tok):
                end_re, piece_re = _try_scan_showcase_js_regex(text, i, mask_strings=mask_strings)
                if end_re != -1:
                    out.append(piece_re)
                    prev_prev_tok, prev_tok = prev_tok, "VALUE"
                    i = end_re
                    continue
            step = 2 if nxt == "=" else 1
            out.append(text[i : i + step])
            prev_prev_tok, prev_tok = prev_tok, "REGEX_OK"
            i += step
            continue
        if ch == "`":
            out.append("`")
            i += 1
            in_template_str = True
            continue
        if ch.isalnum() or ch in ("_", "$"):
            k = i + 1
            while k < n and (text[k].isalnum() or text[k] in ("_", "$")):
                k += 1
            word = text[i:k]
            out.append(word)
            tok = "IDENT" if prev_tok == "." else ("VALUE" if word[0].isdigit() else word)
            prev_prev_tok, prev_tok = prev_tok, tok
            i = k
            continue
        if ch == "{":
            if tpl_brace_stack:
                tpl_brace_stack[-1] += 1
            out.append("{")
            prev_prev_tok, prev_tok = prev_tok, "REGEX_OK"
            i += 1
            continue
        if ch == "}":
            if tpl_brace_stack:
                if tpl_brace_stack[-1] == 0:
                    tpl_brace_stack.pop()
                    out.append(")" if mask_strings else "}")
                    i += 1
                    in_template_str = True
                    continue
                tpl_brace_stack[-1] -= 1
            out.append("}")
            prev_prev_tok, prev_tok = prev_tok, "REGEX_OK"
            i += 1
            continue
        next_i, new_tok = _advance_js_punct_token(text, i, prev_tok, prev_prev_tok, paren_ctrl_stack)
        out.append(text[i:next_i])
        prev_prev_tok, prev_tok = prev_tok, new_tok
        i = next_i
    return "".join(out)


def _find_matching_brace(text: str, open_idx: int) -> int:
    """Return index of matching '}' for '{' at open_idx, skipping JS strings and comments."""
    masked = _transform_js_lexemes(text, mask_strings=True)
    depth = 0
    for i in range(open_idx, len(masked)):
        ch = masked[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _extract_top_level_object_keys(obj_body: str) -> list[str]:
    """Extract top-level property keys from inside '{ ... }' of a comment-stripped JS dictionary."""
    keys: list[str] = []
    depth = 0
    i = 0
    n = len(obj_body)
    key_re = re.compile(r"""^\s*(?:["']([A-Za-z0-9_.-]+)["']|([A-Za-z_$][A-Za-z0-9_$-]*))\s*:""")
    at_prop_start = True

    while i < n:
        ch = obj_body[i]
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
    clean_js = _transform_js_lexemes(script_text, mask_strings=False)
    masked_js = _transform_js_lexemes(script_text, mask_strings=True)
    match = re.search(r"\bI18N\s*=\s*(?:Object\.freeze\s*\(\s*)?\{", masked_js)
    if not match:
        return None
    open_brace = match.end() - 1
    close_brace = _find_matching_brace(masked_js, open_brace)
    if close_brace == -1:
        return None

    outer_clean = clean_js[open_brace + 1 : close_brace]
    outer_masked = masked_js[open_brace + 1 : close_brace]
    locales: dict[str, set[str]] = {}
    loc_prop_re = re.compile(r"""^\s*(?:["'](en|zh(?:-CN)?)["']|(en|zh))\s*:\s*\{""")
    depth = 0
    at_prop_start = True
    i = 0
    n = len(outer_masked)
    while i < n:
        ch = outer_masked[i]
        if depth == 0 and at_prop_start:
            if ch in " \t\r\n,":
                i += 1
                continue
            m_loc = loc_prop_re.match(outer_clean[i:])
            if m_loc:
                raw_loc = m_loc.group(1) or m_loc.group(2) or ""
                loc_open = i + m_loc.end() - 1
                loc_close = _find_matching_brace(outer_masked, loc_open)
                if loc_close == -1:
                    break
                norm_loc = "zh" if raw_loc.startswith("zh") else raw_loc
                locales[norm_loc] = set(_extract_top_level_object_keys(outer_clean[loc_open + 1 : loc_close]))
                i = loc_close + 1
                at_prop_start = False
                continue
            at_prop_start = False
        if ch in "{[(":
            depth += 1
        elif ch in "}])":
            depth = max(0, depth - 1)
        elif depth == 0 and ch == ",":
            at_prop_start = True
        i += 1

    return locales if locales else None


def _has_unguarded_local_storage(script_text: str) -> bool:
    """Return True if any non-comment, non-string localStorage access lies outside a try { ... } catch block."""
    masked = _transform_js_lexemes(script_text, mask_strings=True)
    if not re.search(r"\blocalStorage\b", masked):
        return False

    try_catch_ranges: list[tuple[int, int]] = []
    for m_try in re.finditer(r"\btry\s*\{", masked):
        open_b = masked.find("{", m_try.start())
        close_b = _find_matching_brace(masked, open_b)
        if close_b != -1 and re.match(r"^\s*catch\b", masked[close_b + 1 :]):
            try_catch_ranges.append((open_b, close_b))

    for m_ls in re.finditer(r"\blocalStorage\b", masked):
        # Ignore object-literal property keys `{ localStorage: ... }`
        if re.search(r"[{,]\s*$", masked[: m_ls.start()]) and re.match(r"^\s*:", masked[m_ls.end() :]):
            continue
        pos = m_ls.start()
        if not any(t_open < pos < t_close for t_open, t_close in try_catch_ranges):
            return True
    return False


def _check_privacy_text(rel_path: str, text: str, errors: list[dict[str, str]]) -> None:
    if ABS_HOME_PATH_RE.search(text) or WIN_HOME_PATH_RE.search(text):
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
    if SECRET_TOKEN_RE.search(text) or PRIVATE_KEY_HEADER_RE.search(text):
        errors.append({
            "rule": "privacy_secret_token",
            "path": rel_path,
            "message": "Found credential/API token or private key pattern in showcase file.",
        })


def _find_mermaid_shape_end(line: str, start_idx: int, close_tok: str) -> int:
    idx = start_idx
    n = len(line)
    while idx < n:
        if line[idx] == '"':
            idx += 1
            while idx < n:
                if line[idx] == "\\" and idx + 1 < n:
                    idx += 2
                    continue
                if line[idx] == '"':
                    idx += 1
                    break
                idx += 1
            continue
        if line.startswith(close_tok, idx):
            return idx
        idx += 1
    return -1


def _has_unquoted_mermaid_parens(block: str) -> bool:
    shape_delims = (
        ("[(", ")]"),
        ("[[", "]]"),
        ("([", "])"),
        ("(((", ")))"),
        ("((", "))"),
        ("(", ")"),
        ("{{", "}}"),
        ("[", "]"),
        ("{", "}"),
    )
    for raw_line in block.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("%%") or MERMAID_DIRECTIVE_RE.match(stripped):
            continue
        pos = 0
        n = len(stripped)
        while pos < n:
            m_node = MERMAID_NODE_ID_RE.search(stripped, pos)
            if not m_node:
                break
            open_pos = m_node.start(2)
            matched_delim: tuple[str, str] | None = None
            for open_tok, close_tok in shape_delims:
                if stripped.startswith(open_tok, open_pos):
                    matched_delim = (open_tok, close_tok)
                    break
            if matched_delim is None:
                pos = open_pos + 1
                continue
            open_tok, close_tok = matched_delim
            inner_start = open_pos + len(open_tok)
            close_pos = _find_mermaid_shape_end(stripped, inner_start, close_tok)
            if close_pos == -1:
                pos = inner_start
                continue
            inner = stripped[inner_start:close_pos].strip()
            if open_tok == "[" and len(inner) >= 2 and inner[0] in "/\\" and inner[-1] in "/\\":
                inner = inner[1:-1].strip()
            is_quoted = len(inner) >= 2 and inner[0] == '"' and inner[-1] == '"'
            if not is_quoted and ("(" in inner or ")" in inner):
                return True
            pos = close_pos + len(close_tok)
    return False


def _verify_mermaid_blocks(
    rel_path: str,
    fenced_blocks: list[tuple[str, str]],
    errors: list[dict[str, str]],
) -> None:
    for info, block in fenced_blocks:
        tokens = info.split()
        if not tokens or tokens[0] != "mermaid":
            continue
        clean_block = MERMAID_BLOCK_DIRECTIVE_RE.sub("", block)
        first_line = ""
        for line in clean_block.splitlines():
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
        if (not first_line or first_line.startswith(("flowchart", "graph"))) and _has_unquoted_mermaid_parens(clean_block):
            errors.append({
                "rule": "unquoted_mermaid_label",
                "path": rel_path,
                "message": "Mermaid node label contains parentheses without quotes; use id[\"Label (Detail)\"].",
            })


def _extract_html_open_tag_attrs(pattern: re.Pattern[str], text: str) -> list[str]:
    values: list[str] = []
    for m_tag in HTML_OPEN_TAG_RE.finditer(text):
        for m_attr in HTML_TAG_ATTR_TOKEN_RE.finditer(m_tag.group(2)):
            m_val = pattern.match(m_attr.group(0))
            if m_val:
                val = m_val.group(1) if m_val.group(1) is not None else m_val.group(2)
                if val is not None:
                    values.append(val)
    return values


def _extract_regex_attr_values(pattern: re.Pattern[str], text: str) -> list[str]:
    values: list[str] = []
    for match in pattern.finditer(text):
        val = match.group(1) if match.group(1) is not None else match.group(2)
        if val is not None:
            values.append(val)
    return values


def _verify_readme_file(repo_root: Path, readme_path: Path, errors: list[dict[str, str]]) -> None:
    rel = str(readme_path.relative_to(repo_root)).replace("\\", "/")
    text = _read_text_safe(readme_path)
    if not text.strip():
        errors.append({"rule": "empty_readme", "path": rel, "message": f"{rel} is empty."})
        return

    _check_privacy_text(rel, text, errors)
    prose_no_fences, fenced_blocks = _parse_markdown_fences(text)
    _verify_mermaid_blocks(rel, fenced_blocks, errors)

    prose_with_comments = _strip_inline_code_and_html_comments(prose_no_fences, strip_comments=False)
    prose_clean = _strip_inline_code_and_html_comments(prose_no_fences, strip_comments=True)
    if PLACEHOLDER_RE.search(prose_with_comments):
        errors.append({
            "rule": "unfinished_placeholder",
            "path": rel,
            "message": f"{rel} contains unfinished TODO/FIXME/Lorem ipsum placeholder text.",
        })

    open_details = len(re.findall(r"<details\b", prose_clean, re.IGNORECASE))
    close_details = len(re.findall(r"</details\s*>", prose_clean, re.IGNORECASE))
    if open_details != close_details:
        errors.append({
            "rule": "unbalanced_details_tag",
            "path": rel,
            "message": f"{rel} has {open_details} <details> tag(s) vs {close_details} </details> tag(s).",
        })

    targets = _extract_markdown_link_targets(prose_clean)
    targets.extend(_extract_html_open_tag_attrs(HTML_ATTR_PATH_RE, prose_clean))
    targets.extend(_extract_html_open_tag_attrs(HTML_HREF_RE, prose_clean))

    for raw_target in targets:
        if _is_external_or_anchor(raw_target):
            continue
        clean = _clean_rel_target(raw_target)
        if not clean:
            continue
        if not _is_valid_repo_target(repo_root, readme_path.parent, clean):
            errors.append({
                "rule": "broken_relative_link",
                "path": rel,
                "message": f"Broken or unsafe relative path '{raw_target}' in {rel}.",
            })


def _verify_docs_site(repo_root: Path, index_path: Path, errors: list[dict[str, str]]) -> None:
    rel = str(index_path.relative_to(repo_root)).replace("\\", "/")
    html = _read_text_safe(index_path)
    _check_privacy_text(rel, html, errors)

    script_blocks = [m.group(1) for m in SCRIPT_BLOCK_RE.finditer(html)]
    scripts = "\n".join(script_blocks)
    styles = "\n".join(m.group(1) for m in STYLE_BLOCK_RE.finditer(html))
    html_no_script = SCRIPT_BLOCK_RE.sub("", html)
    html_no_script_style = STYLE_BLOCK_RE.sub("", html_no_script)
    html_markup = HTML_COMMENT_RE.sub("", html_no_script_style)

    if PLACEHOLDER_RE.search(html_no_script_style):
        errors.append({
            "rule": "unfinished_placeholder",
            "path": rel,
            "message": f"{rel} contains unfinished TODO/FIXME/Lorem ipsum placeholder text.",
        })

    # Verify relative src/poster assets inside static HTML (outside <script>/<style>/HTML comments)
    for raw_target in _extract_html_open_tag_attrs(HTML_ATTR_PATH_RE, html_markup):
        if _is_external_or_anchor(raw_target) or "${" in raw_target:
            continue
        clean = _clean_rel_target(raw_target)
        if clean and not _is_valid_repo_target(repo_root, index_path.parent, clean):
            errors.append({
                "rule": "broken_asset_path",
                "path": rel,
                "message": f"Missing or unsafe asset '{raw_target}' referenced in {rel}.",
            })

    # Verify relative <a href="..."> and <link href="..."> targets inside static HTML
    for raw_target in _extract_html_open_tag_attrs(HTML_HREF_RE, html_markup):
        if _is_external_or_anchor(raw_target) or "${" in raw_target:
            continue
        clean = _clean_rel_target(raw_target)
        if clean and not _is_valid_repo_target(repo_root, index_path.parent, clean):
            errors.append({
                "rule": "broken_relative_link",
                "path": rel,
                "message": f"Broken or unsafe relative link '{raw_target}' referenced in {rel}.",
            })

    # Verify localStorage calls are wrapped inside brace-balanced try/catch blocks
    if any(_has_unguarded_local_storage(blk) for blk in script_blocks):
        errors.append({
            "rule": "unguarded_local_storage",
            "path": rel,
            "message": "Direct localStorage call without try/catch breaks sandboxed HTML previews (<iframe sandbox>).",
        })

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

        dom_keys = set(_extract_regex_attr_values(DATA_I18N_RE, html_markup))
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


def _gitattributes_ignores_docs_assets(ga_text: str) -> bool:
    covered_patterns = {
        "docs",
        "docs/",
        "docs/*",
        "docs/**",
        "docs/assets",
        "docs/assets/",
        "docs/assets/*",
        "docs/assets/**",
    }
    ignored = False
    for raw_line in ga_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        pat = parts[0][1:] if parts[0].startswith("/") else parts[0]
        attrs = parts[1:]
        if pat in covered_patterns:
            if "export-ignore" in attrs:
                ignored = True
            if "-export-ignore" in attrs or "!export-ignore" in attrs:
                ignored = False
    return ignored


def verify_repository_showcase(repo_root: Path, *, require_docs_site: bool = False) -> dict[str, Any]:
    root = repo_root.resolve()
    errors: list[dict[str, str]] = []
    checked_files: list[str] = []

    reported_readme_symlinks: set[str] = set()
    en_readme = root / "README.md"
    en_valid = False
    if en_readme.is_symlink():
        reported_readme_symlinks.add("README.md")
        errors.append({
            "rule": "symlink_target",
            "path": "README.md",
            "message": "README.md must be a regular file inside the repository, not a symlink.",
        })
    elif not en_readme.is_file():
        errors.append({"rule": "missing_readme", "path": "README.md", "message": "Missing root README.md."})
    else:
        en_valid = True
        checked_files.append("README.md")
        _verify_readme_file(root, en_readme, errors)

    zh_candidates = [root / "README_zh.md", root / "README.zh-CN.md"]
    zh_readme: Path | None = None
    for cand in zh_candidates:
        if cand.is_symlink():
            reported_readme_symlinks.add(cand.name)
            errors.append({
                "rule": "symlink_target",
                "path": cand.name,
                "message": f"{cand.name} must be a regular file inside the repository, not a symlink.",
            })
        elif zh_readme is None and cand.is_file():
            zh_readme = cand

    if root.is_dir():
        for extra_readme in sorted(root.glob("README*.md")):
            if extra_readme.is_symlink() and extra_readme.name not in reported_readme_symlinks:
                reported_readme_symlinks.add(extra_readme.name)
                errors.append({
                    "rule": "symlink_target",
                    "path": extra_readme.name,
                    "message": f"{extra_readme.name} must be a regular file inside the repository, not a symlink.",
                })

    if zh_readme is not None:
        zh_rel = zh_readme.name
        checked_files.append(zh_rel)
        _verify_readme_file(root, zh_readme, errors)
        if en_valid:
            en_text = _read_text_safe(en_readme)
            zh_text = _read_text_safe(zh_readme)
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

    docs_dir = root / "docs"
    docs_index = docs_dir / "index.html"
    if docs_dir.is_symlink():
        errors.append({
            "rule": "symlink_target",
            "path": "docs",
            "message": "docs directory must not be a symlink.",
        })
    elif docs_index.is_symlink():
        errors.append({
            "rule": "symlink_target",
            "path": "docs/index.html",
            "message": "docs/index.html must be a regular file inside the repository, not a symlink.",
        })
    elif docs_index.is_file():
        checked_files.append("docs/index.html")
        _verify_docs_site(root, docs_index, errors)
    elif require_docs_site:
        errors.append({
            "rule": "missing_docs_site",
            "path": "docs/index.html",
            "message": "docs/index.html is required when --require-docs-site is set.",
        })

    gitattributes = root / ".gitattributes"
    gitattributes_is_symlink = gitattributes.is_symlink()
    if gitattributes_is_symlink:
        errors.append({
            "rule": "symlink_target",
            "path": ".gitattributes",
            "message": ".gitattributes must be a regular file inside the repository, not a symlink.",
        })

    # Check release archive hygiene and reject symlinks inside docs/assets
    assets_dir = docs_dir / "assets"
    if not docs_dir.is_symlink():
        if assets_dir.is_symlink():
            errors.append({
                "rule": "symlink_target",
                "path": "docs/assets",
                "message": "docs/assets directory must not be a symlink.",
            })
        elif assets_dir.is_dir():
            has_large_media = False
            for dirpath, dirnames, filenames in os.walk(str(assets_dir), followlinks=False):
                base_p = Path(dirpath)
                kept_dirs: list[str] = []
                for dname in sorted(dirnames):
                    dp = base_p / dname
                    if dp.is_symlink():
                        rel_dp = str(dp.relative_to(root)).replace("\\", "/")
                        errors.append({
                            "rule": "symlink_target",
                            "path": rel_dp,
                            "message": f"{rel_dp} must not be a symlink.",
                        })
                    else:
                        kept_dirs.append(dname)
                dirnames[:] = kept_dirs
                for fname in sorted(filenames):
                    fp = base_p / fname
                    if fp.is_symlink():
                        rel_fp = str(fp.relative_to(root)).replace("\\", "/")
                        errors.append({
                            "rule": "symlink_target",
                            "path": rel_fp,
                            "message": f"{rel_fp} must not be a symlink.",
                        })
                    elif fp.is_file():
                        try:
                            if fp.stat().st_size >= LARGE_MEDIA_BYTES:
                                has_large_media = True
                        except OSError:
                            pass

            if has_large_media and not gitattributes_is_symlink:
                if not gitattributes.is_file():
                    errors.append({
                        "rule": "missing_assets_export_ignore",
                        "path": ".gitattributes",
                        "message": "docs/assets contains media >= 256 KB but .gitattributes is missing 'docs/assets export-ignore'.",
                    })
                else:
                    ga_text = _read_text_safe(gitattributes)
                    if not _gitattributes_ignores_docs_assets(ga_text):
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


def _is_neutral_release_title_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or re.match(r"^[ \t]*(?:[-*_][ \t]*){3,}$", stripped):
        return True
    m_h = NOTES_HEADING_RE.match(stripped)
    if not m_h or len(m_h.group(1)) > 2:
        return False
    title = _strip_inline_code_and_html_comments(m_h.group(2), strip_comments=True).strip()
    return bool(re.fullmatch(r"v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", title))


def _strip_notes_visible_prose(text: str) -> str:
    """Strip inline code, HTML comments/tags, link destinations, and bare URLs while keeping visible link labels."""
    cur = _strip_inline_code_and_html_comments(text, strip_comments=True)
    while True:
        replaced = NOTES_MD_LINK_RE.sub(r" \1 ", cur)
        if replaced == cur:
            break
        cur = replaced
    cur = re.sub(r"<[^>]+>", " ", cur)
    return NOTES_URL_RE.sub(" ", cur)


def _find_zh_page_boundary_violation(lines: list[str]) -> str | None:
    """Detect English release-wrapper shells or pure-ASCII prose headings inside a Chinese page/partition."""
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        no_code = _strip_notes_visible_prose(stripped).strip()
        if NOTES_EN_SHELL_RE.search(no_code):
            return stripped
        m_h = NOTES_HEADING_RE.match(no_code)
        if m_h:
            hdr_body = re.sub(r"\bv?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\b", "", m_h.group(2)).strip()
            if hdr_body and not NOTES_CJK_RE.search(hdr_body) and re.search(r"[a-z]{2,}", hdr_body):
                return stripped
    return None


def _parse_notes_bilingual_partitions(prose_lines: list[str]) -> dict[str, Any]:
    order: list[str] = []
    partitions: dict[str, list[str]] = {}
    duplicates: list[str] = []
    stray_before: list[str] = []
    stray_after: list[str] = []
    levels: set[int] = set()
    part_level = 0
    current_key: str | None = None
    found_any = False

    for line in prose_lines:
        stripped = line.strip()
        m_part = NOTES_BILINGUAL_HDR_RE.match(stripped)
        if m_part:
            found_any = True
            lvl = len(m_part.group(1))
            levels.add(lvl)
            if part_level == 0:
                part_level = lvl
            key = "zh" if m_part.group(2) == "中文" else "en"
            if key in partitions:
                duplicates.append(m_part.group(2))
                current_key = None
            else:
                order.append(key)
                partitions[key] = []
                current_key = key
            continue
        if not found_any:
            if not _is_neutral_release_title_line(line):
                stray_before.append(stripped)
            continue
        m_hdr = NOTES_HEADING_RE.match(stripped)
        if m_hdr and len(m_hdr.group(1)) <= part_level:
            stray_after.append(stripped)
            current_key = None
            continue
        if current_key is not None:
            partitions[current_key].append(line)

    return {
        "isBilingual": found_any,
        "order": order,
        "partitions": partitions,
        "duplicates": duplicates,
        "strayBefore": stray_before,
        "strayAfter": stray_after,
        "levels": levels,
    }


def _verify_bilingual_notes_structure(
    rel: str,
    parsed: dict[str, Any],
    errors: list[dict[str, str]],
) -> None:
    if len(parsed["levels"]) > 1:
        errors.append({
            "rule": "inconsistent_bilingual_heading_level",
            "path": rel,
            "message": "Bilingual partitions '中文' and 'English' must use the same heading level (e.g. '### 中文' and '### English').",
        })
    if parsed["duplicates"]:
        errors.append({
            "rule": "duplicate_bilingual_partition",
            "path": rel,
            "message": f"Duplicate bilingual partition(s): {', '.join(parsed['duplicates'])}.",
        })
    if parsed["strayBefore"] or parsed["strayAfter"]:
        sample = (parsed["strayBefore"] or parsed["strayAfter"])[0]
        errors.append({
            "rule": "unpartitioned_release_notes_content",
            "path": rel,
            "message": f"Unpartitioned heading or prose outside '### 中文' / '### English' partitions: '{sample}'.",
        })
    missing = [lbl for key, lbl in (("zh", "### 中文"), ("en", "### English")) if key not in parsed["partitions"]]
    if missing:
        errors.append({
            "rule": "missing_bilingual_partition",
            "path": rel,
            "message": f"Bilingual release notes missing required partition(s): {', '.join(missing)}.",
        })

    counts: dict[str, int] = {}
    warnings: dict[str, bool] = {}
    for key, lbl in (("zh", "### 中文"), ("en", "### English")):
        if key not in parsed["partitions"]:
            continue
        part_lines = parsed["partitions"][key]
        part_text = "\n".join(part_lines).strip()
        bullet_count = sum(1 for ln in part_lines if NOTES_BULLET_RE.match(ln))
        counts[key] = bullet_count
        warnings[key] = any(NOTES_WARN_ALERT_RE.match(ln) for ln in part_lines)
        if not part_text or bullet_count == 0:
            errors.append({
                "rule": "empty_bilingual_partition",
                "path": rel,
                "message": f"Bilingual partition '{lbl}' must be non-empty and include at least one bullet item.",
            })
            continue
        if key == "zh":
            bad_zh = _find_zh_page_boundary_violation(part_lines)
            if bad_zh:
                errors.append({
                    "rule": "mixed_language_release_notes",
                    "path": rel,
                    "message": f"Partition '{lbl}' contains English wrapper or unlocalized heading: '{bad_zh}'.",
                })
        else:
            if NOTES_CJK_RE.search(_strip_notes_visible_prose(part_text)):
                errors.append({
                    "rule": "mixed_language_release_notes",
                    "path": rel,
                    "message": f"Partition '{lbl}' contains Chinese characters outside code blocks.",
                })

    if counts.get("zh", 0) > 0 and counts.get("en", 0) > 0 and counts["zh"] != counts["en"]:
        errors.append({
            "rule": "bilingual_item_count_mismatch",
            "path": rel,
            "message": f"Bilingual item count mismatch: '### 中文' has {counts['zh']} bullet(s) vs '### English' with {counts['en']} bullet(s).",
        })
    if "zh" in warnings and "en" in warnings and warnings["zh"] != warnings["en"]:
        errors.append({
            "rule": "bilingual_warning_mismatch",
            "path": rel,
            "message": "Pre-release [!WARNING] callout must appear symmetrically in both '### 中文' and '### English' partitions.",
        })


def _verify_release_notes_links(rel: str, prose_clean: str, errors: list[dict[str, str]]) -> None:
    targets = _extract_markdown_link_targets(prose_clean)
    targets.extend(_extract_html_open_tag_attrs(HTML_ATTR_PATH_RE, prose_clean))
    targets.extend(_extract_html_open_tag_attrs(HTML_HREF_RE, prose_clean))
    for raw_target in targets:
        if not _is_external_or_anchor(raw_target):
            errors.append({
                "rule": "relative_link_in_release_notes",
                "path": rel,
                "message": f"Relative link '{raw_target}' breaks on standalone release pages; use an absolute https:// URL.",
            })


def _verify_notes_integrity_guards(
    rel: str,
    text: str,
    actual_sha256: str,
    *,
    expect_sha256: str | None,
    match_file: Path | None,
    errors: list[dict[str, str]],
) -> None:
    if expect_sha256 is not None:
        norm_expected = expect_sha256.strip().lower()
        if not NOTES_SHA256_HEX_RE.match(norm_expected):
            errors.append({
                "rule": "invalid_expected_sha256",
                "path": rel,
                "message": "--expect-sha256 must be a 64-character lowercase/uppercase hex SHA-256 digest.",
            })
        elif actual_sha256 != norm_expected:
            errors.append({
                "rule": "release_notes_sha256_mismatch",
                "path": rel,
                "message": f"Release notes SHA-256 mismatch: expected {norm_expected}, got {actual_sha256}.",
            })
    if match_file is not None:
        ref_rel = str(match_file).replace("\\", "/")
        if match_file.is_symlink() or not match_file.is_file():
            errors.append({
                "rule": "missing_match_file",
                "path": ref_rel,
                "message": f"Reference notes file for --match-file is missing or a symlink: {ref_rel}.",
            })
            return
        try:
            ref_text = match_file.read_bytes().decode("utf-8")
            if ref_text.startswith("\ufeff"):
                ref_text = ref_text[1:]
        except (OSError, UnicodeDecodeError) as exc:
            errors.append({
                "rule": "unreadable_match_file",
                "path": ref_rel,
                "message": f"Failed to read UTF-8 reference file {ref_rel}: {exc}.",
            })
            return
        norm_actual = text.replace("\r\n", "\n").strip()
        norm_ref = ref_text.replace("\r\n", "\n").strip()
        if norm_actual != norm_ref:
            errors.append({
                "rule": "release_notes_content_mismatch",
                "path": rel,
                "message": f"Release notes content in {rel} does not match reference file {ref_rel}.",
            })


def verify_release_notes_file(
    notes_path: Path,
    *,
    expect_sha256: str | None = None,
    match_file: Path | None = None,
) -> dict[str, Any]:
    rel = str(notes_path).replace("\\", "/")
    errors: list[dict[str, str]] = []
    if notes_path.is_symlink():
        errors.append({
            "rule": "symlink_target",
            "path": rel,
            "message": "Release notes target must be a regular file, not a symlink.",
        })
        return {"ok": False, "mode": "release-notes", "locale": "invalid", "sha256": "", "checkedFiles": [], "errors": errors}
    if not notes_path.is_file():
        errors.append({
            "rule": "missing_release_notes",
            "path": rel,
            "message": f"Release notes file not found: {rel}.",
        })
        return {"ok": False, "mode": "release-notes", "locale": "invalid", "sha256": "", "checkedFiles": [], "errors": errors}

    try:
        raw_bytes = notes_path.read_bytes()
        actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        text = raw_bytes.decode("utf-8")
        if text.startswith("\ufeff"):
            text = text[1:]
    except (OSError, UnicodeDecodeError) as exc:
        errors.append({
            "rule": "unreadable_release_notes",
            "path": rel,
            "message": f"Failed to read UTF-8 release notes: {exc}.",
        })
        return {"ok": False, "mode": "release-notes", "locale": "invalid", "sha256": "", "checkedFiles": [rel], "errors": errors}

    if not text.strip():
        errors.append({
            "rule": "empty_release_notes",
            "path": rel,
            "message": f"Release notes file {rel} is empty.",
        })
        return {"ok": False, "mode": "release-notes", "locale": "invalid", "sha256": actual_sha256, "checkedFiles": [rel], "errors": errors}

    _verify_notes_integrity_guards(
        rel, text, actual_sha256, expect_sha256=expect_sha256, match_file=match_file, errors=errors
    )
    _check_privacy_text(rel, text, errors)
    prose_no_fences, fenced_blocks = _parse_markdown_fences(text)
    _verify_mermaid_blocks(rel, fenced_blocks, errors)

    prose_with_comments = _strip_inline_code_and_html_comments(prose_no_fences, strip_comments=False)
    prose_clean = _strip_inline_code_and_html_comments(prose_no_fences, strip_comments=True)
    if PLACEHOLDER_RE.search(prose_with_comments) or NOTES_PLACEHOLDER_RE.search(prose_with_comments):
        errors.append({
            "rule": "unfinished_placeholder",
            "path": rel,
            "message": f"{rel} contains unfinished TODO/FIXME/TBD/Lorem ipsum placeholder text.",
        })

    open_details = len(re.findall(r"<details\b", prose_clean, re.IGNORECASE))
    close_details = len(re.findall(r"</details\s*>", prose_clean, re.IGNORECASE))
    if open_details != close_details:
        errors.append({
            "rule": "unbalanced_details_tag",
            "path": rel,
            "message": f"{rel} has {open_details} <details> tag(s) vs {close_details} </details> tag(s).",
        })

    _verify_release_notes_links(rel, prose_clean, errors)

    prose_lines = prose_no_fences.replace("\r\n", "\n").splitlines()
    if not any(NOTES_BULLET_RE.match(ln) for ln in prose_lines):
        errors.append({
            "rule": "missing_release_notes_bullets",
            "path": rel,
            "message": f"{rel} must contain at least one bullet point describing changes.",
        })

    parsed = _parse_notes_bilingual_partitions(prose_lines)
    if parsed["isBilingual"]:
        locale = "bilingual"
        _verify_bilingual_notes_structure(rel, parsed, errors)
    else:
        has_cjk = bool(NOTES_CJK_RE.search(_strip_notes_visible_prose(prose_no_fences)))
        locale = "zh" if has_cjk else "en"
        if has_cjk:
            bad_zh = _find_zh_page_boundary_violation(prose_lines)
            if bad_zh:
                errors.append({
                    "rule": "mixed_language_release_notes",
                    "path": rel,
                    "message": (
                        "Release notes mix English shell or unlocalized heading with Chinese content without "
                        f"'### 中文' / '### English' partitions (found: '{bad_zh}')."
                    ),
                })

    return {
        "ok": len(errors) == 0,
        "mode": "release-notes",
        "locale": locale,
        "sha256": actual_sha256,
        "checkedFiles": [rel],
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify bilingual README integrity, interactive docs/index.html safeguards, CJK typography rules, showcase hygiene, or standalone final release notes."
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory (default: .)")
    parser.add_argument(
        "--require-docs-site",
        action="store_true",
        help="Require docs/index.html to exist (Tier 2 Flagship repositories)",
    )
    parser.add_argument(
        "--release-notes",
        type=Path,
        default=None,
        help="Verify only the specified final release notes Markdown file (standalone notes-only gate)",
    )
    parser.add_argument(
        "--expect-sha256",
        default=None,
        help="With --release-notes, require the file's SHA-256 digest to match this 64-hex hash (anti-tamper guard)",
    )
    parser.add_argument(
        "--match-file",
        type=Path,
        default=None,
        help="With --release-notes, require normalized content equality against this reference notes file (e.g. post-publish body read-back)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    if args.release_notes is not None:
        if args.require_docs_site:
            err = {
                "ok": False,
                "mode": "release-notes",
                "locale": "invalid",
                "sha256": "",
                "checkedFiles": [],
                "errors": [{
                    "rule": "invalid_cli_combination",
                    "path": str(args.release_notes).replace("\\", "/"),
                    "message": "--release-notes cannot be combined with --require-docs-site.",
                }],
            }
            if args.json:
                print(json.dumps(err, ensure_ascii=False, indent=2))
            else:
                print("--release-notes cannot be combined with --require-docs-site.", file=sys.stderr)
            return 1
        result = verify_release_notes_file(
            args.release_notes,
            expect_sha256=args.expect_sha256,
            match_file=args.match_file,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif result["ok"]:
            joined = ", ".join(result["checkedFiles"]) or "none"
            print(f"Release notes showcase checks passed ({joined}, locale={result['locale']}, sha256={result['sha256'][:12]}).")
        else:
            print("Release notes showcase verification failed:", file=sys.stderr)
            for item in result["errors"]:
                print(f"  - [{item['rule']}] {item['path']}: {item['message']}", file=sys.stderr)
        return 0 if result["ok"] else 1

    if args.expect_sha256 is not None or args.match_file is not None:
        err_msg = "--expect-sha256 and --match-file require --release-notes."
        if args.json:
            print(json.dumps({"ok": False, "errors": [{"rule": "invalid_cli_combination", "path": "", "message": err_msg}]}, ensure_ascii=False, indent=2))
        else:
            print(err_msg, file=sys.stderr)
        return 1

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
