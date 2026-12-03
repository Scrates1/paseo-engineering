# Stack-Specific CI Quality & Security Gates

Attach only the sections matching languages actually present in the target repository.

## 1. Universal Gates (Every Repository)

- **Privacy & Secret Hygiene**:
  - Run `python3 <skill-dir>/scripts/check_privacy.py --repo .` (or a committed project script under `tests/`).
  - Blocks sensitive tracked filenames (`.env`, `*.pem`, `*.key`, `id_ed25519`, `authorized_keys`, `credentials.json`), secret patterns (private key headers, cloud/Git tokens, hardcoded password assignments), RFC 1918 private IPv4 addresses, and developer absolute home paths.
- **GitHub Actions Security**:
  - Top-level `permissions: contents: read`.
  - Every `uses:` pinned to a 40-hex commit SHA resolved live via `git ls-remote` with `# vX.Y.Z` comment.
  - `.github/dependabot.yml` includes `package-ecosystem: github-actions`.
- **Archive Purity (when distributing via `git archive` / ZIP)**:
  - `.gitattributes` marks `.github`, `tests`, `scripts`, linter configs, and build sources as `export-ignore`.
  - Release workflow verifies both required runtime files exist and excluded dev directories are absent.

## 2. Node.js / TypeScript

- **Locked install**: `npm ci` (or `pnpm install --frozen-lockfile`).
- **Lint & typecheck**: `eslint --max-warnings 0`, `tsc --noEmit` (or `tsc -b`).
- **Tests**: `vitest run` / `jest` / `node --test`.
- **Production vulnerability audit**: `npm audit --omit=dev --audit-level=high` (guards shipped runtime bundles without stalling CI on test-only devDependency majors; Dependabot handles weekly devDependency PRs).
- **Committed build artifact check (only for zero-Node-runtime bundles like `web/dist`)**: verify `git status --porcelain -- <dist-dir>` is empty after build.
- **Dependabot**: `package-ecosystem: npm` for each package directory.

## 3. Python

- **Lint & formatting**: `ruff check .` (or `flake8`) + `mypy` when typed.
- **Tests**: `pytest` or `python3 -m unittest discover -s tests -v`.
- **Security**: `pip-audit` (or `bandit -r src/` for security-sensitive services).
- **Dependabot**: `package-ecosystem: pip` (or `uv`).

## 4. PowerShell (Windows PowerShell 5.1 & PowerShell 7)

- **Dual-runtime CI matrix**: run test suites on both `shell: powershell` (5.1) and `shell: pwsh` (7) when supporting Windows 10/11 desktop users.
- **Static security & correctness lint**: commit `.PSScriptAnalyzerSettings.psd1` (mark `export-ignore` in `.gitattributes`) enabling security & bug-prevention rules:
  - `PSAvoidUsingInvokeExpression`
  - `PSAvoidUsingPlainTextForPassword`
  - `PSAvoidUsingConvertToSecureStringWithPlainText`
  - `PSAvoidUsingUsernameAndPasswordParams`
  - `PSAvoidUsingAllowUnencryptedAuthentication`
  - `PSAvoidUsingBrokenHashAlgorithms`
  - `PSAvoidUsingComputerNameHardcoded`
  - `PSAvoidUsingCmdletAliases`
  - `PSAvoidUsingWMICmdlet`
  - `PSPossibleIncorrectComparisonWithNull`
  - `PSPossibleIncorrectUsageOfAssignmentOperator`
  - `PSPossibleIncorrectUsageOfRedirectionOperator`
  - `PSUseDeclaredVarsMoreThanAssignments`
  - `PSAvoidDefaultValueSwitchParameter`
- **PS 5.1 compatibility guardrails**: forbid PS 7-only operators (`? :`, `??`, `&&`, `||`, `ConvertFrom-Json -AsHashtable`), enforce `Set-StrictMode -Version Latest`, and wrap dynamic arrays in `@(...)`.

## 5. POSIX Shell / Bash

- **Syntax check**: `sh -n` on POSIX scripts; `bash -n` on Bash scripts.
- **Static analysis**: `shellcheck` across all shell scripts.
- **Safety defaults**: `set -euo pipefail` in Bash scripts; quote all variable expansions (`"$var"`).

## 6. Go / Rust

- **Go**: `go vet ./...`, `go test -race ./...`, `govulncheck ./...`; Dependabot `gomod`.
- **Rust**: `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test`, `cargo audit`; Dependabot `cargo`.
