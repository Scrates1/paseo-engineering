# Security Policy

## Reporting a Vulnerability

Please **do not** report security vulnerabilities (such as path-traversal bypasses, symlink-escape defects, command-injection vectors, or Gatekeeper bypasses) in public GitHub issues.

Use **[GitHub Private Vulnerability Reporting](https://github.com/Scrates1/paseo-engineering/security/advisories/new)** on this repository so we can triage, patch, and add regression coverage before public disclosure.

## Security & Trust Boundaries

- **Zero Long-Lived Secrets**: Helper scripts (`scripts/install.py`, `skills/paseo-engineering/scripts/flow.py`, `skills/repo-hardening/scripts/check_privacy.py`, `skills/repo-hardening/scripts/check_code_health.py`, `skills/repo-hardening/scripts/sync_branch_rules.py`, `skills/oss-showcase/scripts/verify_showcase.py`, `skills/release-engineering/scripts/release_tool.py`) never transmit telemetry or require embedded API tokens.
- **Path & Symlink Containment**: File-mutating helpers validate containment inside the target repository or Paseo home directory, reject symlinks (`lstat`) and `.git` traversal, and perform crash-safe atomic writes preserving permissions (`0600` on Paseo `config.json`).
- **Supply-Chain CI**: All GitHub Actions workflows enforce `permissions: contents: read`, `persist-credentials: false`, and 40-character commit SHA pinning.
