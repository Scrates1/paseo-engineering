---
name: release-engineering
description: >-
  标准化 PR 优先版本发布与供应链交付工作流。用于搭建项目发布流水线或执行预发布（RC）
  与正式版发版：强制在 release 分支上通过配置驱动脚本同步多文件版本号，拦截含占位符的
  CHANGELOG，将 vX.Y.Z-rc.N 标签自动路由为 GitHub Pre-release（不误推正式版用户），
  直接从 CHANGELOG.md 提取发布说明，并产出带 SHA-256 校验、SLSA 构建溯源与发布后资产
  核验的 Release 产物。
---

# 标准化 PR 优先版本发布工作流

在为新项目搭建发布流水线，或执行日常预发布（`vX.Y.Z-rc.N`）/ 正式版发版（`vX.Y.Z`）时启用本 Skill。

## 1. 发版硬规则（不可妥协）

1. **严禁绕过 `main` 分支保护，严禁在 CI 全绿前打 `v*` 标签**：
   - 不允许直接向 `main` 推送发版提交；必须走 `release/vX.Y.Z` 分支提 PR，等全部目标平台的必选 CI 检查全绿后再合并并打 Tag。
   - 在 CI 通过前盲打标签，一旦跨平台测试失败就会留下脏 Tag 与占号问题。
2. **预发布（`vX.Y.Z-rc.N`）绝不能伪装成 Latest Release**：
   - `VERSION` 与清单文件保持合法语义化基版本 `X.Y.Z`（确保应用内版本解析与冒烟逻辑正常工作），预发布标签使用 `vX.Y.Z-rc.1`（`N >= 1`）。
   - 发布流水线必须对 `-rc.N` 自动附加 `--prerelease`，确保正式版用户的应用内自动更新（查询 `/releases/latest`）自动忽略预发布版。
3. **`CHANGELOG.md` 是 Release Notes 的唯一真相源**：
   - 每次发版必须在 `CHANGELOG.md` 中具备非空的 `## X.Y.Z - YYYY-MM-DD` 章节（至少 1 条面向用户的要点），且零 `TODO`/`TBD` 占位符。
   - GitHub Release 说明直接从 `CHANGELOG.md` 提取，不依赖散乱的自动 commit 列表。
4. **严禁在 workflow 中写死过期 Action SHA**：
   - 编写或更新 `release.yml` 时，必须现场通过 `git ls-remote` 解析每个 Action 最新的 40 位 Commit SHA（详见 [references/release-workflow.md](references/release-workflow.md)）。

## 2. 配置驱动的发版清单（`release.config.json`）

当仓库存在多处需要同步版本号的文件（如 `VERSION`、`web/package.json`、`README.md`、`README.zh-CN.md`、使用指南）时，可在仓库根目录提交轻量的 `release.config.json`（若分发运行时归档包，记得在 `.gitattributes` 中对其标记 `export-ignore`）：

```json
{
  "projectName": "My Project",
  "repoSlug": "owner/repo",
  "archivePrefix": "my-project",
  "changelog": "CHANGELOG.md",
  "versionFiles": [
    { "path": "VERSION", "type": "raw" },
    { "path": "package.json", "type": "json", "keys": ["version"] },
    { "path": "package-lock.json", "type": "json", "keys": ["version", "packages..version"] },
    {
      "path": "README.md",
      "type": "regex",
      "pattern": "(releases/download/v)\\d+\\.\\d+\\.\\d+(/my-project-)\\d+\\.\\d+\\.\\d+(\\.zip)",
      "replacement": "\\g<1>{version}\\g<2>{version}\\g<3>",
      "count": 2
    }
  ]
}
```

若仓库未提供 `release.config.json`，`<skill-dir>/scripts/release_tool.py` 会自动探测常见根级版本文件（`VERSION`、`package.json`、`package-lock.json`、`pyproject.toml`、`Cargo.toml`）与 `CHANGELOG.md`。

## 3. 标准五步发版 SOP

### 第 1 步 · 确认 `main` 分支 CI 全绿
确认本期所有功能 PR 已合入 `main`，且最新一次 `main` 流水线全绿通过。

### 第 2 步 · 切发版分支并准备版本元数据
```bash
git checkout main && git pull
git checkout -b release/vX.Y.Z
python3 <skill-dir>/scripts/release_tool.py prepare X.Y.Z --repo .
```
- 默认拒绝在 `main`/`master` 或存在未提交改动的工作树上执行。
- 统一更新全部已配置的版本号文件，并在 `CHANGELOG.md` 的 `## Unreleased` 下自动插入 `## X.Y.Z - YYYY-MM-DD` 模板。
- 若项目存在内嵌版本号的预构建产物（如 `web/dist`），同步执行项目构建检查（如 `npm run check`）。

### 第 3 步 · 补全 `CHANGELOG.md`、本地校验并提 PR
1. 将 `CHANGELOG.md` 中的占位行替换为清晰、面向用户的版本变更亮点。
2. 推送前本地执行元数据校验：
   ```bash
   python3 <skill-dir>/scripts/release_tool.py verify --repo . --tag vX.Y.Z
   ```
3. 在 `release/vX.Y.Z` 提交并推送分支，提 PR 到 `main`，等待**全部必选 CI 检查通过**。

### 第 4 步 · 可选预发布冒烟（`vX.Y.Z-rc.1`）
涉及操作系统集成、安装包、计划任务或应用内自更新等高风险改动时，强烈建议先发 RC：
```bash
git tag -a vX.Y.Z-rc.1 -m "Release vX.Y.Z-rc.1"
git push origin vX.Y.Z-rc.1
```
下载 CI 产出的 GitHub Pre-release 在真实目标系统上完成安装、从上一正式版升级以及异常回滚冒烟。

### 第 5 步 · 合并 PR 并在 `main` 上打正式标签
确认发布 PR 全部 CI 绿灯（且可选 RC 实机冒烟通过）后：
1. 将 `release/vX.Y.Z` PR 合并进 `main`。
2. 拉取合并后的最新 `main`，打正式带注释标签并推送：
   ```bash
   git checkout main && git pull
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   git push origin vX.Y.Z
   ```
3. 确认 `.github/workflows/release.yml` 完整跑通跨平台复检、SLSA 构建溯源、GitHub Release 创建与发布后资产核验。

## 4. 搭建 `release.yml` 蓝图

查阅 [references/release-workflow.md](references/release-workflow.md) 获取完整流水线模板，涵盖：
- Linux / Windows 双端复检门禁
- `release_tool.py verify --tag ... --write-notes ... --github-env ...`
- `git archive` 纯净归档 + 开发目录排除守卫 + `sha256sum -c`
- `actions/attest-build-provenance`（SLSA 构建溯源证明）
- 自动识别 `--prerelease` 与发布后 `gh release view` 资产校验
