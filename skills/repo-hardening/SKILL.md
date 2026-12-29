---
name: repo-hardening
description: >-
  Repository hygiene baseline, native-linter & Python AST code-health gates, CI
  supply-chain hardening via zizmor, and automated two-layer branch protection
  workflow. Use when bootstrapping a repository, hardening CI workflows or code
  complexity, or locking branch protection rulesets: adapts governance files to
  the actual Git host, delegates language semantics and workflow security to
  native compilers/linters and zizmor while providing Python stdlib AST
  verification and tracked file-size ratchets via check_code_health.py
  (refusing silent false-greens on non-Python layer rules), scans working-tree
  path/IP/token leaks, verifies live non-skipped PR check-runs on GitHub, and
  idempotently applies anti-deadlock two-layer branch rulesets.
---

# Repository Hygiene, Native Code-Health Gates, CI Hardening & Branch Protection

Apply this skill when initializing a repository, wiring native static analysis and CI supply-chain gates, or locking branch protection. Adapt every file and check to the repository's actual language stack, Git host, and maintainer topology—never paste irrelevant boilerplate, hand-roll pseudo-compilers/YAML lexers, or vendor multi-thousand-line custom scripts into user repositories.

## Bundled Helper Scripts (`<skill-dir>/scripts/`, Python 3.8+ stdlib)

| Script | Exact Scope & Key Flags |
| :--- | :--- |
| `check_privacy.py` | **Working-Tree Path, Private-IP & Plaintext Token Hygiene**: Scans tracked files (and `--include-untracked`) for sensitive tracked filenames (excluding public `.pub` keys and `.env.example` templates), high-confidence plaintext tokens/credential URIs (ignoring `${VAR}` / `<password>` template placeholders), machine-specific RFC 1918 IPv4 addresses (`--allow-private-ips`, ignoring CIDR specs and version/section numbers), and developer home paths (`--allow-home-paths`, ignoring `/data/...` and standard container/placeholder users). Pair with `gitleaks` in CI for full Git commit-history scanning. |
| `check_code_health.py` | **Python AST Architecture/Complexity Gate & Tracked File-Line Ratchet**:<br>**`inspect` / `init` / `verify`** (`--repo .`, `--config code-health.json`, `--include-untracked`, `--write-ratchet`, `--update-ratchet-down`, `--json`):<br>• *All tracked source languages*: enforces honest `maxFileLines` budgets (`ratchet.fileLines`) and `forbiddenPatterns` regexes.<br>• *Python (`.py`) only*: enforces stdlib `ast` + `tokenize` unidirectional `layerRules`, per-function budgets (`maxFunctionLines`, `maxPositionalParams`, `maxNestingDepth`, `maxBranches`), disable-comment ratchets, and broad empty `except` checks.<br>• *Zero silent false-greens*: any `layerRules` entry matching 0 `.py` files fails with `invalid_layer_rule`. Enforce TS/JS, Rust, Go, and Java semantics/boundaries with native tools instead of vendoring this script into non-Python projects. |
| `sync_branch_rules.py` | **Governance Hygiene Check & Two-Layer GitHub Branch Rulesets**:<br>**`audit` / `inspect`** (`--skip-governance-files`, `--remote`, `--json`): Detects Git host/default branch, checks host-appropriate governance files, and lists `.github/workflows/*.{yml,yaml}` (delegating workflow YAML security auditing to `zizmor`).<br>**`apply`** (`--mode solo\|team`, `--approvals <0-10>`, `--check <name>`, `--ref <sha>`, `--dry-run`, `--no-network`, `--json`): Discovers non-skipped PR checks directly from GitHub's live `pull_request` workflow runs (or explicit `--check` flags), verifies `success`/`neutral` (never `skipped`) check-runs on the target ref, and idempotently upserts two layered Rulesets on `~DEFAULT_BRANCH` with graceful manual fallback on GitLab/Gitea or missing admin scopes. |

---

## 1. Stage 0 · Read-Only Stack, Host & Hygiene Discovery

Inspect the repository before changing files:
```bash
python3 <skill-dir>/scripts/sync_branch_rules.py inspect --repo . --json
python3 <skill-dir>/scripts/check_code_health.py inspect --repo . --json
python3 <skill-dir>/scripts/check_privacy.py --repo . --include-untracked
```
1. **Actual Stack & Target OS**: Detect active languages, existing linters/typecheckers, and real target platforms (run Windows CI runners only when the project actually ships cross-platform CLIs, installers, or path handling).
2. **Git Host & Existing Rules**: Detect `github`, `gitlab`, `gitea`, or local-only repos. If remote branch rules already exist, preserve existing required CI job names when refactoring workflows.

---

## 2. Stage 1 · Host-Adapted Governance & Packaging Hygiene

Create or update only the governance files appropriate to the host and delivery shape:

