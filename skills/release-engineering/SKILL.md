---
name: release-engineering
description: >-
  Standardized PR-first release engineering and supply-chain publishing workflow.
  Use when setting up a project's release pipeline or cutting a pre-release (RC)
  or stable release: enforces release-branch preparation with config-driven
  multi-file version sync, blocks placeholder CHANGELOG entries, routes vX.Y.Z-rc.N
  tags to GitHub Pre-releases so stable auto-updaters ignore them, extracts
  release notes from CHANGELOG.md, and publishes checksummed archives with SLSA
  build provenance and post-publish asset verification.
---

# Standardized PR-First Release Engineering Workflow

Use this skill when designing a repository's release pipeline or cutting a new version (`vX.Y.Z` or `vX.Y.Z-rc.N`). Always communicate and write user-facing reports in the user's language.

## 1. Hard Release Rules (Non-Negotiable)

1. **Never bypass branch protection on `main` or tag before CI is green**:
   - Do not push release commits directly to `main` and do not push a `v*` tag until all required CI checks (across every target OS/runtime) pass on a Pull Request.
   - Pushing a tag before CI passes creates occupied/dirty tags when platform-specific tests fail.
2. **Pre-releases (`vX.Y.Z-rc.N`) must never masquerade as Latest Release**:
   - Keep base `VERSION` / manifest files at valid `X.Y.Z` (so in-app version parsers and smoke tests work cleanly), while tagging `vX.Y.Z-rc.1` (with `N >= 1`).
   - Release workflows must automatically pass `--prerelease` for `-rc.N` tags so stable in-app update checkers (`/releases/latest`) ignore them.
3. **`CHANGELOG.md` is the single source of truth for Release Notes**:
   - Every release must have a non-empty `## X.Y.Z - YYYY-MM-DD` section with user-facing bullet points and zero `TODO`/`TBD` placeholder text.
   - Extract GitHub Release Notes directly from `CHANGELOG.md` instead of relying solely on auto-generated commit logs.
4. **Never hardcode stale GitHub Action SHAs**:
   - Resolve every workflow Action to a live 40-char commit SHA via `git ls-remote` when authoring or updating `release.yml` (see [references/release-workflow.md](references/release-workflow.md)).

## 2. Config-Driven Release Manifest (`release.config.json`)

For repositories with multiple versioned files (e.g., `VERSION`, `web/package.json`, `README.md`, `README.zh-CN.md`, user guides), commit a lightweight `release.config.json` (and exclude it from release archives via `.gitattributes` if shipping a runtime archive):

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

When `release.config.json` is absent, `<skill-dir>/scripts/release_tool.py` automatically detects standard root manifests (`VERSION`, `package.json`, `package-lock.json`, `pyproject.toml`, `Cargo.toml`) and `CHANGELOG.md`.

## 3. Standard Five-Step Release SOP

### Step 1 · Verify `main` Is Green
Confirm all feature PRs are merged into `main` and the latest `main` CI run is 100% green.

### Step 2 · Cut a Release Branch & Prepare Metadata
```bash
git checkout main && git pull
git checkout -b release/vX.Y.Z
python3 <skill-dir>/scripts/release_tool.py prepare X.Y.Z --repo .
```
- Refuses to run on `main`/`master` or a dirty working tree by default.
- Updates every configured version file and inserts a `## X.Y.Z - YYYY-MM-DD` stub under `## Unreleased` in `CHANGELOG.md`.
- Re-run the project's build/bundle step (e.g., `npm run check`) if version strings are embedded in committed artifacts.

### Step 3 · Author `CHANGELOG.md`, Verify, and Open the Release PR
1. Replace the placeholder line in `CHANGELOG.md` with clear, user-facing release highlights.
2. Verify metadata locally before pushing:
   ```bash
   python3 <skill-dir>/scripts/release_tool.py verify --repo . --tag vX.Y.Z
   ```
3. Commit on `release/vX.Y.Z`, push the branch, open a PR to `main`, and wait for **every required CI check** to pass.

### Step 4 · Optional Pre-Release Smoke Test (`vX.Y.Z-rc.1`)
Recommended whenever a release touches OS integrations, installers, scheduled tasks, or in-app self-update:
```bash
git tag -a vX.Y.Z-rc.1 -m "Release vX.Y.Z-rc.1"
git push origin vX.Y.Z-rc.1
```
Validate the published GitHub Pre-release on a real target machine (clean install, upgrade from previous stable release, and rollback/recovery behavior).

### Step 5 · Merge PR & Publish Stable Tag on `main`
Once the release PR passes all checks (and optional RC smoke tests succeed):
1. Merge `release/vX.Y.Z` into `main`.
2. Pull the merged `main` commit and push the stable annotated tag:
   ```bash
   git checkout main && git pull
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   git push origin vX.Y.Z
   ```
3. Confirm `.github/workflows/release.yml` completes all validation, SLSA provenance attestation, GitHub Release creation, and post-publish asset checks.

## 4. Setting Up `release.yml`

Consult [references/release-workflow.md](references/release-workflow.md) for the complete blueprint covering:
- Linux & Windows validation gates
- `release_tool.py verify --tag ... --write-notes ... --github-env ...`
- Clean `git archive` packaging + dev-file exclusion guardrail + `sha256sum -c`
- `actions/attest-build-provenance` (SLSA build provenance)
- Conditional `--prerelease` publishing + post-publish `gh release view` verification
