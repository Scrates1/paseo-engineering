#!/usr/bin/env python3
"""Python AST architecture/complexity verifier & polyglot file-size ratchet (stdlib only, Python 3.8+)."""

from __future__ import annotations

import argparse
import ast
import bisect
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import tokenize
from pathlib import Path
from typing import Any, NamedTuple, Pattern

WALK_PRUNE_DIRS = {".git", "node_modules", "dist", "build", "target", "__pycache__", ".venv", "venv", ".next", ".nuxt", ".turbo", "coverage", "out"}
DEFAULT_IGNORE_GLOBS = [f"**/{d}/**" for d in sorted(WALK_PRUNE_DIRS)]
BASE_FILE_LINE_EXEMPT_GLOBS = ["tests/**", "**/tests/**", "**/*.test.*", "**/*.spec.*", "*i18n*", "**/*i18n*", "**/*i18n*/**", "*embedded*", "**/*embedded*", "**/*embedded*/**"]
DEFAULT_BUDGETS = {"maxFileLines": 900, "maxFunctionLines": 140, "maxPositionalParams": 5, "maxNestingDepth": 5, "maxBranches": 30}
DEFAULT_ANTI_BYPASS = {"forbidDisableComments": True, "forbidEmptyCatch": True}
_FN_BUDGET_KEY = {"lines": "maxFunctionLines", "params": "maxPositionalParams", "depth": "maxNestingDepth", "branches": "maxBranches"}

REMEDIATIONS = {
    "layer_violation": "Move shared contracts into a lower layer or inject dependencies via explicit interfaces.",
    "invalid_layer_rule": "check_code_health.py verifies Python stdlib AST imports only; remove empty globs and use native linters for non-Python layers.",
    "forbidden_pattern": "Replace the forbidden API/pattern with the approved abstraction instead of muting the rule.",
    "max_file_lines": "Split cohesive responsibilities into a sibling module; never cram statements or add disables.",
    "max_function_complexity": "Flatten control flow with early-return guard clauses or extract pure helper functions.",
    "max_positional_params": "Group cohesive arguments into a dataclass/NamedTuple or use keyword-only '*' parameters.",
    "suppression_ratchet": "Fix the underlying defect rather than adding lint/type suppression directives.",
    "empty_catch": "Catch the narrowest expected exception type or propagate the error explicitly.",
    "syntax_error": "Fix the Python syntax error so the AST analyzer can verify architectural invariants.",
}
LANG_BY_EXT = {
    ".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".jsx": "javascript", ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".c": "c", ".cc": "cpp", ".cpp": "cpp",
    ".h": "c", ".hpp": "cpp", ".cs": "csharp", ".rb": "ruby", ".php": "php", ".swift": "swift", ".scala": "scala", ".sh": "shell", ".ps1": "powershell",
}
ALLOWED_TOP_KEYS = {"version", "ignoreGlobs", "fileLineExemptGlobs", "budgets", "layerRules", "forbiddenPatterns", "antiBypass", "ratchet"}
PY_SUPPRESS_RE = re.compile(r"(?:^|#)\s*(?:(?:(?:ruff|flake8):\s*)?noqa\b|type:\s*ignore\b|pyright:\s*ignore\b|mypy:\s*(?:ignore-errors|disable-error-code)\b|pylint:\s*disable\b)", re.IGNORECASE)
_GLOB_CACHE: dict[str, Pattern[str]] = {}

class FuncMetric(NamedTuple):
    symbol: str
    line: int
    lines: int
    params: int
    depth: int
    branches: int


class ImportRef(NamedTuple):
    line: int
    raw_spec: str
    resolved_targets: list[str]


class FileAnalysis(NamedTuple):
    rel_path: str
    language: str
    ext: str
    lines: int
    raw_text: str
    stripped_code: str | None
    suppression_lines: list[int]
    empty_catch_lines: list[int]
    imports: list[ImportRef]
    functions: list[FuncMetric]
    syntax_error: tuple[int, str] | None


def _norm_rel_path(path_str: str) -> str:
    return re.sub(r"^(?:\./)+", "", path_str.strip().replace("\\", "/"))


def _as_str_list(val: Any, field_name: str, *, allow_none: bool = True) -> list[str]:
    if val is None and allow_none:
        return []
    items = [val] if isinstance(val, str) else val
    if isinstance(items, list) and all(isinstance(x, str) for x in items):
        return list(items)
    raise ValueError(f"Config field '{field_name}' must be a string or list of strings.")


def _require_dict(obj: Any, allowed: set[str] | None, label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"Config '{label}' must be a JSON object.")
    if allowed is not None and (set(obj.keys()) - allowed):
        raise ValueError(f"Unknown key(s) in {label}: {sorted(set(obj.keys()) - allowed)}")
    return obj


def default_config() -> dict[str, Any]:
    return {"version": 1, "ignoreGlobs": list(DEFAULT_IGNORE_GLOBS), "fileLineExemptGlobs": list(BASE_FILE_LINE_EXEMPT_GLOBS), "budgets": dict(DEFAULT_BUDGETS), "layerRules": [], "forbiddenPatterns": [], "antiBypass": dict(DEFAULT_ANTI_BYPASS), "ratchet": {"fileLines": {}, "suppressionsByFile": {}, "functions": {}}}


