# Contributing to Paseo Engineering

Thank you for contributing to **Paseo Engineering**. Please review [`AGENTS.md`](AGENTS.md) for architectural invariants before opening a pull request.

## Local Verification Suite (Linux / macOS / Windows)

All scripts and tests run on **Python 3.8+** using only the Python standard library:

```bash
# 1. Privacy & secret leak check
python3 -B skills/repo-hardening/scripts/check_privacy.py --repo . --include-untracked

# 2. Governance hygiene audit (plus `zizmor --strict-collection .` when modifying `.github/`)
python3 -B skills/repo-hardening/scripts/sync_branch_rules.py audit --repo .

# 3. Architectural layers, complexity & code-health ratchet verification
python3 -B skills/repo-hardening/scripts/check_code_health.py verify --repo .

# 4. Bilingual README & link/Mermaid verification
python3 -B skills/oss-showcase/scripts/verify_showcase.py --repo .

# 5. Full unit, E2E & AST hygiene test suite
python3 -B -m unittest discover -s tests -p "test_*.py" -v

# 6. Whitespace & conflict-marker check
git diff --check
```

## Required CI Checks

Pull requests targeting `main` must pass both GitHub Actions status checks defined in [`.github/workflows/ci.yml`](.github/workflows/ci.yml):
- `Verify Skills, Hygiene & Gatekeeper (Linux)`
- `Verify Cross-Platform Installer & Release Engine (Windows)`

## Pull Request Guidelines
- Keep skill definitions concise, deterministic, and stack-adaptive; add regression tests in `tests/` for every new parser edge case or state-machine gate.
- Ensure every relative Markdown link resolves (`tests/test_repo.py` verifies all `.md` files) and zero `.pyc` / `__pycache__` artifacts are tracked.
