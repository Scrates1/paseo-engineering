# Modular Supply-Chain Release Workflow Blueprints

Adapt these blueprints to the project's detected **Distribution Shape(s)** and Git host from `release_tool.py inspect --repo . --json`. Never paste irrelevant ecosystem steps blindly.

---

## 1. Universal Workflow Skeleton & Supply-Chain Security Baseline

Before writing `.github/workflows/release.yml`, resolve every third-party Action's live 40-char commit SHA via `git ls-remote` (always dereferencing annotated `^{}` tags to the underlying commit SHA) and retain a trailing `# vX.Y.Z` comment for Dependabot:

```bash
git ls-remote --tags https://github.com/actions/checkout refs/tags/v6 refs/tags/v6^{}
git ls-remote --tags https://github.com/actions/attest-build-provenance refs/tags/v3 refs/tags/v3^{}
```

### Mandatory Workflow Properties
1. **Tag Trigger & Non-Cancelling Concurrency**:
   - Trigger on `on: push: tags: ['v*']` (or `['sdk/v*']` / `['*-v*']` matching `tagPrefix`).
   - Use `concurrency: { group: release-${{ github.ref }}, cancel-in-progress: false }`—**never** set `cancel-in-progress: true` on publish workflows (cancelling mid-publish leaves registries half-published).
2. **Hardened `actions/checkout`, Explicit `timeout-minutes` & Least-Privilege Permissions**:
   - Always pass `persist-credentials: false` on `actions/checkout` so `GITHUB_TOKEN` is never written to `.git/config` where build scripts or third-party package hooks could read it (add `fetch-depth: 0` if running `git describe` or branch ancestry checks). When invoking `gh release` in `run:` steps, explicitly declare `env: { GH_TOKEN: ${{ github.token }} }` on that step (GitHub Actions does not auto-export `GH_TOKEN` into shell steps).
   - Set explicit `timeout-minutes` on every job (e.g. `15`–`30`), and declare top-level `permissions: contents: read`. Elevate permissions (`contents: write`, `packages: write`, `id-token: write`, `attestations: write`) **only** on the narrowest publish job(s) gated by `needs: [validate]`.
3. **Deterministic Metadata & Release-Notes Gate + Multi-Job `$GITHUB_OUTPUT` (`validate` job)**:
   - Vendor **both** standalone scripts into the repository (`scripts/release_tool.py` and `scripts/verify_showcase.py`, `chmod +x`, zero cross-skill imports; legacy single-script repos remain supported independently).
   - Run the vendored `python3 scripts/release_tool.py verify` in `validate` to write `${RUNNER_TEMP}/release-notes.md` and expose job `outputs`, then immediately verify **the exact same file** with `python3 scripts/verify_showcase.py --release-notes "${RUNNER_TEMP}/release-notes.md"` **before** any downstream publish job starts (avoiding unnecessary OIDC token minting, attestations, or partial writes when notes fail):
     ```yaml
     jobs:
       validate:
         runs-on: ubuntu-latest
         timeout-minutes: 15
         outputs:
           base_version: ${{ steps.meta.outputs.base_version }}
           release_version: ${{ steps.meta.outputs.release_version }}
           pep440_version: ${{ steps.meta.outputs.pep440_version }}
           release_tag: ${{ steps.meta.outputs.release_tag }}
           tag_prefix: ${{ steps.meta.outputs.tag_prefix }}
           prerelease_mode: ${{ steps.meta.outputs.prerelease_mode }}
           is_prerelease: ${{ steps.meta.outputs.is_prerelease }}
           prerelease_channel: ${{ steps.meta.outputs.prerelease_channel }}
           npm_dist_tag: ${{ steps.meta.outputs.npm_dist_tag }}
           release_title: ${{ steps.meta.outputs.release_title }}
           build_metadata: ${{ steps.meta.outputs.build_metadata }}
           archive_prefix: ${{ steps.meta.outputs.archive_prefix }}
         steps:
           - uses: actions/checkout@<40-hex-sha> # v6
             with:
               persist-credentials: false
           - id: meta
             run: |
               python3 scripts/release_tool.py verify \
                 --repo . \
                 --tag "${GITHUB_REF_NAME}" \
                 --write-notes "${RUNNER_TEMP}/release-notes.md" \
                 --github-output "${GITHUB_OUTPUT}"
           - name: Verify final release notes showcase gate
             run: python3 scripts/verify_showcase.py --release-notes "${RUNNER_TEMP}/release-notes.md"
     ```
   - Run full test suites, lockfile parity checks, dependency audits, privacy checks, and assert `git status --porcelain --ignore-submodules=none` is empty after build.
   - Inside every `publish` job, extract `${RUNNER_TEMP}/release-notes.md` (`--write-notes "${RUNNER_TEMP}/release-notes.md"` and `--github-env "${GITHUB_ENV}"`, exporting uppercase `BASE_VERSION`, `RELEASE_VERSION`, `PEP440_VERSION`, `RELEASE_TAG`, `TAG_PREFIX`, `PRERELEASE_MODE`, `IS_PRERELEASE`, `PRERELEASE_CHANNEL`, `NPM_DIST_TAG`, `RELEASE_TITLE`, `BUILD_METADATA`, and `ARCHIVE_PREFIX`) and run `python3 scripts/verify_showcase.py --release-notes "${RUNNER_TEMP}/release-notes.md"` **strictly before any publish write operation** (including `gh release upload --clobber`, `gh release edit`, `gh release create`, attestations, or registry uploads) so a failed notes gate produces **zero external writes**.

