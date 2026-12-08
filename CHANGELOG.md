# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## 0.1.0 - 2026-12-08

First tagged release of the Paseo Engineering skill pack.

### Added

- **`paseo-engineering` skill**: a coordinator playbook that separates diagnosing a problem from fixing it, routes work into three effort levels (Gear 1/2/3), and requires code to be reviewed by a different AI model family before it is merged.
- **Gatekeeper script (`flow.py`)**: a Python 3.8+ standard-library state machine that records each task in `state.json` / `status.md`, gives every code change its own isolated worktree, and refuses illegal steps such as same-family self-review, merging uncommitted or unreviewed commits, or merging a conflicting branch.
- **`repo-hardening` skill**: scripts that scan for leaked secrets and private paths (`check_privacy.py`), enforce architecture layers and complexity budgets with a ratchet (`check_code_health.py`), and audit CI workflows and apply two-layer branch protection rules (`sync_branch_rules.py`).
- **`oss-showcase` skill**: guidance and a verifier (`verify_showcase.py`) for plain-language bilingual READMEs and project showcase pages.
- **`release-engineering` skill**: `release_tool.py` to detect version files, bump versions and lockfiles atomically, check that `CHANGELOG.md` matches the release tag, and print release notes and CI variables.
- **Installer (`scripts/install.py`)**: copies or links all four skills into Paseo, Antigravity, Codex, and `~/.agents`, and safely adds the Paseo prompt block and role profiles in English or Simplified Chinese without overwriting your own settings.
- **Fleet profiles**: `profiles.json` and `profiles.zh-CN.json` so Paseo Fleet can inherit the role setup directly from this repository.
- **Release pipeline**: pushing a `v*` tag now verifies the version on Linux and Windows, builds a clean `paseo-engineering-<version>.zip` with a SHA-256 checksum, attaches SLSA build provenance, and publishes a GitHub Release.

### Fixed

- `release_tool.py verify` no longer passes when `CHANGELOG.md` is empty (0 bytes); it now reports the missing version section instead of crashing later while writing release notes.
- An unreadable or non-UTF-8 `CHANGELOG.md` now reports only the read error, without an extra misleading "missing section" error.
