#!/usr/bin/env python3
"""Repository governance hygiene checker & anti-deadlock GitHub branch ruleset engine (stdlib only, Python 3.8+).

Workflow supply-chain & injection auditing is delegated to `zizmor` (and optionally `actionlint`).
This script handles host-adapted governance file checks, discovers verified non-skipped PR check-runs
from GitHub's own `pull_request` workflow runs (or explicit `--check` names), and idempotently applies
two-layer branch protection rulesets without hand-rolled YAML lexers.
"""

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
from typing import Any
from urllib import error as urlerror, parse as urlparse, request as urlrequest

GITHUB_ACTIONS_APP_ID = 15368
REPOSITORY_ADMIN_ROLE_ID = 5
SAFETY_RULESET_NAME = "Main safety lock (no force-push or deletion)"
CI_RULESET_NAME = "Main PR & CI status checks"

SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
NON_PR_SYSTEM_CHECK_NAMES = {
    "Dependabot",
    "report-build-status",
    "pages build and deployment",
    "pages-build-deployment",
}


def _redact_text(text: str, secret: str = "") -> str:
    cleaned = (text or "").replace(secret, "[REDACTED]") if (secret and len(secret) >= 8) else (text or "")
    cleaned = re.sub(r"(?i)\b(Bearer\s+|token\s+)[A-Za-z0-9._-]+", r"\1[REDACTED]", cleaned)
    cleaned = re.sub(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{10,})\b",
        "[REDACTED]",
        cleaned,
    )
    return re.sub(r"((?:(?:git\+)?(?:https?|ssh)|git)://)[^/@\s]+@", r"\1[REDACTED]@", cleaned)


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
    for name, keys in (
        ("github", ("github",)),
        ("gitlab", ("gitlab",)),
        ("gitea", ("gitea", "forgejo")),
        ("bitbucket", ("bitbucket",)),
    ):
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
    clean_host = (host or "github.com").strip().lower()
    api_host = (urlparse.urlparse(api_base).hostname or "").lower()
    if not api_host:
        return False
    if api_host in ("127.0.0.1", "localhost", "::1"):
        return True
    if clean_host == "github.com":
        return api_host == "api.github.com"
    return api_host in (f"api.{clean_host}", clean_host) if clean_host.endswith(".ghe.com") else (api_host == clean_host)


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


