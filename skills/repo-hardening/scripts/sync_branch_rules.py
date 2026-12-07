#!/usr/bin/env python3
"""Universal CI workflow security auditor & idempotent two-layer branch protection engine (stdlib only, Python 3.8+).

Subcommands:
- `audit`: Deterministic local CI & governance gate (verifies 40-char Action commit SHAs, `persist-credentials: false`,
  least-privilege `permissions: contents: read`, `timeout-minutes`, non-cancelling release concurrency, and governance baseline).
- `inspect`: Detects Git host (GitHub / GitLab / Gitea / custom), default branch, and PR-eligible required status checks
  (automatically excluding `push`-only deploy/release jobs and `paths:`-filtered partial workflows to prevent PR deadlocks).
- `apply`: Verifies live green check-runs on GitHub first (expanding matrix job names and binding `github-actions` `app_id=15368`),
  then idempotently creates or updates two layered GitHub Rulesets on `~DEFAULT_BRANCH`:
    1) Zero-bypass safety lock (`deletion` + `non_fast_forward` — blocks `git push -f` even from admin terminals/agents).
    2) PR & CI status checks gate (`--mode solo` grants Repository Admin fast-forward bypass; `--mode team` enforces strict PR review).
  Degrades gracefully to an exact host-specific manual checklist on GitLab/Gitea, missing admin scopes, or GitHub Free private repos.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

GITHUB_ACTIONS_APP_ID = 15368
REPOSITORY_ADMIN_ROLE_ID = 5

SAFETY_RULESET_NAME = "Main safety lock (no force-push or deletion)"
CI_RULESET_NAME = "Main PR & CI status checks"

SHA_PIN_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
USES_LINE_RE = re.compile(r"^\s*(?:-\s*)?uses\s*:\s*([^\s#]+)")
EXPR_RE = re.compile(r"\$\{\{.*?\}\}")

KNOWN_NON_PR_CHECK_NAMES = {
    "Dependabot",
    "build",
    "deploy",
    "report-build-status",
    "pages build and deployment",
    "pages-build-deployment",
}


# ---------------------------------------------------------------------------
# Git & Host Discovery Helpers
# ---------------------------------------------------------------------------

def _run_git(repo_root: Path, *args: str) -> tuple[int, str]:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return res.returncode, (res.stdout or "").strip()
    except OSError:
        return 1, ""


def parse_git_remote_url(remote_url: str) -> dict[str, str]:
    url = (remote_url or "").strip()
    if not url:
        return {"host": "", "provider": "none", "repoSlug": "", "remoteUrl": ""}

    host = ""
    slug = ""
    m_ssh = re.match(r"^(?:ssh://)?(?:[^@/\s]+@)?([A-Za-z0-9.-]+)(?::\d+)?[:/](.+?)(?:\.git)?/?$", url)
    m_http = re.match(r"^https?://(?:[^@/\s]+@)?([A-Za-z0-9.-]+(?::\d+)?)/(.+?)(?:\.git)?/?$", url)
    if m_http:
        host = m_http.group(1).lower()
        slug = m_http.group(2).strip("/")
    elif m_ssh and "://" not in url:
        host = m_ssh.group(1).lower()
        slug = m_ssh.group(2).strip("/")
    elif m_ssh:
        host = m_ssh.group(1).lower()
        slug = m_ssh.group(2).strip("/")

    host_no_port = host.split(":", 1)[0]
    if host_no_port == "github.com" or "github" in host_no_port:
        provider = "github"
    elif host_no_port == "gitlab.com" or "gitlab" in host_no_port:
        provider = "gitlab"
    elif any(k in host_no_port for k in ("gitea", "forgejo", "codeberg.org")):
        provider = "gitea"
    elif "bitbucket" in host_no_port:
        provider = "bitbucket"
    elif host_no_port:
        provider = "other"
    else:
        provider = "none"

    return {
        "host": host_no_port,
        "provider": provider,
        "repoSlug": slug,
        "remoteUrl": url,
    }


def detect_default_branch(repo_root: Path, remote_name: str = "origin") -> str:
    rc, sym = _run_git(repo_root, "symbolic-ref", "--quiet", f"refs/remotes/{remote_name}/HEAD")
    prefix = f"refs/remotes/{remote_name}/"
    if rc == 0 and sym.startswith(prefix):
        branch = sym[len(prefix) :].strip()
        if branch:
            return branch
    rc_h, cur = _run_git(repo_root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if rc_h == 0 and cur in ("main", "master", "trunk"):
        return cur
    return "main"


def detect_head_sha(repo_root: Path, ref: str = "HEAD") -> str:
    rc, sha = _run_git(repo_root, "rev-parse", "--verify", ref)
    if rc == 0 and re.match(r"^[0-9a-f]{40}$", sha):
        return sha
    return ""


# ---------------------------------------------------------------------------
# Indentation-Aware GitHub Actions Workflow Parser & Anti-Deadlock Analyzer
# ---------------------------------------------------------------------------

def _strip_yaml_comment(line: str) -> str:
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
            elif ch == "#" and (idx == 0 or line[idx - 1] in (" ", "\t")):
                return line[:idx]
    return line


def _unquote_yaml_scalar(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def _parse_inline_list_or_scalar(raw: str) -> list[str]:
    s = raw.strip()
    if not s:
        return []
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1]
        return [_unquote_yaml_scalar(part) for part in inner.split(",") if _unquote_yaml_scalar(part)]
    return [_unquote_yaml_scalar(s)]


def parse_workflow_file(wf_path: Path, repo_root: Path, default_branch: str = "main") -> dict[str, Any]:
    raw_text = wf_path.read_text(encoding="utf-8-sig")
    rel_posix = wf_path.relative_to(repo_root).as_posix()
    lines = raw_text.replace("\r\n", "\n").split("\n")

    workflow_name = wf_path.stem
    has_top_contents_read = False
    top_cancel_in_progress_true = False

    triggers: set[str] = set()
    pr_branches: list[str] = []
    pr_has_path_filter = False
    push_tags_only = False
    has_tag_push = False

    jobs: list[dict[str, Any]] = []
    uses_entries: list[dict[str, Any]] = []

    top_section = ""
    on_event = ""
    on_event_indent = -1
    on_subkey = ""
    on_subkey_indent = -1

    current_job: dict[str, Any] | None = None
    job_indent: int | None = None
    in_job_steps = False
    steps_indent = -1
    current_step_is_checkout = False
    current_step_indent = -1
    current_checkout_persists_false = False
    checkout_step_records: list[dict[str, Any]] = []

    def _flush_checkout_step() -> None:
        nonlocal current_step_is_checkout, current_checkout_persists_false
        if current_step_is_checkout:
            checkout_step_records.append({
                "jobId": current_job["id"] if current_job else "",
                "persistCredentialsFalse": current_checkout_persists_false,
            })
        current_step_is_checkout = False
        current_checkout_persists_false = False

    for lineno, raw_line in enumerate(lines, start=1):
        cleaned = _strip_yaml_comment(raw_line)
        stripped = cleaned.strip()
        if not stripped or stripped in ("---", "..."):
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))

        # Track step boundaries for actions/checkout persist-credentials check
        if current_step_is_checkout and indent <= current_step_indent and stripped.startswith("- "):
            _flush_checkout_step()
        elif current_step_is_checkout and indent < current_step_indent:
            _flush_checkout_step()

        # Top-level keys (indent == 0)
        if indent == 0 and not stripped.startswith("-"):
            _flush_checkout_step()
            in_job_steps = False
            m_top = re.match(r'^([A-Za-z0-9_-]+|"[A-Za-z0-9_-]+"|\'[A-Za-z0-9_-]+\')\s*:\s*(.*)$', stripped)
            if m_top:
                tkey = _unquote_yaml_scalar(m_top.group(1))
                tval = m_top.group(2).strip()
                top_section = tkey
                on_event = ""
                on_subkey = ""
                if tkey == "name" and tval:
                    workflow_name = _unquote_yaml_scalar(tval)
                elif tkey == "on" and tval:
                    for ev in _parse_inline_list_or_scalar(tval):
                        triggers.add(ev)
                elif tkey == "permissions" and tval in ("read-all", "{}"):
                    has_top_contents_read = True
                continue

        if top_section == "permissions" and indent > 0:
            m_perm = re.match(r"^contents\s*:\s*(\S+)$", stripped)
            if m_perm and _unquote_yaml_scalar(m_perm.group(1)) in ("read", "none"):
                has_top_contents_read = True

        elif top_section == "concurrency" and indent > 0:
            m_cip = re.match(r"^cancel-in-progress\s*:\s*(.+)$", stripped)
            if m_cip and _unquote_yaml_scalar(m_cip.group(1)).lower() == "true":
                top_cancel_in_progress_true = True

        elif top_section == "on" and (indent > 0 or stripped.startswith("- ")):
            if stripped.startswith("- ") and not on_event:
                triggers.add(_unquote_yaml_scalar(stripped[2:]))
                continue
            if not stripped.startswith("- ") and (on_event_indent == -1 or indent <= on_event_indent):
                m_ev = re.match(r"^([A-Za-z0-9_]+)\s*:(?:\s*(.*))?$", stripped)
                if m_ev:
                    on_event = m_ev.group(1)
                    on_event_indent = indent
                    on_subkey = ""
                    on_subkey_indent = -1
                    triggers.add(on_event)
                    continue
            if on_event and indent > on_event_indent:
                if not stripped.startswith("- ") and (on_subkey_indent == -1 or indent <= on_subkey_indent):
                    m_sub = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", stripped)
                    if m_sub:
                        on_subkey = m_sub.group(1)
                        on_subkey_indent = indent
                        subval = m_sub.group(2).strip()
                        if on_event in ("pull_request", "pull_request_target"):
                            if on_subkey in ("paths", "paths-ignore"):
                                pr_has_path_filter = True
                            elif on_subkey == "branches" and subval:
                                pr_branches.extend(_parse_inline_list_or_scalar(subval))
                        elif on_event == "push":
                            if on_subkey == "tags":
                                has_tag_push = True
                        continue
                if on_subkey and indent >= on_subkey_indent and stripped.startswith("- "):
                    item_val = _unquote_yaml_scalar(stripped[2:])
                    if on_event in ("pull_request", "pull_request_target") and on_subkey == "branches":
                        pr_branches.append(item_val)
                    elif on_event == "push" and on_subkey == "tags":
                        has_tag_push = True

        elif top_section == "jobs" and indent > 0:
            if job_indent is None and not stripped.startswith("-"):
                job_indent = indent
            if job_indent is not None and indent == job_indent and not stripped.startswith("-"):
                _flush_checkout_step()
                in_job_steps = False
                m_job = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*$", stripped)
                if m_job:
                    jid = m_job.group(1)
                    current_job = {
                        "id": jid,
                        "name": jid,
                        "explicitName": False,
                        "hasTimeout": False,
                        "hasMatrix": False,
                        "hasDynamicName": False,
                        "isReusableCall": False,
                    }
                    jobs.append(current_job)
                continue

            if current_job is not None and job_indent is not None and indent > job_indent:
                child_indent = job_indent + 2
                if indent <= child_indent + 1 and not stripped.startswith("-"):
                    _flush_checkout_step()
                    in_job_steps = False
                    m_jprop = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", stripped)
                    if m_jprop:
                        pkey = m_jprop.group(1)
                        pval = m_jprop.group(2).strip()
                        if pkey == "name" and pval:
                            unq = _unquote_yaml_scalar(pval)
                            current_job["name"] = unq
                            current_job["explicitName"] = True
                            if EXPR_RE.search(unq):
                                current_job["hasDynamicName"] = True
                        elif pkey == "timeout-minutes" and pval:
                            current_job["hasTimeout"] = True
                        elif pkey == "steps":
                            in_job_steps = True
                            steps_indent = indent
                        elif pkey == "uses" and pval:
                            current_job["isReusableCall"] = True
                            ref = _unquote_yaml_scalar(pval)
                            uses_entries.append({"line": lineno, "ref": ref, "jobId": current_job["id"]})

                if re.match(r"^matrix\s*:", stripped):
                    current_job["hasMatrix"] = True

                if in_job_steps and (indent > steps_indent or (indent == steps_indent and stripped.startswith("- "))):
                    m_use = USES_LINE_RE.match(cleaned)
                    if m_use:
                        if stripped.startswith("- "):
                            _flush_checkout_step()
                            current_step_indent = indent
                        ref = _unquote_yaml_scalar(m_use.group(1))
                        uses_entries.append({"line": lineno, "ref": ref, "jobId": current_job["id"]})
                        if ref.startswith("actions/checkout@") or ref == "actions/checkout":
                            current_step_is_checkout = True
                            if not stripped.startswith("- ") and current_step_indent < 0:
                                current_step_indent = max(steps_indent, indent - 2)
                    elif stripped.startswith("- ") and indent <= (current_step_indent if current_step_indent > 0 else indent):
                        _flush_checkout_step()
                        current_step_indent = indent

                    if current_step_is_checkout:
                        m_pc = re.match(r"^persist-credentials\s*:\s*(\S+)$", stripped)
                        if m_pc and _unquote_yaml_scalar(m_pc.group(1)).lower() == "false":
                            current_checkout_persists_false = True

    _flush_checkout_step()

    if "push" in triggers and len(triggers) == 1 and has_tag_push:
        push_tags_only = True

    pr_triggered = bool(triggers & {"pull_request", "pull_request_target", "merge_group"})
    pr_targets_default = True
    if pr_triggered and pr_branches:
        pr_targets_default = any(
            b in (default_branch, "*", "**") or fnmatch_branch(default_branch, b)
            for b in pr_branches
        )

    eligible_for_required_checks = pr_triggered and pr_targets_default and not pr_has_path_filter

    return {
        "path": rel_posix,
        "name": workflow_name,
        "triggers": sorted(triggers),
        "prTriggered": pr_triggered,
        "prTargetsDefaultBranch": pr_targets_default,
        "prHasPathFilter": pr_has_path_filter,
        "pushTagsOnly": push_tags_only,
        "hasTagPush": has_tag_push,
        "eligibleForRequiredChecks": eligible_for_required_checks,
        "hasTopContentsRead": has_top_contents_read,
        "topCancelInProgressTrue": top_cancel_in_progress_true,
        "jobs": jobs,
        "uses": uses_entries,
        "checkoutSteps": checkout_step_records,
    }


def fnmatch_branch(branch: str, pattern: str) -> bool:
    regex = "^" + re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*") + "$"
    return bool(re.match(regex, branch))


# ---------------------------------------------------------------------------
# Repository Workflow & Governance Security Audit (`audit` + `inspect`)
# ---------------------------------------------------------------------------

def audit_repository_hardening(
    repo_root: Path,
    *,
    require_governance_files: bool = True,
    remote_name: str = "origin",
) -> dict[str, Any]:
    repo_root = repo_root.resolve()
    default_branch = detect_default_branch(repo_root, remote_name=remote_name)
    _, raw_remote = _run_git(repo_root, "config", "--get", f"remote.{remote_name}.url")
    remote_info = parse_git_remote_url(raw_remote)

    findings: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    governance_status: dict[str, bool] = {}
    required_gov = [
        "AGENTS.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        ".editorconfig",
        ".gitattributes",
        ".github/CODEOWNERS",
        ".github/dependabot.yml",
    ]
    for rel in required_gov:
        exists = (repo_root / rel).is_file()
        governance_status[rel] = exists
        if require_governance_files and not exists:
            findings.append({
                "rule": "missing_governance_file",
                "path": rel,
                "line": 0,
                "message": f"Missing recommended governance/hygiene file: {rel}",
            })

    wf_dir = repo_root / ".github" / "workflows"
    wf_paths = sorted(
        [p for p in wf_dir.glob("*") if p.is_file() and p.suffix in (".yml", ".yaml")]
    ) if wf_dir.is_dir() else []

    parsed_workflows: list[dict[str, Any]] = []
    candidate_checks: list[dict[str, Any]] = []
    skipped_workflows: list[dict[str, str]] = []

    for wf_path in wf_paths:
        wf = parse_workflow_file(wf_path, repo_root, default_branch=default_branch)
        parsed_workflows.append(wf)

        if not wf["hasTopContentsRead"]:
            findings.append({
                "rule": "missing_least_privilege_permissions",
                "path": wf["path"],
                "line": 1,
                "message": "Workflow must declare top-level 'permissions: contents: read'.",
            })

        if (wf["pushTagsOnly"] or wf["hasTagPush"]) and wf["topCancelInProgressTrue"]:
            findings.append({
                "rule": "unsafe_release_cancel_in_progress",
                "path": wf["path"],
                "line": 1,
                "message": "Tag/release workflow must never set 'cancel-in-progress: true' (risks half-published releases).",
            })

        for use_item in wf["uses"]:
            ref = use_item["ref"]
            if ref.startswith(("./", "docker://")):
                continue
            if not SHA_PIN_RE.match(ref):
                findings.append({
                    "rule": "unpinned_github_action",
                    "path": wf["path"],
                    "line": use_item["line"],
                    "message": f"Third-party Action '{ref}' must be pinned to a full 40-char lowercase hex commit SHA.",
                })

        for co in wf["checkoutSteps"]:
            if not co["persistCredentialsFalse"]:
                findings.append({
                    "rule": "checkout_persist_credentials",
                    "path": wf["path"],
                    "line": 1,
                    "message": f"actions/checkout in job '{co['jobId']}' should set 'persist-credentials: false'.",
                })

        for job in wf["jobs"]:
            if not job["isReusableCall"] and not job["hasTimeout"]:
                findings.append({
                    "rule": "missing_job_timeout",
                    "path": wf["path"],
                    "line": 1,
                    "message": f"Job '{job['id']}' in {wf['path']} is missing 'timeout-minutes'.",
                })

        if wf["eligibleForRequiredChecks"]:
            for job in wf["jobs"]:
                needs_live_expansion = bool(job["hasMatrix"] or job["hasDynamicName"])
                candidate_checks.append({
                    "workflow": wf["path"],
                    "jobId": job["id"],
                    "name": job["name"],
                    "needsLiveMatrixExpansion": needs_live_expansion,
                })
                if needs_live_expansion:
                    warnings.append({
                        "rule": "matrix_or_dynamic_job_name",
                        "path": wf["path"],
                        "message": (
                            f"Job '{job['id']}' ('{job['name']}') uses matrix/expression naming; "
                            "resolve expanded check-run names from live GitHub API before locking."
                        ),
                    })
        else:
            if not wf["prTriggered"]:
                reason = f"Triggers on {wf['triggers']} only (not pull_request); excluded to prevent PR deadlock."
            elif not wf["prTargetsDefaultBranch"]:
                reason = f"pull_request branch filter excludes '{default_branch}'; excluded to prevent PR deadlock."
            else:
                reason = "pull_request uses paths/paths-ignore filter; excluded so non-matching PRs never deadlock."
            skipped_workflows.append({"workflow": wf["path"], "reason": reason})

    if (repo_root / ".github" / "dependabot.yml").is_file():
        dep_txt = (repo_root / ".github" / "dependabot.yml").read_text(encoding="utf-8-sig")
        if "github-actions" not in dep_txt and wf_paths:
            findings.append({
                "rule": "missing_dependabot_github_actions",
                "path": ".github/dependabot.yml",
                "line": 1,
                "message": ".github/dependabot.yml should include package-ecosystem: 'github-actions'.",
            })

    return {
        "ok": len(findings) == 0,
        "repo": str(repo_root),
        "defaultBranch": default_branch,
        "headSha": detect_head_sha(repo_root),
        "remote": remote_info,
        "governance": governance_status,
        "workflows": parsed_workflows,
        "candidateRequiredChecks": candidate_checks,
        "excludedWorkflows": skipped_workflows,
        "findings": findings,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# GitHub API Client & Sanctioned Credential Discovery (Zero Token Echo)
# ---------------------------------------------------------------------------

def resolve_github_token(host: str = "github.com") -> str:
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val

    gh_bin = shutil.which("gh")
    if gh_bin:
        try:
            res = subprocess.run(
                [gh_bin, "auth", "token", "--hostname", host],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass

    try:
        res = subprocess.run(
            ["git", "credential", "fill"],
            input=f"protocol=https\nhost={host}\n\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
        if res.returncode == 0:
            creds = dict(
                line.split("=", 1)
                for line in res.stdout.splitlines()
                if "=" in line
            )
            pwd = creds.get("password", "").strip()
            if pwd:
                return pwd
    except (OSError, subprocess.TimeoutExpired):
        pass

    return ""


def _redact_text(text: str) -> str:
    cleaned = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._-]+", r"\1[REDACTED]", text or "")
    cleaned = re.sub(r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{10,})\b", "[REDACTED]", cleaned)
    cleaned = re.sub(r"(https?://)[^/@\s]+@", r"\1[REDACTED]@", cleaned)
    return cleaned


def github_api_request(
    method: str,
    path: str,
    *,
    token: str = "",
    api_base: str = "https://api.github.com",
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    url = f"{api_base.rstrip('/')}/{path.lstrip('/')}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "paseo-repo-hardening",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(err_raw) if err_raw else {}
        except ValueError:
            parsed = {"message": _redact_text(err_raw[:300])}
        return exc.code, parsed
    except urllib.error.URLError as exc:
        return 0, {"message": _redact_text(str(exc.reason))}


# ---------------------------------------------------------------------------
# Live Check-Run Resolution & Two-Layer Ruleset Builder
# ---------------------------------------------------------------------------

def resolve_and_verify_live_checks(
    *,
    repo_slug: str,
    ref: str,
    audit_report: dict[str, Any],
    explicit_checks: list[str] | None = None,
    token: str = "",
    api_base: str = "https://api.github.com",
    api_caller: Any = github_api_request,
) -> dict[str, Any]:
    """Resolve exact check names (including matrix expansions) and verify green status on ref."""
    eligible_wf_paths = {
        wf["path"] for wf in audit_report["workflows"] if wf["eligibleForRequiredChecks"]
    }
    static_candidates = audit_report["candidateRequiredChecks"]

    encoded_ref = urllib.parse.quote(ref, safe="")
    st_cr, cr_data = api_caller(
        "GET",
        f"/repos/{repo_slug}/commits/{encoded_ref}/check-runs?per_page=100",
        token=token,
        api_base=api_base,
    )
    if st_cr != 200 or not isinstance(cr_data, dict):
        msg = cr_data.get("message", f"HTTP {st_cr}") if isinstance(cr_data, dict) else f"HTTP {st_cr}"
        return {
            "ok": False,
            "error": f"Unable to query check-runs on '{ref}': {_redact_text(str(msg))}",
            "checks": [],
            "failedOrMissing": [],
        }

    live_runs = cr_data.get("check_runs") or []
    by_name: dict[str, dict[str, Any]] = {}
    for cr in live_runs:
        name = str(cr.get("name") or "").strip()
        if not name:
            continue
        app_id = (cr.get("app") or {}).get("id")
        by_name[name] = {
            "name": name,
            "status": cr.get("status"),
            "conclusion": cr.get("conclusion"),
            "appId": app_id,
        }

    resolved_names: list[str] = []
    if explicit_checks:
        resolved_names = [c.strip() for c in explicit_checks if c.strip()]
    else:
        has_dynamic = any(c["needsLiveMatrixExpansion"] for c in static_candidates)
        matched_from_wf_runs = False
        if has_dynamic and eligible_wf_paths:
            st_wr, wr_data = api_caller(
                "GET",
                f"/repos/{repo_slug}/actions/runs?head_sha={encoded_ref}&per_page=50",
                token=token,
                api_base=api_base,
            )
            if st_wr == 200 and isinstance(wr_data, dict):
                for run in wr_data.get("workflow_runs") or []:
                    if run.get("path") in eligible_wf_paths:
                        run_id = run.get("id")
                        st_j, j_data = api_caller(
                            "GET",
                            f"/repos/{repo_slug}/actions/runs/{run_id}/jobs?per_page=100",
                            token=token,
                            api_base=api_base,
                        )
                        if st_j == 200 and isinstance(j_data, dict):
                            for job_obj in j_data.get("jobs") or []:
                                jname = str(job_obj.get("name") or "").strip()
                                if jname and jname not in KNOWN_NON_PR_CHECK_NAMES and jname not in resolved_names:
                                    resolved_names.append(jname)
                            matched_from_wf_runs = bool(resolved_names)

        if not matched_from_wf_runs:
            for cand in static_candidates:
                if not cand["needsLiveMatrixExpansion"]:
                    if cand["name"] not in resolved_names:
                        resolved_names.append(cand["name"])
                else:
                    prefix = cand["name"].split("${{", 1)[0].strip().rstrip("(- ")
                    for live_name, meta in sorted(by_name.items()):
                        if live_name in KNOWN_NON_PR_CHECK_NAMES:
                            continue
                        if meta.get("appId") == GITHUB_ACTIONS_APP_ID and (
                            not prefix or live_name.startswith(prefix)
                        ):
                            if live_name not in resolved_names:
                                resolved_names.append(live_name)

    checks_out: list[dict[str, Any]] = []
    failed_or_missing: list[str] = []
    for cname in resolved_names:
        live = by_name.get(cname)
        if not live:
            failed_or_missing.append(f"'{cname}' (not found in check-runs for {ref})")
            checks_out.append({"context": cname, "integration_id": GITHUB_ACTIONS_APP_ID})
            continue
        if live["status"] != "completed" or live["conclusion"] not in ("success", "skipped", "neutral"):
            failed_or_missing.append(
                f"'{cname}' (status={live['status']}, conclusion={live['conclusion']})"
            )
        app_id = live["appId"] if isinstance(live.get("appId"), int) else GITHUB_ACTIONS_APP_ID
        checks_out.append({"context": cname, "integration_id": app_id})

    return {
        "ok": len(failed_or_missing) == 0,
        "error": (
            "Refusing to lock unverified or failing CI checks: " + "; ".join(failed_or_missing)
            if failed_or_missing
            else ""
        ),
        "checks": checks_out,
        "failedOrMissing": failed_or_missing,
    }


def build_two_layer_rulesets(
    *,
    mode: str,
    required_checks: list[dict[str, Any]],
    approvals: int | None = None,
    has_codeowners: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if mode not in ("solo", "team"):
        raise ValueError(f"Unsupported mode '{mode}'. Expected 'solo' or 'team'.")

    effective_approvals = approvals if approvals is not None else (0 if mode == "solo" else 1)
    bypass_actors = (
        [
            {
                "actor_id": REPOSITORY_ADMIN_ROLE_ID,
                "actor_type": "RepositoryRole",
                "bypass_mode": "always",
            }
        ]
        if mode == "solo"
        else []
    )

    safety_ruleset: dict[str, Any] = {
        "name": SAFETY_RULESET_NAME,
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": [],
        "conditions": {
            "ref_name": {
                "include": ["~DEFAULT_BRANCH"],
                "exclude": [],
            }
        },
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
        ],
    }

    ci_rules: list[dict[str, Any]] = [
        {
            "type": "pull_request",
            "parameters": {
                "dismiss_stale_reviews_on_push": True,
                "require_code_owner_review": bool(mode == "team" and has_codeowners),
                "require_last_push_approval": False,
                "required_approving_review_count": effective_approvals,
                "required_review_thread_resolution": True,
            },
        }
    ]
    if required_checks:
        ci_rules.append({
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": bool(mode == "team"),
                "do_not_enforce_on_create": False,
                "required_status_checks": required_checks,
            },
        })

    ci_ruleset: dict[str, Any] = {
        "name": CI_RULESET_NAME,
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": bypass_actors,
        "conditions": {
            "ref_name": {
                "include": ["~DEFAULT_BRANCH"],
                "exclude": [],
            }
        },
        "rules": ci_rules,
    }
    return safety_ruleset, ci_ruleset


def build_manual_fallback_guide(
    *,
    provider: str,
    repo_slug: str,
    default_branch: str,
    mode: str,
    check_names: list[str],
    reason: str,
) -> dict[str, Any]:
    checks_desc = ", ".join(check_names) if check_names else "(none detected)"
    if provider == "gitlab":
        steps = [
            f"Open GitLab Project '{repo_slug}' -> Settings -> Repository -> Protected branches.",
            f"Protect '{default_branch}': set 'Allowed to force push' = Disabled, 'Allowed to merge' = Maintainers/Developers.",
            f"Set 'Allowed to push and merge' = {'Maintainers' if mode == 'solo' else 'No one (PR/MR only)'}.",
            "Under Settings -> Merge requests -> Merge checks, enable 'Pipelines must succeed' and 'All threads must be resolved'.",
        ]
    elif provider == "gitea":
        steps = [
            f"Open Gitea/Forgejo Repository '{repo_slug}' -> Settings -> Branches -> Add New Branch Protection Rule for '{default_branch}'.",
            "Disable force push and branch deletion.",
            f"Enable status checks ({checks_desc}) and {'allow admin push' if mode == 'solo' else 'require Pull Request approvals'}.",
        ]
    else:
        steps = [
            f"Open GitHub Repository '{repo_slug or '<owner/repo>'}' -> Settings -> Rules -> Rulesets -> New branch ruleset.",
            f"Ruleset 1 ('{SAFETY_RULESET_NAME}'): Target Default branch ('{default_branch}'), Bypass list = EMPTY, enable 'Restrict deletions' + 'Block force pushes'.",
            (
                f"Ruleset 2 ('{CI_RULESET_NAME}'): Target Default branch ('{default_branch}'), "
                f"Bypass list = {'Repository admin (Always allow)' if mode == 'solo' else 'EMPTY'}, "
                f"enable 'Require a pull request before merging' + 'Require status checks to pass' ({checks_desc})."
            ),
        ]
    return {
        "applied": False,
        "fallback": True,
        "provider": provider,
        "reason": _redact_text(reason),
        "defaultBranch": default_branch,
        "mode": mode,
        "requiredChecks": check_names,
        "manualSteps": steps,
    }


def apply_github_rulesets(
    *,
    repo_slug: str,
    default_branch: str,
    ref: str,
    mode: str,
    audit_report: dict[str, Any],
    explicit_checks: list[str] | None = None,
    approvals: int | None = None,
    allow_unverified_checks: bool = False,
    dry_run: bool = False,
    token: str = "",
    api_base: str = "https://api.github.com",
    api_caller: Any = github_api_request,
) -> dict[str, Any]:
    static_names = (
        [c.strip() for c in explicit_checks if c.strip()]
        if explicit_checks
        else [c["name"] for c in audit_report["candidateRequiredChecks"] if not c["needsLiveMatrixExpansion"]]
    )
    has_codeowners = bool(audit_report["governance"].get(".github/CODEOWNERS"))

    if dry_run and not token:
        preview_checks = [{"context": n, "integration_id": GITHUB_ACTIONS_APP_ID} for n in static_names]
        safety_rs, ci_rs = build_two_layer_rulesets(
            mode=mode,
            required_checks=preview_checks,
            approvals=approvals,
            has_codeowners=has_codeowners,
        )
        return {
            "ok": True,
            "applied": False,
            "dryRun": True,
            "repoSlug": repo_slug,
            "defaultBranch": default_branch,
            "mode": mode,
            "rulesets": [safety_rs, ci_rs],
        }

    live_check_res = resolve_and_verify_live_checks(
        repo_slug=repo_slug,
        ref=ref or default_branch,
        audit_report=audit_report,
        explicit_checks=explicit_checks,
        token=token,
        api_base=api_base,
        api_caller=api_caller,
    )
    if not live_check_res["ok"] and not allow_unverified_checks:
        if dry_run:
            preview_checks = live_check_res["checks"] or [
                {"context": n, "integration_id": GITHUB_ACTIONS_APP_ID} for n in static_names
            ]
            safety_rs, ci_rs = build_two_layer_rulesets(
                mode=mode,
                required_checks=preview_checks,
                approvals=approvals,
                has_codeowners=has_codeowners,
            )
            return {
                "ok": True,
                "applied": False,
                "dryRun": True,
                "warning": live_check_res["error"],
                "repoSlug": repo_slug,
                "defaultBranch": default_branch,
                "mode": mode,
                "rulesets": [safety_rs, ci_rs],
            }
        return {
            "ok": False,
            "applied": False,
            "error": live_check_res["error"],
            "failedOrMissingChecks": live_check_res["failedOrMissing"],
        }

    verified_checks = live_check_res["checks"]
    safety_rs, ci_rs = build_two_layer_rulesets(
        mode=mode,
        required_checks=verified_checks,
        approvals=approvals,
        has_codeowners=has_codeowners,
    )

    if dry_run:
        return {
            "ok": True,
            "applied": False,
            "dryRun": True,
            "repoSlug": repo_slug,
            "defaultBranch": default_branch,
            "mode": mode,
            "rulesets": [safety_rs, ci_rs],
        }

    if not token:
        guide = build_manual_fallback_guide(
            provider="github",
            repo_slug=repo_slug,
            default_branch=default_branch,
            mode=mode,
            check_names=[c["context"] for c in verified_checks],
            reason="No GitHub admin credential found in GITHUB_TOKEN/GH_TOKEN, gh CLI, or git credential helper.",
        )
        guide["ok"] = True
        guide["plannedRulesets"] = [safety_rs, ci_rs]
        return guide

    st_list, existing_list = api_caller(
        "GET",
        f"/repos/{repo_slug}/rulesets",
        token=token,
        api_base=api_base,
    )
    if st_list in (401, 403, 404):
        msg = existing_list.get("message", f"HTTP {st_list}") if isinstance(existing_list, dict) else f"HTTP {st_list}"
        guide = build_manual_fallback_guide(
            provider="github",
            repo_slug=repo_slug,
            default_branch=default_branch,
            mode=mode,
            check_names=[c["context"] for c in verified_checks],
            reason=f"GitHub Rulesets API returned HTTP {st_list} ({msg}).",
        )
        guide["ok"] = True
        guide["plannedRulesets"] = [safety_rs, ci_rs]
        return guide
    if st_list != 200 or not isinstance(existing_list, list):
        return {
            "ok": False,
            "applied": False,
            "error": f"Unexpected response listing rulesets: HTTP {st_list}",
        }

    existing_by_name = {
        str(item.get("name") or ""): item.get("id")
        for item in existing_list
        if isinstance(item, dict) and item.get("id") is not None
    }

    operations: list[dict[str, Any]] = []
    for payload in (safety_rs, ci_rs):
        rname = payload["name"]
        existing_id = existing_by_name.get(rname)
        if existing_id is not None:
            st_op, res_op = api_caller(
                "PUT",
                f"/repos/{repo_slug}/rulesets/{existing_id}",
                token=token,
                api_base=api_base,
                payload=payload,
            )
            action = "updated"
        else:
            st_op, res_op = api_caller(
                "POST",
                f"/repos/{repo_slug}/rulesets",
                token=token,
                api_base=api_base,
                payload=payload,
            )
            action = "created"

        if st_op in (401, 403) and not operations:
            msg = res_op.get("message", f"HTTP {st_op}") if isinstance(res_op, dict) else f"HTTP {st_op}"
            guide = build_manual_fallback_guide(
                provider="github",
                repo_slug=repo_slug,
                default_branch=default_branch,
                mode=mode,
                check_names=[c["context"] for c in verified_checks],
                reason=f"GitHub Rulesets write returned HTTP {st_op} ({msg}).",
            )
            guide["ok"] = True
            guide["plannedRulesets"] = [safety_rs, ci_rs]
            return guide
        if st_op not in (200, 201):
            msg = res_op.get("message", f"HTTP {st_op}") if isinstance(res_op, dict) else f"HTTP {st_op}"
            return {
                "ok": False,
                "applied": False,
                "error": f"Failed to upsert ruleset '{rname}': HTTP {st_op} ({_redact_text(str(msg))})",
            }
        operations.append({
            "name": rname,
            "id": res_op.get("id", existing_id),
            "action": action,
        })

    encoded_branch = urllib.parse.quote(default_branch, safe="")
    st_eff, eff_rules = api_caller(
        "GET",
        f"/repos/{repo_slug}/rules/branches/{encoded_branch}",
        token=token,
        api_base=api_base,
    )
    effective_types = (
        [r.get("type") for r in eff_rules if isinstance(r, dict)]
        if st_eff == 200 and isinstance(eff_rules, list)
        else []
    )

    return {
        "ok": True,
        "applied": True,
        "repoSlug": repo_slug,
        "defaultBranch": default_branch,
        "mode": mode,
        "requiredChecks": [c["context"] for c in verified_checks],
        "operations": operations,
        "effectiveRuleTypes": effective_types,
    }


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def cmd_audit(args: argparse.Namespace) -> int:
    report = audit_repository_hardening(
        args.repo,
        require_governance_files=not args.skip_governance_files,
        remote_name=args.remote,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report["ok"]:
        wf_cnt = len(report["workflows"])
        chk_cnt = len(report["candidateRequiredChecks"])
        print(
            f"Hardening audit passed ({wf_cnt} workflow(s), {chk_cnt} PR-eligible required check(s))."
        )
    else:
        print(f"Hardening audit failed with {len(report['findings'])} finding(s):", file=sys.stderr)
        for item in report["findings"]:
            loc = f"{item['path']}:{item['line']}" if item["line"] else item["path"]
            print(f"  - [{item['rule']}] {loc}: {item['message']}", file=sys.stderr)
    return 0 if report["ok"] else 1


def cmd_inspect(args: argparse.Namespace) -> int:
    report = audit_repository_hardening(
        args.repo,
        require_governance_files=True,
        remote_name=args.remote,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        rem = report["remote"]
        print(f"Repository: {report['repo']}")
        print(f"Git Host: {rem['provider']} ({rem['repoSlug'] or 'no remote'})")
        print(f"Default Branch: {report['defaultBranch']}")
        print(f"PR-Eligible Required Status Checks ({len(report['candidateRequiredChecks'])}):")
        for c in report["candidateRequiredChecks"]:
            dyn = " [matrix/dynamic]" if c["needsLiveMatrixExpansion"] else ""
            print(f"  - {c['name']} ({c['workflow']}#{c['jobId']}){dyn}")
        if report["excludedWorkflows"]:
            print("Excluded Non-PR / Path-Filtered Workflows (anti-deadlock):")
            for ex in report["excludedWorkflows"]:
                print(f"  - {ex['workflow']}: {ex['reason']}")
        print(f"Local Hardening Findings: {len(report['findings'])}")
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    report = audit_repository_hardening(
        args.repo,
        require_governance_files=False,
        remote_name=args.remote,
    )
    provider = report["remote"]["provider"]
    repo_slug = args.repo_slug or report["remote"]["repoSlug"]
    default_branch = args.branch or report["defaultBranch"]
    ref = args.ref or report["headSha"] or default_branch

    if provider != "github" and not args.repo_slug:
        static_names = args.check or [c["name"] for c in report["candidateRequiredChecks"]]
        guide = build_manual_fallback_guide(
            provider=provider,
            repo_slug=repo_slug,
            default_branch=default_branch,
            mode=args.mode,
            check_names=static_names,
            reason=f"Automated Rulesets API applies to GitHub; detected provider '{provider}'.",
        )
        guide["ok"] = True
        if args.json:
            print(json.dumps(guide, ensure_ascii=False, indent=2))
        else:
            print(f"Manual branch protection checklist ({provider}):")
            for step in guide["manualSteps"]:
                print(f"  - {step}")
        return 0

    host = report["remote"]["host"] or "github.com"
    token = "" if (args.dry_run and args.no_network) else resolve_github_token(host)
    result = apply_github_rulesets(
        repo_slug=repo_slug,
        default_branch=default_branch,
        ref=ref,
        mode=args.mode,
        audit_report=report,
        explicit_checks=args.check or None,
        approvals=args.approvals,
        allow_unverified_checks=args.allow_unverified_checks,
        dry_run=args.dry_run,
        token=token,
        api_base=args.api_base,
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif not result.get("ok"):
        print(f"Branch ruleset setup failed: {result.get('error')}", file=sys.stderr)
        return 1
    elif result.get("dryRun"):
        print(f"[dry-run] Planned 2 layered rulesets on {repo_slug} ({default_branch}, mode={args.mode}):")
        for rs in result["rulesets"]:
            print(f"  - {rs['name']} (bypass_actors={len(rs['bypass_actors'])}, rules={[r['type'] for r in rs['rules']]})")
    elif result.get("fallback"):
        print(f"Note: {result['reason']}")
        print("Follow these exact manual branch protection steps:")
        for step in result["manualSteps"]:
            print(f"  - {step}")
    else:
        print(f"Applied two-layer branch rulesets on {repo_slug} ({default_branch}, mode={args.mode}):")
        for op in result["operations"]:
            print(f"  - [{op['action']}] {op['name']} (id={op['id']})")
        print(f"Required status checks: {', '.join(result['requiredChecks']) or '(none)'}")
        print(f"Effective rules on '{default_branch}': {result['effectiveRuleTypes']}")
    return 0 if result.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit CI workflow supply-chain security and apply two-layer branch protection rulesets."
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_audit = sub.add_parser("audit", help="Verify workflow SHA-pinning, permissions, timeouts, and governance files")
    p_audit.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_audit.add_argument("--remote", default="origin", help="Git remote name (default: origin)")
    p_audit.add_argument("--skip-governance-files", action="store_true", help="Audit workflows only")
    p_audit.add_argument("--json", action="store_true", help="Emit JSON report")

    p_insp = sub.add_parser("inspect", help="Inspect Git host and PR-eligible required status checks")
    p_insp.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_insp.add_argument("--remote", default="origin", help="Git remote name (default: origin)")
    p_insp.add_argument("--json", action="store_true", help="Emit JSON report")

    p_apply = sub.add_parser("apply", help="Idempotently apply two-layer GitHub branch protection rulesets")
    p_apply.add_argument("--repo", type=Path, default=Path("."), help="Repository root directory")
    p_apply.add_argument("--remote", default="origin", help="Git remote name (default: origin)")
    p_apply.add_argument("--repo-slug", default="", help="Override GitHub owner/repo slug")
    p_apply.add_argument("--branch", default="", help="Override default branch name")
    p_apply.add_argument("--ref", default="", help="Commit SHA/ref to verify live check-runs against")
    p_apply.add_argument(
        "--mode",
        choices=("solo", "team"),
        default="solo",
        help="'solo' lets Repository Admin fast-forward push while locking force-push/delete; 'team' requires PRs for all",
    )
    p_apply.add_argument("--approvals", type=int, default=None, help="Override required PR approving review count")
    p_apply.add_argument("--check", action="append", default=[], help="Explicit required status check name (repeatable)")
    p_apply.add_argument(
        "--allow-unverified-checks",
        action="store_true",
        help="Allow configuring checks before their first green cloud run",
    )
    p_apply.add_argument("--dry-run", action="store_true", help="Preview ruleset payloads without mutating GitHub")
    p_apply.add_argument("--no-network", action="store_true", help="Skip live API lookup during --dry-run")
    p_apply.add_argument("--api-base", default="https://api.github.com", help="GitHub API base URL")
    p_apply.add_argument("--json", action="store_true", help="Emit JSON output")

    args = parser.parse_args(argv)
    if args.subcommand == "audit":
        return cmd_audit(args)
    if args.subcommand == "inspect":
        return cmd_inspect(args)
    return cmd_apply(args)


if __name__ == "__main__":
    raise SystemExit(main())