| File | Purpose & Scope |
| :--- | :--- |
| `AGENTS.md` | Architectural boundaries, exact local verification commands, privacy rules (RFC 5737 doc IPs only), and clean refactoring discipline (never silence linters with disable comments). |
| `CONTRIBUTING.md` | Exact local test/typecheck/lint/build commands and required CI check names. |
| `SECURITY.md` | Private vulnerability reporting channel and trust/secret boundaries. |
| `.editorconfig` / `.gitattributes` | Explicit UTF-8 & LF/CRLF rules; `export-ignore` on dev-only paths (`.github`, `tests`, `AGENTS.md`, `CONTRIBUTING.md`, linter configs) when shipping `git archive` packages. |
| `CODEOWNERS` & Dependabot | On GitHub repositories: `.github/CODEOWNERS` and `.github/dependabot.yml` (including `package-ecosystem: "github-actions"` with `cooldown: { default-days: 7 }`). On GitLab/Gitea: use native `CODEOWNERS` / Renovate instead of dead `.github/` files. |

---

## 3. Stage 2 · Native Static Analysis, `zizmor` Workflow Hardening & Local Verification

Consult [references/stack-checks.md](references/stack-checks.md) for stack-specific native tool configs:

1. **Delegate Language Semantics & Layer Boundaries to Native Compilers/Linters**:
   - **TypeScript / JavaScript**: `tsc --noEmit` (`"strict": true`) + `Biome` / `oxlint` / `typescript-eslint` (`no-floating-promises`, `no-misused-promises`, `no-explicit-any`, `no-restricted-imports`).
   - **Python**: `ruff` (`F401`, `C901`, `PLR0913`, `E722`, `BLE001`, `S110`, `B006`, `TID251`) + `pyright`/`mypy` (plus `check_code_health.py` when zero-dependency stdlib AST layer/complexity ratchets are desired).
   - **Rust / Go / JVM**: `cargo clippy --all-targets -- -D warnings`, `golangci-lint` (`gocognit`, `errcheck`, `depguard`, `bodyclose`) + `go test -race`, Gradle/Maven + `ArchUnit`/`Checkstyle`; use `ast-grep` (`sg`) for custom polyglot AST rules.
   - Do **not** vendor `check_code_health.py` into target application repositories or write redundant unit tests that re-grep workflow YAML files.
2. **Hardened Workflows Audited by `zizmor` (and Optional `actionlint`)**:
   - Pin every Action `uses:` across `.github/workflows/*.{yml,yaml}` and composite actions to a live 40-char lowercase commit SHA (`git ls-remote --tags` dereferencing `^{}`) with a `# vX.Y.Z` comment.
   - Pass `with: { persist-credentials: false }` on every `actions/checkout` step.
   - Keep top-level `permissions` strictly read-only (`contents: read` or `{}`); scope write/OIDC permissions to isolated publish jobs only and never check out untrusted PR heads inside `pull_request_target`.
   - Declare `timeout-minutes` on every non-reusable job so hung tasks never burn 6-hour defaults; never set `cancel-in-progress: true` on tag/release publish workflows.
   - Run **`zizmor --strict-collection .`** (`pipx run zizmor --strict-collection .` / `uvx zizmor --strict-collection .` / `'pip install --only-binary=:all: zizmor'`) in CI and locally so syntax/schema errors never warn-and-skip silently, auditing all workflows, composite actions, and `dependabot.yml` cooldowns; pair with `actionlint` for expression/shellcheck validation and `gitleaks` for full Git history secret scanning.
3. **Verify Locally Before Push**:
   ```bash
   python3 <skill-dir>/scripts/check_privacy.py --repo . --include-untracked
   python3 <skill-dir>/scripts/sync_branch_rules.py audit --repo .
   zizmor --strict-collection .
   ```
   Run the repository's native test, typecheck, and linter suite (and `check_code_health.py verify --repo .` if `code-health.json` is used) with 0 findings before pushing.

---

## 4. Stage 3 · Live Green CI Verification & Two-Layer Branch Protection

Never lock a required status check before verifying it passes (`conclusion` in `success`/`neutral`, never `skipped`) on remote runners:

1. **Confirm Cloud PR Check-Runs Pass**: Open/push the PR (or pass explicit `--check <job-name>` flags on an initial `main` push or when `paths:`-filtered PR workflows exist) and verify all required jobs complete green. Exclude conditional or path-filtered jobs that do not run on every PR so PRs never deadlock.
2. **Apply Two-Layer GitHub Rulesets (`--mode solo` vs `--mode team`)**:
   - **Layer 1 · `Main safety lock (no force-push or deletion)`** (`bypass_actors: []`): Blocks force-push and branch deletion on `~DEFAULT_BRANCH` even for Repository Admins.
   - **Layer 2 · `Main PR & CI status checks`**: Enforces PR thread resolution, stale-review dismissal, and `required_status_checks` bound to `github-actions` (`app_id=15368`). `--mode solo` grants Repository Admin bypass on Layer 2 only for fast-forward pushes; `--mode team` enforces strict PR reviews for everyone.
   ```bash
   python3 <skill-dir>/scripts/sync_branch_rules.py apply --repo . --mode solo --dry-run
   python3 <skill-dir>/scripts/sync_branch_rules.py apply --repo . --mode solo
   ```
