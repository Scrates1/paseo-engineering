---
name: repo-hardening
description: >-
  Enterprise-grade repository standardization, polyglot code-health & architectural
  fitness ratchets, CI supply-chain hardening, and automated two-layer branch
  protection workflow. Use when bootstrapping a new repository, preparing a project
  for open-source or team delivery, auditing repository hygiene or code complexity,
  or locking branch protection rulesets: auto-detects stacks and distribution shapes,
  establishes governance files (AGENTS.md, CONTRIBUTING.md, SECURITY.md, CODEOWNERS,
  Dependabot, .gitattributes export-ignore, code-health.json), enforces unidirectional
  layer DAGs, complexity/size budgets, anti-bypass disable locks, and remediation-injecting
  ratchets via check_code_health.py alongside millisecond native linters, enforces
  40-char SHA-pinned CI workflows with persist-credentials:false, runs privacy/secret
  leak scans, verifies live cloud CI check-runs, and idempotently applies anti-deadlock
  two-layer branch rulesets.
---

# Repository Standardization, Code-Health Ratchets, CI Hardening & Automated Branch Protection

Apply this skill whenever initializing a new repository, enforcing architectural layer boundaries and code-complexity ratchets, upgrading CI/typecheck/dead-code gates, or locking branch protection on an existing project. Adapt every artifact to the repository's actual stack, Git host, and team topology—never paste irrelevant tooling blindly. Always communicate and write user-facing reports in the user's language.

## Bundled Zero-Dependency Engines (`<skill-dir>/scripts/`)

| Script | Responsibility & Key Flags |
| :--- | :--- |
| `check_privacy.py` | **Secrets, Privacy & Path Hygiene**: Scans tracked (and `--include-untracked`) files including non-ASCII paths, UTF-16 BOM text, and `.env.example` contents for sensitive filenames, classic/fine-grained tokens (`ghp_*`, `github_pat_*`, `sk-*`, `glpat-*`, PGP/SSH keys), RFC 1918 private IPs (`--allow-private-ips`), and POSIX/Windows developer home paths (`--allow-home-paths`, `--exclude <path>`, `--json`). |
| `check_code_health.py` | **Architectural Layer DAG, Complexity/Size Budgets, Anti-Bypass & Ratchet Harness**:<br>**`inspect`** (`--repo .`, `--config code-health.json`, `--json`): Profiles polyglot source trees (`TS/JS/TSX`, `Python`, `Rust`, `Go`), reporting file/function/component lengths, positional params, control-flow nesting depth, branch counts, disable comments, blind catches, explicit TS `any`, and Rust `.unwrap()` hotspots.<br>**`init`** (`--repo .`, `--config code-health.json`, `--write-ratchet`, `--force`, `--json`): Generates declarative `code-health.json` (`version: 1`) with role-scoped `budgets`, `ignoreGlobs`, `fileLineExemptGlobs`, `layerRules`, `forbiddenPatterns`, and `antiBypass` gates—strict zero-debt baseline for greenfield repos, or `--write-ratchet` for brownfield repos to freeze legacy hotspots under symbol/file-anchored watermarks (`fileLines`, `explicitAnyByFile`, `suppressionsByFile`, `functions["path::symbol"]`).<br>**`verify`** (`--repo .`, `--config code-health.json`, `--update-ratchet-down`, `--json`): Enforces unidirectional layer DAGs, complexity/size budgets, anti-bypass locks, and monotonic ratchets in `<0.5s`, emitting OpenAI Harness-style remediation prompts that guide clean refactoring and forbid AI reward-hacking (`--update-ratchet-down` tightens watermarks as legacy debt shrinks). |
| `sync_branch_rules.py` | **CI Workflow Supply-Chain Audit & Two-Layer Anti-Deadlock Branch Rulesets**:<br>**`audit`** (`--skip-governance-files`, `--remote`, `--json`): Enforces 40-char Action commit SHAs, least-privilege top-level `permissions: contents: read` (or `{}`), `persist-credentials: false`, `timeout-minutes`, non-cancelling release concurrency, and governance baseline.<br>**`inspect`** (`--remote`, `--json`): Detects Git host (GitHub / GHES / GitLab / Gitea) and discovers PR-eligible required status checks while excluding `push`-only deploy/release workflows, `branches-ignore`/`!branch` exclusions, non-sync PR `types`, and `paths:`-filtered partial workflows so PRs never deadlock.<br>**`apply`** (`--mode solo\|team`, `--approvals <0-10>`, `--check <name>`, `--ref <sha>`, `--branch <name>`, `--repo-slug <owner/repo>`, `--api-base <url>`, `--allow-unverified-checks`, `--dry-run`, `--no-network`, `--json`): Verifies live green check-runs on GitHub first (expanding matrix/reusable job names per workflow, picking newest re-runs, and binding `github-actions` `app_id=15368`), then idempotently creates/updates two layered Rulesets with host-isolated token routing and graceful manual fallback. |

