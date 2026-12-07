# Modular Supply-Chain Release Workflow Blueprints

Adapt these blueprints to the project's detected **Distribution Shape(s)** from `release_tool.py inspect --repo . --json`. Never paste irrelevant ecosystem steps blindly.

---

## 1. Universal Workflow Skeleton & Security Baseline

Before writing `.github/workflows/release.yml`, resolve every third-party Action's live 40-char commit SHA via `git ls-remote` (dereferencing annotated `^{}` tags when present) and retain a trailing `# vX.Y.Z` comment for Dependabot:

```bash
git ls-remote --tags https://github.com/actions/checkout refs/tags/v6 refs/tags/v6^{}
git ls-remote --tags https://github.com/actions/attest-build-provenance refs/tags/v3 refs/tags/v3^{}
```

### Mandatory Workflow Properties
1. **Tag Trigger**: `on: push: tags: ['v*']` (or `['sdk/v*']` / `['*-v*']` matching `tagPrefix`).
2. **Least-Privilege Permissions**: Top-level `permissions: contents: read`. Elevate permissions (`contents: write`, `packages: write`, `id-token: write`, `attestations: write`) **only** on the narrowest publish job(s) after all validation jobs pass (`needs: [validate]`).
3. **Deterministic Metadata Gate (`validate` job)**:
   - Run `python3 scripts/release_tool.py verify --repo . --tag "${GITHUB_REF_NAME}"` (or invoke the installed skill script / project copy).
   - Run full cross-OS test suites, linters, dependency audits, privacy checks, and verify `git status --porcelain` is empty after build.
4. **Environment Exports in `publish` Job**:
   ```bash
   python3 scripts/release_tool.py verify \
     --repo . \
     --tag "${GITHUB_REF_NAME}" \
     --write-notes "${RUNNER_TEMP}/release-notes.md" \
     --github-env "${GITHUB_ENV}"
   ```
   Exports sanitized `BASE_VERSION`, `RELEASE_VERSION`, `PEP440_VERSION`, `RELEASE_TAG`, `TAG_PREFIX`, `PRERELEASE_MODE`, `IS_PRERELEASE` (`true`|`false`), `NPM_DIST_TAG` (`next`|`latest`), and `RELEASE_TITLE`.

---

## 2. Blueprints Across the 6 Canonical Distribution Shapes

### Shape 1 · Package Registry Libraries & SDKs (`npm`, `PyPI`, `crates.io`, `Maven`, `Go`)

> **Update Notifier Gate**: **NEVER** add runtime update probes to libraries or SDKs.

- **npm (OIDC Trusted Publishing + Dist-Tag Isolation)**:
  - Set `"prereleaseMode": "manifest"` if publishing RCs to npm. Use Node 22.14+ / npm >= 11.5.1 so pure OIDC Trusted Publishing works with **zero** static `NPM_TOKEN`.
  - Job permissions: `contents: read`, `id-token: write`.
  - **Critical**: `npm publish` defaults to dist-tag `latest` even for `1.2.0-rc.1`! Always pass `--tag "${NPM_DIST_TAG}"`:
    ```bash
    if [[ "${PRERELEASE_MODE}" == "tag-only" && "${IS_PRERELEASE}" == "true" ]]; then
      echo "Skipping npm publish in tag-only pre-release mode."
    else
      npm publish --provenance --access public --tag "${NPM_DIST_TAG}"
    fi
    ```
- **PyPI (OIDC Trusted Publisher + PEP 740 Attestations)**:
  - Set `"prereleaseMode": "manifest"` (`pyproject.toml` receives PEP 440 `1.2.0rc1`; `pip install` automatically ignores pre-releases unless `--pre` is passed).
  - Build sdist/wheel in an unprivileged job (`python3 -m build --sdist --wheel && twine check --strict dist/*`) and inspect archive entries to confirm `tests/` and `.github/` are excluded.
  - Publish in a dedicated job (`environment: pypi`, `permissions: { id-token: write }`) using `pypa/gh-action-pypi-publish@<40-hex-sha>` with `attestations: true`.
- **Rust `crates.io` (OIDC Trusted Publishing)**:
  - Set `"prereleaseMode": "manifest"`. Run `cargo publish --dry-run --locked` during validation; authenticate via `rust-lang/crates-io-auth-action@<40-hex-sha>` (`id-token: write`) and publish crates in dependency order with `cargo publish --locked`.
- **Go Modules**:
  - Go resolves versions directly from Git tags (`vX.Y.Z`, or `subdir/vX.Y.Z` for nested `go.mod`). Run `go test ./...` and `go vet ./...` before tagging; Go module proxies automatically hide `-rc.N` from `@latest`.

### Shape 2 · Standalone CLIs & Cross-Platform Compiled Binaries

- Build reproducible static/self-contained binaries across target triples (`linux/amd64`, `linux/arm64`, `darwin/amd64`, `darwin/arm64`, `windows/amd64`):
  - **Go**: `CGO_ENABLED=0 go build -trimpath -ldflags="-s -w -X main.version=${RELEASE_VERSION}"`
  - **Rust**: `cargo build --release --locked --target <triple>`