def _check_governance_files(
    repo_root: Path,
    *,
    provider: str,
    has_gh_workflows: bool,
    require_files: bool,
) -> tuple[dict[str, bool], list[dict[str, Any]]]:
    findings: list[dict[str, Any]] = []
    status: dict[str, bool] = {}
    gh_like = provider == "github" or has_gh_workflows or (provider == "none" and (repo_root / ".github").is_dir())
    co_paths = (
        (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
        if gh_like
        else ("CODEOWNERS", ".gitlab/CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS")
    )
    dep_ok = any(
        _is_safe_repo_file(repo_root / ".github" / name, repo_root)
        for name in ("dependabot.yml", "dependabot.yaml")
    )
    checks = [
        *((rel, _is_safe_repo_file(repo_root / rel, repo_root), True) for rel in ("AGENTS.md", "CONTRIBUTING.md", "SECURITY.md", ".editorconfig", ".gitattributes")),
        (".github/CODEOWNERS", any(_is_safe_repo_file(repo_root / p, repo_root) for p in co_paths), gh_like),
        (".github/dependabot.yml", dep_ok, gh_like),
    ]
    for key, ok, req_on_host in checks:
        status[key] = ok
        if require_files and req_on_host and not ok:
            findings.append({
                "rule": "missing_governance_file",
                "path": key,
                "line": 0,
                "message": f"Missing recommended governance/hygiene file: {key}",
            })
    return status, findings


def audit_repository_hardening(
    repo_root: Path,
    *,
    require_governance_files: bool = True,
    remote_name: str = "origin",
) -> dict[str, Any]:
    repo_root = repo_root.resolve()
    default_branch = detect_default_branch(repo_root, remote_name=remote_name)
    remote_info = parse_git_remote_url(_run_git(repo_root, "config", "--get", f"remote.{remote_name}.url")[1])
    wf_dir = repo_root / ".github" / "workflows"
    wf_files = (
        sorted(
            p.relative_to(repo_root).as_posix()
            for p in wf_dir.glob("*")
            if _is_safe_repo_file(p, repo_root) and p.suffix.lower() in (".yml", ".yaml")
        )
        if (wf_dir.is_dir() and not wf_dir.is_symlink())
        else []
    )
    gov_status, findings = _check_governance_files(
        repo_root,
        provider=remote_info["provider"],
        has_gh_workflows=bool(wf_files),
        require_files=require_governance_files,
    )
    rc_sha, raw_sha = _run_git(repo_root, "rev-parse", "--verify", "HEAD")
    head_sha = raw_sha if (rc_sha == 0 and re.match(r"^[0-9a-f]{40}$", raw_sha)) else ""
    return {
        "ok": not findings,
        "repo": str(repo_root),
        "defaultBranch": default_branch,
        "headSha": head_sha,
        "remote": remote_info,
        "governance": gov_status,
        "workflowFiles": wf_files,
        "findings": findings,
    }


def resolve_github_token(host: str = "github.com", *, allow_host_helpers: bool = True) -> str:
    def _quiet(cmd: list[str], env: dict[str, str], stdin_text: str | None = None) -> str:
        try:
            r = subprocess.run(
                cmd,
                input=stdin_text,
                stdin=(None if stdin_text is not None else subprocess.DEVNULL),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=5,
                check=False,
            )
            return r.stdout.strip() if r.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    clean_host = (host or "github.com").strip().lower()
    if not clean_host or not re.match(r"^[A-Za-z0-9.-]+$", clean_host):
        return ""
    keys = (
        ("GITHUB_TOKEN", "GH_TOKEN")
        if clean_host == "github.com"
        else ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")
    )
    for k in keys:
        if os.environ.get(k, "").strip():
            return os.environ[k].strip()
    if not allow_host_helpers:
        return ""
    sub_env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
        "GCM_INTERACTIVE": "never",
        "GH_PROMPT_DISABLED": "1",
    }
    gh_bin = shutil.which("gh")
    if gh_bin:
        tok = _quiet([gh_bin, "auth", "token", "--hostname", clean_host], sub_env)
        if tok:
            return tok
    cred_out = _quiet(["git", "credential", "fill"], sub_env, stdin_text=f"protocol=https\nhost={clean_host}\n\n")
    return dict(ln.split("=", 1) for ln in cred_out.splitlines() if "=" in ln).get("password", "").strip()


def github_api_request(
    method: str,
    path: str,
    *,
    token: str = "",
    api_base: str = "https://api.github.com",
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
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
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "paseo-repo-hardening",
        **({"Authorization": f"Bearer {token}"} if token else {}),
        **({"Content-Type": "application/json"} if body is not None else {}),
    }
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


def _paginate_github_items(
    api_caller: Any,
    base_path: str,
    *,
    list_key: str | None = None,
    token: str = "",
    api_base: str = "https://api.github.com",
    per_page: int = 100,
) -> tuple[int, list[Any], Any]:
    acc: list[Any] = []
    sep = "&" if "?" in base_path else "?"
    for page in range(1, 11):
        st, data = api_caller(
            "GET",
            f"{base_path}{sep}per_page={per_page}{'' if page == 1 else f'&page={page}'}",
            token=token,
            api_base=api_base,
        )
        if st != 200 or (list_key is None and not isinstance(data, list)) or (list_key is not None and not isinstance(data, dict)):
            return st, acc, data
        items = data if list_key is None else (data.get(list_key) if isinstance(data.get(list_key), list) else [])
        total = None if list_key is None else (data.get("total_count") if isinstance(data.get("total_count"), int) else None)
        acc.extend(items)
        if len(items) < per_page or (total is not None and len(acc) >= total):
            break
    return 200, acc, {}


def _is_green_run(run: dict[str, Any]) -> bool:
    return (
        str(run.get("status") or "").lower() == "completed"
        and str(run.get("conclusion") or "").lower() in ("success", "neutral")
    )


