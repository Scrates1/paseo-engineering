# 各技术栈 CI 质量与安全门禁对照表

仅按目标仓库实际存在的语言技术栈启用对应章节，避免无谓堆砌。

## 1. 通用门禁（所有仓库必选）

- **隐私与密钥防泄漏**：
  - 执行 `python3 <skill-dir>/scripts/check_privacy.py --repo .`（或在项目中落盘脚本并接入 CI）。
  - 拦截敏感已跟踪路径（`.env`、`*.pem`、`*.key`、`id_ed25519`、`authorized_keys`、`credentials.json`）、私钥头与 Token、RFC 1918 私网 IPv4、以及开发者绝对主目录路径。
- **GitHub Actions 供应链安全**：
  - 顶层 `permissions: contents: read`。
  - 所有第三方 `uses:` 通过 `git ls-remote` 现场查询并锁定 40 位 Commit SHA，附 `# vX.Y.Z` 注释。
  - `.github/dependabot.yml` 必须包含 `package-ecosystem: github-actions`。
- **发布包纯净度（适用于 `git archive` / ZIP 分发）**：
  - `.gitattributes` 对 `.github`、`tests`、`scripts`、静态分析配置与前端源码标记 `export-ignore`。
  - 发布流水线双向校验：必选运行文件齐全 + 开发目录已排除。

## 2. Node.js / TypeScript

- **锁文件安装**：`npm ci`（或 `pnpm install --frozen-lockfile`）。
- **静态检查与类型**：`eslint --max-warnings 0`、`tsc --noEmit`（或 `tsc -b`）。
- **自动化测试**：`vitest run` / `jest` / `node --test`。
- **生产依赖漏洞门禁**：`npm audit --omit=dev --audit-level=high`（保护真正打包发布的运行时依赖，不因仅测试用的 devDependency 大版本升级阻塞日常 PR；devDependency 由 Dependabot 每周自动提 PR 跟进）。
- **已提交构建产物同步检查（仅适用于免 Node 运行的预构建目录如 `web/dist`）**：构建后检查 `git status --porcelain -- <dist-dir>` 必须为空。
- **Dependabot**：为每个含 `package.json` 的目录配置 `package-ecosystem: npm`。

## 3. Python

- **静态检查与类型**：`ruff check .`（或 `flake8`），含类型标注时加 `mypy`。
- **自动化测试**：`pytest` 或 `python3 -m unittest discover -s tests -v`。
- **安全扫描**：`pip-audit`（服务端项目可追加 `bandit -r src/`）。
- **Dependabot**：`package-ecosystem: pip`（或 `uv`）。

## 4. PowerShell（Windows PowerShell 5.1 & PowerShell 7）

- **双运行时 CI 矩阵**：面向 Windows 桌面端工具时，同时在 `shell: powershell`（5.1）与 `shell: pwsh`（7）执行测试套件。
- **静态安全与正确性门禁**：提交 `.PSScriptAnalyzerSettings.psd1`（在 `.gitattributes` 标记 `export-ignore`），启用核心安全与防错规则：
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
- **PS 5.1 兼容红线**：禁用 PS 7 专属语法（`? :`、`??`、`&&`、`||`、`ConvertFrom-Json -AsHashtable`），开启 `Set-StrictMode -Version Latest`，动态数组统一用 `@(...)` 包装。

## 5. POSIX Shell / Bash

- **语法检查**：POSIX 脚本跑 `sh -n`，Bash 脚本跑 `bash -n`。
- **静态分析**：全部 Shell 脚本通过 `shellcheck`。
- **安全默认**：Bash 脚本头部启用 `set -euo pipefail`，变量展开一律加双引号（`"$var"`）。

## 6. Go / Rust

- **Go**：`go vet ./...`、`go test -race ./...`、`govulncheck ./...`；Dependabot 配置 `gomod`。
- **Rust**：`cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、`cargo test`、`cargo audit`；Dependabot 配置 `cargo`。