def _validate_rules_and_patterns(raw_layers: Any, raw_patterns: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(raw_layers, list) or not isinstance(raw_patterns, list):
        raise ValueError("'layerRules' and 'forbiddenPatterns' must be JSON arrays.")
    layers, patterns = [], []
    for idx, item in enumerate(raw_layers):
        e = _require_dict(item, {"name", "from", "forbid", "remediation"}, f"layerRules[{idx}]")
        frm, fbd = _as_str_list(e.get("from"), f"layerRules[{idx}].from", allow_none=False), _as_str_list(e.get("forbid"), f"layerRules[{idx}].forbid", allow_none=False)
        if any(k in e and not isinstance(e[k], str) for k in ("name", "remediation")) or not frm or not fbd:
            raise ValueError(f"Invalid layerRules[{idx}].")
        layers.append({**e, "from": frm, "forbid": fbd})
    for idx, item in enumerate(raw_patterns):
        e = _require_dict(item, {"id", "regex", "globs", "excludeGlobs", "scanStrippedCode", "remediation"}, f"forbiddenPatterns[{idx}]")
        rx = e.get("regex")
        if any(k in e and not isinstance(e[k], str) for k in ("id", "remediation")) or ("scanStrippedCode" in e and not isinstance(e["scanStrippedCode"], bool)) or not isinstance(rx, str) or not rx:
            raise ValueError(f"Invalid field types in forbiddenPatterns[{idx}].")
        try:
            re.compile(rx, re.MULTILINE)
        except re.error as exc:
            raise ValueError(f"Invalid regex in forbiddenPatterns[{idx}]: {exc}") from exc
        patterns.append({**e, "globs": _as_str_list(e["globs"], f"forbiddenPatterns[{idx}].globs", allow_none=False) if "globs" in e else ["**"], "excludeGlobs": _as_str_list(e.get("excludeGlobs"), f"forbiddenPatterns[{idx}].excludeGlobs")})
    return layers, patterns


def _merge_config(raw: dict[str, Any]) -> dict[str, Any]:
    _require_dict(raw, ALLOWED_TOP_KEYS, "code-health.json")
    cfg = default_config()
    if "version" in raw and (type(raw["version"]) is not int or raw["version"] != 1):
        raise ValueError(f"Unsupported code-health.json version: {raw['version']!r} (expected 1).")
    for key in ("ignoreGlobs", "fileLineExemptGlobs"):
        if key in raw:
            cfg[key] = _as_str_list(raw[key], key, allow_none=False)
    for k, v in _require_dict(raw.get("budgets", {}), set(DEFAULT_BUDGETS.keys()), "budgets").items():
        if type(v) is not int or v <= 0:
            raise ValueError(f"Budget '{k}' must be a positive integer, got {v!r}.")
        cfg["budgets"][k] = v
    for k, v in _require_dict(raw.get("antiBypass", {}), set(DEFAULT_ANTI_BYPASS.keys()), "antiBypass").items():
        if not isinstance(v, bool):
            raise ValueError(f"antiBypass.{k} must be a boolean, got {v!r}.")
        cfg["antiBypass"][k] = v
    if "ratchet" in raw:
        src = _require_dict(raw["ratchet"], {"fileLines", "suppressionsByFile", "functions"}, "ratchet")
        for bucket in ("fileLines", "suppressionsByFile"):
            for k, v in _require_dict(src.get(bucket, {}), None, f"ratchet.{bucket}").items():
                if not isinstance(k, str) or type(v) is not int or v < 0:
                    raise ValueError(f"Invalid entry in 'ratchet.{bucket}' for {k!r}: {v!r}")
                cfg["ratchet"][bucket][_norm_rel_path(k)] = v
        for fn_k, metrics in _require_dict(src.get("functions", {}), None, "ratchet.functions").items():
            m_dict = _require_dict(metrics, set(_FN_BUDGET_KEY.keys()), f"ratchet.functions[{fn_k!r}]")
            if not isinstance(fn_k, str) or "::" not in fn_k or any(type(v) is not int or v < 0 for v in m_dict.values()):
                raise ValueError(f"Invalid ratchet.functions entry for {fn_k!r}.")
            rel_p, sym_p = fn_k.split("::", 1)
            cfg["ratchet"]["functions"][f"{_norm_rel_path(rel_p)}::{sym_p}"] = dict(m_dict)
    cfg["layerRules"], cfg["forbiddenPatterns"] = _validate_rules_and_patterns(raw.get("layerRules", []), raw.get("forbiddenPatterns", []))
    return cfg


def _has_symlink_ancestor(target: Path, *, repo_root: Path) -> bool:
    root_real, cur = Path(os.path.realpath(str(repo_root))), Path(os.path.abspath(str(target))).parent
    if target.is_symlink():
        return True
    while not (sys.platform == "darwin" and str(cur) in ("/var", "/tmp", "/etc")):
        if cur.is_symlink():
            return True
        if (cur.exists() and Path(os.path.realpath(str(cur))) == root_real) or cur.parent == cur:
            return False
        cur = cur.parent
    return False


def _assert_contained_in_repo(target: Path, repo_root: Path) -> None:
    resolved_root, abs_target = Path(os.path.realpath(str(repo_root))), Path(os.path.abspath(str(target)))
    if abs_target == resolved_root or _has_symlink_ancestor(target, repo_root=repo_root):
        raise ValueError(f"Refusing unsafe or symlinked config path: {target}")
    resolved_target = Path(os.path.realpath(str(abs_target.parent))) / abs_target.name
    if resolved_root not in resolved_target.parents or (resolved_target.exists() and resolved_target.is_dir()):
        raise ValueError(f"Config path '{target}' must reside as a regular file within repository root '{resolved_root}'.")


def write_json_atomic(target: Path, payload: dict[str, Any], *, repo_root: Path) -> None:
    _assert_contained_in_repo(target, repo_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    prev_mode = (target.stat().st_mode & 0o777) if (os.name != "nt" and target.exists()) else None
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp_name, prev_mode if prev_mode is not None else (0o666 & ~umask))
        os.replace(tmp_name, str(target))
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _expand_braces(pattern: str) -> list[str]:
    for start, ch in enumerate(pattern):
        if ch != "{":
            continue
        depth, seg, parts = 0, start + 1, []
        for idx in range(start, len(pattern)):
            depth += 1 if pattern[idx] == "{" else (-1 if pattern[idx] == "}" else 0)
            if pattern[idx] == "," and depth == 1:
                parts.append(pattern[seg:idx])
                seg = idx + 1
            elif pattern[idx] == "}" and depth == 0:
                parts.append(pattern[seg:idx])
                if len(parts) > 1:
                    return [x for p in parts for x in _expand_braces(pattern[:start] + p + pattern[idx + 1 :])]
                break
    return [pattern]


def glob_match(path: str, pattern: str) -> bool:
    compiled = _GLOB_CACHE.get(pattern)
    if compiled is None:
        rep = {"**/": "(?:.+/)?", "/**/": "(?:/|/.+/)", "/**": "/.*", "**": ".*", "*": "[^/]*", "?": "[^/]"}
        regexes = []
        for pat in _expand_braces(pattern):
            tokens = [t for t in re.split(r"(^\*\*/|/\*\*/|/\*\*$|\*\*|\*|\?)", _norm_rel_path(pat)) if t]
            regexes.append("^" + "".join(rep.get(t, re.escape(t)) for t in tokens) + "$")
        compiled = _GLOB_CACHE.setdefault(pattern, re.compile("|".join(regexes)))
    return compiled.match(_norm_rel_path(path)) is not None


def matches_any_glob(path: str, patterns: list[str] | str) -> bool:
    return any(glob_match(path, pat) for pat in ([patterns] if isinstance(patterns, str) else patterns))


def list_repo_files(repo_root: Path, ignore_globs: list[str], *, include_untracked: bool = False) -> list[str]:
    root, candidates = repo_root.resolve(), None
    has_own_git = (root / ".git").exists()
    try:
        tracked = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if tracked.returncode == 0 and (has_own_git or bool(tracked.stdout.strip("\0"))):
            items = [item.replace("\\", "/") for item in tracked.stdout.split("\0") if item]
            if include_untracked:
                others = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
                if others.returncode == 0:
                    items.extend(item.replace("\\", "/") for item in others.stdout.split("\0") if item)
            candidates = items
    except OSError:
        candidates = None
    if candidates is None:
        candidates = []
        for cur_dir, dirnames, filenames in os.walk(str(root), followlinks=False):
            cur_p = Path(cur_dir)
            dirnames[:] = sorted(d for d in dirnames if d not in WALK_PRUNE_DIRS and not (cur_p / d).is_symlink())
            candidates.extend((cur_p / f).relative_to(root).as_posix() for f in sorted(filenames))
    return sorted({r for r in candidates if not matches_any_glob(r, ignore_globs) and (root / r).is_file() and not _has_symlink_ancestor(root / r, repo_root=root) and root in (root / r).resolve().parents})


def _read_text_file(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    return None if b"\x00" in raw[:4096] else raw.decode("utf-8-sig", errors="ignore")


def _tokenize_python(text: str) -> tuple[str, list[int]]:
    line_starts = [0] + [idx + 1 for idx, ch in enumerate(text) if ch == "\n"]
    chars, suppressions, fstring_mid = list(text), [], getattr(tokenize, "FSTRING_MIDDLE", -1)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type not in (tokenize.COMMENT, tokenize.STRING, fstring_mid):
                continue
            s_idx, e_idx = line_starts[tok.start[0] - 1] + tok.start[1], line_starts[tok.end[0] - 1] + tok.end[1]
            if tok.type == tokenize.COMMENT:
                suppressions.extend(tok.start[0] for _ in PY_SUPPRESS_RE.finditer(tok.string))
            lo, hi = (s_idx + 1, max(s_idx + 1, e_idx - 1)) if tok.type == tokenize.STRING else (s_idx, e_idx)
            for idx in range(lo, min(hi, len(chars))):
                if chars[idx] not in ("\n", "\r"):
                    chars[idx] = " "
    except (tokenize.TokenError, IndentationError):
        pass
    return "".join(chars), suppressions


def _is_py_broad_empty_except(handler: ast.ExceptHandler) -> bool:
    if not handler.body or not all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and ((isinstance(s.value, ast.Constant) and s.value.value is Ellipsis) or s.value.__class__.__name__ == "Ellipsis")) for s in handler.body):
        return False
    if handler.type is None:
        return True
    nodes = list(handler.type.elts) if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any((n.id if isinstance(n, ast.Name) else getattr(n, "attr", "")) in ("Exception", "BaseException") for n in nodes)


