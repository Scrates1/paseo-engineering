# Two-Tier Agent Code Quality Harness & Stack-Specific CI Gates

Attach only the sections matching languages and distribution shapes actually present in the target repository.

## Why Two Tiers? (High-Signal Backpressure Without AI Reward-Hacking)

Unchecked AI coding loops erode codebases via monolithic files, deep control-flow nesting, reverse layer imports, and silent `@ts-ignore` / `# noqa` / empty `catch {}` escapes—yet bloated stylistic linter presets trigger AI **reward-hacking** (cramming statements onto one line, deleting docstrings, or sprinkling disable directives). Enforce backpressure in **two complementary tiers**:

| Tier | Share of Backpressure | Speed & Footprint | What It Enforces |
| :--- | :--- | :--- | :--- |
| **Tier 1 · Universal Structural & Architectural Harness** | **~80%** (every repo, polyglot) | **`<0.5s`**, Python 3.8+ stdlib only (`check_code_health.py` + `code-health.json`) | Unidirectional architectural layer DAGs (`layerRules`), role-scoped file/component/function budgets, positional-param / nesting / branch ceilings, domain `forbiddenPatterns`, `antiBypass` disable-comment & blind-catch locks, symbol-anchored monotonic `ratchet`, and **OpenAI Harness-style remediation prompts** telling the agent *how* to refactor cleanly. |
| **Tier 2 · Compiler & Millisecond Type-Aware Native Linters** | **~20%** (language-specific semantics) | **Millisecond Rust binaries** + native typecheckers | Sound static types, async/promise lifetime hazards, unchecked error returns, resource leaks, and unsafe blocks—curated to **zero stylistic bikeshedding**. |

---

## 1. Universal Gates & Tier 1 `code-health.json` Contract (Every Repository)

### 1.1 Architectural Fitness & Code-Health Ratchet (`check_code_health.py`)

- **CLI Contract**:
  ```bash
  # Read-only hotspot & layer discovery
  python3 <skill-dir>/scripts/check_code_health.py inspect --repo . [--config code-health.json] [--json]

  # Bootstrap config (omit --write-ratchet for strict greenfield; pass --write-ratchet for brownfield)
  python3 <skill-dir>/scripts/check_code_health.py init --repo . [--config code-health.json] [--write-ratchet] [--force] [--json]

  # Enforce in <0.5s locally & in Linux/Windows CI (--update-ratchet-down tightens watermarks after cleanups)
  python3 <skill-dir>/scripts/check_code_health.py verify --repo . [--config code-health.json] [--update-ratchet-down] [--json]
  ```
- **Declarative `code-health.json` Template** (placed at repository root and marked `code-health.json export-ignore` in `.gitattributes`):
  ```json
  {
    "version": 1,
    "ignoreGlobs": [".git/**", "node_modules/**", "dist/**", "build/**", "target/**", ".venv/**"],
    "fileLineExemptGlobs": ["tests/**", "**/locales/**", "**/*.generated.*", "scripts/*.py"],
    "budgets": {
      "maxFileLines": 900,
      "maxFunctionLines": 140,
      "maxComponentLines": 220,
      "maxPositionalParams": 5,
      "maxNestingDepth": 5,
      "maxBranches": 30
    },
    "layerRules": [
      {
        "name": "types-must-stay-pure",
        "from": ["src/types/**"],
        "forbid": ["src/domain/**", "src/server/**", "src/ui/**"],
        "remediation": "Keep Types/Shared pure; move runtime logic upward into Domain/Service or Server/UI."
      },
      {
        "name": "domain-cannot-import-adapters",
        "from": ["src/domain/**"],
        "forbid": ["src/server/**", "src/ui/**"],
        "remediation": "Enforce Types/Shared -> Domain/Service -> Runtime/Server | Client/UI; inject IO via ports/interfaces."
      }
    ],
    "forbiddenPatterns": [
      {
        "id": "no-raw-write-file-sync",
        "globs": ["src/**/*.ts"],
        "excludeGlobs": ["src/persistence/atomic.ts"],
        "regex": "\\bwriteFileSync\\s*\\(",
        "remediation": "Use atomicWriteFile() from src/persistence/atomic.ts (temp file + fsync + rename) instead of raw writeFileSync."
      }
    ],
    "antiBypass": {
      "forbidDisableComments": true,
      "forbidEmptyCatch": true,
      "trackExplicitAny": true,
      "forbidRustUnwrap": true
    },
    "ratchet": {
      "fileLines": {},
      "explicitAnyByFile": {},
      "suppressionsByFile": {},
      "functions": {}
    }
  }
  ```
