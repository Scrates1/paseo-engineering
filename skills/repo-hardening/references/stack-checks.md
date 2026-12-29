# Native Static-Analysis Gates, Python AST Ratchets & CI Hardening Templates

Attach only the checks matching languages and distribution shapes actually present in the target repository.

## Architectural Principle: Real Compilers & ASTs Over Regex Imitation

Never use regex lexers to imitate non-Python compilers, and never vendor multi-thousand-line custom linters into application repositories:

| Responsibility | Tooling Choice | Why |
| :--- | :--- | :--- |
| **TypeScript / JS / Rust / Go / JVM semantics, complexity & import boundaries** | Native compilers & millisecond Rust/Go binaries (`tsc`, `Biome`/`oxlint`/`typescript-eslint`, `cargo clippy`, `golangci-lint`, `ArchUnit`, `ast-grep`) | True type-checked AST/HIR precision, catches anonymous callbacks/closures, zero false syntax errors, and zero vendored script drift. |
| **Python stdlib-only AST boundaries & tracked file-line ratchets** | `ruff` + `pyright`/`mypy` (and optional `<skill-dir>/scripts/check_code_health.py` + `code-health.json`) | `check_code_health.py` uses Python's real `ast` + `tokenize` modules for `.py` imports/complexity and tracks honest file-line ceilings across tracked files—failing explicitly (`invalid_layer_rule`) if `layerRules` match 0 Python files. |
| **Secrets, privacy & workflow supply-chain security** | `check_privacy.py` + `gitleaks` (CI history) + `zizmor` (+ optional `actionlint`) + `sync_branch_rules.py` | Fast working-tree path/IP/token hygiene locally, full Git history scanning in CI, real YAML/expression AST workflow security auditing via `zizmor` (`unpinned-uses`, `artipacked`, `excessive-permissions`, `dangerous-triggers`, `template-injection`, `dependabot-cooldown`), and live cloud PR check-run verification before Ruleset locking. |

---

## 1. Optional `code-health.json` Contract (`check_code_health.py`)

Use `code-health.json` primarily for Python repositories needing zero-dependency stdlib AST `layerRules` / function complexity ratchets, or polyglot repositories tracking `maxFileLines` / `forbiddenPatterns` watermarks:

```bash
python3 <skill-dir>/scripts/check_code_health.py inspect --repo . [--include-untracked] [--json]
python3 <skill-dir>/scripts/check_code_health.py init --repo . [--write-ratchet] [--force] [--json]
python3 <skill-dir>/scripts/check_code_health.py verify --repo . [--update-ratchet-down] [--json]
```

```json
{
  "version": 1,
  "ignoreGlobs": ["**/.git/**", "**/node_modules/**", "**/dist/**", "**/build/**", "**/target/**", "**/.venv/**"],
  "fileLineExemptGlobs": ["tests/**", "**/locales/**", "**/*.generated.*"],
  "budgets": {
    "maxFileLines": 900,
    "maxFunctionLines": 140,
    "maxPositionalParams": 5,
    "maxNestingDepth": 5,
    "maxBranches": 30
  },
  "layerRules": [
    {
      "name": "domain-cannot-import-adapters",
      "from": ["src/domain/**/*.py"],
      "forbid": ["src/server/**", "src/cli/**"],
      "remediation": "Keep Python domain modules pure; pass adapters via explicit interfaces."
    }
  ],
  "forbiddenPatterns": [
    {
      "id": "no-non-atomic-write",
      "globs": ["src/**/*.py"],
      "excludeGlobs": ["src/persistence/atomic.py"],
      "regex": "\\.write_(?:text|bytes)\\s*\\(",
      "scanStrippedCode": true,
      "remediation": "Use atomic temp-file + os.fsync + os.replace helpers."
    }
  ],
  "antiBypass": {
    "forbidDisableComments": true,
    "forbidEmptyCatch": true
  },
  "ratchet": {
    "fileLines": {},
    "suppressionsByFile": {},
    "functions": {}
  }
}
```

- **Tracked Files by Default**: Scans `git ls-files --cached` by default so untracked local scratch files never cause false failures; pass `--include-untracked` only when desired.
- **No Silent False-Greens**: `layerRules` only evaluate Python `ast` imports. If `from` matches `0` `.py` files (for example, non-Python or stale paths), `verify` fails immediately with `invalid_layer_rule`.

---

## 2. TypeScript / JavaScript

- **Locked install & strict typecheck**: `npm ci` / `pnpm install --frozen-lockfile` + `tsc --noEmit` (`"strict": true`; mandatory even when running `node --experimental-strip-types --test`, Bun, or esbuild).
- **Fast AST Lint via Biome (`biome.json`)**:
  ```json
  {
    "$schema": "https://biomejs.dev/schemas/1.9.4/schema.json",
    "linter": {
      "enabled": true,
      "rules": {
        "recommended": false,
        "complexity": { "noExcessiveCognitiveComplexity": { "level": "error", "options": { "maxAllowedComplexity": 20 } } },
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
- **Type-Aware Promise & Layer Boundaries (`typescript-eslint` or `oxlint --type-aware`)**:
  - Enforce `@typescript-eslint/no-floating-promises`, `@typescript-eslint/no-misused-promises`, and `no-restricted-imports` for unidirectional client/domain/server layer boundaries (covering all functions, closures, and route callbacks).

---

## 3. Python

- **Fast AST Lint via Ruff (`pyproject.toml`)**:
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
    "TID251",  # banned module / layer imports
  ]

  [tool.ruff.lint.mccabe]
  max-complexity = 12

  [tool.ruff.lint.pylint]
  max-args = 5
  ```
- **Typecheck & Cross-Platform Test Hygiene**:
  - `pyright` or `mypy` + `pip-audit` (for external-dependency apps).
  - Run tests with `python3 -B` / `PYTHONDONTWRITEBYTECODE=1`. When supporting Windows, guard POSIX `st_mode` checks with `os.name != "nt"`, `.resolve()` temp paths against 8.3 `RUNNER~1` aliases, and pass `encoding="utf-8"` to `subprocess.run`.

---

## 4. Rust, Go, JVM, Shell & SAST

- **Rust**: `cargo clippy --all-targets -- -D warnings` with `[lints.clippy]` (`cognitive_complexity = "deny"`, `too_many_arguments = "deny"`, `unwrap_used = "deny"`, `undocumented_unsafe_blocks = "deny"`, allowing unwrap/expect in `#[cfg(test)]` via `clippy.toml`), `cargo fmt --check`, `cargo test --locked`, `cargo audit`.
- **Go**: `golangci-lint` enabling `gocognit`, `errcheck`, `govet`, `depguard` (unidirectional package layer boundaries), and `bodyclose`; `go test -race ./...`; `govulncheck ./...`.
- **JVM / .NET**: `./gradlew check` or `mvn -B verify` (with `ArchUnit` for package layer rules) / `dotnet test --configuration Release`.
- **Shell / PowerShell**: `shellcheck` (`set -euo pipefail`) for Bash/POSIX; `PSScriptAnalyzer` (`Set-StrictMode -Version Latest`) for PowerShell.
- **Custom Polyglot AST Rules & Cloud SAST**: Use `ast-grep` (`sg`) for syntax-tree rules across languages; keep heavy cross-function taint SAST (`Opengrep` / `Semgrep`) and full-history `gitleaks` in Linux cloud CI.