def _select_latest_pr_runs(
    runs: list[Any], active_wfs: set[str], default_branch: str, *, green_single_sha: bool = False
) -> list[dict[str, Any]]:
    by_sha: dict[str, dict[str, tuple[tuple[str, int], dict[str, Any]]]] = {}
    for run in runs:
        if not isinstance(run, dict) or str(run.get("event") or "") != "pull_request":
            continue
        wpath = str(run.get("path") or "").strip()
        if not wpath or (active_wfs and wpath not in active_wfs):
            continue
        prs = run.get("pull_requests")
        if default_branch and isinstance(prs, list) and prs:
            bases = {str((pr.get("base") or {}).get("ref") or "") for pr in prs if isinstance(pr, dict)}
            if any(bases) and default_branch not in bases:
                continue
        rank = (str(run.get("created_at") or ""), run.get("id") if isinstance(run.get("id"), int) else 0)
        sha_key = str(run.get("head_sha") or f"run:{run.get('id')}") if green_single_sha else "_"
        slot = by_sha.setdefault(sha_key, {})
        if wpath not in slot or rank > slot[wpath][0]:
            slot[wpath] = (rank, run)
    if not by_sha:
        return []
    if not green_single_sha:
        only = by_sha["_"]
        return [only[k][1] for k in sorted(only)]
    green_shas = [
        (max(slot[w][0] for w in slot), sha)
        for sha, slot in by_sha.items()
        if slot and all(_is_green_run(slot[w][1]) for w in slot)
    ]
    if not green_shas:
        return []
    best = by_sha[max(green_shas, key=lambda it: it[0])[1]]
    return [best[k][1] for k in sorted(best)]


def _api_err_msg(prefix: str, st: int, err_obj: Any, token: str) -> str:
    raw = err_obj.get("message", f"HTTP {st}") if isinstance(err_obj, dict) else f"HTTP {st}"
    return f"{prefix}: {_redact_text(str(raw), secret=token)}"