---

## 1. Stage 0 · Stack, Code-Health, Host & Governance Discovery (Read-Only First)

Inspect the repository before editing files:
```bash
python3 <skill-dir>/scripts/sync_branch_rules.py inspect --repo . --json
python3 <skill-dir>/scripts/check_code_health.py inspect --repo . --json
python3 <skill-dir>/scripts/check_privacy.py --repo . --include-untracked
```
1. **Language & Runtime Stacks**: Node/TypeScript (`package.json`, `tsconfig.json`), Python (`pyproject.toml`, `tests/`), Go (`go.mod`), Rust (`Cargo.toml`), JVM, .NET, PowerShell (`*.ps1`), Shell (`*.sh`), Docker (`Dockerfile`).
2. **Architectural Layers & Greenfield vs. Brownfield Health**: Map unidirectional module layers (e.g. `Types/Shared -> Domain/Service -> Runtime/Server | Client/UI`), identify role-exempt paths for `fileLineExemptGlobs` (`tests/**`, i18n dictionaries, generated artifacts, zero-dependency single-file portable scripts), and use `check_code_health.py inspect` to select strict `init` (greenfield) vs `init --write-ratchet` (brownfield).
3. **Distribution Shape**: Package registry (`npm`, `PyPI`, `crates.io`), source/plugin/skill archive (`git archive`, binary installer), or container/web service.
4. **Existing Required Checks & Git Host**: Identify the remote host (`github`, `gitlab`, `gitea`, etc.) and, if remote branch rules already exist (e.g. `gh api repos/<owner>/<repo>/rules/branches/<default>`), preserve existing required CI job **names** when refactoring workflows.

---

## 2. Stage 1 · Governance & Packaging Hygiene Baseline

Establish or audit these repository-root files (tailored concisely to the project):

| File | Purpose & Non-Negotiable Content |
| :--- | :--- |
| `AGENTS.md` | Single source of truth for AI agents & engineers: architectural layer invariants, anti-reward-hacking rules (refactor cleanly; never silence `code-health.json` with disable comments or single-line cramming), forbidden direct mutations, exact local verification commands (including `check_code_health.py verify --repo .`), privacy rules (RFC 5737 doc IPs only), and PR-first release discipline. |
| `CONTRIBUTING.md` | Exact local test/typecheck/lint/code-health/build commands per OS, required CI check names, and release process pointer. |
| `SECURITY.md` | Private vulnerability reporting channel (e.g. GitHub Private Vulnerability Reporting), trust boundaries, and secrets/opt-out environment variables. |
| `code-health.json` | Declarative `version: 1` code-health contract: `budgets` (`maxFileLines: 900`, `maxFunctionLines: 140`, `maxComponentLines: 220`, `maxPositionalParams: 5`, `maxNestingDepth: 5`, `maxBranches: 30`), `fileLineExemptGlobs`, unidirectional `layerRules`, domain `forbiddenPatterns`, `antiBypass` locks, and symbol-anchored `ratchet` watermarks. |
| `.github/CODEOWNERS` | Explicit default review owner(s) (`* @<owner>` or path-scoped owners). |
| `.github/dependabot.yml` | Weekly grouped updates for every detected package ecosystem **plus `github-actions`** (keeps SHA-pinned Actions updated automatically). |
| `.gitattributes` | Explicit line endings (`* text=auto eol=lf`; `*.{ps1,cmd,bat} text eol=crlf`), `code-health.json export-ignore`, and `export-ignore` on dev-only paths (`.editorconfig`, `.gitattributes`, `.github`, `.gitignore`, `AGENTS.md`, `CONTRIBUTING.md`, `tests`, `scripts`, linter configs, heavy docs media) when shipping `git archive` packages. |
| `.editorconfig` | Consistent `utf-8`, LF/CRLF, indentation, and final newline rules. |

---

## 3. Stage 2 · Architectural Fitness, Code-Health Ratchet, Fast Linters & CI Supply-Chain Security

Consult [references/stack-checks.md](references/stack-checks.md) for the **Two-Tier Agent Code Quality Harness** and millisecond native linter templates, and enforce these **universal CI & code-hygiene rules**:

