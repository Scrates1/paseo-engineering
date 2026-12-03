---
name: repo-hardening
description: >-
  企业级仓库正规化与 CI 安全加固工作流。用于新建项目初始化、老仓库开源或团队交付前治理、
  以及 CI 供应链安全加固：自动探测语言技术栈与分发形态，建立治理基线（AGENTS.md、
  CONTRIBUTING.md、SECURITY.md、CODEOWNERS、Dependabot、.gitattributes export-ignore），
  强制所有 GitHub Actions 锁定 40 位 Commit SHA 与最小权限，接入跨平台隐私与密钥泄露扫描，
  并对齐分支保护门禁。
---

# 仓库正规化与企业级安全加固工作流

在新建仓库初始化、或需要将已有项目拉齐到生产级工程与供应链安全标准时启用本 Skill。所有配置与门禁必须**按项目真实技术栈与分发形态动态适配**，严禁把不相关的语言工具或某个仓库特有的业务规则生搬硬套。

## 1. Stage 0 · 技术栈与分发形态只读探测

在创建或修改任何文件前，先盘点仓库结构并明确：

1. **语言与运行时栈**：Node/TypeScript（`package.json`）、Python（`pyproject.toml`、`requirements*.txt`）、Go（`go.mod`）、Rust（`Cargo.toml`）、PowerShell（`*.ps1`）、POSIX/Bash（`*.sh`）、容器（`Dockerfile`）等。
2. **分发形态**：
   - 包仓库发布（`npm` / `PyPI` / `crates.io`）
   - 压缩归档 / 二进制 / 桌面工具（`git archive`、ZIP、安装包）
   - Web 服务 / 后端部署
3. **既有治理与分支保护**：
   - 检查现有 `.github/workflows/*.yml` 的 Job **名称（`name:`）**——若分支保护已绑定具体检查名，新增安全步骤应嵌入原有 Job，**保持 Job 名称不变**，避免破坏分支保护门禁。

## 2. Stage 1 · 治理与打包纯净度基线

按项目实际情况补齐或审查以下仓库根级文件：

| 文件 | 职责与核心内容 |
| :--- | :--- |
| `AGENTS.md` | 面向 AI Agent 与工程师的单一真相源：架构不变量、禁止直接手工篡改的状态、本地验证命令、隐私规范（仅用 RFC 5737 文档 IP）、以及 PR 优先发版纪律。 |
| `CONTRIBUTING.md` | 分平台的本地 lint/test/build 命令、必选 CI 检查项，以及发版 SOP 指引。 |
| `SECURITY.md` | 安全漏洞反馈渠道、清晰的威胁边界与非目标说明、明确禁止提交或在 Issue 中粘贴的凭据类型。 |
| `.github/CODEOWNERS` | 明确默认审查归属人（`* @<owner>` 或按目录划分）。 |
| `.github/dependabot.yml` | 为每个探测到的包生态开启每周分组更新，**且必须包含 `github-actions`**（让锁定 SHA 的 Action 也能自动更新）。 |
| `.gitattributes` | 明确换行符规则（Shell/JSON/YAML/Markdown 用 `eol=lf`；Windows `.ps1`/`.vbs`/`.cmd` 用 `eol=crlf`），若涉及 `git archive` 分发则对开发目录（`.github`、`tests`、`scripts`、静态分析配置）标记 `export-ignore`。 |
| `.editorconfig` | 统一字符集（`utf-8`）、缩进与文件末尾换行规则。 |

## 3. Stage 2 · CI 供应链安全、隐私扫描与多栈门禁

按实际技术栈查阅 [references/stack-checks.md](references/stack-checks.md)，并强制执行以下**通用 CI 安全红线**：

1. **第三方 Action 强制动态锁定 40 位 Commit SHA（禁止浮动标签）**：
   - 严禁在 workflow 中使用浮动标签（如 `uses: actions/checkout@v4` 或 `@main`）。
   - 每次生成或更新 workflow 前，必须现场运行 `git ls-remote` 获取最新真实 Commit SHA（带注释标签需取 `^{}` 解引用后的真实提交 SHA），并在行尾保留版本注释以便 Dependabot 识别：
     ```bash
     git ls-remote --tags https://github.com/actions/checkout refs/tags/v7 refs/tags/v7^{}
     # 写入示例：
     # uses: actions/checkout@<40位十六进制CommitSHA> # v7.x.y
     ```
2. **最小权限原则**：
   - 所有 workflow 顶层统一声明 `permissions: contents: read`。
   - 仅在真正需要写权限的单个 Job（如 `publish`）上按需声明 `contents: write`、`id-token: write`、`attestations: write`。
3. **超时与并发控制**：
   - 每个 Job 显式声明 `timeout-minutes`（通常 10–15 分钟）；CI 流水线配置 `concurrency: cancel-in-progress: true`。
4. **仓库隐私与密钥泄露门禁**：
   - 运行零依赖扫描器 `<skill-dir>/scripts/check_privacy.py`（或将其复制到目标项目的 `tests/` 并接入 CI），自动拦截敏感路径（`.env`、私钥、`authorized_keys`、`credentials.json`）、内嵌密钥/Token、RFC 1918 私网 IPv4 及开发者本机绝对主目录路径。
   - 所有测试、示例与文档统一使用 RFC 5737 文档 IP（`203.0.113.10`、`198.51.100.8`、`192.0.2.17`）与 `*.example.com`。
5. **技术栈专属扫描与本地零告警**：
   - 按 [references/stack-checks.md](references/stack-checks.md) 接入对应语言的 Lint、测试与生产依赖漏洞审计。
   - 所有新增扫描器必须在**本地先跑通且 0 告警**后再提交 workflow。

## 4. Stage 3 · 分支保护与验收清单

交付前逐项核验：

- [ ] 改动位于独立分支（如 `chore/repo-hardening`），**严禁**绕过分支保护直接推送到受保护的 `main`。
- [ ] 所有 `.github/workflows/*.yml` 通过 YAML 语法解析校验。
- [ ] 所有第三方 `uses:` 均已通过 `git ls-remote` 锁定为真实 40 位 Commit SHA 并附 `# vX.Y.Z` 注释。
- [ ] `python3 <skill-dir>/scripts/check_privacy.py --repo .` 退出码 `0`。
- [ ] 所有探测到的技术栈 Lint、依赖审计与单测本地全部通过。
- [ ] 若项目产出归档包，已通过 `git archive` 确认 `.github`、`tests`、`scripts` 等开发文件不会混入发布包。
- [ ] 向用户输出与 CI Job 名称完全对齐的 GitHub Branch Protection / Rulesets 推荐配置（强制 PR、必选状态检查全绿、禁强推与删分支）。

> **下一步（版本化发布项目）**：完成仓库加固后，调用配套的 `release-engineering` Skill 搭建配置驱动的版本同步脚本、`CHANGELOG.md` 自动提取、`-rc.N` 预发布与 SLSA 构建溯源流水线。