def _count_py_expr_branches(node: ast.AST | None) -> int:
    if node is None or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return 0
    extra = 1 if isinstance(node, ast.IfExp) else (max(0, len(node.values) - 1) if isinstance(node, ast.BoolOp) else 0)
    return extra + sum(_count_py_expr_branches(child) for child in ast.iter_child_nodes(node))


def _compound_subblocks(stmt: ast.stmt) -> list[list[ast.stmt]]:
    if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
        return [stmt.body, stmt.orelse]
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        return [stmt.body]
    if stmt.__class__.__name__ in ("Try", "TryStar"):
        return [getattr(stmt, "body", []), *(h.body for h in getattr(stmt, "handlers", [])), getattr(stmt, "orelse", []), getattr(stmt, "finalbody", [])]
    return [getattr(c, "body", []) for c in getattr(stmt, "cases", [])] if stmt.__class__.__name__ == "Match" else []


def _walk_py_stmts(stmts: list[ast.stmt], cur_depth: int, src_lines: list[str]) -> tuple[int, int, list[int]]:
    max_d, branches, catches = cur_depth, 0, []
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If):
            sub = stmt.orelse[0] if (len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If)) else None
            is_elif = sub is not None and (src_lines[sub.lineno - 1].encode("utf-8")[sub.col_offset : sub.col_offset + 4] == b"elif" if 1 <= sub.lineno <= len(src_lines) else sub.col_offset == stmt.col_offset)
            d_b, b_b, c_b = _walk_py_stmts(stmt.body, cur_depth + 1, src_lines)
            d_e, b_e, c_e = _walk_py_stmts(stmt.orelse, cur_depth if is_elif else cur_depth + 1, src_lines)
            max_d, branches = max(max_d, cur_depth + 1, d_b, d_e), branches + 1 + _count_py_expr_branches(stmt.test) + b_b + b_e
            catches.extend(c_b + c_e)
            continue
        blocks = _compound_subblocks(stmt)
        if not blocks:
            branches += _count_py_expr_branches(stmt)
            continue
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            branches += 1 + _count_py_expr_branches(stmt.test if isinstance(stmt, ast.While) else stmt.iter)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            branches += sum(_count_py_expr_branches(it.context_expr) for it in stmt.items)
        elif stmt.__class__.__name__ in ("Try", "TryStar"):
            handlers = getattr(stmt, "handlers", [])
            branches += len(handlers)
            catches.extend(h.lineno for h in handlers if _is_py_broad_empty_except(h))
        elif stmt.__class__.__name__ == "Match":
            branches += _count_py_expr_branches(getattr(stmt, "subject", None)) + sum(1 + _count_py_expr_branches(getattr(c, "guard", None)) for c in getattr(stmt, "cases", []))
        max_d = max(max_d, cur_depth + 1)
        for blk in blocks:
            d_s, b_s, c_s = _walk_py_stmts(blk, cur_depth + 1, src_lines)
            max_d, branches = max(max_d, d_s), branches + b_s
            catches.extend(c_s)
    return max_d, branches, catches


