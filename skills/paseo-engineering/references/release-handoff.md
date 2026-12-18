# Release & Showcase Three-Skill Handoff

Apply to new and rerun pre-releases, stable releases and forward hotfixes under `release-engineering` Modes B and C. The Coordinator loads `oss-showcase` §7 even for a bare release request.

## Perspective Allocation Across Existing Roles

Use the [standard dispatch and review rules](../SKILL.md#43-the-five-steps). Keep the existing profiles and `flow.py` state machine. Only the Coordinator dispatches.

### Worker

Prepare the version, lockfiles and `CHANGELOG.md`. Draft notes with product value visible on the first screen, clear visual hierarchy, copy-pasteable install commands and clean prose in one locale or under `### 中文` and `### English`.

Run both checks in an isolated temporary directory. Use the installed scripts under `~/.paseo/skills/` if the repository does not vendor them.

```bash
release_tool.py verify --write-notes "${NOTES_DIR}/release-notes.md"
verify_showcase.py --release-notes "${NOTES_DIR}/release-notes.md" --json
```

Run real installation and applicable channel checks. Skip nonexistent `.zip.sha256` files on non-archive channels. Attach the final rendered preview path, `sha256` and raw logs.

### Red-Team

Feature, minor, major and flagship releases also require a read-only cross-family Red-Team. Read the final rendered notes without codebase context. Can a newcomer understand the value in three seconds? Challenge the visual hierarchy, install entry points, pre-release boundaries and bilingual editorial parity.

### Reviewer

Every release, including routine patches and hotfixes, requires independent cross-family review after the Worker. Audit the final preview, worktree diff, raw installation and verification logs and reviewed `sha256`. Check each item's factual and semantic parity across locales, including install commands, version/tag, pre-release limits and applicable links. Matching counts alone never suffice.

## Publication gate

Preview evidence adds no confirmation stop beyond existing release authorization. Bind automated checks (`--expect-sha256` / `--match-file`), independent review, preview evidence and post-publish live `body` read-back to the exact same artifact. Any failed gate forbids tagging and publishing.
