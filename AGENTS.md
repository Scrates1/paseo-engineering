# AGENTS.md — Paseo Engineering Skill Pack Invariants

## 1. Canonical Single-Track Skill Architecture
- All skills live strictly under `skills/{paseo-engineering,autoresearch-loop,formal-spec-guard,repo-hardening,oss-showcase,release-engineering}/` in a single canonical English track (agents automatically reply in the user's language). Never create duplicate `skills/zh-CN/` trees.
- Root fleet manifests [`profiles.json`](profiles.json) and [`profiles.zh-CN.json`](profiles.zh-CN.json) must stay synchronized with [`profiles/paseo-profiles.en.json`](profiles/paseo-profiles.en.json) and [`profiles/paseo-profiles.zh-CN.json`](profiles/paseo-profiles.zh-CN.json) (formatted with 2-space indent, `ensure_ascii=False`, and trailing LF).

## 2. Python 3.8+ Zero-Dependency Script Contract
- Helper scripts (`scripts/install.py`, `skills/*/scripts/*.py`) must use **Python 3.8+ standard library only** (`chmod 0755` on POSIX).
- Never use `tomllib` (3.11+), `str.removeprefix` / `removesuffix` (3.9+), `Path.is_relative_to` (3.9+), or `X | Y` runtime `isinstance` unions.
- Every disk write must use atomic temp-file replacement (`tempfile.mkstemp` + `os.fsync` + `os.replace`) preserving file permissions and enforcing strict path/symlink containment.

## 3. Privacy & Supply-Chain Hygiene
- Never commit developer home paths, private RFC 1918 IPv4 addresses, hostnames, or tokens; use RFC 5737 documentation IPs (`203.0.113.10`, `198.51.100.8`) and `*.example.com` in tests and docs.
- Pin every third-party GitHub Action in `.github/workflows/*.yml` to a live 40-character commit SHA with `persist-credentials: false` and `permissions: contents: read`.

## 4. Mandatory Local Verification Before Push
```bash
python3 -B skills/repo-hardening/scripts/check_privacy.py --repo . --include-untracked
python3 -B skills/repo-hardening/scripts/sync_branch_rules.py audit --repo .
zizmor --strict-collection .  # when zizmor is installed locally (mandatory in CI)
python3 -B skills/repo-hardening/scripts/check_code_health.py verify --repo .
python3 -B skills/oss-showcase/scripts/verify_showcase.py --repo .
python3 -B -m unittest discover -s tests -p "test_*.py" -v
git diff --check
```
