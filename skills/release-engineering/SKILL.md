---
name: release-engineering
description: >-
  Universal, stack-adaptive PR-first release engineering, OIDC supply-chain
  publishing, and non-intrusive client update-notification workflow for any
  software project. Use when bootstrapping or auditing a release pipeline,
  cutting a pre-release (RC) or stable release across registries/binaries/containers/apps/monorepos,
  performing an emergency rollback/yank/hotfix, or adding single-source version
  awareness and calm update notifications to CLIs, desktop apps, plugins, or
  self-hosted services.
---

# Universal PR-First Release Engineering & Version Lifecycle

Use this skill to bootstrap, execute, or recover releases for **any software project**—libraries/SDKs, standalone CLIs, compiled multi-OS binaries, desktop apps, containers/Helm services, plugins/archives, or multi-package monorepos. Always communicate and write user-facing reports in the user's language.

## Operational Mode Router

Select the mode matching the user's request before editing any file:

| Mode | Trigger / Goal | Primary Runbook |
| :--- | :--- | :--- |
| **Mode A · Bootstrap / Upgrade Pipeline** | Set up or standardize versioning, `release.yml`, OIDC publishing, or runtime update checks | §1 → §2 → **§3** (+ load [references/release-workflow.md](references/release-workflow.md); load [references/update-notifier.md](references/update-notifier.md) *only* if eligible) |
| **Mode B · Cut a Release (`RC` or `Stable`)** | Prepare a release branch, bump versions, validate `CHANGELOG.md`, tag, and verify live assets | §1 → **§4** (consult [references/release-workflow.md](references/release-workflow.md) §3 for channel verification) |
| **Mode C · Rollback / Yank / Forward Hotfix** | Contain a broken or regressed release safely and ship `vX.Y.(Z+1)` without breaking lockfiles | §1 → **§5** |

---

## 1. Five Hard Release Invariants (Non-Negotiable)

1. **PR-First & Green-CI Before Tagging**: Never push release commits directly to a protected `main` branch and never push a release tag until every required CI check passes on the PR.
2. **Strict Pre-Release Channel Isolation**: `-rc.N` tags (`N >= 1`) must **never** masquerade as stable releases—never become GitHub `/releases/latest`, npm dist-tag `latest`, PyPI/Cargo stable versions, Docker `:latest`/`:X.Y`, Homebrew stable formulas, or desktop `latest.json` updater feeds.
3. **Single-Source Version Parity**: Every manifest, lockfile root entry, compile-time version constant (`version.{ts,py,go,rs}`), and download/version badge must update atomically from one config (`release.config.json`) and be verified in CI.
4. **Placeholder-Free `CHANGELOG.md` Truth**: Every release requires a `## X.Y.Z - YYYY-MM-DD` section with plain-language user-facing bullet points and zero placeholder text; extract Release Notes directly from `CHANGELOG.md`.
5. **Immutable Published Tags & Zero Long-Lived Secrets**: Never force-move or delete an already-published stable tag (breaks lockfile hashes, `sum.golang.org`, and CDN caches). Prefer OIDC Trusted Publishing and live 40-char SHA-pinned GitHub Actions over static tokens.

---

## 2. Universal Release Engine (`scripts/release_tool.py` & `release.config.json`)