def _discover_live_pr_check_names(
    *, repo_slug: str, encoded_ref: str, active_wfs: set[str], default_branch: str, token: str, api_base: str, api_caller: Any
) -> tuple[int, list[str], list[str], str]:
    if not active_wfs:
        return 200, [], [], ""
    st_ref, ref_runs, ref_err = _paginate_github_items(
        api_caller, f"/repos/{repo_slug}/actions/runs?head_sha={encoded_ref}",
        list_key="workflow_runs", token=token, api_base=api_base, per_page=50,
    )
    if st_ref != 200:
        return st_ref, [], [], _api_err_msg("Unable to query workflow runs", st_ref, ref_err, token)
    pr_runs = _select_latest_pr_runs(ref_runs, active_wfs, default_branch)
    if not pr_runs:
        st_pr, hist_runs, pr_err = _paginate_github_items(
            api_caller, f"/repos/{repo_slug}/actions/runs?event=pull_request",
            list_key="workflow_runs", token=token, api_base=api_base, per_page=50,
        )
        if st_pr != 200:
            return st_pr, [], [], _api_err_msg("Unable to query pull_request workflow runs", st_pr, pr_err, token)
        pr_runs = _select_latest_pr_runs(hist_runs, active_wfs, default_branch, green_single_sha=True)
    if not pr_runs:
        return 200, [], [], (
            "No passing 'pull_request' workflow runs found on GitHub to infer PR-eligible checks; "
            "ensure a PR passes CI first or pass explicit --check <job-name> flags."
        )
    names: list[str] = []
    non_green_runs: list[str] = []
    for run in pr_runs:
        wpath = str(run.get("path") or "<workflow>")
        if not _is_green_run(run):
            non_green_runs.append(f"workflow '{wpath}' (status={run.get('status')}, conclusion={run.get('conclusion')})")
        rid = run.get("id")
        if rid is None:
            return 0, [], [], f"Malformed workflow run without id for '{wpath}'."
        st_j, jobs_list, j_err = _paginate_github_items(
            api_caller, f"/repos/{repo_slug}/actions/runs/{rid}/jobs",
            list_key="jobs", token=token, api_base=api_base,
        )
        if st_j != 200:
            return st_j, [], [], _api_err_msg(f"Unable to query jobs for workflow run {rid}", st_j, j_err, token)
        for job in jobs_list:
            if not isinstance(job, dict) or str(job.get("conclusion") or "").lower() == "skipped":
                continue
            jname = str(job.get("name") or "").strip()
            if jname and jname not in NON_PR_SYSTEM_CHECK_NAMES and jname not in names:
                names.append(jname)
    if not names and not non_green_runs:
        return 200, [], [], "No non-skipped jobs found in 'pull_request' workflow runs; pass explicit --check <job-name> flags."
    return 200, names, non_green_runs, ""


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
    if not validate_github_repo_slug(repo_slug):
        return {
            "ok": False,
            "httpStatus": 0,
            "error": f"Invalid GitHub repository slug '{_redact_text(repo_slug, secret=token)}'; expected 'owner/repo'.",
            "checks": [],
            "failedOrMissing": [],
        }
    encoded_ref = urlparse.quote(ref, safe="")
    st_cr, live_runs, cr_err = _paginate_github_items(
        api_caller,
        f"/repos/{repo_slug}/commits/{encoded_ref}/check-runs?filter=latest",
        list_key="check_runs",
        token=token,
        api_base=api_base,
    )
    if st_cr != 200:
        msg = cr_err.get("message", f"HTTP {st_cr}") if isinstance(cr_err, dict) else f"HTTP {st_cr}"
        return {
            "ok": False,
            "httpStatus": st_cr,
            "error": f"Unable to query check-runs on '{ref}': {_redact_text(str(msg), secret=token)}",
            "checks": [],
            "failedOrMissing": [],
        }

    by_name: dict[str, dict[str, Any]] = {}
    for cr in live_runs:
        name = str(cr.get("name") or "").strip() if isinstance(cr, dict) else ""
        if name:
            app_id = (cr.get("app") or {}).get("id")
            rank = (
                1 if app_id == GITHUB_ACTIONS_APP_ID else 0,
                str(cr.get("completed_at") or cr.get("started_at") or ""),
                cr.get("id") if isinstance(cr.get("id"), int) else 0,
            )
            if name not in by_name or rank > by_name[name]["_rank"]:
                by_name[name] = {
                    "name": name,
                    "status": cr.get("status"),
                    "conclusion": cr.get("conclusion"),
                    "appId": app_id,
                    "_rank": rank,
                }

    resolved_names = [c.strip() for c in (explicit_checks or []) if c.strip()]
    run_failures: list[str] = []
    if not resolved_names:
        resolved_sha = next(
            (str(cr.get("head_sha") or "") for cr in live_runs if isinstance(cr, dict) and re.match(r"^[0-9a-f]{40}$", str(cr.get("head_sha") or ""))),
            "",
        ) or ref
        disc_st, resolved_names, run_failures, disc_err = _discover_live_pr_check_names(
            repo_slug=repo_slug, encoded_ref=urlparse.quote(resolved_sha, safe=""), active_wfs=set(audit_report.get("workflowFiles") or ()),
            default_branch=str(audit_report.get("defaultBranch") or ""), token=token, api_base=api_base, api_caller=api_caller,
        )
        if disc_err:
            return {"ok": False, "httpStatus": disc_st, "error": disc_err, "checks": [], "failedOrMissing": [disc_err]}

    checks_out, failed = [], list(run_failures)
    for cname in resolved_names:
        live = by_name.get(cname)
        if not live:
            failed.append(f"'{cname}' (not found in check-runs for {ref})")
            checks_out.append({"context": cname, "integration_id": GITHUB_ACTIONS_APP_ID})
            continue
        if live["status"] != "completed" or live["conclusion"] not in ("success", "neutral"):
            failed.append(f"'{cname}' (status={live['status']}, conclusion={live['conclusion']})")
        checks_out.append({
            "context": cname,
            "integration_id": live["appId"] if isinstance(live.get("appId"), int) else GITHUB_ACTIONS_APP_ID,
        })
    return {
        "ok": not failed,
        "httpStatus": 200,
        "error": ("Refusing to lock unverified, skipped, or failing CI checks: " + "; ".join(failed)) if failed else "",
        "checks": checks_out,
        "failedOrMissing": failed,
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
    eff_app = approvals if approvals is not None else (0 if mode == "solo" else 1)
    if isinstance(eff_app, bool) or not isinstance(eff_app, int) or not (0 <= eff_app <= 10):
        raise ValueError(f"Invalid required approving review count '{eff_app}'; expected 0..10.")
    ref_cond = {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}}
    safety = {
        "name": SAFETY_RULESET_NAME,
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": [],
        "conditions": ref_cond,
        "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}],
    }
    ci_rules: list[dict[str, Any]] = [{
        "type": "pull_request",
        "parameters": {
            "dismiss_stale_reviews_on_push": True,
            "require_code_owner_review": bool(mode == "team" and has_codeowners),
            "require_last_push_approval": False,
            "required_approving_review_count": eff_app,
            "required_review_thread_resolution": True,
        },
    }]
    if required_checks:
        ci_rules.append({
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": bool(mode == "team"),
                "do_not_enforce_on_create": False,
                "required_status_checks": required_checks,
            },
        })
    bypass = [{"actor_id": REPOSITORY_ADMIN_ROLE_ID, "actor_type": "RepositoryRole", "bypass_mode": "always"}] if mode == "solo" else []
    return safety, {
        "name": CI_RULESET_NAME,
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": bypass,
        "conditions": ref_cond,
        "rules": ci_rules,
    }


