#!/usr/bin/env python3
"""CI workflow/action supply-chain auditor & anti-deadlock branch protection engine (stdlib only, Python 3.8+)."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator
from urllib import error as urlerror, parse as urlparse, request as urlrequest

GITHUB_ACTIONS_APP_ID = 15368
REPOSITORY_ADMIN_ROLE_ID = 5
SAFETY_RULESET_NAME = "Main safety lock (no force-push or deletion)"
CI_RULESET_NAME = "Main PR & CI status checks"

SHA_PIN_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
EXPR_RE = re.compile(r"\$\{\{.*?\}\}")
BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?[0-9]*$")
YAML_KEY_VAL_RE = re.compile(r'^([A-Za-z0-9_./-]+|"[A-Za-z0-9_./ -]+"|\'[A-Za-z0-9_./ -]+\')\s*:(?:\s+(.*?))?\s*$')
ANCHOR_PREFIX_RE = re.compile(r"^(?:&[A-Za-z0-9_.-]+)(?:\s+(.*))?$")
SAFE_PR_TARGET_WRITE_SCOPES = {"pull-requests", "issues"}
UNTRUSTED_PR_HEAD_REF_RE = re.compile(r"pull_request\.head\b|github\.head_ref\b", re.IGNORECASE)
NON_PR_SYSTEM_CHECK_NAMES = {"Dependabot", "report-build-status", "pages build and deployment", "pages-build-deployment"}


def _redact_text(text: str, secret: str = "") -> str:
    cleaned = (text or "").replace(secret, "[REDACTED]") if (secret and len(secret) >= 8) else (text or "")
    cleaned = re.sub(r"(?i)\b(Bearer\s+|token\s+)[A-Za-z0-9._-]+", r"\1[REDACTED]", cleaned)
    cleaned = re.sub(r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{10,})\b", "[REDACTED]", cleaned)
    return re.sub(r"((?:(?:git\+)?(?:https?|ssh)|git)://)[^/@\s]+@", r"\1[REDACTED]@", cleaned)


def _run_git(repo_root: Path, *args: str) -> tuple[int, str]:
    try:
        res = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        return res.returncode, (res.stdout or "").strip()
    except OSError:
        return 1, ""


def validate_github_repo_slug(repo_slug: str) -> bool:
    slug = (repo_slug or "").strip()
    return bool(SLUG_RE.match(slug)) and all(part not in (".", "..") for part in slug.split("/", 1))


def parse_git_remote_url(remote_url: str) -> dict[str, str]:
    url = (remote_url or "").strip()
    if not url:
        return {"host": "", "provider": "none", "repoSlug": "", "remoteUrl": ""}
    host, slug = "", ""
    for match in (
        re.match(r"^(?:git\+)?https?://(?:[^@/\s]+@)?([A-Za-z0-9.-]+(?::\d+)?)/(.+?)(?:\.git)?/?$", url),
        re.match(r"^(?:(?:git\+)?ssh|git)://(?:[^@/\s]+@)?([A-Za-z0-9.-]+)(?::\d+)?/(.+?)(?:\.git)?/?$", url),
        re.match(r"^(?:[^@:/\s]+@)?([A-Za-z0-9.-]+):(.+?)(?:\.git)?/?$", url) if "://" not in url else None,
    ):
        if match is not None:
            host, slug = match.group(1).lower(), match.group(2).strip("/")
            break
    h = host.split(":", 1)[0]
    prov = "none" if not h else ("github" if h.endswith(".ghe.com") else ("gitea" if h == "codeberg.org" else "other"))
    for name, keys in (("github", ("github",)), ("gitlab", ("gitlab",)), ("gitea", ("gitea", "forgejo")), ("bitbucket", ("bitbucket",))):
        if any(h == f"{k}.com" or h == f"{k}.org" or h.startswith(f"{k}.") or f".{k}." in h for k in keys):
            prov = name
            break
    return {"host": h, "provider": prov, "repoSlug": slug, "remoteUrl": _redact_text(url)}


def resolve_github_api_base(host: str, explicit_api_base: str = "") -> str:
    clean_host = (host or "github.com").strip().lower()
    if explicit_api_base.strip():
        base = explicit_api_base.strip().rstrip("/")
        parsed = urlparse.urlparse(base)
        api_host = (parsed.hostname or "").lower()
        if parsed.scheme == "http" and api_host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"Refusing cleartext HTTP GitHub API base '{_redact_text(base)}' for non-loopback host.")
        if parsed.scheme not in ("https", "http") or not api_host:
            raise ValueError(f"Invalid GitHub API base URL: '{_redact_text(base)}'")
        return base
    if not clean_host or clean_host == "github.com":
        return "https://api.github.com"
    return f"https://api.{clean_host}" if clean_host.endswith(".ghe.com") else f"https://{clean_host}/api/v3"


def _api_base_matches_git_host(host: str, api_base: str) -> bool:
    clean_host, api_host = (host or "github.com").strip().lower(), (urlparse.urlparse(api_base).hostname or "").lower()
    if not api_host:
        return False
    if api_host in ("127.0.0.1", "localhost", "::1"):
        return True
    return (api_host == "api.github.com") if clean_host == "github.com" else (api_host in (f"api.{clean_host}", clean_host) if clean_host.endswith(".ghe.com") else (api_host == clean_host))


def detect_default_branch(repo_root: Path, remote_name: str = "origin") -> str:
    rc, sym = _run_git(repo_root, "symbolic-ref", "--quiet", f"refs/remotes/{remote_name}/HEAD")
    prefix = f"refs/remotes/{remote_name}/"
    if rc == 0 and sym.startswith(prefix) and sym[len(prefix) :].strip():
        return sym[len(prefix) :].strip()
    rc_h, cur = _run_git(repo_root, "symbolic-ref", "--quiet", "--short", "HEAD")
    return cur if (rc_h == 0 and cur in ("main", "master", "trunk")) else "main"


def _is_safe_repo_file(path: Path, repo_root: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        root = repo_root.resolve()
        cur = path.parent
        while cur != root and cur.parent != cur:
            if cur.is_symlink():
                return False
            cur = cur.parent
        return path.resolve() == root or root in path.resolve().parents
    except OSError:
        return False


class _YMap(dict):
    def __init__(self, line: int = 1) -> None:
        super().__init__()
        self.line, self.key_lines = line, {}
    def line_of(self, key: str, default: int = 0) -> int:
        return self.key_lines.get(key, default or self.line)

class _YSeq(list):
    def __init__(self, line: int = 1) -> None:
        super().__init__()
        self.line = line


def _iter_unquoted_yaml_chars(text: str, *, require_quote_boundary: bool = False) -> Iterator[tuple[int, str, int]]:
    in_quote, escaped, depth, idx, n = None, False, 0, 0, len(text)
    while idx < n:
        ch = text[idx]
        if in_quote:
            if in_quote == '"' and ch == "\\" and not escaped:
                escaped = True
            else:
                if ch == "'" and in_quote == "'" and idx + 1 < n and text[idx + 1] == "'":
                    idx += 2
                    continue
                if ch == in_quote and not escaped:
                    in_quote = None
                escaped = False
        elif ch in ('"', "'") and (not require_quote_boundary or idx == 0 or text[idx - 1] in (" ", "\t", ":", "-", "[", "{", ",", "?")):
            in_quote = ch
        else:
            yield idx, ch, depth
            depth += 1 if ch in ("[", "{") else (-1 if ch in ("]", "}") else 0)
        idx += 1


def _unquote_yaml_scalar(raw: str) -> str:
    s = raw.strip()
    m_anc = ANCHOR_PREFIX_RE.match(s)
    s = (m_anc.group(1) or "").strip() if m_anc else s
    return (s[1:-1].replace("''", "'") if s[0] == "'" else s[1:-1]) if (len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'")) else s


def _parse_yaml_inline(raw: str, lineno: int) -> Any:
    def _items(inner: str) -> list[str]:
        b = [-1, *[idx for idx, ch, d in _iter_unquoted_yaml_chars(inner) if ch == "," and d == 0], len(inner)]
        return [inner[b[i] + 1 : b[i + 1]].strip() for i in range(len(b) - 1) if inner[b[i] + 1 : b[i + 1]].strip()]

    s = raw.strip()
    m_anc = ANCHOR_PREFIX_RE.match(s)
    s = (m_anc.group(1) or "").strip() if m_anc else s
    if s.startswith("[") and s.endswith("]"):
        seq = _YSeq(lineno)
        seq.extend(_parse_yaml_inline(p, lineno) for p in _items(s[1:-1]))
        return seq
    if s.startswith("{") and s.endswith("}"):
        mapping = _YMap(lineno)
        for entry in _items(s[1:-1]):
            colon = next((i for i, ch, d in _iter_unquoted_yaml_chars(entry) if ch == ":" and d == 0 and (i + 1 == len(entry) or entry[i + 1] in (" ", "\t"))), -1)
            key = _unquote_yaml_scalar(entry[:colon] if colon > 0 else entry)
            mapping[key] = _parse_yaml_inline(entry[colon + 1 :], lineno) if colon > 0 else ""
            mapping.key_lines[key] = lineno
        return mapping
    return _unquote_yaml_scalar(s)


def _parse_key_val_line(stripped: str) -> tuple[str, str] | None:
    match = YAML_KEY_VAL_RE.match(stripped)
    if not match:
        return None
    val = (match.group(2) or "").strip()
    m_anc = ANCHOR_PREFIX_RE.match(val)
    return _unquote_yaml_scalar(match.group(1)), ((m_anc.group(1) or "").strip() if m_anc else val)


def _tokenize_yaml_lines(raw_text: str) -> list[tuple[int, int, str]]:
    def _strip_comment(line: str) -> tuple[str, int]:
        d = 0
        for idx, ch, _ in _iter_unquoted_yaml_chars(line, require_quote_boundary=True):
            if ch == "#" and (idx == 0 or line[idx - 1] in (" ", "\t")):
                return line[:idx], d
            d += 1 if ch in ("[", "{") else (-1 if ch in ("]", "}") else 0)
        return line, d

    tokens, block_indent, flow_buf = [], None, []
    flow_indent, flow_line, flow_depth = 0, 1, 0
    for lineno, raw_line in enumerate(raw_text.replace("\r\n", "\n").split("\n"), start=1):
        expanded = raw_line.expandtabs(2)
        if not expanded.strip():
            continue
        if block_indent is not None:
            if len(expanded) - len(expanded.lstrip(" ")) > block_indent:
                continue
            block_indent = None
        cleaned, delta = _strip_comment(expanded)
        stripped = cleaned.strip()
        if not stripped or (not flow_buf and stripped in ("---", "...")):
            continue
        if flow_buf:
            flow_buf.append(stripped)
            flow_depth = max(0, flow_depth + delta)
            if flow_depth == 0:
                tokens.append((flow_indent, flow_line, " ".join(flow_buf)))
                flow_buf = []
            continue
        cur_indent = len(cleaned) - len(cleaned.lstrip(" "))
        rest_raw, last_dash = cleaned[cur_indent:].rstrip(), None
        while rest_raw == "-" or rest_raw.startswith("- "):
            tokens.append((cur_indent, lineno, "-"))
            last_dash = cur_indent
            if rest_raw == "-":
                rest_raw = ""
                break
            after = rest_raw[1:]
            cur_indent += 1 + (len(after) - len(after.lstrip(" ")))
            rest_raw = after.lstrip(" ")
        if not rest_raw:
            continue
        if delta > 0:
            flow_buf, flow_indent, flow_line, flow_depth = [rest_raw], cur_indent, lineno, delta
        else:
            tokens.append((cur_indent, lineno, rest_raw))
            kv = _parse_key_val_line(rest_raw)
            if BLOCK_SCALAR_RE.match(rest_raw):
                block_indent = last_dash if last_dash is not None else cur_indent
            elif kv is not None and BLOCK_SCALAR_RE.match(kv[1]):
                block_indent = cur_indent
    if flow_buf:
        tokens.append((flow_indent, flow_line, " ".join(flow_buf)))
    return tokens


def _read_cont_scalar(first: str, tokens: list[tuple[int, int, str]], cur: int, min_indent: int) -> tuple[str, int]:
    parts = [first]
    while cur < len(tokens) and tokens[cur][0] >= min_indent and tokens[cur][2] != "-" and _parse_key_val_line(tokens[cur][2]) is None:
        parts.append(tokens[cur][2])
        cur += 1
    return _unquote_yaml_scalar(" ".join(parts)), cur


def _parse_yaml_block(tokens: list[tuple[int, int, str]], idx: int, min_indent: int) -> tuple[Any, int]:
    if idx >= len(tokens) or tokens[idx][0] < min_indent:
        return "", idx
    indent, lineno, text = tokens[idx]
    if text == "-":
        seq, cur = _YSeq(lineno), idx
        while cur < len(tokens) and tokens[cur][0] == indent and tokens[cur][2] == "-":
            cur += 1
            child, cur = _parse_yaml_block(tokens, cur, tokens[cur][0]) if (cur < len(tokens) and tokens[cur][0] > indent) else ("", cur)
            seq.append(child)
        return seq, cur
    if _parse_key_val_line(text) is not None:
        return _parse_yaml_map(tokens, idx, indent)
    if BLOCK_SCALAR_RE.match(text):
        return "|", idx + 1
    if text.startswith(("[", "{")):
        return _parse_yaml_inline(text, lineno), idx + 1
    val, nxt = _read_cont_scalar(text, tokens, idx + 1, indent)
    return (_parse_yaml_inline(text, lineno) if nxt == idx + 1 else val), nxt


def _parse_yaml_map(tokens: list[tuple[int, int, str]], idx: int, map_indent: int) -> tuple[_YMap, int]:
    mapping, cur = _YMap(tokens[idx][1]), idx
    while cur < len(tokens):
        indent, lineno, stripped = tokens[cur]
        if indent < map_indent or (indent == map_indent and stripped == "-"):
            break
        kv = _parse_key_val_line(stripped) if indent == map_indent else None
        cur += 1
        if kv is None:
            continue
        key, val = kv
        mapping.key_lines[key] = lineno
        if BLOCK_SCALAR_RE.match(val):
            mapping[key] = "|"
        elif val:
            if not val.startswith(("[", "{")) and cur < len(tokens) and tokens[cur][0] > map_indent:
                joined, nxt = _read_cont_scalar(val, tokens, cur, map_indent + 1)
                mapping[key], cur = (joined if nxt > cur else _parse_yaml_inline(val, lineno)), nxt
            else:
                mapping[key] = _parse_yaml_inline(val, lineno)
        elif cur < len(tokens) and (tokens[cur][0] > map_indent or (tokens[cur][0] == map_indent and tokens[cur][2] == "-")):
            mapping[key], cur = _parse_yaml_block(tokens, cur, tokens[cur][0])
        else:
            mapping[key] = ""
    return mapping, cur


def load_yaml_structure(raw_text: str) -> _YMap:
    tokens = _tokenize_yaml_lines(raw_text)
    parsed = _parse_yaml_block(tokens, 0, tokens[0][0])[0] if tokens else None
    return parsed if isinstance(parsed, _YMap) else _YMap(1)


def _finding(rule: str, path: str, line: int, message: str) -> dict[str, Any]:
    return {"rule": rule, "path": path, "line": line, "message": message}


def _extract_triggers(on_node: Any, default_branch: str) -> dict[str, Any]:
    def _slist(node: Any) -> list[str]:
        return [str(x).strip() for x in node if str(x).strip()] if isinstance(node, list) else ([node.strip()] if (isinstance(node, str) and node.strip()) else [])
    def _mb(patterns: list[str]) -> bool:
        hit = False
        for pat in patterns:
            raw = pat[1:] if pat.startswith("!") else pat
            if raw in ("*", "**") or re.match("^" + re.escape(raw).replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]") + "$", default_branch):
                hit = not pat.startswith("!")
        return hit

    triggers, pr_branches, pr_ignore, pr_types = set(), [], [], []
    pr_has_path, has_tag_push, has_branch_push = False, False, False
    if isinstance(on_node, (str, list)):
        triggers.update(_slist(on_node))
    elif isinstance(on_node, dict):
        for ev, cfg in on_node.items():
            triggers.add(str(ev))
            if isinstance(cfg, dict) and ev in ("pull_request", "pull_request_target"):
                pr_has_path = pr_has_path or ("paths" in cfg or "paths-ignore" in cfg)
                pr_branches, pr_ignore, pr_types = pr_branches + _slist(cfg.get("branches")), pr_ignore + _slist(cfg.get("branches-ignore")), pr_types + _slist(cfg.get("types"))
            elif isinstance(cfg, dict) and ev == "push":
                has_tag_push, has_branch_push = has_tag_push or ("tags" in cfg or "tags-ignore" in cfg), has_branch_push or ("branches" in cfg or "branches-ignore" in cfg)
    pr_trig = "pull_request" in triggers
    pr_def = (_mb(pr_branches) if pr_branches else (not _mb(pr_ignore) if pr_ignore else True)) if pr_trig else True
    pr_sync = (bool(set(pr_types) & {"opened", "synchronize"}) if (pr_trig and pr_types) else True)
    tags_only = bool(has_tag_push and not has_branch_push and "push" in triggers and not (triggers - {"push", "workflow_dispatch"}))
    return {"triggers": sorted(triggers), "prTriggered": pr_trig, "prTargetsDefaultBranch": pr_def, "prRunsOnOpenSync": pr_sync, "prHasPathFilter": pr_has_path, "pushTagsOnly": tags_only, "hasTagPush": has_tag_push, "eligibleForRequiredChecks": (pr_trig and pr_def and pr_sync and not pr_has_path)}


def _split_bool_expr(expr: str, op: str) -> tuple[list[str], bool]:
    parts, depth, last, wrapped = [], 0, 0, (expr.startswith("(") and expr.endswith(")"))
    for idx, ch, _ in _iter_unquoted_yaml_chars(expr):
        depth += 1 if ch == "(" else (-1 if ch == ")" else 0)
        if depth == 0 and idx < len(expr) - 1:
            wrapped = False
        if depth == 0 and expr[idx : idx + 2] == op:
            parts.append(expr[last:idx].strip())
            last = idx + 2
    parts.append(expr[last:].strip())
    return [p for p in parts if p], (wrapped and depth == 0)


def _is_non_pr_job_if(job_if: str, pr_events: set[str], _depth: int = 0) -> bool:
    s = job_if.strip()
    if not s or not pr_events or _depth > 5:
        return False
    s = s[3:-2].strip() if (s.startswith("${{") and s.endswith("}}")) else s
    if not s or s.startswith("!"):
        return False
    or_parts, wrapped = _split_bool_expr(s, "||")
    if len(or_parts) > 1:
        return all(_is_non_pr_job_if(p, pr_events, _depth + 1) for p in or_parts)
    and_parts, _ = _split_bool_expr(s, "&&")
    if len(and_parts) > 1:
        return any(_is_non_pr_job_if(p, pr_events, _depth + 1) for p in and_parts)
    if wrapped:
        return _is_non_pr_job_if(s[1:-1], pr_events, _depth + 1)
    m_cmp = re.match(r"^(.+?)\s*(==|!=)\s*(.+)$", s)
    if m_cmp:
        lhs, op, rhs = m_cmp.group(1).strip(), m_cmp.group(2), m_cmp.group(3).strip()
        var, raw_lit = (rhs.lower(), lhs) if (len(lhs) >= 2 and lhs[0] == lhs[-1] and lhs[0] in ("'", '"')) else (lhs.lower(), rhs)
        if len(raw_lit) >= 2 and raw_lit[0] == raw_lit[-1] and raw_lit[0] in ("'", '"'):
            lit = raw_lit[1:-1].lower()
            if var == "github.event_name":
                return (lit not in pr_events) if op == "==" else (pr_events == {lit})
            if op == "==" and ((var == "github.ref_type" and lit == "tag") or (var == "github.ref" and pr_events == {"pull_request"} and lit.startswith("refs/heads/"))):
                return True
    m_sw = re.match(r"^startsWith\s*\(\s*github\.ref\s*,\s*['\"]([^'\"]+)['\"]", s, re.IGNORECASE)
    return bool(m_sw and (m_sw.group(1).startswith("refs/tags/") or (pr_events == {"pull_request"} and m_sw.group(1).startswith("refs/heads/"))))


def _inspect_permissions_node(perm_node: Any) -> tuple[bool, set[str], bool]:
    if isinstance(perm_node, str):
        low = perm_node.strip().lower()
        return (False, ({"*"} if "write" in low else set()), True) if low in ("write-all", "read-all") else (False, set(), bool(low))
    if isinstance(perm_node, dict):
        vals = {str(k).strip().lower(): str(v).strip().lower() for k, v in perm_node.items()}
        if any(v not in ("read", "write", "none") for v in vals.values()):
            return False, {k for k, v in vals.items() if v != "none"}, True
        writes = {k for k, v in vals.items() if v == "write"}
        return (not writes), writes, False
    return False, set(), True


def _collect_steps_records(steps_node: Any, job_id: str, uses_entries: list[dict[str, Any]], checkout_records: list[dict[str, Any]]) -> None:
    for step in (steps_node if isinstance(steps_node, list) else []):
        if not isinstance(step, dict) or not str(step.get("uses") or "").strip():
            continue
        ref = str(step["uses"]).strip()
        line = step.line_of("uses", step.line) if isinstance(step, _YMap) else 1
        uses_entries.append({"line": line, "ref": ref, "jobId": job_id})
        if ref.lower().startswith("actions/checkout@") or ref.lower() == "actions/checkout":
            w_node = step.get("with")
            persist = str(w_node.get("persist-credentials", "")).strip().lower() == "false" if isinstance(w_node, dict) else False
            co_ref = str(w_node.get("ref", "")).strip() if isinstance(w_node, dict) else ""
            checkout_records.append({"jobId": job_id, "line": line, "persistCredentialsFalse": persist, "checkoutRef": co_ref})


def _parse_single_job(jid: str, jnode: dict[str, Any], jline: int, pr_events: set[str], *, uses_entries: list[dict[str, Any]], checkout_records: list[dict[str, Any]], job_perm_issues: list[tuple[int, str, str]]) -> dict[str, Any]:
    if "permissions" in jnode:
        p_line = jnode.line_of("permissions", jline) if isinstance(jnode, _YMap) else jline
        _, j_writes, j_broad = _inspect_permissions_node(jnode.get("permissions"))
        if j_broad:
            job_perm_issues.append((p_line, "broad_job_permissions", f"Job '{jid}' must declare valid narrow permissions instead of broad/invalid grants."))
        elif "pull_request_target" in pr_events and (j_writes - SAFE_PR_TARGET_WRITE_SCOPES):
            bad = ", ".join(sorted(j_writes - SAFE_PR_TARGET_WRITE_SCOPES))
            job_perm_issues.append((p_line, "unsafe_pr_target_write_permissions", f"Job '{jid}' grants privileged write scope(s) ({bad}) inside 'pull_request_target'."))
    explicit_name = "name" in jnode and bool(str(jnode.get("name") or "").strip())
    jname = str(jnode.get("name") or "").strip() if explicit_name else jid
    t_raw, reusable = str(jnode.get("timeout-minutes") or "").strip(), str(jnode.get("uses") or "").strip()
    raw_if = jnode.get("if")
    job_if = raw_if.strip() if isinstance(raw_if, str) else ""
    if reusable:
        uses_entries.append({"line": jnode.line_of("uses", jline) if isinstance(jnode, _YMap) else jline, "ref": reusable, "jobId": jid})
    _collect_steps_records(jnode.get("steps"), jid, uses_entries, checkout_records)
    return {
        "id": jid, "name": jname, "line": jline, "explicitName": explicit_name,
        "hasTimeout": bool(re.match(r"^[1-9]\d*$", t_raw) or EXPR_RE.search(t_raw)),
        "hasMatrix": isinstance(jnode.get("strategy"), dict) and "matrix" in jnode["strategy"],
        "hasDynamicName": bool(EXPR_RE.search(jname)), "isReusableCall": bool(reusable),
        "ifCondition": job_if, "nonPrIfExcluded": _is_non_pr_job_if(job_if, pr_events),
    }


def parse_workflow_file(wf_path: Path, repo_root: Path, default_branch: str = "main") -> dict[str, Any]:
    def _cancel_ln(node: Any, fb: int) -> int:
        return (node.line_of("cancel-in-progress", fb) if isinstance(node, _YMap) else fb) if (isinstance(node, dict) and str(node.get("cancel-in-progress", "")).strip().lower() == "true") else 0

    doc = load_yaml_structure(wf_path.read_text(encoding="utf-8-sig"))
    trig = _extract_triggers(doc.get("on"), default_branch)
    pr_events = set(trig["triggers"]) & {"pull_request", "pull_request_target"}
    has_top_perm = "permissions" in doc
    top_ok, top_writes, top_broad = _inspect_permissions_node(doc.get("permissions")) if has_top_perm else (False, set(), False)
    cancel_line = _cancel_ln(doc.get("concurrency"), doc.line_of("concurrency", 1))
    jobs, uses_entries, checkout_records, job_perm_issues = [], [], [], []
    jobs_map = doc.get("jobs")
    for raw_jid, jnode in (jobs_map.items() if isinstance(jobs_map, dict) else ()):
        if not isinstance(jnode, dict):
            continue
        jid, jline = str(raw_jid), (jobs_map.line_of(str(raw_jid), 1) if isinstance(jobs_map, _YMap) else 1)
        if cancel_line == 0 and "concurrency" in jnode:
            cancel_line = _cancel_ln(jnode.get("concurrency"), jnode.line_of("concurrency", jline) if isinstance(jnode, _YMap) else jline)
        jobs.append(_parse_single_job(jid, jnode, jline, pr_events, uses_entries=uses_entries, checkout_records=checkout_records, job_perm_issues=job_perm_issues))
    if "pull_request_target" in pr_events:
        for co in checkout_records:
            if co["checkoutRef"] and UNTRUSTED_PR_HEAD_REF_RE.search(co["checkoutRef"]):
                job_perm_issues.append((co["line"] or 1, "unsafe_pr_target_checkout", f"actions/checkout in job '{co['jobId']}' checks out untrusted PR head inside 'pull_request_target'."))
    return {
        "path": wf_path.relative_to(repo_root).as_posix(), "name": str(doc.get("name") or wf_path.stem).strip() or wf_path.stem,
        **trig, "hasTopContentsRead": bool(has_top_perm and top_ok), "topPermissionsLine": doc.line_of("permissions", 1) if has_top_perm else 1,
        "topHasWriteOrBroadPermissions": bool(top_writes or top_broad), "jobPermissionIssues": job_perm_issues,
        "cancelInProgressTrue": cancel_line > 0, "cancelInProgressLine": cancel_line,
        "jobs": jobs, "uses": uses_entries, "checkoutSteps": checkout_records,
    }


def _audit_composite_actions(repo_root: Path, local_refs: list[str] | None = None) -> list[dict[str, Any]]:
    def _local_manifest(ref: str) -> Path | None:
        base = (repo_root / ref[2:].strip("/")) if ref.startswith("./") else None
        return next((c for c in ((base / "action.yml", base / "action.yaml") if base else ()) if _is_safe_repo_file(c, repo_root)), None)

    findings: list[dict[str, Any]] = []
    queue = [p for p in (repo_root / "action.yml", repo_root / "action.yaml") if _is_safe_repo_file(p, repo_root)]
    act_dir = repo_root / ".github" / "actions"
    if act_dir.is_dir() and not act_dir.is_symlink():
        queue.extend(p for p in sorted(act_dir.rglob("*")) if p.name.lower() in ("action.yml", "action.yaml") and _is_safe_repo_file(p, repo_root))
    queue.extend(p for p in (_local_manifest(r) for r in (local_refs or [])) if p is not None)
    seen: set[Path] = set()
    while queue:
        act_path = queue.pop(0)
        if act_path.resolve() in seen:
            continue
        seen.add(act_path.resolve())
        rel = act_path.relative_to(repo_root).as_posix()
        runs = load_yaml_structure(act_path.read_text(encoding="utf-8-sig")).get("runs")
        if not isinstance(runs, dict):
            continue
        uses_entries, checkouts = [], []
        _collect_steps_records(runs.get("steps"), "composite", uses_entries, checkouts)
        for u in uses_entries:
            nested = _local_manifest(u["ref"])
            if nested is not None:
                queue.append(nested)
            elif not u["ref"].startswith(("./", "docker://")) and not SHA_PIN_RE.match(u["ref"]):
                findings.append(_finding("unpinned_github_action", rel, u["line"], f"Composite Action step '{u['ref']}' must be pinned to a 40-char commit SHA."))
        findings.extend(_finding("checkout_persist_credentials", rel, co["line"] or 1, "actions/checkout in composite action should set 'persist-credentials: false'.") for co in checkouts if not co["persistCredentialsFalse"])
    return findings


def _check_governance_files(repo_root: Path, *, provider: str, has_gh_workflows: bool, require_files: bool) -> tuple[dict[str, bool], Path | None, list[dict[str, Any]]]:
    findings, status = [], {}
    gh_like = provider == "github" or has_gh_workflows or (provider == "none" and (repo_root / ".github").is_dir())
    co_paths = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS") if gh_like else ("CODEOWNERS", ".gitlab/CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS")
    dep_path = next((p for p in (repo_root / ".github" / "dependabot.yml", repo_root / ".github" / "dependabot.yaml") if _is_safe_repo_file(p, repo_root)), None)
    checks = [*((rel, _is_safe_repo_file(repo_root / rel, repo_root), True) for rel in ("AGENTS.md", "CONTRIBUTING.md", "SECURITY.md", ".editorconfig", ".gitattributes")), (".github/CODEOWNERS", any(_is_safe_repo_file(repo_root / p, repo_root) for p in co_paths), gh_like), (".github/dependabot.yml", dep_path is not None, gh_like)]
    for key, ok, req_on_host in checks:
        status[key] = ok
        if require_files and req_on_host and not ok:
            findings.append(_finding("missing_governance_file", key, 0, f"Missing recommended governance/hygiene file: {key}"))
    return status, dep_path, findings


def _audit_single_workflow(wf: dict[str, Any], default_branch: str, *, findings: list[dict[str, Any]], warnings: list[dict[str, Any]], candidate_checks: list[dict[str, Any]], skipped_workflows: list[dict[str, str]]) -> None:
    path = wf["path"]
    if not wf["hasTopContentsRead"]:
        msg = "Top-level 'permissions' must stay read-only; elevate write scopes at job level only." if wf["topHasWriteOrBroadPermissions"] else "Workflow must declare top-level least-privilege 'permissions' (e.g. 'contents: read' or '{}')."
        findings.append(_finding("missing_least_privilege_permissions", path, wf["topPermissionsLine"], msg))
    findings.extend(_finding(r, path, ln, m) for ln, r, m in wf["jobPermissionIssues"])
    if (wf["pushTagsOnly"] or wf["hasTagPush"] or "release" in wf["triggers"]) and wf["cancelInProgressTrue"]:
        findings.append(_finding("unsafe_release_cancel_in_progress", path, wf["cancelInProgressLine"] or 1, "Tag/release workflow must never set 'cancel-in-progress: true'."))
    findings.extend(_finding("unpinned_github_action", path, u["line"], f"Third-party Action '{u['ref']}' must be pinned to a 40-char lowercase hex commit SHA.") for u in wf["uses"] if not u["ref"].startswith(("./", "docker://")) and not SHA_PIN_RE.match(u["ref"]))
    findings.extend(_finding("checkout_persist_credentials", path, co["line"] or 1, f"actions/checkout in job '{co['jobId']}' should set 'persist-credentials: false'.") for co in wf["checkoutSteps"] if not co["persistCredentialsFalse"])
    findings.extend(_finding("missing_job_timeout", path, j["line"] or 1, f"Job '{j['id']}' in {path} is missing a valid 'timeout-minutes'.") for j in wf["jobs"] if not j["isReusableCall"] and not j["hasTimeout"])

    if not wf["eligibleForRequiredChecks"]:
        reason = f"Triggers on {wf['triggers']} only (not pull_request)." if not wf["prTriggered"] else (f"pull_request branch filter excludes '{default_branch}'." if not wf["prTargetsDefaultBranch"] else ("pull_request activity types exclude opened/synchronize." if not wf["prRunsOnOpenSync"] else "pull_request uses paths/paths-ignore filter."))
        skipped_workflows.append({"workflow": path, "reason": reason})
        return
    for job in wf["jobs"]:
        if job["nonPrIfExcluded"]:
            warnings.append({"rule": "excluded_non_pr_job_if", "path": path, "message": f"Excluded non-PR job '{job['id']}' ('if: {job['ifCondition']}')."})
            continue
        needs_live = bool(job["hasMatrix"] or job["hasDynamicName"] or job["isReusableCall"])
        candidate_checks.append({"workflow": path, "jobId": job["id"], "name": job["name"], "hasMatrix": job["hasMatrix"], "hasDynamicName": job["hasDynamicName"], "isReusableCall": job["isReusableCall"], "hasJobIf": bool(job["ifCondition"]), "needsLiveMatrixExpansion": needs_live})
        if needs_live:
            warnings.append({"rule": "matrix_or_dynamic_job_name", "path": path, "message": f"Job '{job['id']}' uses matrix/dynamic/reusable naming."})


def audit_repository_hardening(repo_root: Path, *, require_governance_files: bool = True, remote_name: str = "origin") -> dict[str, Any]:
    repo_root = repo_root.resolve()
    default_branch = detect_default_branch(repo_root, remote_name=remote_name)
    remote_info = parse_git_remote_url(_run_git(repo_root, "config", "--get", f"remote.{remote_name}.url")[1])
    wf_dir = repo_root / ".github" / "workflows"
    wf_paths = sorted(p for p in wf_dir.glob("*") if _is_safe_repo_file(p, repo_root) and p.suffix.lower() in (".yml", ".yaml")) if (wf_dir.is_dir() and not wf_dir.is_symlink()) else []

    gov_status, dep_path, findings = _check_governance_files(repo_root, provider=remote_info["provider"], has_gh_workflows=bool(wf_paths), require_files=require_governance_files)
    warnings, parsed_workflows, candidate_checks, skipped_workflows = [], [], [], []
    for wf_path in wf_paths:
        wf = parse_workflow_file(wf_path, repo_root, default_branch=default_branch)
        parsed_workflows.append(wf)
        _audit_single_workflow(wf, default_branch, findings=findings, warnings=warnings, candidate_checks=candidate_checks, skipped_workflows=skipped_workflows)
    local_refs = [u["ref"] for wf in parsed_workflows for u in wf["uses"] if u["ref"].startswith("./")]
    findings.extend(_audit_composite_actions(repo_root, local_refs))

    if dep_path is not None and wf_paths:
        updates = load_yaml_structure(dep_path.read_text(encoding="utf-8-sig")).get("updates")
        if "github-actions" not in [str(it.get("package-ecosystem") or "").strip() for it in (updates if isinstance(updates, list) else []) if isinstance(it, dict)]:
            findings.append(_finding("missing_dependabot_github_actions", dep_path.relative_to(repo_root).as_posix(), 1, f"{dep_path.name} should include package-ecosystem: 'github-actions'."))
    rc_sha, raw_sha = _run_git(repo_root, "rev-parse", "--verify", "HEAD")
    head_sha = raw_sha if (rc_sha == 0 and re.match(r"^[0-9a-f]{40}$", raw_sha)) else ""
    return {"ok": not findings, "repo": str(repo_root), "defaultBranch": default_branch, "headSha": head_sha, "remote": remote_info, "governance": gov_status, "workflows": parsed_workflows, "candidateRequiredChecks": candidate_checks, "excludedWorkflows": skipped_workflows, "findings": findings, "warnings": warnings}


def resolve_github_token(host: str = "github.com", *, allow_host_helpers: bool = True) -> str:
    def _quiet(cmd: list[str], env: dict[str, str], stdin_text: str | None = None) -> str:
        try:
            r = subprocess.run(cmd, input=stdin_text, stdin=(None if stdin_text is not None else subprocess.DEVNULL), capture_output=True, text=True, encoding="utf-8", env=env, timeout=5, check=False)
            return r.stdout.strip() if r.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    clean_host = (host or "github.com").strip().lower()
    if not clean_host or not re.match(r"^[A-Za-z0-9.-]+$", clean_host):
        return ""
    keys = ("GITHUB_TOKEN", "GH_TOKEN") if clean_host == "github.com" else ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")
    for k in keys:
        if os.environ.get(k, "").strip():
            return os.environ[k].strip()
    if not allow_host_helpers:
        return ""
    sub_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "", "GCM_INTERACTIVE": "never", "GH_PROMPT_DISABLED": "1"}
    gh_bin = shutil.which("gh")
    if gh_bin:
        tok = _quiet([gh_bin, "auth", "token", "--hostname", clean_host], sub_env)
        if tok:
            return tok
    cred_out = _quiet(["git", "credential", "fill"], sub_env, stdin_text=f"protocol=https\nhost={clean_host}\n\n")
    return dict(ln.split("=", 1) for ln in cred_out.splitlines() if "=" in ln).get("password", "").strip()


def github_api_request(method: str, path: str, *, token: str = "", api_base: str = "https://api.github.com", payload: dict[str, Any] | None = None) -> tuple[int, Any]:
    def _body(raw: str) -> Any:
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            return {"message": _redact_text(raw[:300], secret=token)}

    parsed_base = urlparse.urlparse(api_base)
    if token and parsed_base.scheme != "https" and (parsed_base.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return 0, {"message": "Refusing to transmit Bearer token over non-HTTPS api_base."}
    url = f"{api_base.rstrip('/')}/{path.lstrip('/')}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "paseo-repo-hardening", **({"Authorization": f"Bearer {token}"} if token else {}), **({"Content-Type": "application/json"} if body is not None else {})}
    try:
        with urlrequest.urlopen(urlrequest.Request(url, data=body, method=method, headers=headers), timeout=15) as resp:
            return resp.status, _body(resp.read().decode("utf-8", errors="replace"))
    except urlerror.HTTPError as exc:
        try:
            return exc.code, _body(exc.read().decode("utf-8", errors="replace"))
        finally:
            exc.close()
    except (urlerror.URLError, OSError, http.client.HTTPException) as exc:
        return 0, {"message": _redact_text(str(getattr(exc, "reason", exc)), secret=token)}


def _paginate_github_items(api_caller: Any, base_path: str, *, list_key: str | None = None, token: str = "", api_base: str = "https://api.github.com", per_page: int = 100) -> tuple[int, list[Any], Any]:
    acc: list[Any] = []
    sep = "&" if "?" in base_path else "?"
    for page in range(1, 11):
        st, data = api_caller("GET", f"{base_path}{sep}per_page={per_page}{'' if page == 1 else f'&page={page}'}", token=token, api_base=api_base)
        if st != 200 or (list_key is None and not isinstance(data, list)) or (list_key is not None and not isinstance(data, dict)):
            return st, acc, data
        items = data if list_key is None else (data.get(list_key) if isinstance(data.get(list_key), list) else [])
        total = None if list_key is None else (data.get("total_count") if isinstance(data.get("total_count"), int) else None)
        acc.extend(items)
        if len(items) < per_page or (total is not None and len(acc) >= total):
            break
    return 200, acc, {}


def _compile_job_name_regex(job: dict[str, Any]) -> re.Pattern[str] | None:
    raw = str(job.get("name") or "")
    if job.get("isReusableCall") and not EXPR_RE.search(raw):
        return re.compile(rf"^{re.escape(raw)} / .+$")
    if EXPR_RE.search(raw):
        parts = EXPR_RE.split(raw)
        return re.compile("^" + ".+".join(re.escape(p) for p in parts) + "$") if any(p.strip() for p in parts) else None
    return re.compile(rf"^{re.escape(raw)}\s*\(.+\)$") if job.get("hasMatrix") else re.compile(rf"^{re.escape(raw)}$")


def _fetch_expanded_workflow_jobs(*, repo_slug: str, encoded_ref: str, eligible_wf_paths: list[str], token: str, api_base: str, api_caller: Any) -> dict[str, list[str]]:
    st_wr, wf_runs, _ = _paginate_github_items(api_caller, f"/repos/{repo_slug}/actions/runs?head_sha={encoded_ref}", list_key="workflow_runs", token=token, api_base=api_base, per_page=50)
    if st_wr != 200:
        return {}
    latest: dict[str, dict[str, Any]] = {}
    for run in wf_runs:
        wpath = str(run.get("path") or "") if isinstance(run, dict) else ""
        if wpath in eligible_wf_paths:
            rank = (1 if str(run.get("event") or "") in ("pull_request", "pull_request_target") else 0, str(run.get("created_at") or ""), run.get("id") if isinstance(run.get("id"), int) else 0)
            if wpath not in latest or rank > latest[wpath]["_rank"]:
                latest[wpath] = {**run, "_rank": rank}
    wf_jobs: dict[str, list[str]] = {}
    for wpath, run in latest.items():
        if run.get("id") is None:
            continue
        st_j, jobs_list, _ = _paginate_github_items(api_caller, f"/repos/{repo_slug}/actions/runs/{run['id']}/jobs", list_key="jobs", token=token, api_base=api_base)
        if st_j == 200:
            names = [str(j.get("name") or "").strip() for j in jobs_list if isinstance(j, dict)]
            wf_jobs[wpath] = [n for i, n in enumerate(names) if n and n not in NON_PR_SYSTEM_CHECK_NAMES and n not in names[:i]]
    return wf_jobs


def _resolve_workflow_check_names(wf: dict[str, Any], wf_cands: list[dict[str, Any]], wf_run_names: list[str] | None, by_name: dict[str, dict[str, Any]]) -> list[str]:
    excl_rxs = [rx for j in wf["jobs"] if j.get("nonPrIfExcluded") for rx in (_compile_job_name_regex(j),) if rx is not None]
    excl_raw = {j["name"] for j in wf["jobs"] if j.get("nonPrIfExcluded")}
    base_pool = wf_run_names if wf_run_names is not None else [n for n, m in sorted(by_name.items()) if n not in NON_PR_SYSTEM_CHECK_NAMES and m.get("appId") == GITHUB_ACTIONS_APP_ID]
    clean_pool = [n for n in base_pool if n not in excl_raw and not any(rx.match(n) for rx in excl_rxs)]
    out: list[str] = []
    for cand in wf_cands:
        if not cand["needsLiveMatrixExpansion"]:
            names = [cand["name"]]
        else:
            dyn_re = _compile_job_name_regex(cand)
            hits = [n for n in clean_pool if dyn_re is not None and dyn_re.match(n)]
            names = hits or (clean_pool if (dyn_re is None and wf_run_names is not None and clean_pool) else [str(cand.get("name") or "")])
        out.extend(n for n in names if n not in out)
    return out


def resolve_and_verify_live_checks(*, repo_slug: str, ref: str, audit_report: dict[str, Any], explicit_checks: list[str] | None = None, token: str = "", api_base: str = "https://api.github.com", api_caller: Any = github_api_request) -> dict[str, Any]:
    if not validate_github_repo_slug(repo_slug):
        return {"ok": False, "httpStatus": 0, "error": f"Invalid GitHub repository slug '{_redact_text(repo_slug, secret=token)}'; expected 'owner/repo'.", "checks": [], "failedOrMissing": []}
    encoded_ref = urlparse.quote(ref, safe="")
    st_cr, live_runs, cr_err = _paginate_github_items(api_caller, f"/repos/{repo_slug}/commits/{encoded_ref}/check-runs?filter=latest", list_key="check_runs", token=token, api_base=api_base)
    if st_cr != 200:
        msg = cr_err.get("message", f"HTTP {st_cr}") if isinstance(cr_err, dict) else f"HTTP {st_cr}"
        return {"ok": False, "httpStatus": st_cr, "error": f"Unable to query check-runs on '{ref}': {_redact_text(str(msg), secret=token)}", "checks": [], "failedOrMissing": []}

    by_name: dict[str, dict[str, Any]] = {}
    for cr in live_runs:
        name = str(cr.get("name") or "").strip() if isinstance(cr, dict) else ""
        if name:
            app_id = (cr.get("app") or {}).get("id")
            rank = (1 if app_id == GITHUB_ACTIONS_APP_ID else 0, str(cr.get("completed_at") or cr.get("started_at") or ""), cr.get("id") if isinstance(cr.get("id"), int) else 0)
            if name not in by_name or rank > by_name[name]["_rank"]:
                by_name[name] = {"name": name, "status": cr.get("status"), "conclusion": cr.get("conclusion"), "appId": app_id, "_rank": rank}

    resolved_names: list[str] = [c.strip() for c in (explicit_checks or []) if c.strip()]
    if not resolved_names:
        eligible_wfs = [wf for wf in audit_report["workflows"] if wf["eligibleForRequiredChecks"]]
        cands, wf_paths = audit_report["candidateRequiredChecks"], [wf["path"] for wf in eligible_wfs]
        wf_jobs = _fetch_expanded_workflow_jobs(repo_slug=repo_slug, encoded_ref=encoded_ref, eligible_wf_paths=wf_paths, token=token, api_base=api_base, api_caller=api_caller) if (wf_paths and any(c["needsLiveMatrixExpansion"] for c in cands)) else {}
        for wf in eligible_wfs:
            for n in _resolve_workflow_check_names(wf, [c for c in cands if c["workflow"] == wf["path"]], wf_jobs.get(wf["path"]), by_name):
                if n not in resolved_names:
                    resolved_names.append(n)

    checks_out, failed = [], []
    for cname in resolved_names:
        live = by_name.get(cname)
        if not live:
            failed.append(f"'{cname}' (not found in check-runs for {ref})")
            checks_out.append({"context": cname, "integration_id": GITHUB_ACTIONS_APP_ID})
            continue
        if live["status"] != "completed" or live["conclusion"] not in ("success", "neutral"):
            failed.append(f"'{cname}' (status={live['status']}, conclusion={live['conclusion']})")
        checks_out.append({"context": cname, "integration_id": live["appId"] if isinstance(live.get("appId"), int) else GITHUB_ACTIONS_APP_ID})
    return {"ok": not failed, "httpStatus": 200, "error": ("Refusing to lock unverified, skipped, or failing CI checks: " + "; ".join(failed)) if failed else "", "checks": checks_out, "failedOrMissing": failed}


def build_two_layer_rulesets(*, mode: str, required_checks: list[dict[str, Any]], approvals: int | None = None, has_codeowners: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    if mode not in ("solo", "team"):
        raise ValueError(f"Unsupported mode '{mode}'. Expected 'solo' or 'team'.")
    eff_app = approvals if approvals is not None else (0 if mode == "solo" else 1)
    if isinstance(eff_app, bool) or not isinstance(eff_app, int) or not (0 <= eff_app <= 10):
        raise ValueError(f"Invalid required approving review count '{eff_app}'; expected 0..10.")
    ref_cond = {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}}
    safety = {"name": SAFETY_RULESET_NAME, "target": "branch", "enforcement": "active", "bypass_actors": [], "conditions": ref_cond, "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}]}
    ci_rules: list[dict[str, Any]] = [{"type": "pull_request", "parameters": {"dismiss_stale_reviews_on_push": True, "require_code_owner_review": bool(mode == "team" and has_codeowners), "require_last_push_approval": False, "required_approving_review_count": eff_app, "required_review_thread_resolution": True}}]
    if required_checks:
        ci_rules.append({"type": "required_status_checks", "parameters": {"strict_required_status_checks_policy": bool(mode == "team"), "do_not_enforce_on_create": False, "required_status_checks": required_checks}})
    bypass = [{"actor_id": REPOSITORY_ADMIN_ROLE_ID, "actor_type": "RepositoryRole", "bypass_mode": "always"}] if mode == "solo" else []
    return safety, {"name": CI_RULESET_NAME, "target": "branch", "enforcement": "active", "bypass_actors": bypass, "conditions": ref_cond, "rules": ci_rules}


def build_manual_fallback_guide(*, provider: str, repo_slug: str, default_branch: str, mode: str, check_names: list[str], reason: str, secret: str = "", planned: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    checks_desc = ", ".join(check_names) if check_names else "(none detected)"
    by_prov = {
        "gitlab": [f"Open GitLab Project '{repo_slug}' -> Settings -> Repository -> Protected branches.", f"Protect '{default_branch}': set 'Allowed to force push' = Disabled, 'Allowed to merge' = Maintainers/Developers.", f"Set 'Allowed to push and merge' = {'Maintainers' if mode == 'solo' else 'No one (PR/MR only)'}.", "Under Settings -> Merge requests -> Merge checks, enable 'Pipelines must succeed' and 'All threads must be resolved'."],
        "gitea": [f"Open Gitea/Forgejo Repository '{repo_slug}' -> Settings -> Branches -> Add New Branch Protection Rule for '{default_branch}'.", "Disable force push and branch deletion.", f"Enable status checks ({checks_desc}) and {'allow admin push' if mode == 'solo' else 'require Pull Request approvals'}."],
    }
    gh_steps = [f"Open GitHub Repository '{repo_slug or '<owner/repo>'}' -> Settings -> Rules -> Rulesets -> New branch ruleset.", f"Ruleset 1 ('{SAFETY_RULESET_NAME}'): Target Default branch ('{default_branch}'), Bypass list = EMPTY, enable 'Restrict deletions' + 'Block force pushes'.", f"Ruleset 2 ('{CI_RULESET_NAME}'): Target Default branch ('{default_branch}'), Bypass list = {'Repository admin (Always allow)' if mode == 'solo' else 'EMPTY'}, enable 'Require a pull request' + 'Require status checks' ({checks_desc})."]
    extra = {"plannedRulesets": planned} if planned is not None else {}
    return {"ok": True, "applied": False, "fallback": True, "provider": provider, "reason": _redact_text(reason, secret=secret), "defaultBranch": default_branch, "mode": mode, "requiredChecks": check_names, "manualSteps": by_prov.get(provider, gh_steps), **extra}


def _upsert_two_layer_rulesets(*, repo_slug: str, default_branch: str, mode: str, safety_rs: dict[str, Any], ci_rs: dict[str, Any], verified_checks: list[dict[str, Any]], token: str, api_base: str, api_caller: Any) -> dict[str, Any]:
    check_names, planned = [c["context"] for c in verified_checks], [safety_rs, ci_rs]
    st_list, existing_list, list_err = _paginate_github_items(api_caller, f"/repos/{repo_slug}/rulesets?includes_parents=false", list_key=None, token=token, api_base=api_base)
    if st_list in (401, 403, 404):
        msg = list_err.get("message", f"HTTP {st_list}") if isinstance(list_err, dict) else f"HTTP {st_list}"
        return build_manual_fallback_guide(provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode, check_names=check_names, reason=f"GitHub Rulesets API returned HTTP {st_list} ({msg}).", secret=token, planned=planned)
    if st_list != 200:
        return {"ok": False, "applied": False, "error": f"Unexpected response listing rulesets: HTTP {st_list}"}

    by_name = {str(it.get("name") or ""): it.get("id") for it in existing_list if isinstance(it, dict) and it.get("id") is not None and it.get("source_type") in (None, "", "Repository")}
    operations: list[dict[str, Any]] = []
    for payload in planned:
        rname, eid = payload["name"], by_name.get(payload["name"])
        method, path, action = ("PUT", f"/repos/{repo_slug}/rulesets/{eid}", "updated") if eid is not None else ("POST", f"/repos/{repo_slug}/rulesets", "created")
        st_op, res_op = api_caller(method, path, token=token, api_base=api_base, payload=payload)
        msg = res_op.get("message", f"HTTP {st_op}") if isinstance(res_op, dict) else f"HTTP {st_op}"
        if st_op in (401, 403) and not operations:
            return build_manual_fallback_guide(provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode, check_names=check_names, reason=f"GitHub Rulesets write returned HTTP {st_op} ({msg}).", secret=token, planned=planned)
        if st_op not in (200, 201):
            return {"ok": False, "applied": bool(operations), "operations": operations, "error": f"Failed to upsert ruleset '{rname}': HTTP {st_op} ({_redact_text(str(msg), secret=token)})"}
        operations.append({"name": rname, "id": res_op.get("id", eid) if isinstance(res_op, dict) else eid, "action": action})

    st_eff, eff_rules = api_caller("GET", f"/repos/{repo_slug}/rules/branches/{urlparse.quote(default_branch, safe='')}", token=token, api_base=api_base)
    eff_types = [r.get("type") for r in eff_rules if isinstance(r, dict)] if (st_eff == 200 and isinstance(eff_rules, list)) else []
    return {"ok": True, "applied": True, "repoSlug": repo_slug, "defaultBranch": default_branch, "mode": mode, "requiredChecks": check_names, "operations": operations, "effectiveRuleTypes": eff_types}


def apply_github_rulesets(*, repo_slug: str, default_branch: str, ref: str, mode: str, audit_report: dict[str, Any], explicit_checks: list[str] | None = None, approvals: int | None = None, allow_unverified_checks: bool = False, dry_run: bool = False, token: str = "", api_base: str = "https://api.github.com", api_caller: Any = github_api_request) -> dict[str, Any]:
    candidates = audit_report["candidateRequiredChecks"]
    clean_exp = [c.strip() for c in (explicit_checks or []) if c.strip()]
    static_names = clean_exp or [c["name"] for c in candidates if not c["needsLiveMatrixExpansion"]]
    display_names = clean_exp or [(f"{c['name']} [expand matrix/reusable]" if c["needsLiveMatrixExpansion"] else c["name"]) for c in candidates]
    has_unexpanded = bool(not clean_exp and any(c["needsLiveMatrixExpansion"] for c in candidates))
    has_co = bool(audit_report["governance"].get(".github/CODEOWNERS"))
    static_chks = [{"context": n, "integration_id": GITHUB_ACTIONS_APP_ID} for n in static_names]

    def _dry(chks: list[dict[str, Any]], rs_pair: tuple[dict[str, Any], dict[str, Any]], warn: str = "") -> dict[str, Any]:
        w_extra = {"warning": warn} if warn else {}
        return {"ok": True, "applied": False, "dryRun": True, "repoSlug": repo_slug, "defaultBranch": default_branch, "mode": mode, "requiredChecks": [c["context"] for c in chks], "rulesets": list(rs_pair), **w_extra}

    try:
        prev_pair = build_two_layer_rulesets(mode=mode, required_checks=static_chks, approvals=approvals, has_codeowners=has_co)
    except ValueError as exc:
        return {"ok": False, "applied": False, "error": str(exc)}
    if dry_run and not token:
        return _dry(static_chks, prev_pair, "Matrix/dynamic/reusable jobs detected; run with credentials or pass --check." if has_unexpanded else "")
    if not validate_github_repo_slug(repo_slug):
        return {"ok": False, "applied": False, "error": f"Invalid or missing GitHub repository slug '{_redact_text(repo_slug, secret=token)}'; expected 'owner/repo'."}
    if not token and not dry_run:
        return build_manual_fallback_guide(provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode, check_names=display_names, reason="No GitHub admin credential found.", planned=list(prev_pair))

    live_res = resolve_and_verify_live_checks(repo_slug=repo_slug, ref=ref or default_branch, audit_report=audit_report, explicit_checks=clean_exp or None, token=token, api_base=api_base, api_caller=api_caller)
    if not live_res["ok"] and not allow_unverified_checks:
        if not dry_run and live_res.get("httpStatus") in (401, 403):
            return build_manual_fallback_guide(provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode, check_names=display_names, reason=live_res["error"], secret=token, planned=list(prev_pair))
        if not dry_run:
            return {"ok": False, "applied": False, "error": live_res["error"], "failedOrMissingChecks": live_res["failedOrMissing"]}
        p_chks = live_res["checks"] or static_chks
        return _dry(p_chks, build_two_layer_rulesets(mode=mode, required_checks=p_chks, approvals=approvals, has_codeowners=has_co), live_res["error"])

    verified = live_res["checks"]
    if allow_unverified_checks:
        if [c["context"] for c in verified if EXPR_RE.search(c["context"])] or (not verified and has_unexpanded):
            return {"ok": False, "applied": False, "error": "Refusing --allow-unverified-checks with unexpanded matrix/dynamic/reusable jobs; pass explicit --check flags."}
        verified = verified or static_chks
    final_pair = build_two_layer_rulesets(mode=mode, required_checks=verified, approvals=approvals, has_codeowners=has_co)
    return _dry(verified, final_pair) if dry_run else _upsert_two_layer_rulesets(repo_slug=repo_slug, default_branch=default_branch, mode=mode, safety_rs=final_pair[0], ci_rs=final_pair[1], verified_checks=verified, token=token, api_base=api_base, api_caller=api_caller)


def _run_apply_cmd(args: argparse.Namespace, rep: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    provider, slug, branch = rep["remote"]["provider"], (args.repo_slug or rep["remote"]["repoSlug"]), (args.branch or rep["defaultBranch"])
    ref, host = (args.ref or rep["headSha"] or branch), (rep["remote"]["host"] or "github.com")
    if provider != "github" and not args.repo_slug and not (args.dry_run and provider == "none"):
        res = build_manual_fallback_guide(provider=provider, repo_slug=slug, default_branch=branch, mode=args.mode, check_names=(args.check or [c["name"] for c in rep["candidateRequiredChecks"]]), reason=f"Automated Rulesets API applies to GitHub; detected provider '{provider}'.")
    else:
        try:
            api_base = resolve_github_api_base(host, args.api_base)
            skip_tok = bool(args.dry_run and (args.no_network or (provider == "none" and not args.repo_slug)))
            token = "" if skip_tok else resolve_github_token(host, allow_host_helpers=_api_base_matches_git_host(host, api_base))
            res = apply_github_rulesets(repo_slug=slug, default_branch=branch, ref=ref, mode=args.mode, audit_report=rep, explicit_checks=args.check or None, approvals=args.approvals, allow_unverified_checks=args.allow_unverified_checks, dry_run=args.dry_run, token=token, api_base=api_base)
        except ValueError as exc:
            res = {"ok": False, "applied": False, "error": str(exc)}
    if not args.json:
        if not res.get("ok"):
            print(f"Branch ruleset setup failed: {res.get('error')}", file=sys.stderr)
        elif res.get("dryRun"):
            print(f"[dry-run] Planned 2 layered rulesets on {slug or '<local-repo>'} ({branch}, mode={args.mode}).")
        elif res.get("fallback"):
            print(f"Note: {res['reason']}\n" + "\n".join(f"  - {s}" for s in res["manualSteps"]))
        else:
            print(f"Applied two-layer branch rulesets on {slug} ({branch}, mode={args.mode}).")
    return (0 if res.get("ok") else 1), res


def _run_cli(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    rep = audit_repository_hardening(args.repo, require_governance_files=(args.subcommand == "inspect" or (args.subcommand == "audit" and not args.skip_governance_files)), remote_name=args.remote)
    if args.subcommand == "apply":
        return _run_apply_cmd(args, rep)
    if not args.json and args.subcommand == "audit":
        if rep["ok"]:
            print(f"Hardening audit passed ({len(rep['workflows'])} workflow(s), {len(rep['candidateRequiredChecks'])} PR-eligible required check(s)).")
        else:
            print(f"Hardening audit failed with {len(rep['findings'])} finding(s):", file=sys.stderr)
            for it in rep["findings"]:
                print(f"  - [{it['rule']}] {it['path']}{':' + str(it['line']) if it['line'] else ''}: {it['message']}", file=sys.stderr)
    elif not args.json:
        print(f"Repository: {rep['repo']}\nGit Host: {rep['remote']['provider']} ({rep['remote']['repoSlug'] or 'no remote'})\nDefault Branch: {rep['defaultBranch']}")
        for cand in rep["candidateRequiredChecks"]:
            print(f"  - {cand['name']} ({cand['workflow']}#{cand['jobId']}){' [matrix/dynamic/reusable]' if cand['needsLiveMatrixExpansion'] else ''}")
    return (0 if (args.subcommand == "inspect" or rep["ok"]) else 1), rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit CI workflow/action supply-chain security and apply two-layer branch protection rulesets.")
    sub = parser.add_subparsers(dest="subcommand", required=True)
    for name in ("audit", "inspect", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--repo", type=Path, default=Path("."))
        p.add_argument("--remote", default="origin")
        p.add_argument("--json", action="store_true")
        if name == "audit":
            p.add_argument("--skip-governance-files", action="store_true")
        elif name == "apply":
            for flag in ("--repo-slug", "--branch", "--ref", "--api-base"):
                p.add_argument(flag, default="")
            p.add_argument("--mode", choices=("solo", "team"), default="solo")
            p.add_argument("--approvals", type=int, default=None)
            p.add_argument("--check", action="append", default=[])
            for bflag in ("--allow-unverified-checks", "--dry-run", "--no-network"):
                p.add_argument(bflag, action="store_true")
    args = parser.parse_args(argv)
    rc, payload = _run_cli(args)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