def _collect_py_functions(stmts: list[ast.stmt], scope: tuple[str, ...], src_lines: list[str], *, in_class: bool) -> tuple[list[FuncMetric], list[int]]:
    funcs, catches = [], []
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pos = list(getattr(stmt.args, "posonlyargs", [])) + list(stmt.args.args)
            is_static = any((isinstance(d, ast.Name) and d.id == "staticmethod") or (isinstance(d, ast.Attribute) and d.attr == "staticmethod") for d in stmt.decorator_list)
            params = len(pos) - (1 if (in_class and pos and not is_static and pos[0].arg in ("self", "cls")) else 0)
            end_v = getattr(stmt, "end_lineno", None)
            end_ln = end_v if isinstance(end_v, int) else max((getattr(s, "lineno", stmt.lineno) for s in ast.walk(stmt)), default=stmt.lineno)
            depth, branches, fn_c = _walk_py_stmts(stmt.body, 0, src_lines)
            funcs.append(FuncMetric(".".join((*scope, stmt.name)), stmt.lineno, end_ln - stmt.lineno + 1, params, depth, branches))
            sub_f, sub_c = _collect_py_functions(stmt.body, (*scope, stmt.name), src_lines, in_class=False)
            funcs.extend(sub_f)
            catches.extend(fn_c + sub_c)
        elif isinstance(stmt, ast.ClassDef):
            _, _, cls_c = _walk_py_stmts(stmt.body, 0, src_lines)
            sub_f, sub_c = _collect_py_functions(stmt.body, (*scope, stmt.name), src_lines, in_class=True)
            funcs.extend(sub_f)
            catches.extend(cls_c + sub_c)
        else:
            for blk in _compound_subblocks(stmt):
                sub_f, sub_c = _collect_py_functions(blk, scope, src_lines, in_class=in_class)
                funcs.extend(sub_f)
                catches.extend(sub_c)
    return funcs, catches