def build_manual_fallback_guide(
    *,
    provider: str,
    repo_slug: str,
    default_branch: str,
    mode: str,
    check_names: list[str],
    reason: str,
    secret: str = "",
    planned: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    checks_desc = ", ".join(check_names) if check_names else "(discover from live PR checks)"
    by_prov = {
        "gitlab": [
            f"Open GitLab Project '{repo_slug}' -> Settings -> Repository -> Protected branches.",
            f"Protect '{default_branch}': set 'Allowed to force push' = Disabled, 'Allowed to merge' = Maintainers/Developers.",
            f"Set 'Allowed to push and merge' = {'Maintainers' if mode == 'solo' else 'No one (PR/MR only)'}.",
            "Under Settings -> Merge requests -> Merge checks, enable 'Pipelines must succeed' and 'All threads must be resolved'.",
        ],
        "gitea": [
            f"Open Gitea/Forgejo Repository '{repo_slug}' -> Settings -> Branches -> Add New Branch Protection Rule for '{default_branch}'.",
            "Disable force push and branch deletion.",
            f"Enable status checks ({checks_desc}) and {'allow admin push' if mode == 'solo' else 'require Pull Request approvals'}.",
        ],
    }
    gh_steps = [
        f"Open GitHub Repository '{repo_slug or '<owner/repo>'}' -> Settings -> Rules -> Rulesets -> New branch ruleset.",
        f"Ruleset 1 ('{SAFETY_RULESET_NAME}'): Target Default branch ('{default_branch}'), Bypass list = EMPTY, enable 'Restrict deletions' + 'Block force pushes'.",
        f"Ruleset 2 ('{CI_RULESET_NAME}'): Target Default branch ('{default_branch}'), Bypass list = {'Repository admin (Always allow)' if mode == 'solo' else 'EMPTY'}, enable 'Require a pull request' + 'Require status checks' ({checks_desc}).",
    ]
    extra = {"plannedRulesets": planned} if planned is not None else {}
    return {
        "ok": True,
        "applied": False,
        "fallback": True,
        "provider": provider,
        "reason": _redact_text(reason, secret=secret),
        "defaultBranch": default_branch,
        "mode": mode,
        "requiredChecks": check_names,
        "manualSteps": by_prov.get(provider, gh_steps),
        **extra,
    }


def _upsert_two_layer_rulesets(
    *,
    repo_slug: str,
    default_branch: str,
    mode: str,
    safety_rs: dict[str, Any],
    ci_rs: dict[str, Any],
    verified_checks: list[dict[str, Any]],
    token: str,
    api_base: str,
    api_caller: Any,
) -> dict[str, Any]:
    check_names, planned = [c["context"] for c in verified_checks], [safety_rs, ci_rs]
    st_list, existing_list, list_err = _paginate_github_items(
        api_caller,
        f"/repos/{repo_slug}/rulesets?includes_parents=false",
        list_key=None,
        token=token,
        api_base=api_base,
    )
    if st_list in (401, 403, 404):
        msg = list_err.get("message", f"HTTP {st_list}") if isinstance(list_err, dict) else f"HTTP {st_list}"
        return build_manual_fallback_guide(
            provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode,
            check_names=check_names, reason=f"GitHub Rulesets API returned HTTP {st_list} ({msg}).", secret=token, planned=planned,
        )
    if st_list != 200:
        return {"ok": False, "applied": False, "error": f"Unexpected response listing rulesets: HTTP {st_list}"}

    by_name = {
        str(it.get("name") or ""): it.get("id")
        for it in existing_list
        if isinstance(it, dict) and it.get("id") is not None and it.get("source_type") in (None, "", "Repository")
    }
    operations: list[dict[str, Any]] = []
    for payload in planned:
        rname, eid = payload["name"], by_name.get(payload["name"])
        method, path, action = (
            ("PUT", f"/repos/{repo_slug}/rulesets/{eid}", "updated")
            if eid is not None
            else ("POST", f"/repos/{repo_slug}/rulesets", "created")
        )
        st_op, res_op = api_caller(method, path, token=token, api_base=api_base, payload=payload)
        msg = res_op.get("message", f"HTTP {st_op}") if isinstance(res_op, dict) else f"HTTP {st_op}"
        if st_op in (401, 403) and not operations:
            return build_manual_fallback_guide(
                provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode,
                check_names=check_names, reason=f"GitHub Rulesets write returned HTTP {st_op} ({msg}).", secret=token, planned=planned,
            )
        if st_op not in (200, 201):
            return {
                "ok": False,
                "applied": bool(operations),
                "operations": operations,
                "error": f"Failed to upsert ruleset '{rname}': HTTP {st_op} ({_redact_text(str(msg), secret=token)})",
            }
        operations.append({"name": rname, "id": res_op.get("id", eid) if isinstance(res_op, dict) else eid, "action": action})

    st_eff, eff_rules = api_caller(
        "GET",
        f"/repos/{repo_slug}/rules/branches/{urlparse.quote(default_branch, safe='')}",
        token=token,
        api_base=api_base,
    )
    eff_types = [r.get("type") for r in eff_rules if isinstance(r, dict)] if (st_eff == 200 and isinstance(eff_rules, list)) else []
    return {
        "ok": True,
        "applied": True,
        "repoSlug": repo_slug,
        "defaultBranch": default_branch,
        "mode": mode,
        "requiredChecks": check_names,
        "operations": operations,
        "effectiveRuleTypes": eff_types,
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
    dry_run: bool = False,
    token: str = "",
    api_base: str = "https://api.github.com",
    api_caller: Any = github_api_request,
) -> dict[str, Any]:
    clean_exp = [c.strip() for c in (explicit_checks or []) if c.strip()]
    has_wfs = bool(audit_report.get("workflowFiles"))
    has_co = bool(audit_report.get("governance", {}).get(".github/CODEOWNERS"))
    exp_chks = [{"context": n, "integration_id": GITHUB_ACTIONS_APP_ID} for n in clean_exp]

    def _dry(chks: list[dict[str, Any]], rs_pair: tuple[dict[str, Any], dict[str, Any]], warn: str = "") -> dict[str, Any]:
        w_extra = {"warning": warn} if warn else {}
        return {
            "ok": True,
            "applied": False,
            "dryRun": True,
            "repoSlug": repo_slug,
            "defaultBranch": default_branch,
            "mode": mode,
            "requiredChecks": [c["context"] for c in chks],
            "rulesets": list(rs_pair),
            **w_extra,
        }

    try:
        prev_pair = build_two_layer_rulesets(mode=mode, required_checks=exp_chks, approvals=approvals, has_codeowners=has_co)
    except ValueError as exc:
        return {"ok": False, "applied": False, "error": str(exc)}
    if dry_run and not token:
        warn = "Pass --check <job-name> or run with GitHub credentials to discover live PR checks." if (has_wfs and not clean_exp) else ""
        return _dry(exp_chks, prev_pair, warn)
    if not validate_github_repo_slug(repo_slug):
        return {"ok": False, "applied": False, "error": f"Invalid or missing GitHub repository slug '{_redact_text(repo_slug, secret=token)}'; expected 'owner/repo'."}
    if not token and not dry_run:
        return build_manual_fallback_guide(
            provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode,
            check_names=clean_exp, reason="No GitHub admin credential found.", planned=list(prev_pair),
        )

    live_res = resolve_and_verify_live_checks(
        repo_slug=repo_slug, ref=ref or default_branch, audit_report=audit_report,
        explicit_checks=clean_exp or None, token=token, api_base=api_base, api_caller=api_caller,
    )
    if not live_res["ok"]:
        if not dry_run and live_res.get("httpStatus") in (401, 403):
            return build_manual_fallback_guide(
                provider="github", repo_slug=repo_slug, default_branch=default_branch, mode=mode,
                check_names=clean_exp, reason=live_res["error"], secret=token, planned=list(prev_pair),
            )
        if not dry_run:
            return {"ok": False, "applied": False, "error": live_res["error"], "failedOrMissingChecks": live_res["failedOrMissing"]}
        p_chks = live_res["checks"] or exp_chks
        return _dry(p_chks, build_two_layer_rulesets(mode=mode, required_checks=p_chks, approvals=approvals, has_codeowners=has_co), live_res["error"])

    verified = live_res["checks"]
    final_pair = build_two_layer_rulesets(mode=mode, required_checks=verified, approvals=approvals, has_codeowners=has_co)
    if dry_run:
        return _dry(verified, final_pair)
    return _upsert_two_layer_rulesets(
        repo_slug=repo_slug, default_branch=default_branch, mode=mode, safety_rs=final_pair[0],
        ci_rs=final_pair[1], verified_checks=verified, token=token, api_base=api_base, api_caller=api_caller,
    )


def _run_apply_cmd(args: argparse.Namespace, rep: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    provider = rep["remote"]["provider"]
    slug = args.repo_slug or rep["remote"]["repoSlug"]
    branch = args.branch or rep["defaultBranch"]
    ref, host = (args.ref or rep["headSha"] or branch), (rep["remote"]["host"] or "github.com")
    if provider != "github" and not args.repo_slug and not (args.dry_run and provider == "none"):
        res = build_manual_fallback_guide(
            provider=provider,
            repo_slug=slug,
            default_branch=branch,
            mode=args.mode,
            check_names=list(args.check or ()),
            reason=f"Automated Rulesets API applies to GitHub; detected provider '{provider}'.",
        )
    else:
        try:
            api_base = resolve_github_api_base(host, args.api_base)
            skip_tok = bool(args.dry_run and (args.no_network or (provider == "none" and not args.repo_slug)))
            token = "" if skip_tok else resolve_github_token(host, allow_host_helpers=_api_base_matches_git_host(host, api_base))
            res = apply_github_rulesets(
                repo_slug=slug,
                default_branch=branch,
                ref=ref,
                mode=args.mode,
                audit_report=rep,
                explicit_checks=args.check or None,
                approvals=args.approvals,
                dry_run=args.dry_run,
                token=token,
                api_base=api_base,
            )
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
    req_gov = args.subcommand == "inspect" or (args.subcommand == "audit" and not args.skip_governance_files)
    rep = audit_repository_hardening(args.repo, require_governance_files=req_gov, remote_name=args.remote)
    if args.subcommand == "apply":
        return _run_apply_cmd(args, rep)
    if not args.json and args.subcommand == "audit":
        if rep["ok"]:
            print(f"Governance audit passed ({len(rep['workflowFiles'])} workflow file(s); run 'zizmor --strict-collection .' for workflow security audit).")
        else:
            print(f"Governance audit failed with {len(rep['findings'])} finding(s):", file=sys.stderr)
            for it in rep["findings"]:
                print(f"  - [{it['rule']}] {it['path']}: {it['message']}", file=sys.stderr)
    elif not args.json:
        print(
            f"Repository: {rep['repo']}\n"
            f"Git Host: {rep['remote']['provider']} ({rep['remote']['repoSlug'] or 'no remote'})\n"
            f"Default Branch: {rep['defaultBranch']}\n"
            f"Workflow Files: {', '.join(rep['workflowFiles']) or '(none)'}"
        )
    return (0 if (args.subcommand == "inspect" or rep["ok"]) else 1), rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify host-adapted governance hygiene and apply anti-deadlock two-layer GitHub branch rulesets.",
    )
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
            for bflag in ("--dry-run", "--no-network"):
                p.add_argument(bflag, action="store_true")
    args = parser.parse_args(argv)
    rc, payload = _run_cli(args)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
