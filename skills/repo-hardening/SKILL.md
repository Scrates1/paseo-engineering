---
name: repo-hardening
description: >-
  Enterprise-grade repository standardization, CI supply-chain hardening, and
  automated two-layer branch protection workflow. Use when bootstrapping a new
  repository, preparing a project for open-source or team delivery, auditing
  repository hygiene, or locking branch protection rulesets: auto-detects stacks
  and distribution shapes, establishes governance files (AGENTS.md, CONTRIBUTING.md,
  SECURITY.md, CODEOWNERS, Dependabot, .gitattributes export-ignore), enforces
  40-char SHA-pinned CI workflows with persist-credentials:false and strict
  static/dead-code gates, runs privacy/secret leak scans, verifies live cloud
  CI check-runs, and idempotently applies anti-deadlock two-layer branch rulesets.
---

# Repository Standardization, CI Hardening & Automated Branch Protection

Apply this skill whenever initializing a new repository, upgrading CI/typecheck/dead-code gates, or locking branch protection on an existing project. Adapt every artifact to the repository's actual stack, Git host, and team topology—never paste irrelevant tooling blindly. Always communicate and write user-facing reports in the user's language.

## Bundled Zero-Dependency Engines (`<skill-dir>/scripts/`)

| Script | Responsibility & Key Flags |
| :--- | :--- |
| `check_privacy.py` | Scans tracked (and `--include-untracked`) files including non-ASCII paths, UTF-16 BOM text, and `.env.example` contents for sensitive filenames, classic/fine-grained tokens (`ghp_*`, `github_pat_*`, `sk-*`, `glpat-*`, PGP/SSH keys), RFC 1918 private IPs (`--allow-private-ips`), and POSIX/Windows developer home paths (`--allow-home-paths`, `--exclude <path>`, `--json`). |
| `sync_branch_rules.py` | **`audit`** (`--skip-governance-files`, `--remote`, `--json`): Enforces 40-char Action commit SHAs, least-privilege top-level `permissions: contents: read` (or `{}`), `persist-credentials: false`, `timeout-minutes`, non-cancelling release concurrency, and governance baseline.<br>**`inspect`** (`--remote`, `--json`): Detects Git host (GitHub / GHES / GitLab / Gitea) and discovers PR-eligible required status checks while excluding `push`-only deploy/release workflows, `branches-ignore`/`!branch` exclusions, non-sync PR `types`, and `paths:`-filtered partial workflows so PRs never deadlock.<br>**`apply`** (`--mode solo\|team`, `--approvals <0-10>`, `--check <name>`, `--ref <sha>`, `--branch <name>`, `--repo-slug <owner/repo>`, `--api-base <url>`, `--allow-unverified-checks`, `--dry-run`, `--no-network`, `--json`): Verifies live green check-runs on GitHub first (expanding matrix/reusable job names per workflow, picking newest re-runs, and binding `github-actions` `app_id=15368`), then idempotently creates/updates two layered Rulesets with host-isolated token routing and graceful manual fallback. |

---

## 1. Stage 0 · Stack, Host & Governance Discovery (Read-Only First)

Inspect the repository before editing files:
```bash
python3 <skill-dir>/scripts/sync_branch_rules.py inspect --repo . --json
python3 <skill-dir>/scripts/check_privacy.py --repo . --include-untracked
```
1. **Language & Runtime Stacks**: Node/TypeScript (`package.json`, `tsconfig.json`), Python (`pyproject.toml`, `tests/`), Go (`go.mod`), Rust (`Cargo.toml`), JVM, .NET, PowerShell (`*.ps1`), Shell (`*.sh`), Docker (`Dockerfile`).
2. **Distribution Shape**: Package registry (`npm`, `PyPI`, `crates.io`), source/plugin/skill archive (`git archive`, binary installer), or container/web service.
3. **Existing Required Checks & Git Host**: Identify the remote host (`github`, `gitlab`, `gitea`, etc.) and, if remote branch rules already exist (e.g. `gh api repos/<owner>/<repo>/rules/branches/<default>`), preserve existing required CI job **names** when refactoring workflows.

---

## 2. Stage 1 · Governance & Packaging Hygiene Baseline

Establish or audit these repository-root files (tailored concisely to the project):

| File | Purpose & Non-Negotiable Content |
| :--- | :--- |
| `AGENTS.md` | Single source of truth for AI agents & engineers: architecture invariants, forbidden direct mutations, exact local verification commands, privacy rules (RFC 5737 doc IPs only), and PR-first release discipline. |
| `CONTRIBUTING.md` | Exact local test/typecheck/lint/build commands per OS, required CI check names, and release process pointer. |
| `SECURITY.md` | Private vulnerability reporting channel (e.g. GitHub Private Vulnerability Reporting), trust boundaries, and secrets/opt-out environment variables. |
| `.github/CODEOWNERS` | Explicit default review owner(s) (`* @<owner>` or path-scoped owners). |
| `.github/dependabot.yml` | Weekly grouped updates for every detected package ecosystem **plus `github-actions`** (keeps SHA-pinned Actions updated automatically). |
| `.gitattributes` | Explicit line endings (`* text=auto eol=lf`; `*.{ps1,cmd,bat} text eol=crlf`) and `export-ignore` on dev-only paths (`.editorconfig`, `.gitattributes`, `.github`, `.gitignore`, `AGENTS.md`, `CONTRIBUTING.md`, `tests`, `scripts`, heavy docs media) when shipping `git archive` packages. |
| `.editorconfig` | Consistent `utf-8`, LF/CRLF, indentation, and final newline rules. |

