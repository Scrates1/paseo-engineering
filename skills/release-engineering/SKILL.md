---
name: release-engineering
description: >-
  Universal, stack-adaptive PR-first release engineering, OIDC supply-chain
  publishing, and non-intrusive client update-notification workflow for any
  software project. Use when bootstrapping or auditing a release pipeline,
  cutting a pre-release (alpha/beta/RC) or stable release across
  registries/binaries/containers/apps/monorepos, performing an emergency
  rollback/yank/hotfix, or adding single-source version awareness and calm
  update notifications to CLIs, desktop apps, plugins, or self-hosted services.
---

# Universal PR-First Release Engineering & Version Lifecycle

Use this skill to bootstrap, execute, or recover releases for **any software project**—libraries/SDKs, standalone CLIs, compiled multi-OS binaries, desktop/mobile apps, containers/Helm services, plugins/archives, or multi-package monorepos. Always communicate and write user-facing reports in the user's language.

## Operational Mode Router

Select the mode matching the user's request before editing any file:

| Mode | Trigger / Goal | Primary Runbook |
| :--- | :--- | :--- |
| **Mode A · Bootstrap / Upgrade Pipeline** | Set up or standardize versioning, CI release pipeline, OIDC publishing, or runtime update checks | §1 → §2 → **§3** (+ load [references/release-workflow.md](references/release-workflow.md); load [references/update-notifier.md](references/update-notifier.md) *only* if eligible) |
| **Mode B · Cut a Release (`Pre-release` or `Stable`)** | Prepare a release branch, bump versions/lockfiles, validate `CHANGELOG.md`, pass mandatory `oss-showcase` release-page acceptance, tag, and verify live assets & body | §1 → **§4** (handoff to `oss-showcase` §7; consult [references/release-workflow.md](references/release-workflow.md) §3 for channel + body read-back) |
| **Mode C · Rollback / Yank / Forward Hotfix** | Contain a broken or regressed release safely and ship `vX.Y.(Z+1)` without breaking lockfiles (still gated by `oss-showcase` §7) | §1 → **§5** |

---

## 1. Five Hard Release Invariants (Non-Negotiable)

1. **PR-First & Green-CI Before Tagging**: Never push release commits directly to a protected `main` branch and never push a release tag until every required CI check passes on the PR.
2. **Strict Pre-Release Channel Isolation**: `-alpha.N`, `-beta.N`, and `-rc.N` tags (`N >= 1`) must **never** masquerade as stable releases—never become GitHub `/releases/latest`, npm dist-tag `latest`, PyPI/Cargo stable versions, Docker `:latest`/`:X.Y`, Homebrew/Scoop stable formulas, desktop `latest.json` updater feeds, or static `version.json` stable feeds.
3. **Single-Source Version & Lockfile Parity**: Every manifest, workspace/nested lockfile entry (`Cargo.lock`, `uv.lock`, `package-lock.json`), mobile `+build` version, compile-time version constant (`version.{ts,py,go,rs}`), and download badge must update atomically from `release.config.json` and pass CI parity verification.
4. **Placeholder-Free `CHANGELOG.md` Truth & Mandatory Showcase Release-Page Gate**: Every release requires a `## X.Y.Z - YYYY-MM-DD` (or `## [X.Y.Z] - YYYY-MM-DD` / `## [X.Y.Z](https://...) - YYYY-MM-DD`) section with plain-language user-facing bullet points and zero placeholder text. Extract Release Notes directly from `CHANGELOG.md` in legacy monolingual English, pure Chinese, or structured partitioned bilingual (`### 中文` / `### English`, never wrapping Chinese prose in an English shell), and **pass `oss-showcase` §7 (Release Page & Release Notes Acceptance Branch) on the exact final notes artifact before any tag push or publish write**.
5. **Immutable Published Tags & Zero Long-Lived Secrets**: Never force-move or delete an already-published stable tag (breaks lockfile hashes, `sum.golang.org`, and CDN caches). Prefer OIDC Trusted Publishing and live 40-char SHA-pinned CI Actions over static tokens.