`<skill-dir>/scripts/release_tool.py` (stdlib-only Python 3.8+) supports auto-discovery and deterministic multi-format syncing across `raw`, `json` (including `packages..version`), section-scoped `toml` (`[project]`, `[tool.poetry]`, `[package]`, `[workspace.package]`), indentation-scoped `yaml` (`Chart.yaml`, `pubspec.yaml`), project-scoped `xml` (`pom.xml`, `Directory.Build.props`, `*.csproj` skipping `<parent>`/`<dependencies>`), and `regex`:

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
    { "path": "package.json", "type": "json", "keys": ["version"] },
    { "path": "pyproject.toml", "type": "toml", "section": "project", "key": "version", "pep440": true },
    { "path": "Cargo.toml", "type": "toml", "section": "package", "key": "version" },
    {
      "path": "src/version.ts",
      "type": "regex",
      "pattern": "export const VERSION = \"\\d+\\.\\d+\\.\\d+(?:-[0-9A-Za-z.-]+)?\";",
      "replacement": "export const VERSION = \"{version}\";",
      "count": 1
    }
  ]
}
```

- **`prereleaseMode`**:
  - `"tag-only"` *(default, ideal for GitHub Releases, Go modules, containers, git/archive plugins)*: Keeps manifests at `X.Y.Z`; `vX.Y.Z-rc.1` publishes only to pre-release-safe channels and skips immutable registries until final `vX.Y.Z`.
  - `"manifest"` *(required when publishing RCs to npm/PyPI/crates.io)*: Allows `prepare X.Y.Z-rc.N`, writing PEP 440 `X.Y.ZrcN` to Python files (`pep440: true`) and SemVer `X.Y.Z-rc.N` elsewhere, enforcing exact tag↔manifest parity.
- **`tagPrefix`**: Empty `""` for standard `vX.Y.Z` repos, or `"sdk/"` / `"cli-"` for independent-version monorepos (`sdk/v1.2.0`).

---

## 3. Mode A · Bootstrap / Upgrade Release Pipeline

1. **Stage 0 Read-Only Discovery**:
   ```bash
   python3 <skill-dir>/scripts/release_tool.py inspect --repo . --json
   ```
   Review detected ecosystems, distribution shapes (`registry_library`, `cli_binary`, `desktop_app`, `container_service`, `plugin_archive`, `monorepo`), candidate `versionFiles`, existing CI job names (preserve required check names!), and `updateNotifier` eligibility.
2. **Confirm Ambiguous Decisions Once**:
   Ask concise questions **only** if ambiguous: (a) which registries/channels publish automatically on tag push, (b) `"tag-only"` vs `"manifest"` RC strategy, (c) lockstep vs independent monorepo tags, and (d) **only when `updateNotifier.recommended == true` and no native updater exists**, whether to add non-intrusive runtime update notifications (**never** offer or add runtime update checks to libraries, SDKs, or stdio LSP/MCP servers).
3. **Implement on a Feature Branch (`chore/release-pipeline`)**:
   - Generate or refine `release.config.json` (`inspect --write-config`), `CHANGELOG.md`, and `.gitattributes` (`export-ignore` for archives).
   - Consult [references/release-workflow.md](references/release-workflow.md) to author `.github/workflows/release.yml` with live 40-char Action SHAs (`git ls-remote`), OIDC Trusted Publishing, channel RC isolation, SHA-256 checksums, and SLSA build provenance.
   - If runtime update awareness applies and is approved, consult [references/update-notifier.md](references/update-notifier.md) to wire single-source version parity + zero-rate-limit update probes (`git ls-remote` or static HTTPS `version.json`).
4. **Local Dry-Run Gate**: Verify workflow YAML syntax, zero floating Action tags, `release_tool.py verify --repo . --tag v<current>`, stack packaging dry-run (`npm pack --dry-run` / `cargo publish --dry-run` / `python3 -m build` / `git archive`), and unit tests before opening the PR.

---

## 4. Mode B · Cut a Release (`vX.Y.Z-rc.N` or `vX.Y.Z`)

1. **Pre-Flight**: Confirm `main` CI is green, working tree is clean, and target tag is unused (`git ls-remote --tags origin`).
2. **Prepare Release Branch**:
   ```bash
   git checkout main && git pull
   git checkout -b release/vX.Y.Z
   python3 <skill-dir>/scripts/release_tool.py prepare <version> --repo .
   ```
   Sync lockfiles or committed build outputs if applicable, then replace the stub entry in `CHANGELOG.md` with clear user-facing release highlights.
3. **Verify Locally & Pass PR CI**:
   ```bash
   python3 <skill-dir>/scripts/release_tool.py verify --repo . --tag vX.Y.Z
   ```
   Push `release/vX.Y.Z`, open the PR, and wait for every required CI check to pass.
4. **Tag & Enforce Multi-Channel RC Isolation**:

   | Channel | Mandatory `-rc.N` Pre-Release Rule | Stable `vX.Y.Z` Rule |
   | :--- | :--- | :--- |
   | **GitHub Release** | Pass `--prerelease`; `/releases/latest` remains on previous stable | Publish as latest stable release |
   | **npm** | Skip in `tag-only`; in `manifest` mode **must** pass `--tag next` (`NPM_DIST_TAG`) | Publish `X.Y.Z` with `--tag latest --provenance` |
   | **PyPI / crates.io / Maven** | Skip in `tag-only` (never burn `X.Y.Z`!); upload `X.Y.ZrcN` / `X.Y.Z-rc.N` in `manifest` mode | Upload final `X.Y.Z` |
   | **Docker / GHCR** | Push **only** `:X.Y.Z-rc.N` / `:sha-*`; **never** push `:latest`, `:X.Y`, or `:X` | Push `:X.Y.Z`, `:X.Y`, `:X`, and `:latest` |
   | **Homebrew / Scoop / `latest.json` / `version.json`** | **Skip** stable formula, bucket, desktop feed, and static `version.json` updates | Update stable formula/manifest and `version.json` |

   - **Optional RC Smoke Test**: Push annotated `git tag -a vX.Y.Z-rc.1 -m "Release vX.Y.Z-rc.1"` on the green release branch and test real installation/upgrade.
   - **Stable Publish**: Merge the green Release PR to `main` (if `manifest` mode stamped `-rc.N`, run `prepare X.Y.Z` and pass CI first), pull `main`, and push annotated `git tag -a vX.Y.Z -m "Release vX.Y.Z"`.
5. **Post-Publish Verification**: Confirm `release.yml` succeeded and verify every active channel (see [references/release-workflow.md](references/release-workflow.md) §3).

---

## 5. Mode C · Emergency Rollback, Yank & Forward Hotfix (`vX.Y.(Z+1)`)

1. **Never Delete or Force-Move a Published Tag**: Mutating or deleting `vX.Y.Z` breaks pinned lockfile SHA-512/SHA-256 integrity checks, triggers permanent `sum.golang.org` security errors, and fails on immutable registries. *(If a secret leaked, revoke/rotate the credential at the provider first.)*
2. **Contain Blast Radius Immediately**:

   | Ecosystem | Safe Immediate Containment (Preserves Existing Pinned Lockfiles) |
   | :--- | :--- |
   | **GitHub Release & Notifiers** | Re-point latest stable (`gh release edit vX.Y.(Z-1) --latest`), mark broken `vX.Y.Z` `--prerelease`, and re-emit `version.json` from `vX.Y.(Z-1)` |
   | **npm** | `npm dist-tag add <pkg>@X.Y.(Z-1) latest` + `npm deprecate <pkg>@X.Y.Z "Regression; upgrade to >=X.Y.(Z+1) or pin X.Y.(Z-1)"` |
   | **PyPI / crates.io** | **Yank** `X.Y.Z` (PyPI PEP 592 yank / `cargo yank --version X.Y.Z`)—blocks new unpinned resolution without breaking pinned lockfiles |
   | **Go Modules** | Keep tag `vX.Y.Z`; add `retract vX.Y.Z // <reason>` in `go.mod` inside the `vX.Y.(Z+1)` hotfix |
   | **Docker / GHCR** | Re-point `:latest` and `:X.Y` back to `vX.Y.(Z-1)`'s immutable digest (`docker buildx imagetools create`) |
   | **Homebrew / Scoop / Winget** | Revert the formula/manifest bump commit in the tap/bucket repository |

3. **Ship Forward Hotfix (`vX.Y.(Z+1)`)**: Cut `hotfix/vX.Y.(Z+1)`, add a regression test reproducing the defect, and execute **Mode B** for `X.Y.(Z+1)`, noting in `CHANGELOG.md` that it supersedes `X.Y.Z`.