---

## 2. Blueprints Across the 6 Canonical Distribution Shapes

### Shape 1 · Package Registry Libraries & SDKs (`npm`, `PyPI`, `crates.io`, `Maven`, `Go`)

> **Update Notifier Gate**: **NEVER** add runtime update probes to libraries or SDKs.
> **First-Publish (`0.1.0`) OIDC Bootstrap Note**: PyPI allows pre-registering an OIDC *Pending Publisher* before `0.1.0` exists. On **npm** and **crates.io**, a maintainer must publish `0.1.0` (or placeholder `0.0.1`) interactively once before binding OIDC Trusted Publishing in package settings.

- **npm (OIDC Trusted Publishing + Dist-Tag Isolation)**:
  - Gate the job with `if: needs.validate.outputs.is_prerelease != 'true' || needs.validate.outputs.prerelease_mode == 'manifest'`.
  - Use Node 22.14+ / npm >= 11.5.1 for pure OIDC (`permissions: { contents: read, id-token: write }`, zero static `NPM_TOKEN`).
  - **Critical**: `npm publish` defaults to dist-tag `latest` even for `1.2.0-rc.1`! Always pass `--tag "${NPM_DIST_TAG}"` (`alpha`, `beta`, `next`, or `latest`):
    ```bash
    npm publish --provenance --access public --tag "${NPM_DIST_TAG}"
    ```
- **PyPI (OIDC Trusted Publisher + PEP 740 Attestations)**:
  - Gate job on `if: needs.validate.outputs.is_prerelease != 'true' || needs.validate.outputs.prerelease_mode == 'manifest'`.
  - Build in an unprivileged build job (`python3 -m build --sdist --wheel && twine check --strict dist/*`), inspect archive entries to confirm `tests/` and `.github/` are excluded, and upload via `actions/upload-artifact`.
  - Publish in an isolated job (`environment: pypi`, `permissions: { id-token: write }`, no checkout needed) using `pypa/gh-action-pypi-publish@<40-hex-sha>` with `attestations: true`.
- **Rust `crates.io` (OIDC Trusted Publishing)**:
  - Gate job on `if: needs.validate.outputs.is_prerelease != 'true' || needs.validate.outputs.prerelease_mode == 'manifest'`.
  - Run `cargo publish --dry-run --locked` in `validate`; authenticate via `rust-lang/crates-io-auth-action@<40-hex-sha>` (`id-token: write`) and publish workspace crates in topological dependency order with `cargo publish --locked`.
- **Go Modules**:
  - `release_tool.py verify` automatically enforces Go Semantic Import Versioning (`module .../v2` required for `v2+` tags). Run `go test ./...` and `go vet ./...`; Go proxies automatically exclude `-alpha.N`/`-beta.N`/`-rc.N` from `@latest`.

### Shape 2 · Standalone CLIs & Cross-Platform Compiled Binaries

- Build reproducible static/self-contained binaries across target triples (`linux/amd64`, `linux/arm64`, `darwin/amd64`, `darwin/arm64`, `windows/amd64`):
  - **Go**: `CGO_ENABLED=0 go build -trimpath -ldflags="-s -w -X main.version=${RELEASE_VERSION}"`
  - **Rust**: `cargo build --release --locked --target <triple>`