def _module_path_variants(mod_slash: str, *, include_src: bool) -> list[str]:
    base = [mod_slash, f"{mod_slash}.py", f"{mod_slash}/__init__.py"]
    if include_src and mod_slash and not mod_slash.startswith("src/"):
        base.extend(f"src/{item}" for item in list(base))
    return base


def _resolve_py_imports(tree: ast.AST, rel_path: str, *, has_src_dir: bool = False) -> list[ImportRef]:
    parent_posix = posixpath.dirname(rel_path)
    dir_parts = [p for p in parent_posix.split("/") if p] if parent_posix else []
    imports: list[ImportRef] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                slash = alias.name.replace(".", "/")
                imports.append(ImportRef(node.lineno, alias.name, _module_path_variants(slash, include_src=has_src_dir)))
        elif isinstance(node, ast.ImportFrom):
            mod_parts, up = (node.module.split(".") if node.module else []), node.level - 1
            base = (([".."] * (up - len(dir_parts)) if up > len(dir_parts) else dir_parts[: len(dir_parts) - up]) + mod_parts) if node.level > 0 else mod_parts
            for alias in node.names:
                clean = [p for p in (base + ([] if alias.name == "*" else [alias.name])) if p not in ("", ".")]
                targs = [x for seq in (base, clean) if seq for x in _module_path_variants("/".join(seq), include_src=(has_src_dir and node.level == 0))]
                imports.append(ImportRef(node.lineno, ".".join(p for p in clean if p != "..") or (node.module or ""), targs))
    return imports


def _analyze_python_file(rel_path: str, text: str, *, has_src_dir: bool = False) -> FileAnalysis:
    text = text.lstrip("\ufeff")
    stripped, suppressions = _tokenize_python(text)
    parts = re.split(r"\r\n|\r|\n", text) if text else []
    line_count = len(parts) - (1 if parts and parts[-1] == "" else 0)
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError as exc:
        return FileAnalysis(rel_path, "python", ".py", line_count, text, stripped, suppressions, [], [], [], (int(exc.lineno or 1), exc.msg or "invalid syntax"))
    _, _, top_c = _walk_py_stmts(tree.body, 0, src_lines=parts)
    funcs, nes_c = _collect_py_functions(tree.body, (), parts, in_class=False)
    return FileAnalysis(rel_path, "python", ".py", line_count, text, stripped, suppressions, sorted(set(top_c + nes_c)), _resolve_py_imports(tree, rel_path, has_src_dir=has_src_dir), funcs, None)


def analyze_source_files(repo_root: Path, rel_files: list[str]) -> list[FileAnalysis]:
    root = repo_root.resolve()
    has_src, analyses = (root / "src").is_dir(), []
    for rel in rel_files:
        ext = posixpath.splitext(rel)[1].lower()
        lang = LANG_BY_EXT.get(ext)
        txt = _read_text_file(root / rel) if lang is not None else None
        if lang is None or txt is None:
            continue
        if lang == "python":
            analyses.append(_analyze_python_file(rel, txt, has_src_dir=has_src))
            continue
        pts = re.split(r"\r\n|\r|\n", txt.lstrip("\ufeff")) if txt.lstrip("\ufeff") else []
        analyses.append(FileAnalysis(rel, lang, ext, len(pts) - (1 if pts and pts[-1] == "" else 0), txt.lstrip("\ufeff"), None, [], [], [], [], None))
    return analyses


def infer_repository_config(repo_root: Path, *, include_untracked: bool = False) -> tuple[dict[str, Any], list[str]]:
    cfg = default_config()
    rel_files = list_repo_files(repo_root, cfg["ignoreGlobs"], include_untracked=include_untracked)
    py_files = [f for f in rel_files if f.lower().endswith(".py")]
    skills = sorted({f.split("/")[1] for f in py_files if f.startswith("skills/") and len(f.split("/")) >= 3})
    for sk in sorted({f.split("/")[1] for f in py_files if glob_match(f, "skills/*/scripts/*.py")}):
        cfg["layerRules"].append({"name": f"skill-script-isolation-{sk}", "from": [f"skills/{sk}/scripts/**"], "forbid": [*[f"skills/{o}/**" for o in skills if o != sk], "scripts/**", "tests/**"], "remediation": f"Keep 'skills/{sk}/scripts/' standalone."})
    return cfg, rel_files


