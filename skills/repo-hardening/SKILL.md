---
name: repo-hardening
description: >-
  Enterprise-grade repository standardization and CI security hardening workflow.
  Use when bootstrapping a new repository, preparing a project for open-source
  or team delivery, or auditing repository hygiene: auto-detects language stacks
  and distribution shape, establishes governance files (AGENTS.md, CONTRIBUTING.md,
  SECURITY.md, CODEOWNERS, Dependabot, .gitattributes export-ignore), enforces
  40-char SHA-pinned GitHub Actions with least-privilege permissions, installs
  cross-platform privacy/secret leak checks, and aligns branch-protection gates.
---

# Repository Standardization & Enterprise Hardening Workflow

Apply this skill whenever initializing a new repository or raising an existing repository to production-ready engineering and supply-chain standards. Adapt every artifact to the repository's actual stack and distribution model—never copy irrelevant language tooling or business-specific rules blindly. Always communicate and write user-facing reports in the user's language.

## 1. Stage 0 · Stack & Distribution Discovery (Read-Only First)

Before creating or editing files, inspect the repository layout and classify:

1. **Language & Runtime Stacks**: Node/TypeScript (`package.json`), Python (`pyproject.toml`, `requirements*.txt`), Go (`go.mod`), Rust (`Cargo.toml`), PowerShell (`*.ps1`), POSIX/Bash (`*.sh`), Docker (`Dockerfile`), etc.
2. **Distribution Shape**:
   - Package registry (`npm`, `PyPI`, `crates.io`)
   - Release archive / binary / desktop app (`git archive`, ZIP, installer)
   - Service / web deployment
3. **Existing Governance & Branch Protection**:
   - Inspect existing `.github/workflows/*.yml` job **names**—if branch protection already pins specific check names, **preserve exact job names** when adding security steps inside them so required checks never break.

## 2. Stage 1 · Governance & Packaging Hygiene Baseline

Establish or audit these repository-root files (tailoring each to the actual project):

| File | Purpose & Non-Negotiable Content |
| :--- | :--- |
| `AGENTS.md` | Single source of truth for AI agents & engineers: architecture invariants, forbidden direct mutations, local verification commands, privacy rules (RFC 5737 doc IPs only), and PR-first release discipline. |
| `CONTRIBUTING.md` | Exact local test/lint/build commands per OS, required CI jobs, and link to the release SOP. |
| `SECURITY.md` | Supported reporting channel, explicit trust boundaries / non-goals, and what secrets/configs must never be committed or attached to issues. |
| `.github/CODEOWNERS` | Explicit default review owner(s) (`* @<owner>` or path-scoped owners). |
| `.github/dependabot.yml` | Weekly grouped updates for every detected package ecosystem **plus `github-actions`** (so SHA-pinned Actions stay automatically updated). |
| `.gitattributes` | Explicit line endings (`eol=lf` for shell/JSON/YAML/Markdown; `eol=crlf` for Windows `.ps1`/`.vbs`/`.cmd`) and `export-ignore` on dev-only paths (`.github`, `tests`, `scripts`, linter configs, test fixtures) when shipping `git archive` packages. |
| `.editorconfig` | Consistent charset (`utf-8`), indentation, and final newline rules. |

## 3. Stage 2 · CI Security, Privacy & Stack-Specific Gates

Consult [references/stack-checks.md](references/stack-checks.md) for each detected stack, and enforce these **universal CI security rules**:

1. **Dynamic 40-Char Commit SHA Pinning (Zero Floating Tags)**:
   - Never ship floating tags like `uses: actions/checkout@v4` or `@main` in workflows.
   - Always resolve the **current live commit SHA** right before writing workflows via `git ls-remote` (dereferencing annotated tags with `^{}` when present) and keep the human-readable tag as a trailing comment for Dependabot:
     ```bash
     git ls-remote --tags https://github.com/actions/checkout refs/tags/v7 refs/tags/v7^{}
     # Example result:
     # uses: actions/checkout@<40-hex-commit-sha> # v7.x.y
     ```
2. **Least-Privilege Permissions**:
   - Declare top-level `permissions: contents: read` in every workflow.
   - Elevate permissions (`contents: write`, `id-token: write`, `attestations: write`) **only** on the narrowest job that strictly needs them (e.g., `publish`).
3. **Concurrency & Timeouts**:
   - Set `timeout-minutes` on every job (typically 10–15 min) and PR `concurrency: cancel-in-progress: true` on CI workflows.
4. **Repository Privacy & Secret Leak Gate**:
   - Run the zero-dependency scanner `<skill-dir>/scripts/check_privacy.py` (or install a project copy under `tests/` and wire it into CI) to block tracked sensitive filenames (`.env`, private keys, `authorized_keys`, `credentials.json`), embedded credentials/tokens, private RFC 1918 IPv4 addresses, and developer absolute home paths.
   - Use RFC 5737 documentation IPs (`203.0.113.10`, `198.51.100.8`, `192.0.2.17`) and `*.example.com` in all tests, fixtures, and docs.
5. **Stack-Specific Lint, Audit & Tests**:
   - Wire each detected stack's linter, unit/integration suite, and production dependency audit (see [references/stack-checks.md](references/stack-checks.md)).
   - Run every newly added scanner/linter **locally first** and confirm **0 findings** before committing workflows.

## 4. Stage 3 · Branch Protection & Verification Checklist

Before declaring hardening complete, verify every item:

- [ ] Changes are on a feature/chore branch (`chore/repo-hardening`), **never** pushed directly to a protected `main` branch bypassing status checks.
- [ ] All workflow YAML files parse cleanly (`python3 -c "import yaml; ..."`).
- [ ] Every third-party `uses:` in `.github/workflows/*.yml` is pinned to a real 40-char commit SHA resolved via `git ls-remote` and paired with a `# vX.Y.Z` comment.
- [ ] `python3 <skill-dir>/scripts/check_privacy.py --repo .` passes with exit code `0`.
- [ ] All detected stack linters, audits, and unit tests pass locally.
- [ ] If the repo distributes archives, `git archive` verifies dev-only files (`.github`, `tests`, `scripts`, analyzer configs) are excluded.
- [ ] Provide the user with recommended GitHub Branch Protection / Rulesets settings matching the exact CI job names (require PR, require all CI status checks up-to-date, block force-push and branch deletion).

> **Next step for versioned projects**: Once repository hardening is in place, invoke the companion `release-engineering` skill to set up config-driven version bumping, `CHANGELOG.md` release-note extraction, `-rc.N` pre-releases, and SLSA build provenance.
