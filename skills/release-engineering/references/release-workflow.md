# Modular GitHub Actions Release Workflow Blueprint

Adapt this blueprint to the repository's actual build/test matrix. Before committing `.github/workflows/release.yml`, resolve every Action's live 40-char commit SHA:

```bash
git ls-remote --tags https://github.com/actions/checkout refs/tags/v7 refs/tags/v7^{}
git ls-remote --tags https://github.com/actions/setup-node refs/tags/v7 refs/tags/v7^{}
git ls-remote --tags https://github.com/actions/attest-build-provenance refs/tags/v3 refs/tags/v3^{}
```

## Required Workflow Properties

1. **Trigger**: `push.tags: ['v*']`.
2. **Least-Privilege Top-Level Permissions**: `permissions: contents: read`.
3. **Pre-Publish Validation Jobs** (`needs:` gate before `publish`):
   - Validate release metadata & `CHANGELOG.md` via `release_tool.py verify --tag "${GITHUB_REF_NAME}"` (or project-local `scripts/verify-release.*`).
   - Re-run all platform tests, linters, production dependency audits, and privacy checks.
   - Verify committed build artifacts have zero drift (`git status --porcelain`).
4. **Publish Job** (`needs: [validation-jobs]`):
   - Narrow job-level permissions:
     ```yaml
     permissions:
       contents: write
       id-token: write
       attestations: write
     ```
   - Resolve `BASE_VERSION`, `RELEASE_VERSION`, `IS_PRERELEASE`, `RELEASE_TITLE`, and `${RUNNER_TEMP}/release-notes.md` via `release_tool.py verify --tag "${GITHUB_REF_NAME}" --write-notes "${RUNNER_TEMP}/release-notes.md" --github-env "${GITHUB_ENV}"`.
   - Build archive via `git archive --format=zip --prefix="${prefix}/" --output="${archive}" HEAD` (or stack-native artifact build).
   - Verify required runtime entries are present AND excluded dev paths (`tests`, `scripts`, `.github`, `release.config.json`, analyzer configs) are absent.
   - Generate and self-verify checksum:
     ```bash
     sha256sum "${archive}" > "${archive}.sha256"
     sha256sum -c "${archive}.sha256"
     ```
   - Generate SLSA build provenance attestation:
     ```yaml
     - name: Generate build provenance attestation
       uses: actions/attest-build-provenance@<40-hex-commit-sha> # v3.x.y
       with:
         subject-path: ${{ env.RELEASE_ARCHIVE }}
     ```
   - Create GitHub Release (automatically appending `--prerelease` when `IS_PRERELEASE == true`):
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
   - Verify published release assets and `isPrerelease` flag via `gh release view "${GITHUB_REF_NAME}" --json tagName,isPrerelease,assets`.

## Post-Release Checklist (Manual Verification for Desktop / Self-Updating Apps)

- [ ] Download `.zip` and `.sha256` from the published Release page and verify checksum locally.
- [ ] For stable releases: confirm `/releases/latest` points to `vX.Y.Z` (and never to an `-rc.N` pre-release).
- [ ] For apps with in-app self-update: verify upgrading from the previous stable release (`vX.(Y-1).0` → `vX.Y.Z`) succeeds cleanly without losing user state.
