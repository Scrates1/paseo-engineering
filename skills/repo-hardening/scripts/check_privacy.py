#!/usr/bin/env python3
"""Lightweight working-tree privacy, path-hygiene & plaintext token check (stdlib only, Python 3.8+).

Scope:
- Catches tracked sensitive filenames (excluding public `.pub` keys and `.env.example` templates),
  common high-confidence plaintext credentials/URIs, machine-specific RFC 1918 private IPv4 addresses
  (without false-flagging 4-part versions, document section numbers, or CIDR block specs), and
  developer home directory paths (without false-flagging `/data/...` or container/placeholder users).
- Pair with `gitleaks` in CI whenever full Git commit history secret scanning is required.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SENSITIVE_PATH_RE = re.compile(
    r"(^|/)("
    r"\.env(\.[^/]+)?|"
    r"auth\.json|credentials\.json|secrets\.json|"
    r"authorized_keys|known_hosts(\.old)?|"
    r"id_(rsa|dsa|ecdsa|ed25519)|"
    r"[^/]+\.(pem|key|ppk|p12|pfx|ed25519)"
    r")$",
    re.IGNORECASE,
)

# Built from segments so this scanner file never self-triggers external pattern checks.
PRIVATE_KEY_HEADER_RE = re.compile(
    r"-----" + r"BEGIN (?:(?:OPENSSH|RSA|DSA|EC|ENCRYPTED|PGP) )?PRIVATE KEY(?: BLOCK)?-----"
)
TOKEN_PATTERNS = [
    ("private_key_header", PRIVATE_KEY_HEADER_RE),
    ("openai_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("stripe_live_key", re.compile(r"\bsk" + r"_live_[0-9A-Za-z]{20,}\b")),
    ("github_token", re.compile(r"\bgh" + r"[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub" + r"_pat_[A-Za-z0-9_]{20,}\b")),
    ("gitlab_token", re.compile(r"\bgl" + r"pat-[A-Za-z0-9_-]{12,}\b")),
    ("slack_token", re.compile(r"\bxox" + r"[baprs]-[0-9A-Za-z-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
]
HARDCODED_PASSWORD_RE = re.compile(
    r"""\bpassword\s*(?::=|:|=(?!=))\s*["']([^"'\s]{4,})["']""",
    re.IGNORECASE,
)
CREDENTIAL_URI_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://([^/\s:@\"']*):([^/\s@\"']+)@",
    re.IGNORECASE,
)
_TEMPLATE_SECRET_RE = re.compile(
    r"(?:"
    r"\$\{[^}]+\}|^\$[A-Za-z_][A-Za-z0-9_]*$|"
    r"\{\{?[^}]+\}?\}|<[^>]+>|"
    r"%\([^)]+\)s|^%[A-Za-z_][A-Za-z0-9_]*%$|"
    r"^\*+$|\*{3,}"
    r")"
)
_PLACEHOLDER_PASSWORDS = {
    "password", "passwd", "pass", "pwd", "secret", "token", "changeme", "change-me",
    "replace_me", "replace-me", "your_password", "your-password", "example", "dummy",
    "placeholder", "redacted", "none", "null", "true", "false", "string", "text",
    "required", "optional", "default", "xxx", "xxxx",
}
_LOCAL_SERVICE_DEFAULTS = {
    "postgres", "mysql", "mariadb", "redis", "mongo", "mongodb", "guest", "root", "admin", "user", "test", "dev", "app",
}

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
PRIVATE_IPV4_RE = re.compile(
    r"(?<![0-9A-Za-z_.])("
    rf"10\.(?:{_OCTET}\.){{2}}{_OCTET}|"
    rf"192\.168\.{_OCTET}\.{_OCTET}|"
    rf"172\.(?:1[6-9]|2\d|3[01])\.{_OCTET}\.{_OCTET}"
    r")(?![0-9.])"
)
_DOC_SECTION_OR_VERSION_PREFIX_RE = re.compile(
    r"(?:version|ver|release|section|sec|chapter|chap|clause|§)\s*$",
    re.IGNORECASE,
)
_RFC1918_CIDR_BASES = {
    ("10." + "0.0.0", "/8"),
    ("172." + "16.0.0", "/12"),
    ("192." + "168.0.0", "/16"),
}

_SAFE_HOME_USERS = (
    r"Shared|Public|Default|Default User|All Users|Administrator|ContainerAdministrator|"
    r"WDAGUtilityAccount|runner|runneradmin|RUNNER~\d+|developer|user|username|example|test|demo|"
    r"node|nonroot|nobody|app|appuser|ubuntu|debian|alpine|git|docker"
)
POSIX_HOME_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])/(?:Users|home)/"
    rf"(?!(?:{_SAFE_HOME_USERS})/)"
    r"[A-Za-z0-9][A-Za-z0-9._-]*/"
)
WIN_HOME_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]:(?:\\+|/)Users(?:\\+|/)"
    rf"(?!(?:{_SAFE_HOME_USERS})(?:\\+|/))"
    r"[A-Za-z0-9][A-Za-z0-9._-]*(?:\\+|/)"
)

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf",
    ".zip", ".tar", ".gz", ".7z", ".exe", ".dll", ".so", ".dylib",
    ".woff", ".woff2", ".ttf", ".eot", ".pyc", ".pyo",
}

SAFE_TEMPLATE_FILENAMES = {
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.defaults",
}

SKIPPED_WALK_DIRS = {".git", "node_modules", "dist", "build", "target", "__pycache__", ".venv", "venv"}


def _is_placeholder_secret(secret: str) -> bool:
    val = secret.strip()
    if not val or _TEMPLATE_SECRET_RE.search(val):
        return True
    if any("\u4e00" <= ch <= "\u9fff" for ch in val):
        return True
    return val.lower() in _PLACEHOLDER_PASSWORDS


def _has_hardcoded_password(line: str) -> bool:
    return any(not _is_placeholder_secret(m.group(1)) for m in HARDCODED_PASSWORD_RE.finditer(line))


def _has_live_credential_uri(line: str) -> bool:
    for match in CREDENTIAL_URI_RE.finditer(line):
        user, pwd = match.group(1).strip(), match.group(2).strip()
        if _is_placeholder_secret(pwd):
            continue
        if user.lower() == pwd.lower() and pwd.lower() in _LOCAL_SERVICE_DEFAULTS:
            continue
        return True
    return False


def _has_private_ipv4(line: str) -> bool:
    for match in PRIVATE_IPV4_RE.finditer(line):
        ip_str = match.group(1)
        tail = line[match.end() :]
        if any(ip_str == base and tail.startswith(mask) for base, mask in _RFC1918_CIDR_BASES):
            continue
        if ip_str.startswith("10.") and _DOC_SECTION_OR_VERSION_PREFIX_RE.search(line[: match.start()]):
            continue
        return True
    return False


def _is_contained_regular_file(path: Path, repo_root: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        resolved_root = repo_root.resolve()
        cur = path.parent
        while cur != resolved_root and cur.parent != cur:
            if cur.is_symlink():
                return False
            cur = cur.parent
        resolved_file = path.resolve()
        return resolved_file == resolved_root or resolved_root in resolved_file.parents
    except OSError:
        return False


def list_target_files(repo_root: Path, include_untracked: bool) -> list[str]:
    repo_root = repo_root.resolve()
    has_own_git = (repo_root / ".git").exists()
    tracked = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z", "--cached"],
        capture_output=True, text=True, encoding="utf-8", errors="surrogateescape", check=False,
    )
    if tracked.returncode == 0 and (has_own_git or bool(tracked.stdout.strip("\0"))):
        entries = list(tracked.stdout.split("\0"))
        if include_untracked:
            others = subprocess.run(
                ["git", "-C", str(repo_root), "ls-files", "-z", "--others", "--exclude-standard"],
                capture_output=True, text=True, encoding="utf-8", errors="surrogateescape", check=False,
            )
            if others.returncode == 0:
                entries.extend(others.stdout.split("\0"))
        seen: set[str] = set()
        ordered: list[str] = []
        for entry in entries:
            if entry and entry not in seen:
                seen.add(entry)
                ordered.append(entry)
        return ordered

    files: list[str] = []
    for path in repo_root.rglob("*"):
        try:
            rel_parts = path.relative_to(repo_root).parts
        except ValueError:
            continue
        if any(part in SKIPPED_WALK_DIRS for part in rel_parts):
            continue
        if _is_contained_regular_file(path, repo_root):
            files.append(path.relative_to(repo_root).as_posix())
    return sorted(files)


def _decode_text_bytes(raw_bytes: bytes) -> str | None:
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16", errors="ignore")
    if b"\x00" in raw_bytes[:4096]:
        return None
    return raw_bytes.decode("utf-8", errors="ignore")


def scan_repository(
    repo_root: Path,
    *,
    include_untracked: bool = False,
    allow_private_ips: bool = False,
    allow_home_paths: bool = False,
    exclude_paths: set[str] | None = None,
) -> dict:
    repo_root = repo_root.resolve()
    user_excludes: set[str] = set()
    for raw_exclude in exclude_paths or set():
        cleaned = raw_exclude.strip().replace("\\", "/")
        while cleaned.startswith("./"):
            cleaned = cleaned[2:]
        if cleaned:
            user_excludes.add(cleaned)

    findings: list[dict] = []
    rel_files = list_target_files(repo_root, include_untracked=include_untracked)

    for rel in rel_files:
        norm_rel = rel.replace("\\", "/")
        if norm_rel in user_excludes:
            continue

        is_safe_template = Path(norm_rel).name.lower() in SAFE_TEMPLATE_FILENAMES
        if not is_safe_template and SENSITIVE_PATH_RE.search(norm_rel):
            findings.append({
                "path": norm_rel,
                "line": 0,
                "rule": "sensitive_path",
                "detail": f"Sensitive file path tracked in repository: {norm_rel}",
            })
            continue

        full_path = repo_root / norm_rel
        if not _is_contained_regular_file(full_path, repo_root) or full_path.suffix.lower() in BINARY_EXTENSIONS:
            continue
        try:
            text = _decode_text_bytes(full_path.read_bytes())
        except OSError:
            continue
        if text is None:
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            for rule_name, pattern in TOKEN_PATTERNS:
                if pattern.search(line):
                    findings.append({
                        "path": norm_rel,
                        "line": lineno,
                        "rule": rule_name,
                        "detail": f"Matched {rule_name} pattern.",
                    })
            if _has_hardcoded_password(line):
                findings.append({
                    "path": norm_rel,
                    "line": lineno,
                    "rule": "hardcoded_password",
                    "detail": "Matched hardcoded_password pattern.",
                })
            if _has_live_credential_uri(line):
                findings.append({
                    "path": norm_rel,
                    "line": lineno,
                    "rule": "credential_uri",
                    "detail": "Matched credential_uri pattern.",
                })
            if not allow_private_ips and _has_private_ipv4(line):
                findings.append({
                    "path": norm_rel,
                    "line": lineno,
                    "rule": "private_ipv4",
                    "detail": "Possible machine-specific RFC 1918 private IPv4 address (use RFC 5737 doc IPs instead).",
                })
            if not allow_home_paths and (POSIX_HOME_PATH_RE.search(line) or WIN_HOME_PATH_RE.search(line)):
                findings.append({
                    "path": norm_rel,
                    "line": lineno,
                    "rule": "absolute_home_path",
                    "detail": "Absolute developer home/user path detected.",
                })

    return {
        "ok": len(findings) == 0,
        "scannedFiles": len(rel_files),
        "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan a repository for tracked sensitive files, plaintext tokens, private IPv4s, and home paths.",
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory (default: .)")
    parser.add_argument("--include-untracked", action="store_true", help="Also scan untracked non-ignored files")
    parser.add_argument("--allow-private-ips", action="store_true", help="Do not flag RFC 1918 private IPv4 addresses")
    parser.add_argument("--allow-home-paths", action="store_true", help="Do not flag absolute developer home paths")
    parser.add_argument("--exclude", action="append", default=[], help="Relative file path to exclude (repeatable)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    result = scan_repository(
        args.repo.resolve(),
        include_untracked=args.include_untracked,
        allow_private_ips=args.allow_private_ips,
        allow_home_paths=args.allow_home_paths,
        exclude_paths=set(args.exclude),
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result["ok"]:
        print(f"Privacy checks passed ({result['scannedFiles']} file(s) scanned).")
    else:
        print(f"Privacy checks failed with {len(result['findings'])} finding(s):", file=sys.stderr)
        for item in result["findings"]:
            loc = f"{item['path']}:{item['line']}" if item["line"] > 0 else item["path"]
            print(f"  - [{item['rule']}] {loc}: {item['detail']}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