---

## 3. Stage 2 · CI Supply-Chain Security, Static Typecheck & Self-Enforcing Hygiene Gates

Consult [references/stack-checks.md](references/stack-checks.md) for stack-specific checks and enforce these **universal CI & code-hygiene rules**:

1. **Dynamic 40-Char Commit SHA Pinning & Hardened Checkout**:
   - Resolve live 40-char commit SHAs via `git ls-remote --tags` (dereferencing annotated `^{}` tags) with trailing `# vX.Y.Z` comments; **never** use floating `@v4` or `@main`.
   - Pass `with: { persist-credentials: false }` on **every** `actions/checkout` step so `GITHUB_TOKEN` is never persisted in `.git/config` during test/build execution.
2. **Least-Privilege Permissions & Safe Concurrency**:
   - Declare top-level `permissions: contents: read` in every workflow; elevate write/OIDC permissions only on isolated publish jobs.
   - Set `timeout-minutes` on every job. Use `cancel-in-progress: ${{ github.event_name == 'pull_request' }}` on CI workflows, and **never** set `cancel-in-progress: true` on tag/release publish workflows.
3. **Cross-OS Runner Truth & Static + Dead-Code Self-Tests**:
   - Whenever a project supports Windows/macOS/Linux (installers, CLIs, path containment, sync adapters), run CI on **both** `ubuntu-latest` and `windows-latest` (guarding POSIX-only `0600`/`0755` `st_mode` assertions with `os.name != "nt"`, resolving Windows 8.3 `RUNNER~1` temp paths via `.resolve()`, and passing `encoding="utf-8"` on subprocess pipes).
   - Pair runtime tests with strict static typechecking (`tsc --noEmit` even when Node runs `--experimental-strip-types --test`) and embed a lightweight unit test asserting workflow SHA-pinning + 0 unused imports / 0 dead exports so regressions fail locally in `<1s`.
4. **Local Verification Before Push**:
   ```bash
   python3 <skill-dir>/scripts/check_privacy.py --repo . --include-untracked
   python3 <skill-dir>/scripts/sync_branch_rules.py audit --repo .
   ```
   Run the full stack test/typecheck suite and `git archive` purity check locally with **0 findings** before pushing.

---

## 4. Stage 3 · Cloud CI Green Verification & Two-Layer Branch Protection Closure

Never leave branch protection as manual user homework when API credentials are available—and **never lock a required status check before verifying it actually passes on cloud runners**:

1. **Verify Live Cloud Check-Runs Are Green First**:
   - Push the CI commit/PR and confirm every cross-OS job finishes with `conclusion == "success"` on the remote host. If a platform runner reveals an OS-specific failure, fix and re-verify before locking rulesets.
2. **Select Maintainer Topology (`--mode solo` vs `--mode team`)**:
   - Ask concisely only if ambiguous; default to `--mode solo` for single-owner repositories and `--mode team` for multi-maintainer org repositories.
   - **Why Two Layered Rulesets Are Mandatory** (never lump everything into one admin-bypassed ruleset!):
     - **Layer 1 · `Main safety lock (no force-push or deletion)`** (`bypass_actors: []` — **zero bypass even for Repository Admin**): Enforces `deletion` + `non_fast_forward` on `~DEFAULT_BRANCH`. Even an accidental `git push -f origin main` from an admin terminal or AI agent is hard-blocked by GitHub.
     - **Layer 2 · `Main PR & CI status checks`**: Enforces `pull_request` (thread resolution + stale-review dismissal) and `required_status_checks` bound to official `github-actions` `app_id=15368` (preventing status spoofing) across **PR-triggered, non-path-filtered** jobs only (excluding `push`-only GitHub Pages `build`/`deploy` or tag-release jobs so PRs never deadlock!).
       - `--mode solo`: Adds `Repository admin` (`Always allow`) to Layer 2's bypass list **only**, so external PRs and formal `release/vX.Y.Z` PRs enforce full CI gates while the solo owner's daily fast-forward `git push origin main` stays frictionless.
       - `--mode team`: Leaves Layer 2's bypass list empty and requires PR review approvals + `CODEOWNERS` review (`strict_required_status_checks_policy: true`).
3. **Apply Idempotently & Verify Effective Rules**:
   ```bash
   # Preview first without mutating remote settings
   python3 <skill-dir>/scripts/sync_branch_rules.py apply --repo . --mode solo --dry-run

   # Apply idempotently (creates or updates existing rulesets in place & verifies /rules/branches/<default>)
   python3 <skill-dir>/scripts/sync_branch_rules.py apply --repo . --mode solo
   ```
   *(On GitLab, Gitea/Forgejo, GitHub Free private repos returning HTTP 403, or environments without admin credentials, `sync_branch_rules.py apply` automatically outputs the exact host-specific step-by-step configuration checklist.)*

> **Next step for versioned releases**: Invoke the companion `release-engineering` skill to set up config-driven polyglot version & lockfile syncing, `CHANGELOG.md` release-note extraction, pre-release channel isolation, OIDC publishing, and SLSA build provenance.