---

## 2. Universal Release Engine (`scripts/release_tool.py` & `release.config.json`)

`<skill-dir>/scripts/release_tool.py` (stdlib-only Python 3.8+, path-contained, BOM/CRLF/mode-preserving) supports auto-discovery and deterministic syncing across:
- **`raw`** (`VERSION`), **`json`** (preserves 2-space/4-space/tab/compact style; supports `packages..version` and `\.` escaped keys), **`properties`** (`gradle.properties` `version` / `VERSION_NAME`),
- **Section-scoped `toml`** (`[project]`, `[tool.poetry]`, `[package]`, `[workspace.package]`), **indentation-scoped `yaml`** (`Chart.yaml`, `pubspec.yaml` with automatic `+build` preservation plus `--bump-build` / `--build-number`),
- **Project-scoped `xml`** (`pom.xml`, `Directory.Build.props`, `*.csproj` up to depth 3 skipping `<parent>`/`<dependencies>`/`<ItemGroup>`), **`regex`** (supports named `(?P<version>...)` / `(?P<version_1>...)`),
- **Monorepo `glob` specs** (`{ "glob": "packages/*/package.json", "type": "json", "keys": ["version"], "exclude": [...] }`),
- **Pure tag-driven repos** (`"versionSource": "git-tag"` for zero-manifest Go modules, with automatic Go Semantic Import Versioning `/v2+` `go.mod` validation), and
- **Automatic Lockfile Sync & Drift Check** (`Cargo.lock`, `uv.lock` including `dynamic = ["version"]` projects, and `package-lock.json` across root, nested subdirs, and workspace entries), and
- **Locale-Clean Release Notes Extraction & Validation**: Supports legacy monolingual English, pure Chinese (localized title, pre-release warning, checksum, and history links with zero English outer shell), and structured partitioned bilingual (`### 中文` / `### English`); rejects Try-style mixed-language headings/paragraphs, missing/duplicate/empty partitions, and unequal item counts while excluding fenced code, inline code, URLs, CLI flags, and technical terms.

```json
{
  "projectName": "Acme CLI",
  "repoSlug": "example/acme-cli",
  "archivePrefix": "acme-cli",
  "changelog": "CHANGELOG.md",
  "prereleaseMode": "tag-only",
  "tagPrefix": "",
  "versionFiles": [
    { "path": "VERSION", "type": "raw" },
    { "glob": "packages/*/package.json", "type": "json", "keys": ["version"] },
    { "path": "pyproject.toml", "type": "toml", "section": "project", "key": "version", "pep440": true },
    { "path": "Cargo.toml", "type": "toml", "section": "workspace.package", "key": "version" },
    {
      "path": "src/version.ts",
      "type": "regex",
      "pattern": "export const VERSION = \"(?P<version>[^\"]+)\";",
      "replacement": "export const VERSION = \"{version}\";",
      "count": 1
    }
  ]
}
```

- **`prereleaseMode`**:
  - `"tag-only"` *(default, ideal for GitHub Releases, Go modules, containers, git/archive plugins)*: Keeps manifests at `X.Y.Z`; `vX.Y.Z-rc.1` publishes only to pre-release-safe channels and skips immutable registries until final `vX.Y.Z`.
  - `"manifest"` *(required when publishing alpha/beta/RCs to npm/PyPI/crates.io)*: Allows `prepare X.Y.Z-(alpha|beta|rc).N`, writing PEP 440 (`1.2.0a1` / `1.2.0b1` / `1.2.0rc1`) to Python files (`pep440: true`) and SemVer elsewhere, exporting channel-isolated `NPM_DIST_TAG` (`alpha` | `beta` | `next`) and enforcing exact tag↔manifest↔lockfile parity.
