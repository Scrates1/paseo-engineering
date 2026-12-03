# 模块化 GitHub Actions 发布流水线蓝图

按目标仓库的实际构建与测试矩阵裁剪本蓝图。在提交 `.github/workflows/release.yml` 之前，务必先通过 `git ls-remote` 现场解析所有第三方 Action 的 40 位 Commit SHA：

```bash
git ls-remote --tags https://github.com/actions/checkout refs/tags/v7 refs/tags/v7^{}
git ls-remote --tags https://github.com/actions/setup-node refs/tags/v7 refs/tags/v7^{}
git ls-remote --tags https://github.com/actions/attest-build-provenance refs/tags/v3 refs/tags/v3^{}
```

## 必备流水线要素

1. **触发条件**：`push.tags: ['v*']`。
2. **顶层最小权限**：`permissions: contents: read`。
3. **发布前复检 Job**（作为 `publish` 的 `needs:` 前置门禁）：
   - 执行 `release_tool.py verify --tag "${GITHUB_REF_NAME}"`（或项目内脚本）校验标签格式、多文件版本号一致性与 `CHANGELOG.md` 完整性。
   - 重跑全部平台单测、Lint、生产依赖漏洞审计与隐私防泄漏检查。
   - 若提交预构建产物，验证构建后 `git status --porcelain` 无漂移。
4. **打包发布 Job**（`needs: [validation-jobs]`）：
   - 仅在 `publish` 声明必要写权限：
     ```yaml
     permissions:
       contents: write
       id-token: write
       attestations: write
     ```
   - 通过 `release_tool.py verify --tag "${GITHUB_REF_NAME}" --write-notes "${RUNNER_TEMP}/release-notes.md" --github-env "${GITHUB_ENV}"` 导出 `BASE_VERSION`、`RELEASE_VERSION`、`IS_PRERELEASE`、`RELEASE_TITLE` 与发布说明文件。
   - 通过 `git archive --format=zip --prefix="${prefix}/" --output="${archive}" HEAD`（或语言原生构建）生成产物。
   - 双向核验归档内容：必备运行文件均存在，且开发文件（`tests`、`scripts`、`.github`、`release.config.json`、静态分析配置等）均已排除。
   - 生成并自校验 SHA-256：
     ```bash
     sha256sum "${archive}" > "${archive}.sha256"
     sha256sum -c "${archive}.sha256"
     ```
   - 生成 SLSA 构建溯源证明：
     ```yaml
     - name: Generate build provenance attestation
       uses: actions/attest-build-provenance@<40位CommitSHA> # v3.x.y
       with:
         subject-path: ${{ env.RELEASE_ARCHIVE }}
     ```
   - 创建 GitHub Release（当 `IS_PRERELEASE == true` 时自动附加 `--prerelease`）：
     ```bash
     args=(
       "${GITHUB_REF_NAME}"
       "${RELEASE_ARCHIVE}"
       "${RELEASE_ARCHIVE}.sha256"
       --verify-tag
       --notes-file "${RUNNER_TEMP}/release-notes.md"
       --title "${RELEASE_TITLE}"
     )
     if [[ "${IS_PRERELEASE}" == "true" ]]; then
       args+=(--prerelease)
     fi
     gh release create "${args[@]}"
     ```
   - 发布后调用 `gh release view "${GITHUB_REF_NAME}" --json tagName,isPrerelease,assets` 核验 `.zip` / `.sha256` 资产齐全且预发布标记无误。

## 发布后人工核验清单（适用于桌面端 / 带自更新能力的软件）

- [ ] 从 GitHub Release 页面下载 `.zip` 与 `.sha256` 并本地核验哈希一致。
- [ ] 正式版发布后确认 `/releases/latest` 指向 `vX.Y.Z`（且绝不指向 `-rc.N`）。
- [ ] 若软件支持应用内自更新，实机验证从上一正式版（`vX.(Y-1).0` → `vX.Y.Z`）升级丝滑且用户配置零丢失。