- Package each target archive with `LICENSE` and `README.md`, generate consolidated `SHA256SUMS`, verify with `sha256sum -c SHA256SUMS`, and attest all archives with `actions/attest-build-provenance`.
- **Package Manager Taps (Homebrew / Scoop / Winget)**: Gate tap/bucket update jobs strictly on `if: env.IS_PRERELEASE == 'false'`.

### Shape 3 · Desktop Applications (`Tauri`, `Electron`, `Flutter`)

- Keep `package.json`, `src-tauri/tauri.conf.json` (v2 `"version"` or v1 `"package.version"`), and `src-tauri/Cargo.toml` synchronized in `release.config.json`.
- Build per-OS installers on native runners (`ubuntu`, `macos`, `windows`), generate `.sha256` checksums + SLSA provenance, and upload to GitHub Releases (`--prerelease` when `IS_PRERELEASE == "true"`).
- **Auto-Updater Feed Guardrail**: Upload or overwrite stable updater manifests (`latest.json`, `latest.yml`, `latest-mac.yml`, `appcast.xml`, or static `version.json`) **only when `IS_PRERELEASE == "false"`**.

### Shape 4 · Containers & Self-Hosted Services (`Docker`, `GHCR`, `Helm`)

- Authenticate to `ghcr.io` with `GITHUB_TOKEN` (`packages: write`, `id-token: write`, `attestations: write`).
- **Floating Tag Isolation**: Never move `:latest`, `:X`, or `:X.Y` on an `-rc.N` tag:
  ```yaml
  tags: |
    type=semver,pattern={{version}},value=${{ env.RELEASE_TAG }}
    type=semver,pattern={{major}}.{{minor}},value=${{ env.RELEASE_TAG }},enable=${{ env.IS_PRERELEASE == 'false' }}
    type=semver,pattern={{major}},value=${{ env.RELEASE_TAG }},enable=${{ env.IS_PRERELEASE == 'false' }}
    type=raw,value=latest,enable=${{ env.IS_PRERELEASE == 'false' }}
  ```
- Attest the pushed multi-arch manifest digest (`subject-name` + `subject-digest`, `push-to-registry: true`). For Helm charts, sync `Chart.yaml` (`type: "yaml"`, `key: "version"`).

### Shape 5 · Source, Plugin & Skill Archives (`git archive`)

- Configure `.gitattributes` `export-ignore` on dev-only paths (`.github`, `tests`, `scripts`, `release.config.json`, linter configs, heavy docs media).
- Build deterministic archive and assert purity before publishing:
  ```bash
  git archive --format=zip --prefix="${ARCHIVE_PREFIX}-${RELEASE_VERSION}/" --output="${RELEASE_ARCHIVE}" HEAD
  python3 -c '
  import sys, zipfile
  forbidden = {".github", "tests", "release.config.json"}
  with zipfile.ZipFile(sys.argv[1]) as zf:
      names = zf.namelist()
      assert names, "empty archive"
      for n in names:
          parts = n.strip("/").split("/")[1:]
          if parts and parts[0] in forbidden:
              raise SystemExit(f"Dev path leaked into release archive: {n}")
  ' "${RELEASE_ARCHIVE}"
  sha256sum "${RELEASE_ARCHIVE}" > "${RELEASE_ARCHIVE}.sha256"
  sha256sum -c "${RELEASE_ARCHIVE}.sha256"
  ```
- Attest `${RELEASE_ARCHIVE}` via `actions/attest-build-provenance` and publish with `gh release create` (appending `--prerelease` whenever `IS_PRERELEASE == "true"`).
- **Optional Static `version.json` for GitHub Pages / CDN**:
  When `IS_PRERELEASE == "false"`, run `release_tool.py emit-manifest --repo . --tag "${GITHUB_REF_NAME}" --output version.json` (fails closed automatically on `-rc.N`!).

### Shape 6 · Multi-Package Monorepos

- **6a Lockstep Versioning (`vX.Y.Z`)**: List all workspace manifests (`packages/*/package.json` or Cargo `[workspace.package]`) in root `release.config.json` so `prepare` updates every package atomically.
- **6b Independent Package Versioning (`<pkg>/vX.Y.Z` or `<pkg>-vX.Y.Z`)**: Place `release.config.json` with `"tagPrefix": "<pkg>/"` inside each releasable package directory and trigger `release-<pkg>.yml` on `tags: ['<pkg>/v*']`.

---

## 3. Post-Publish Verification Commands (Mandatory Gate)

Never declare a release complete without verifying the live published artifacts across every active channel:

- **GitHub Release & Pre-Release Flag**:
  ```bash
  gh release view "${RELEASE_TAG}" --json tagName,isPrerelease,assets
  ```
  Confirm `isPrerelease` matches `IS_PRERELEASE`, `.sha256` / archives are non-empty, and (for stable releases) `/releases/latest` resolves to `${RELEASE_TAG}`.
- **SLSA Provenance**: `gh attestation verify <downloaded-artifact> --repo <owner/repo>`
- **npm**: `npm view <pkg> dist-tags --json` (confirm `latest` was **not** overwritten by an RC, and `version` matches on stable).
- **PyPI / crates.io**: Verify package page / JSON metadata version and clean install in an isolated temp environment.
- **Docker / GHCR**: `docker buildx imagetools inspect ghcr.io/<owner>/<repo>:${RELEASE_VERSION}` (confirm `linux/amd64` + `linux/arm64` manifests and `:latest` isolation).