- **`tagPrefix`**: Empty `""` for standard `vX.Y.Z` repos, or `"sdk/"` / `"cli-"` for independent-version monorepos (`sdk/v1.2.0`).

---

## 3. Mode A · Bootstrap / Upgrade Release Pipeline

1. **Stage 0 Read-Only Discovery**:
   ```bash
   python3 <skill-dir>/scripts/release_tool.py inspect --repo . --json
   ```
   Review detected ecosystems, distribution shapes (`registry_library`, `cli_binary`, `desktop_app`, `container_service`, `plugin_archive`, `monorepo`), Git remote host (`git remote get-url origin` — GitHub vs GitLab/Gitea/self-hosted; keep `"repoSlug": ""` on non-GitHub hosts), existing CI check names, and `updateNotifier` eligibility (`isStdioProtocolServer == true` hard-blocks update notifiers even if a CLI entrypoint exists).
2. **Confirm Ambiguous Decisions Once**:
   Ask concise questions **only** if ambiguous: (a) which registries/channels publish automatically on tag push, (b) `"tag-only"` vs `"manifest"` pre-release strategy, (c) lockstep vs independent monorepo tags, and (d) **only when `updateNotifier.recommended == true` and no native updater exists**, whether to add non-intrusive runtime update notifications (**never** offer or add runtime update checks to libraries, SDKs, or stdio MCP/LSP servers).
3. **Implement on a Feature Branch (`chore/release-pipeline`)**:
   - **Vendor Both Standalone Scripts (`scripts/release_tool.py` & `scripts/verify_showcase.py`)**: Copy `<release-engineering-dir>/scripts/release_tool.py` and `<oss-showcase-dir>/scripts/verify_showcase.py` into the repository's `scripts/` directory (`chmod +x`) as **two independent single-file stdlib copies** with zero cross-skill imports so CI runs self-contained offline (legacy repositories carrying only one script remain supported independently). Add `scripts export-ignore` (unless the repo ships runtime scripts such as an installer) and `release.config.json export-ignore` to `.gitattributes` when shipping `git archive` packages.
   - Generate or refine `release.config.json` (`inspect --write-config`) and `CHANGELOG.md`.
   - Consult [references/release-workflow.md](references/release-workflow.md) to author `.github/workflows/release.yml` (or `.gitlab-ci.yml` on GitLab) with `persist-credentials: false`, live 40-char Action SHAs, `$GITHUB_OUTPUT` job-level pre-release gating, **final release-notes verification (`verify_showcase.py --release-notes "${RUNNER_TEMP}/release-notes.md"`) strictly before every publish write operation (including `gh release upload --clobber`, `gh release edit`, and `gh release create`)**, post-publish live `body` read-back, OIDC Trusted Publishing, cross-OS SHA-256 checksums, and SLSA build provenance.
   - If runtime update awareness applies and is approved, consult [references/update-notifier.md](references/update-notifier.md) to wire single-source version parity + zero-rate-limit update probes.
4. **Local Dry-Run Gate**: Verify workflow YAML syntax, zero floating Action tags, run `NOTES_DIR="$(mktemp -d)"` with `python3 scripts/release_tool.py verify --repo . --tag v<current> --write-notes "${NOTES_DIR}/release-notes.md"` and `python3 scripts/verify_showcase.py --release-notes "${NOTES_DIR}/release-notes.md"` (or invoke the installed skill-bundled scripts under `~/.paseo/skills/{release-engineering,oss-showcase}/scripts/` when not yet vendored), run applicable stack packaging dry-run (`npm pack --dry-run` / `cargo publish --dry-run --locked` / `python3 -m build` / `git archive`), and pass unit tests before opening the PR.

---

## 4. Mode B · Cut a Release (`vX.Y.Z-(alpha|beta|rc).N` or `vX.Y.Z`)