1. **Architectural Fitness, Code Health Ratchet & Fast Native Linters**:
   - **Bootstrap `code-health.json`**:
     - *Greenfield repos*: Run `python3 <skill-dir>/scripts/check_code_health.py init --repo .` for strict zero-debt budgets from commit one.
     - *Brownfield repos*: Run `python3 <skill-dir>/scripts/check_code_health.py init --repo . --write-ratchet` to snapshot legacy hotspots by symbol/file (`fileLines`, `explicitAnyByFile`, `suppressionsByFile`, `functions["path::symbol"]`—never line-number-anchored, avoiding merge conflicts). New code enforces strict budgets immediately; legacy watermarks can only stay flat or shrink via `--update-ratchet-down`.
   - **Encode Layer DAG, Role Exemptions & Anti-Bypass Locks**:
     - Define unidirectional `layerRules` (`from`, `forbid`, `remediation`, e.g. `Types/Shared -> Domain/Service -> Runtime/Server | Client/UI`) and project-specific `forbiddenPatterns` (e.g. banning raw `writeFileSync` outside atomic persistence helpers).
     - List `tests/**`, i18n dictionaries, generated artifacts, and zero-dependency single-file portable scripts in `fileLineExemptGlobs` (exempting `maxFileLines` while **still** checking per-function complexity inside them) and keep `antiBypass` enabled (`forbidDisableComments`, `forbidEmptyCatch`, `trackExplicitAny`, `forbidRustUnwrap`).
   - **Pair with Millisecond Native Linters & Wire into CI + `AGENTS.md`**:
     - Combine Tier 1 (`check_code_health.py verify --repo .`, `<0.5s`, remediation-injecting errors) with Tier 2 compiler/type-aware fast linters (`tsc --noEmit` + Biome/`oxlint`/`typescript-eslint`, `ruff` + `pyright`/`mypy`, `cargo clippy`, `golangci-lint`; keep heavy taint SAST like `Opengrep`/`Semgrep` strictly in Linux cloud CI for web/API pipelines).
     - Wire `check_code_health.py verify --repo .` (vendoring `scripts/check_code_health.py` into the repository when standalone cloud runners execute CI) into **`AGENTS.md`**, **`CONTRIBUTING.md`**, and **both Linux (`ubuntu-latest`) and Windows (`windows-latest`) CI jobs**.
2. **Dynamic 40-Char Commit SHA Pinning & Hardened Checkout**:
   - Resolve live 40-char commit SHAs via `git ls-remote --tags` (dereferencing annotated `^{}` tags) with trailing `# vX.Y.Z` comments; **never** use floating `@v4` or `@main`.
   - Pass `with: { persist-credentials: false }` on **every** `actions/checkout` step so `GITHUB_TOKEN` is never persisted in `.git/config` during test/build execution.
3. **Least-Privilege Permissions & Safe Concurrency**:
   - Declare top-level `permissions: contents: read` in every workflow; elevate write/OIDC permissions only on isolated publish jobs.
   - Set `timeout-minutes` on every job. Use `cancel-in-progress: ${{ github.event_name == 'pull_request' }}` on CI workflows, and **never** set `cancel-in-progress: true` on tag/release publish workflows.
4. **Cross-OS Runner Truth & Static + Dead-Code Self-Tests**:
   - Whenever a project supports Windows/macOS/Linux (installers, CLIs, path containment, sync adapters), run CI on **both** `ubuntu-latest` and `windows-latest` (guarding POSIX-only `0600`/`0755` `st_mode` assertions with `os.name != "nt"`, resolving Windows 8.3 `RUNNER~1` temp paths via `.resolve()`, and passing `encoding="utf-8"` on subprocess pipes).
   - Pair runtime tests with strict static typechecking (`tsc --noEmit` even when Node runs `--experimental-strip-types --test`) and embed a lightweight unit test asserting workflow SHA-pinning + 0 unused imports / 0 dead exports so regressions fail locally in `<1s`.
5. **Local Verification Before Push**:
   ```bash
   python3 <skill-dir>/scripts/check_privacy.py --repo . --include-untracked
   python3 <skill-dir>/scripts/check_code_health.py verify --repo .
   python3 <skill-dir>/scripts/sync_branch_rules.py audit --repo .
   ```
   *(After refactoring legacy hotspots smaller, run `check_code_health.py verify --repo . --update-ratchet-down` to lock in the lower watermark.)* Run the full stack test/typecheck/linter suite and `git archive` purity check locally with **0 findings** before pushing.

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
