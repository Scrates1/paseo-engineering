# Stack-Specific CI Quality, Hygiene & Cross-Platform Gates

Attach only the sections matching languages and distribution shapes actually present in the target repository.

## 1. Universal Gates (Every Repository)

- **Privacy & Secret Hygiene**:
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
  - `.gitattributes` marks `.editorconfig`, `.gitattributes`, `.github`, `.gitignore`, `AGENTS.md`, `CONTRIBUTING.md`, `tests`, `scripts`, linter configs, and heavy docs media as `export-ignore`.
  - CI runs `git archive` into `$RUNNER_TEMP` and verifies both required runtime files exist and dev-only paths are absent.

## 2. Node.js / TypeScript

- **Locked or isolated install**: `npm ci` / `pnpm install --frozen-lockfile` (or `--no-save --no-package-lock` for zero-lockfile plugin subpackages).
- **Mandatory Static Typecheck (`tsc --noEmit`)**:
  - **Trap Warning**: Node 22+ `node --experimental-strip-types --test`, Bun, and esbuild strip TypeScript annotations without checking types—missing interface drift and Temporal Dead Zone (`TS2454`) bugs! Always run `tsc --noEmit` (`"strict": true`) in CI alongside runtime tests.
- **Lint & Tests**: `eslint --max-warnings 0` (when configured) + `vitest run` / `jest` / `node --test`.
- **Production vulnerability audit**: `npm audit --omit=dev --audit-level=high` (guards shipped runtime dependencies without stalling CI on dev-only tooling; Dependabot handles weekly `npm` updates).
- **Committed build/embedded artifact parity**: Verify `git status --porcelain` (or `--check` generator scripts) is clean after build.

## 3. Python

- **Zero-bytecode & UTF-8 test execution**: Run `python3 -B -m unittest discover -s tests -p "test_*.py" -v` (or `PYTHONDONTWRITEBYTECODE=1 pytest`) so `__pycache__` / `.pyc` artifacts never pollute workspaces.
- **Minimum Python AST Compatibility Gate**: When targeting broad Python compatibility (e.g. Python 3.8+ stdlib-only scripts), parse all `.py` files with `ast.parse(src, feature_version=(3, 8))` and reject 3.9+/3.11+ stdlib/methods (`tomllib`, `removeprefix`, `removesuffix`, `is_relative_to`, runtime `isinstance(x, A | B)`).
- **Windows Cross-Platform Test Hygiene**:
  - Guard POSIX permission-bit assertions (`stat().st_mode & 0o777 == 0o600` / `0o755`) with `if os.name != "nt":`.
  - Resolve `tempfile.TemporaryDirectory()` paths via `.resolve()` before string path comparisons (Windows runners expose 8.3 short paths like `C:\Users\RUNNER~1\...` vs resolved `C:\Users\runneradmin\...`).
  - Pass `target_is_directory=True` on directory symlinks, handle `OSError` when Windows symlink privileges are absent, and pass `encoding="utf-8"` to `subprocess.run(..., text=True)`.
- **Lint & Security (for external-dependency apps)**: `ruff check .` + `mypy` + `pip-audit`; Dependabot `pip` / `uv`.

## 4. PowerShell (Windows PowerShell 5.1 & PowerShell 7)

- **Dual-runtime CI matrix**: Run test suites on both `shell: powershell` (5.1) and `shell: pwsh` (7) when supporting Windows desktop/server hosts.
- **Static security & correctness lint**: Commit `.PSScriptAnalyzerSettings.psd1` (`export-ignore` in `.gitattributes`) enabling:
  - `PSAvoidUsingInvokeExpression`, `PSAvoidUsingPlainTextForPassword`, `PSAvoidUsingConvertToSecureStringWithPlainText`, `PSAvoidUsingUsernameAndPasswordParams`
  - `PSAvoidUsingAllowUnencryptedAuthentication`, `PSAvoidUsingBrokenHashAlgorithms`, `PSAvoidUsingComputerNameHardcoded`
  - `PSAvoidUsingCmdletAliases`, `PSAvoidUsingWMICmdlet`, `PSPossibleIncorrectComparisonWithNull`
  - `PSPossibleIncorrectUsageOfAssignmentOperator`, `PSPossibleIncorrectUsageOfRedirectionOperator`, `PSUseDeclaredVarsMoreThanAssignments`, `PSAvoidDefaultValueSwitchParameter`
- **PS 5.1 compatibility**: Forbid PS 7-only operators (`? :`, `??`, `&&`, `||`, `ConvertFrom-Json -AsHashtable`), enforce `Set-StrictMode -Version Latest`, and wrap dynamic arrays in `@(...)`.

## 5. POSIX Shell / Bash

- **Syntax & Static Analysis**: `sh -n` / `bash -n` + `shellcheck`; enforce `set -euo pipefail` and quoted expansions (`"$var"`).

## 6. Go / Rust / JVM / .NET

- **Go**: `go vet ./...`, `go test -race ./...`, `govulncheck ./...`; Dependabot `gomod`.
- **Rust**: `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test --locked`, `cargo audit`; Dependabot `cargo`.
- **JVM (Gradle / Maven)**: `./gradlew check` or `mvn -B verify`; Dependabot `gradle` / `maven`.
- **.NET**: `dotnet build --configuration Release` + `dotnet test --no-build --configuration Release`; Dependabot `nuget`.