1. **Pre-Flight & First-Publish (`0.1.0`) OIDC Check**:
   - Confirm `main` CI is green, `git status --porcelain --ignore-submodules=none` is empty, and the target tag is unused (`git ls-remote --tags origin`).
   - **First-ever `0.1.0` registry check**: PyPI supports OIDC *Pending Publishers* before first upload, whereas **npm** and **crates.io** require creating the initial package once via interactive maintainer auth before binding OIDC Trusted Publishing in registry settings.
2. **Prepare Release Branch**:
   ```bash
   git checkout main && git pull --ff-only
   git checkout -b release/vX.Y.Z
   python3 scripts/release_tool.py prepare <version> --repo .
   ```
   `prepare` atomically updates manifests, preserves or bumps mobile `+build` (`--bump-build` / `--build-number`), syncs `Cargo.lock` / `uv.lock` / `package-lock.json` root entries, and promotes `[Unreleased]` or inserts a `CHANGELOG.md` section. Refresh ecosystem-specific lockfiles (`pnpm install --lockfile-only`, `go mod tidy`) if applicable, and ensure `CHANGELOG.md` has clear user-facing highlights.
3. **Verify Locally, Proactively Execute `oss-showcase` §7 Release-Page Acceptance & Pass PR CI**:
   ```bash
   NOTES_DIR="$(mktemp -d)"
   python3 scripts/release_tool.py verify --repo . --tag vX.Y.Z --write-notes "${NOTES_DIR}/release-notes.md"
   python3 scripts/verify_showcase.py --release-notes "${NOTES_DIR}/release-notes.md" --json
   ```
   *(Applies to both new releases and existing/rerun versions; if `scripts/release_tool.py` or `scripts/verify_showcase.py` is not vendored in the repo, invoke the installed skill-bundled scripts directly from `~/.paseo/skills/` or `~/.{gemini/config,codex,agents}/skills/`.)*
   - **Mandatory Proactive `oss-showcase` §7 Handoff (Never Optional; No Pass → Publishing Forbidden)**: Even if the user only says "cut a release", proactively load **`oss-showcase` §7 (Release Page & Release Notes Acceptance Branch)** against `"${NOTES_DIR}/release-notes.md"` (rendered first-screen value/hierarchy, per-item semantic parity on install entrypoints/version/pre-release limits/applicable channel verification—never item count alone and never blocking non-archive repos on nonexistent `.zip.sha256`, isolated temp-dir install test, independent review, and preview evidence + `sha256` without adding an extra human confirmation stop). Do not duplicate `oss-showcase`'s checklist here; in multi-agent runs, follow `paseo-engineering`'s scale-tiered handoff reusing `[Worker]`, `[Red-Team]`, and `[Reviewer]`.
   - Push `release/vX.Y.Z`, open the PR, and wait for every required CI check to pass.
4. **Tag & Enforce Multi-Channel Pre-Release Isolation**:

   | Channel | Mandatory `-alpha.N` / `-beta.N` / `-rc.N` Rule | Stable `vX.Y.Z` Rule |
   | :--- | :--- | :--- |
   | **GitHub Release** | Pass `--prerelease`; `/releases/latest` remains on previous stable | Publish as latest stable release |
   | **npm** | Skip in `tag-only`; in `manifest` mode **must** pass `--tag "${NPM_DIST_TAG}"` (`alpha`\|`beta`\|`next`) | Publish `X.Y.Z` with `--tag latest --provenance` |
   | **PyPI / crates.io / Maven** | Skip in `tag-only` (never burn `X.Y.Z`!); upload `1.2.0a1` / `1.2.0b1` / `1.2.0rc1` or `-rc.N` in `manifest` mode | Upload final `X.Y.Z` |
   | **Docker / GHCR** | Push **only** `:X.Y.Z-(alpha|beta|rc).N` / `:sha-*`; **never** push `:latest`, `:X.Y`, or `:X` | Push `:X.Y.Z`, `:X.Y`, `:X`, and `:latest` |
   | **Homebrew / Scoop / `latest.json` / `version.json`** | **Skip** stable formula, bucket, desktop feed, and static `version.json` updates | Update stable formula/manifest and `version.json` |

   - **Optional Pre-Release Smoke Test**: Push annotated `git tag -a vX.Y.Z-rc.1 -m "Release vX.Y.Z-rc.1"` via `git push origin refs/tags/vX.Y.Z-rc.1` (**never** `git push --tags`) and test real installation/upgrade.
   - **Stable Publish**: Merge the green Release PR to `main` (if `manifest` mode stamped `-rc.N`, run `prepare X.Y.Z` and pass CI first). Pull `main`, verify commit ancestry (`git fetch origin main && git merge-base --is-ancestor HEAD origin/main`), create annotated `git tag -a vX.Y.Z -m "Release vX.Y.Z"`, and push `git push origin refs/tags/vX.Y.Z`.