- **Key Semantics & Anti-Reward-Hacking Design**:
  - **Role-Scoped Exemptions (`fileLineExemptGlobs`)**: Exempts `tests/**`, i18n dictionaries, generated artifacts, and zero-dependency single-file portable scripts from `maxFileLines` while **still** checking per-function complexity (`maxFunctionLines`, `maxPositionalParams`, `maxNestingDepth`, `maxBranches`) inside them.
  - **Clean Signature & Control-Flow Accounting**: Keyword-only `*` parameters in Python and destructured typed Options objects (`{ a, b }: Opts`) in TypeScript count without `maxPositionalParams` penalty; flat `if`/`elif` and `else if` chains do not inflate `maxNestingDepth`; `.tsx` components use `maxComponentLines` (`220`).
  - **Anti-Bypass Lock (`antiBypass`)**: `forbidDisableComments` blocks `@ts-ignore`, `@ts-expect-error`, `eslint-disable`, `biome-ignore`, `# noqa`, `# type: ignore`, `// nolint`, and `#[allow]`; `forbidEmptyCatch` blocks blind `except: pass` / `except Exception: pass` and empty `catch {}`; `trackExplicitAny` tracks TypeScript `: any` / `as any`; `forbidRustUnwrap` blocks non-test `.unwrap()`.
  - **Conflict-Free Symbol Ratchet (`ratchet`)**: Watermarks anchor to files and `"path::symbol"` keys (`fileLines`, `explicitAnyByFile`, `suppressionsByFile`, `functions["path::symbol"]`)—**never** line numbers, so unrelated edits never trigger merge conflicts. New files/functions enforce strict budgets immediately; legacy hotspots can only stay flat or shrink via `--update-ratchet-down`.
  - **Remediation-Injecting Errors**: Every failure prints an OpenAI Harness-style remediation prompt instructing the agent *how* to refactor cleanly (early-return guard clauses, pure domain sub-modules, `unknown` + schema narrowing, typed Options objects) and forbidding reward-hacking (statement cramming, comment deletion, disable directives).

### 1.2 Privacy, Supply-Chain & Packaging Hygiene

- **Privacy & Secret Hygiene (`check_privacy.py`)**:
  - Run `python3 <skill-dir>/scripts/check_privacy.py --repo .` in CI (and `--include-untracked` locally).
  - Blocks sensitive tracked filenames (`.env`, `*.pem`, `*.key`, `id_ed25519`, `authorized_keys`, `credentials.json`), secret patterns (private key headers, cloud/Git tokens, hardcoded password assignments), RFC 1918 private IPv4 addresses, and developer absolute home paths.
- **Workflow Supply-Chain Security (`sync_branch_rules.py audit`)**:
  - Top-level `permissions: contents: read` on every workflow.
  - Every third-party `uses:` pinned to a live 40-char lowercase hex commit SHA (`git ls-remote --tags` dereferencing `^{}`) with a `# vX.Y.Z` comment.
  - Every `actions/checkout` step configured with `with: { persist-credentials: false }`.
  - Explicit `timeout-minutes` on every job; never set `cancel-in-progress: true` on tag/release publish workflows.
  - `.github/dependabot.yml` includes `package-ecosystem: "github-actions"`.
- **Self-Enforcing Repo Hygiene Unit Test**:
  - Add a fast (`<1s`) repository test asserting workflow 40-char SHA pinning, `persist-credentials: false`, zero unused imports, and zero dead unreferenced exports/helpers so technical debt cannot silently accumulate.
- **Archive Purity (when distributing via `git archive` / ZIP)**:
  - `.gitattributes` marks `code-health.json`, `.editorconfig`, `.gitattributes`, `.github`, `.gitignore`, `AGENTS.md`, `CONTRIBUTING.md`, `tests`, `scripts`, linter configs, and heavy docs media as `export-ignore`.
  - CI runs `git archive` into `$RUNNER_TEMP` and verifies both required runtime files exist and dev-only paths are absent.