def _group_functions(functions: list[FuncMetric]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for fn in functions:
        cur = out.setdefault(fn.symbol, {"lines": fn.lines, "lines_ln": fn.line, "params": fn.params, "params_ln": fn.line, "depth": fn.depth, "depth_ln": fn.line, "branches": fn.branches, "branches_ln": fn.line})
        for m in _FN_BUDGET_KEY:
            if getattr(fn, m) > cur[m]:
                cur[m], cur[f"{m}_ln"] = getattr(fn, m), fn.line
    return out


def build_ratchet_from_analyses(analyses: list[FileAnalysis], config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    budgets, exempt, anti = config["budgets"], config["fileLineExemptGlobs"], config["antiBypass"]
    fl = {it.rel_path: it.lines for it in analyses if not matches_any_glob(it.rel_path, exempt) and it.lines > budgets["maxFileLines"]}
    sp = {it.rel_path: len(it.suppression_lines) for it in analyses if anti["forbidDisableComments"] and it.suppression_lines}
    fn_r: dict[str, dict[str, int]] = {}
    for it in analyses:
        for sym, agg in sorted(_group_functions(it.functions).items()):
            exc = {m: agg[m] for m in _FN_BUDGET_KEY if agg[m] > budgets[_FN_BUDGET_KEY[m]]}
            if exc:
                fn_r[f"{it.rel_path}::{sym}"] = exc
    return {"fileLines": dict(sorted(fl.items())), "suppressionsByFile": dict(sorted(sp.items())), "functions": dict(sorted(fn_r.items()))}


def tighten_ratchet_down(analyses: list[FileAnalysis], config: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], bool]:
    old, curr = config["ratchet"], build_ratchet_from_analyses(analyses, config)
    broken, sp_on = {a.rel_path for a in analyses if a.syntax_error is not None}, config["antiBypass"]["forbidDisableComments"]
    fl = {r: (int(v) if r in broken else min(int(v), int(curr["fileLines"][r]))) for r, v in sorted(old["fileLines"].items()) if r in broken or r in curr["fileLines"]}
    sp = {r: (int(v) if (not sp_on or r in broken) else min(int(v), int(curr["suppressionsByFile"][r]))) for r, v in sorted(old["suppressionsByFile"].items()) if not sp_on or r in broken or r in curr["suppressionsByFile"]}
    fns: dict[str, dict[str, int]] = {}
    for fk, om in sorted(old["functions"].items()):
        if isinstance(om, dict) and fk.split("::", 1)[0] in broken:
            fns[fk] = {k: int(v) for k, v in om.items()}
        elif isinstance(om, dict) and fk in curr["functions"]:
            kept = {m: min(int(om[m]), curr["functions"][fk][m]) for m in _FN_BUDGET_KEY if m in om and m in curr["functions"][fk]}
            if kept:
                fns[fk] = kept
    tightened = {"fileLines": fl, "suppressionsByFile": sp, "functions": fns}
    return tightened, tightened != old


def _v(rule: str, path: str, line: int, msg: str, *, rem: str = "", **extra: Any) -> dict[str, Any]:
    return {"rule": rule, "path": path, "line": line, "message": msg, "remediation": rem or REMEDIATIONS[rule], **extra}


def _import_matches(imp: ImportRef, pat: str) -> bool:
    pat = pat.strip()
    if not pat:
        return False
    if "/" in pat:
        base = pat[:-3] if pat.endswith("/**") else ""
        return any(glob_match(c, pat) or (base and (c == base or c.startswith(base + "/"))) for c in (*imp.resolved_targets, imp.raw_spec))
    return glob_match(imp.raw_spec, pat) if any(c in pat for c in ("*", "?", "{")) else (imp.raw_spec == pat or imp.raw_spec.startswith((pat + ".", pat + "/")))


def _check_patterns(root: Path, rel_files: list[str], by_path: dict[str, FileAnalysis], patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not patterns:
        return []
    violations, compiled = [], [(p, re.compile(str(p["regex"]), re.MULTILINE)) for p in patterns]
    for rel in rel_files:
        hits = [(c, rx) for c, rx in compiled if matches_any_glob(rel, c["globs"]) and not matches_any_glob(rel, c["excludeGlobs"])]
        fa = by_path.get(rel) if hits else None
        raw_txt = (fa.raw_text if fa is not None else _read_text_file(root / rel)) if hits else None
        if raw_txt is None:
            continue
        for c, rx in hits:
            hay = fa.stripped_code if (bool(c.get("scanStrippedCode", True)) and fa is not None and fa.stripped_code is not None) else raw_txt
            nls, pid, rem = [m.start() for m in re.finditer("\n", hay)], str(c.get("id") or "forbidden-pattern"), str(c.get("remediation") or REMEDIATIONS["forbidden_pattern"])
            violations.extend(_v("forbidden_pattern", rel, bisect.bisect_right(nls, m.start()) + 1, f"Forbidden pattern '{pid}' matched in '{rel}' at line {bisect.bisect_right(nls, m.start()) + 1}.", rem=rem, patternId=pid) for m in rx.finditer(hay))
    return violations


def _evaluate_all_rules(root: Path, rel_files: list[str], analyses: list[FileAnalysis], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    violations, py_map = [], {a.rel_path: a for a in analyses if a.language == "python"}
    for idx, rule in enumerate(cfg["layerRules"]):
        rname, rem = str(rule.get("name") or f"layer-rule-{idx}"), str(rule.get("remediation") or REMEDIATIONS["layer_violation"])
        py_hits = [r for r in rel_files if r in py_map and matches_any_glob(r, rule["from"])]
        if not py_hits:
            violations.append(_v("invalid_layer_rule", "code-health.json", 1, f"Layer rule '{rname}' matched 0 Python files.", ruleName=rname))
            continue
        for r in py_hits:
            for imp in py_map[r].imports:
                hit = next((str(fp) for fp in rule["forbid"] if _import_matches(imp, str(fp))), None)
                if hit is not None:
                    violations.append(_v("layer_violation", r, imp.line, f"Layer rule '{rname}' forbids importing '{imp.raw_spec}' (matched '{hit}').", rem=rem, ruleName=rname))

    budgets, ratchet, anti = cfg["budgets"], cfg["ratchet"], cfg["antiBypass"]
    specs = (("lines", "max_function_lines", "lines", "max_function_complexity"), ("params", "max_positional_params", "positional parameters", "max_positional_params"), ("depth", "max_function_depth", "control-flow nesting depth", "max_function_complexity"), ("branches", "max_function_branches", "decision branches", "max_function_complexity"))
    for it in analyses:
        if it.syntax_error is not None:
            violations.append(_v("syntax_error", it.rel_path, it.syntax_error[0], f"Syntax error in '{it.rel_path}' at line {it.syntax_error[0]}: {it.syntax_error[1]}."))
        if not matches_any_glob(it.rel_path, cfg["fileLineExemptGlobs"]):
            lim = max(budgets["maxFileLines"], int(ratchet["fileLines"].get(it.rel_path, 0)))
            if it.lines > lim:
                violations.append(_v("max_file_lines", it.rel_path, 1, f"File '{it.rel_path}' has {it.lines} lines (limit: {lim}).", actual=it.lines, limit=lim))
        if it.language != "python":
            continue
        sl = max(0, int(ratchet["suppressionsByFile"].get(it.rel_path, 0)))
        if anti["forbidDisableComments"] and len(it.suppression_lines) > sl:
            violations.append(_v("suppression_ratchet", it.rel_path, it.suppression_lines[-1], f"File '{it.rel_path}' has {len(it.suppression_lines)} suppressions (ceiling: {sl}).", actual=len(it.suppression_lines), limit=sl))
        if anti["forbidEmptyCatch"]:
            violations.extend(_v("empty_catch", it.rel_path, ln, f"Silent broad empty except in '{it.rel_path}' at line {ln}.") for ln in it.empty_catch_lines)
        for sym, agg in sorted(_group_functions(it.functions).items()):
            re_fn = ratchet["functions"].get(f"{it.rel_path}::{sym}") or {}
            for m, rid, lbl, rem_k in specs:
                flim = max(budgets[_FN_BUDGET_KEY[m]], int(re_fn.get(m, 0)))
                if agg[m] > flim:
                    violations.append(_v(rid, it.rel_path, agg[f"{m}_ln"], f"Function '{sym}' has {agg[m]} {lbl} (limit: {flim}).", rem=REMEDIATIONS[rem_k], symbol=sym, actual=agg[m], limit=flim))
    return violations + _check_patterns(root, rel_files, {a.rel_path: a for a in analyses}, cfg["forbiddenPatterns"])


def _load_cfg(root: Path, config_path: Path | None, config: dict[str, Any] | None, *, require_file: bool, include_untracked: bool) -> tuple[Path, dict[str, Any] | None, dict[str, Any], bool]:
    cfg_p = root / (config_path or "code-health.json")
    if config is not None:
        return cfg_p, None, _merge_config(config), True
    _assert_contained_in_repo(cfg_p, root)
    if cfg_p.is_file():
        parsed = _require_dict(json.loads(cfg_p.read_text(encoding="utf-8-sig")), None, "code-health.json")
        return cfg_p, parsed, _merge_config(parsed), True
    if require_file:
        raise FileNotFoundError(f"Config file not found: {cfg_p}")
    return cfg_p, None, infer_repository_config(root, include_untracked=include_untracked)[0], False


def inspect_repository(repo_root: Path, *, config_path: Path | None = None, config: dict[str, Any] | None = None, include_untracked: bool = False) -> dict[str, Any]:
    root = repo_root.resolve()
    inf_cfg, _ = infer_repository_config(root, include_untracked=include_untracked)
    cfg_p, _, cfg, present = _load_cfg(root, config_path, config, require_file=False, include_untracked=include_untracked)
    rel_files = list_repo_files(root, cfg["ignoreGlobs"], include_untracked=include_untracked)
    analyses = analyze_source_files(root, rel_files)
    langs = sorted({a.language for a in analyses})
    counts, pot = {k: sum(1 for a in analyses if a.language == k) for k in langs}, build_ratchet_from_analyses(analyses, cfg)
    top_fns = sorted([(a.rel_path, fn) for a in analyses for fn in a.functions], key=lambda p: (-p[1].lines, -p[1].branches, p[0], p[1].symbol))[:10]
    return {
        "ok": True, "configPresent": present, "configPath": str(cfg_p), "languages": langs, "fileCounts": counts, "totalSourceFiles": len(analyses),
        "totalRepoFiles": len(rel_files), "suggestedLayerRules": inf_cfg["layerRules"], "suggestedFileLineExemptGlobs": inf_cfg["fileLineExemptGlobs"],
        "metrics": {"totalLines": sum(a.lines for a in analyses), "totalFunctions": sum(len(a.functions) for a in analyses), "suppressionCount": sum(len(a.suppression_lines) for a in analyses), "emptyCatchCount": sum(len(a.empty_catch_lines) for a in analyses), "filesOverLineBudget": len(pot["fileLines"]), "functionsOverBudget": len(pot["functions"])},
        "hotspots": {"largestFiles": [{"path": a.rel_path, "lines": a.lines} for a in sorted(analyses, key=lambda x: (-x.lines, x.rel_path))[:10]], "largestFunctions": [{"path": r, "symbol": f.symbol, "line": f.line, "lines": f.lines, "params": f.params, "depth": f.depth, "branches": f.branches} for r, f in top_fns]},
    }


def init_config(repo_root: Path, *, config_path: Path | None = None, write_ratchet: bool = False, force: bool = False, include_untracked: bool = False) -> dict[str, Any]:
    root, cfg_p = repo_root.resolve(), repo_root.resolve() / (config_path or "code-health.json")
    _assert_contained_in_repo(cfg_p, root)
    if cfg_p.exists() and not force:
        raise FileExistsError(f"Config already exists at {cfg_p} (pass --force to overwrite).")
    cfg, rel_files = infer_repository_config(root, include_untracked=include_untracked)
    if write_ratchet:
        cfg["ratchet"] = build_ratchet_from_analyses(analyze_source_files(root, rel_files), cfg)
    write_json_atomic(cfg_p, cfg, repo_root=root)
    return {"ok": True, "configPath": str(cfg_p), "wroteRatchet": write_ratchet, "config": cfg}


def verify_repository(repo_root: Path, *, config_path: Path | None = None, config: dict[str, Any] | None = None, update_ratchet_down: bool = False, include_untracked: bool = False) -> dict[str, Any]:
    root = repo_root.resolve()
    cfg_p, raw_cfg, cfg, _ = _load_cfg(root, config_path, config, require_file=(config_path is not None), include_untracked=include_untracked)
    rel_files = list_repo_files(root, cfg["ignoreGlobs"], include_untracked=include_untracked)
    analyses = analyze_source_files(root, rel_files)
    violations, updated = _evaluate_all_rules(root, rel_files, analyses, cfg), False
    if update_ratchet_down and raw_cfg is not None and not violations:
        tightened, updated = tighten_ratchet_down(analyses, cfg)
        if updated:
            write_json_atomic(cfg_p, {**raw_cfg, "ratchet": tightened}, repo_root=root)
    return {"ok": not violations, "scannedSourceFiles": len(analyses), "scannedRepoFiles": len(rel_files), "ratchetUpdated": updated, "violationCount": len(violations), "violations": violations}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Python AST architecture/complexity verifier & file-size ratchet.")
    sub = parser.add_subparsers(dest="subcommand", required=True)
    for name in ("inspect", "init", "verify"):
        p = sub.add_parser(name)
        for flag, kw in (("--repo", {"type": Path, "default": Path(".")}), ("--config", {"type": Path, "default": None}), ("--include-untracked", {"action": "store_true"}), ("--json", {"action": "store_true"})):
            p.add_argument(flag, **kw)
        if name == "init":
            p.add_argument("--write-ratchet", action="store_true")
            p.add_argument("--force", action="store_true")
        elif name == "verify":
            p.add_argument("--update-ratchet-down", action="store_true")
    args = parser.parse_args(argv)
    dispatch = {
        "inspect": lambda: inspect_repository(args.repo, config_path=args.config, include_untracked=args.include_untracked),
        "init": lambda: init_config(args.repo, config_path=args.config, write_ratchet=args.write_ratchet, force=args.force, include_untracked=args.include_untracked),
        "verify": lambda: verify_repository(args.repo, config_path=args.config, update_ratchet_down=args.update_ratchet_down, include_untracked=args.include_untracked),
    }
    try:
        res = dispatch[args.subcommand]()
    except (ValueError, FileExistsError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2) if args.json else f"Error: {exc}", file=sys.stdout if args.json else sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.subcommand == "inspect":
        print(f"Languages: {', '.join(res['languages']) or 'none'} | Source files: {res['totalSourceFiles']} | Lines: {res['metrics']['totalLines']}")
    elif args.subcommand == "init":
        print(f"Initialized code health config at {res['configPath']}")
    elif res["ok"]:
        print(f"Code health checks passed ({res['scannedSourceFiles']} source file(s) scanned){' (ratchet tightened)' if res['ratchetUpdated'] else ''}.")
    else:
        print(f"Code health verification failed with {res['violationCount']} violation(s):", file=sys.stderr)
        for v in res["violations"]:
            print(f"  - [{v['rule']}] {v['path']}:{v['line']}: {v['message']}\n    Remediation: {v['remediation']}", file=sys.stderr)
    return 0 if res.get("ok", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