5. **Post-Publish Verification & Live Body Read-Back**: Confirm the release workflow succeeded, verify every active channel, and read back the live GitHub Release `body` against the pre-verified release-notes file + `verify_showcase.py --release-notes` (see [references/release-workflow.md](references/release-workflow.md) §3).

---

## 5. Mode C · Emergency Rollback, Yank & Forward Hotfix (`vX.Y.(Z+1)`)

1. **Never Delete or Force-Move a Published Tag**: Mutating or deleting `vX.Y.Z` breaks pinned lockfile SHA-512/SHA-256 integrity checks, triggers permanent `sum.golang.org` security errors, and fails on immutable registries. *(If a secret leaked, revoke/rotate the credential at the provider first.)*
2. **Contain Blast Radius Immediately** *(Note: on OIDC-only repos, registry yank/deprecate commands require interactive maintainer CLI login; if `v0.1.0` itself is broken and no `Z-1` exists, mark `v0.1.0` `--prerelease`, yank/deprecate `0.1.0`, remove `version.json`, and ship `v0.1.1`)*:

   | Ecosystem | Safe Immediate Containment (Preserves Existing Pinned Lockfiles) |
   | :--- | :--- |
   | **GitHub Release & Notifiers** | Re-point latest stable (`gh release edit vX.Y.(Z-1) --latest`), mark broken `vX.Y.Z` `--prerelease`, and re-emit `version.json` from `vX.Y.(Z-1)`. *(Note: `git ls-remote` clients still see immutable tag `vX.Y.Z` until `vX.Y.(Z+1)` is tagged—ship Step 3 promptly!)* |
   | **npm** | `npm dist-tag add <pkg>@X.Y.(Z-1) latest` + `npm deprecate <pkg>@X.Y.Z "Regression; upgrade to >=X.Y.(Z+1) or pin X.Y.(Z-1)"` |
   | **PyPI / crates.io** | **Yank** `X.Y.Z` (PyPI PEP 592 yank / `cargo yank --version X.Y.Z`)—blocks new unpinned resolution without breaking pinned lockfiles |
   | **Go Modules** | Keep tag `vX.Y.Z`; add `retract vX.Y.Z // <reason>` in `go.mod` inside the `vX.Y.(Z+1)` hotfix |
   | **Docker / GHCR** | Re-point `:latest` and `:X.Y` back to `vX.Y.(Z-1)`'s immutable digest (`docker buildx imagetools create`) |
   | **Homebrew / Scoop / Winget** | Revert the formula/manifest bump commit in the tap/bucket repository |

3. **Ship Forward Hotfix (`vX.Y.(Z+1)`)**: Cut `hotfix/vX.Y.(Z+1)`, add a regression test reproducing the defect, and execute **Mode B** for `X.Y.(Z+1)`, noting in `CHANGELOG.md` that it supersedes `X.Y.Z`. Any containment release-note edit and the forward hotfix release MUST still pass **`oss-showcase` §7 (Release Page & Release Notes Acceptance Branch)** before publishing and post-publish live `body` read-back afterward.