- **Cross-Platform Portable SHA-256 Checksums**: Because `sha256sum` is absent in Windows PowerShell and macOS default environments vary, set `shell: bash` and compute/verify checksums via stdlib Python across all OS runners:
  ```bash
  python3 -c '
  import hashlib, pathlib, sys
  lines = []
  for p in sorted(pathlib.Path(sys.argv[1]).glob("*")):
      if p.is_file() and p.name != "SHA256SUMS":
          h = hashlib.sha256(p.read_bytes()).hexdigest()
          lines.append(f"{h}  {p.name}")
  assert lines, "no artifacts to hash"
  (pathlib.Path(sys.argv[1]) / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
  ' dist/
  ```
- Attest all archives with `actions/attest-build-provenance`.
- **Package Manager Taps (Homebrew / Scoop / Winget)**: Gate tap/bucket update jobs strictly at job level: `if: needs.validate.outputs.is_prerelease != 'true'`.

### Shape 3 · Desktop & Mobile Applications (`Tauri`, `Electron`, `Flutter`)

- Keep `package.json`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml` (+ `src-tauri/Cargo.lock`), or `pubspec.yaml` (`X.Y.Z+build`) synchronized in `release.config.json`.
- Build per-OS installers on native runners (`ubuntu`, `macos`, `windows`), generate `.sha256` checksums + SLSA provenance, and upload to GitHub Releases.
- **Auto-Updater Feed Guardrail**: Upload or overwrite stable updater manifests (`latest.json`, `latest.yml`, `latest-mac.yml`, `appcast.xml`, or static `version.json`) **only when `IS_PRERELEASE == "false"`**.

### Shape 4 · Containers & Self-Hosted Services (`Docker`, `GHCR`, `Helm`)

- Authenticate to `ghcr.io` with `GITHUB_TOKEN` (`packages: write`, `id-token: write`, `attestations: write`).
- **Floating Tag Isolation**: Never move `:latest`, `:X`, or `:X.Y` on a pre-release tag:
  ```yaml
  tags: |
    type=semver,pattern={{version}},value=v${{ env.RELEASE_VERSION }}
    type=semver,pattern={{major}}.{{minor}},value=v${{ env.RELEASE_VERSION }},enable=${{ env.IS_PRERELEASE == 'false' }}
    type=semver,pattern={{major}},value=v${{ env.RELEASE_VERSION }},enable=${{ env.IS_PRERELEASE == 'false' }}
    type=raw,value=latest,enable=${{ env.IS_PRERELEASE == 'false' }}
  ```
- Attest the pushed multi-arch manifest digest (`subject-name` + `subject-digest`, `push-to-registry: true`). For Helm charts, sync both `version` and `appVersion` in `Chart.yaml`.

### Shape 5 · Source, Plugin & Skill Archives (`git archive`)

- Configure `.gitattributes` `export-ignore` on dev-only paths (`.github`, `tests`, `scripts`, `release.config.json`, linter configs, heavy docs media).
- Build deterministic archive, assert zero dev-path leaks, generate portable `.sha256`, attest with `actions/attest-build-provenance`, and publish using an **idempotent rerun-safe GitHub Release step** (with `env: { GH_TOKEN: ${{ github.token }} }`)—gating the exact `--notes-file` with `scripts/verify_showcase.py --release-notes` **strictly before** any `gh release upload --clobber`, `gh release edit`, or `gh release create`:
  ```yaml
  - name: Extract & verify final release notes before publish
    run: |
      python3 scripts/release_tool.py verify \
        --repo . \
        --tag "${GITHUB_REF_NAME}" \
        --write-notes "${RUNNER_TEMP}/release-notes.md" \
        --github-env "${GITHUB_ENV}"
      python3 scripts/verify_showcase.py --release-notes "${RUNNER_TEMP}/release-notes.md"

  - name: Build & publish verified GitHub Release
    env:
      GH_TOKEN: ${{ github.token }}
    run: |
      git archive --format=zip --prefix="${ARCHIVE_PREFIX}-${RELEASE_VERSION}/" --output="${RELEASE_ARCHIVE}" HEAD
      python3 -c '
      import hashlib, pathlib, sys, zipfile
      archive = pathlib.Path(sys.argv[1])
      forbidden = {".github", "tests", "release.config.json"}
      with zipfile.ZipFile(archive) as zf:
          names = zf.namelist()
          assert names, "empty archive"
          for n in names:
              parts = n.strip("/").split("/")[1:]
              if parts and parts[0] in forbidden:
                  raise SystemExit(f"Dev path leaked into release archive: {n}")
      digest = hashlib.sha256(archive.read_bytes()).hexdigest()
      pathlib.Path(f"{archive}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
      ' "${RELEASE_ARCHIVE}"

      COMMON_FLAGS=(--title "${RELEASE_TITLE}" --notes-file "${RUNNER_TEMP}/release-notes.md")
      if gh release view "${RELEASE_TAG}" >/dev/null 2>&1; then
        gh release upload "${RELEASE_TAG}" "${RELEASE_ARCHIVE}" "${RELEASE_ARCHIVE}.sha256" --clobber
        # On rerun, publish any leftover draft without passing --latest so older tag retries never roll back /releases/latest.
        if [[ "${IS_PRERELEASE}" == "true" ]]; then
          gh release edit "${RELEASE_TAG}" --draft=false "${COMMON_FLAGS[@]}" --prerelease
        else
          gh release edit "${RELEASE_TAG}" --draft=false "${COMMON_FLAGS[@]}" --prerelease=false
        fi
      else
        if [[ "${IS_PRERELEASE}" == "true" ]]; then
          gh release create "${RELEASE_TAG}" "${RELEASE_ARCHIVE}" "${RELEASE_ARCHIVE}.sha256" --verify-tag "${COMMON_FLAGS[@]}" --prerelease
        else
          gh release create "${RELEASE_TAG}" "${RELEASE_ARCHIVE}" "${RELEASE_ARCHIVE}.sha256" --verify-tag "${COMMON_FLAGS[@]}" --latest
        fi
      fi
  ```
- **Optional Static `version.json` for GitHub Pages / CDN**: When `IS_PRERELEASE == "false"`, run `python3 scripts/release_tool.py emit-manifest --repo . --tag "${GITHUB_REF_NAME}" --output version.json` (fails closed automatically on pre-release tags).

### Shape 6 · Multi-Package Monorepos

- **6a Lockstep Versioning (`vX.Y.Z`)**: Use `{ "glob": "packages/*/package.json", "type": "json", "keys": ["version"] }` or Cargo `[workspace.package]` in root `release.config.json` so `prepare` updates every package and root lockfile atomically.
- **6b Independent Package Versioning (`<pkg>/vX.Y.Z` or `<pkg>-vX.Y.Z`)**: Place `release.config.json` with `"tagPrefix": "<pkg>/"` inside each releasable package directory and trigger `release-<pkg>.yml` on `tags: ['<pkg>/v*']`.

---

## 3. Post-Publish Verification Commands (Mandatory Gate)

Never declare a release complete without verifying the live published artifacts across every active channel:

- **GitHub Release, Pre-Release Flag & Live Body Read-Back**:
  ```bash
  gh release view "${RELEASE_TAG}" --json tagName,isDraft,isPrerelease,assets
  NOTES_DIR="${RUNNER_TEMP:-$(mktemp -d)}"
  gh release view "${RELEASE_TAG}" --json body --jq '.body' > "${NOTES_DIR}/published-release-notes.md"
  python3 scripts/verify_showcase.py \
    --release-notes "${NOTES_DIR}/published-release-notes.md" \
    --match-file "${NOTES_DIR}/release-notes.md"
  ```
  *(If `scripts/verify_showcase.py` is not vendored in the repo, invoke the installed skill's bundled copy—e.g. `~/.paseo/skills/oss-showcase/scripts/verify_showcase.py`—or pass `--expect-sha256 <reviewed-sha256>` when checking against an audited hash.)*
  Confirm `isDraft` is `false`, `isPrerelease` matches `IS_PRERELEASE`, applicable channel artifacts (`.sha256`/archives only when shipping archives; otherwise registry package/image digest/tag) are intact, the live read-back `body` matches the pre-verified `release-notes.md` (no silent truncation, broken links, or stale draft body), and (for stable releases) `/releases/latest` resolves to `${RELEASE_TAG}`.
- **SLSA Provenance**: `gh attestation verify <downloaded-artifact> --repo <owner/repo>`
- **npm**: `npm view <pkg> dist-tags --json` (confirm `latest` was **not** overwritten by an alpha/beta/RC, and `version` matches on stable).
- **PyPI / crates.io**: Verify package metadata version and clean install in an isolated temporary environment.
- **Docker / GHCR**: `docker buildx imagetools inspect ghcr.io/<owner>/<repo>:${RELEASE_VERSION}` (confirm `linux/amd64` + `linux/arm64` manifests and `:latest` isolation).