---

## 2. TypeScript / JavaScript (Tier 2 Fast Templates)

- **Locked or isolated install**: `npm ci` / `pnpm install --frozen-lockfile` (or `--no-save --no-package-lock` for zero-lockfile plugin subpackages).
- **Mandatory Static Typecheck (`tsc --noEmit`)**:
  - **Trap Warning**: Node 22+ `node --experimental-strip-types --test`, Bun, and esbuild strip TypeScript annotations without checking types—missing interface drift and Temporal Dead Zone (`TS2454`) bugs! Always run `tsc --noEmit` (`"strict": true`) in CI alongside runtime tests.
- **Fast AST Lint via Biome (`biome.json`, Millisecond Rust Binary)**:
  ```json
  {
    "$schema": "https://biomejs.dev/schemas/1.9.4/schema.json",
    "linter": {
      "enabled": true,
      "rules": {
        "recommended": false,
        "correctness": { "useExhaustiveDependencies": "error" },
        "suspicious": {
          "noExplicitAny": "error",
          "noAsyncPromiseExecutor": "error",
          "noEmptyBlockStatements": "error"
        }
      }
    }
  }
  ```
- **Type-Aware Promise Safety (`typescript-eslint` or `oxlint --type-aware`)**:
  - Specifically enforce `@typescript-eslint/no-floating-promises` and `@typescript-eslint/no-misused-promises` so unawaited promises and async callbacks passed to void listeners never swallow rejections:
  ```js
  // eslint.config.mjs (minimal type-aware async gate)
  import tseslint from "typescript-eslint";
  export default tseslint.config({
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: { parser: tseslint.parser, parserOptions: { projectService: true } },
    plugins: { "@typescript-eslint": tseslint.plugin },
    rules: {
      "@typescript-eslint/no-floating-promises": "error",
      "@typescript-eslint/no-misused-promises": "error"
    }
  });
  ```
- **Tests, Prod Audit & Artifact Parity**: `vitest run` / `jest` / `node --test` + `npm audit --omit=dev --audit-level=high` + `git status --porcelain` clean after build.

---

## 3. Python (Tier 2 Fast Templates)

- **Millisecond AST Lint via Ruff (`pyproject.toml`)**:
  ```toml
  [tool.ruff.lint]
  select = [
    "F401",    # unused imports
    "C901",    # McCabe cyclomatic complexity
    "PLR0913", # too many function arguments
    "E722",    # bare except:
    "BLE001",  # blind except Exception:
    "S110",    # try-except-pass silent error swallowing
    "B006",    # mutable default argument ([] / {})
    "TID251",  # banned module / dangerous API imports
  ]

  [tool.ruff.lint.mccabe]
  max-complexity = 12

  [tool.ruff.lint.pylint]
  max-args = 5
  ```
- **Static Typecheck & Dependency Audit**:
  - External-dependency apps/services: `pyright` or `mypy` + `pip-audit`; Dependabot `pip` / `uv`.
  - Zero-dependency portable stdlib packages (targeting Python 3.8+): parse all `.py` files with `ast.parse(src, feature_version=(3, 8))` and reject 3.9+/3.11+ APIs (`tomllib`, `removeprefix`, `removesuffix`, `is_relative_to`, runtime `isinstance(x, A | B)`).
- **Zero-Bytecode & Windows Cross-Platform Test Hygiene**:
  - Run `python3 -B -m unittest discover -s tests -p "test_*.py" -v` (or `PYTHONDONTWRITEBYTECODE=1 pytest`) so `__pycache__` / `.pyc` artifacts never pollute workspaces.
  - Guard POSIX permission-bit assertions (`stat().st_mode & 0o777 == 0o600` / `0o755`) with `if os.name != "nt":`.
  - Resolve `tempfile.TemporaryDirectory()` paths via `.resolve()` before string comparisons (Windows runners expose 8.3 short paths like `C:\Users\RUNNER~1\...` vs resolved `C:\Users\runneradmin\...`).
  - Pass `target_is_directory=True` on directory symlinks, handle `OSError` when Windows symlink privileges are absent, and pass `encoding="utf-8"` to `subprocess.run(..., text=True)`.

---

## 4. Rust (Tier 2 Fast Templates)

- **Strict Clippy Gate (`cargo clippy --all-targets -- -D warnings`)**:
  - Deny panicking shortcuts in production crates and require safety invariants on `unsafe` blocks via `Cargo.toml` + `clippy.toml`:
  ```toml
  # Cargo.toml (or [workspace.lints.clippy])
  [lints.clippy]
  cognitive_complexity = "deny"
  too_many_arguments = "deny"
  unwrap_used = "deny"
  expect_used = "deny"
  undocumented_unsafe_blocks = "deny"
  ```
  ```toml
  # clippy.toml (keep non-test crates panic-free while allowing ergonomic assertions in #[cfg(test)])
  cognitive-complexity-threshold = 20
  too-many-arguments-threshold = 5
  allow-unwrap-in-tests = true
  allow-expect-in-tests = true
  ```
- **Format, Tests & Supply Chain**: `cargo fmt --check`, `cargo test --locked`, `cargo audit`; Dependabot `cargo`.

---

## 5. Go (Tier 2 Fast Templates)

- **High-Signal `golangci-lint` (`.golangci.yml`)**:
  ```yaml
  version: "2"
  linters:
    default: none
    enable:
      - gocognit   # cognitive complexity ceiling
      - errcheck   # unchecked error returns
      - govet      # suspicious compiler/runtime constructs
      - depguard   # unidirectional package layer boundaries
      - bodyclose  # unclosed net/http response body leaks
    settings:
      gocognit:
        min-complexity: 20
  ```
- **Race Detector & Vulnerability Check**: `go test -race ./...`, `govulncheck ./...`; Dependabot `gomod`.

---

## 6. PowerShell, POSIX Shell, JVM & .NET

- **PowerShell (Windows PowerShell 5.1 & PowerShell 7)**:
  - Run test suites on both `shell: powershell` (5.1) and `shell: pwsh` (7) when supporting Windows hosts.
  - Commit `.PSScriptAnalyzerSettings.psd1` (`export-ignore` in `.gitattributes`) enabling: `PSAvoidUsingInvokeExpression`, `PSAvoidUsingPlainTextForPassword`, `PSAvoidUsingConvertToSecureStringWithPlainText`, `PSAvoidUsingUsernameAndPasswordParams`, `PSAvoidUsingAllowUnencryptedAuthentication`, `PSAvoidUsingBrokenHashAlgorithms`, `PSAvoidUsingComputerNameHardcoded`, `PSAvoidUsingCmdletAliases`, `PSAvoidUsingWMICmdlet`, `PSPossibleIncorrectComparisonWithNull`, `PSPossibleIncorrectUsageOfAssignmentOperator`, `PSPossibleIncorrectUsageOfRedirectionOperator`, `PSUseDeclaredVarsMoreThanAssignments`, `PSAvoidDefaultValueSwitchParameter`.
  - Forbid PS 7-only operators (`? :`, `??`, `&&`, `||`, `ConvertFrom-Json -AsHashtable`), enforce `Set-StrictMode -Version Latest`, and wrap dynamic arrays in `@(...)`.
- **POSIX Shell / Bash**: `sh -n` / `bash -n` + `shellcheck`; enforce `set -euo pipefail` and quoted expansions (`"$var"`).
- **JVM (Gradle / Maven)**: `./gradlew check` or `mvn -B verify`; Dependabot `gradle` / `maven`.
- **.NET**: `dotnet build --configuration Release` + `dotnet test --no-build --configuration Release`; Dependabot `nuget`.

---

## 7. Optional AST Rewrites (`ast-grep`) & Cloud-Only Taint SAST

- **Custom Structural AST Rules & Codemods (`ast-grep` / `sg`)**:
  - When a project invariant requires syntax-tree matching or automated multi-file rewrites beyond `code-health.json` `forbiddenPatterns` regexes, use **`ast-grep` (`sg`)** (MIT-licensed single Rust binary) for fast local AST lint/rewrite rules across TypeScript, Python, Rust, and Go.
- **Cloud-Only Heavy Taint SAST (`Opengrep` / `Semgrep`)**:
  - Cross-function taint-tracking SAST (`Opengrep` / `Semgrep`) belongs **only in Linux cloud CI (`ubuntu-latest`)** for web/API SQLi, SSRF, and XSS pipelines—**never** inside the `<1s` local agent edit-verify loop or Windows native CI jobs.
