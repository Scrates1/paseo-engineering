# Release & Showcase Three-Skill Handoff

Apply to new and rerun pre-releases, stable releases and forward hotfixes under `release-engineering` Modes B and C. The Coordinator loads `oss-showcase` §7 even for a bare release request.

## Perspective Allocation Across Existing Roles

Use the [standard dispatch and review rules](../SKILL.md#43-the-five-steps). Apply the [dispatch policy](../SKILL.md#dispatch-policy) at each stage, including cross-family review for major architecture, security or concurrency changes. Keep the existing profiles and `flow.py` state machine. Only the Coordinator dispatches.

### Worker

Prepare the version, lockfiles and `CHANGELOG.md`. Draft notes with product value visible on the first screen, clear visual hierarchy, copy-pasteable install commands and clean prose in one locale or under `### 中文` and `### English`.

Run this Python 3.8+ block from the target repository root on Windows or Linux. For each script prefer the project’s `scripts/`, then its skill bundle, then the installed copy. Argument lists preserve spaces. Keep the printed evidence directory through review and live read-back. Use only a successful run's preview.

```python
import hashlib, os, subprocess, sys, tempfile
from pathlib import Path

repo = Path.cwd()
out = Path(tempfile.mkdtemp(prefix="release-")).resolve()
notes = out / "release-notes.md"
print("Evidence", out, flush=True)

def resolve_script(repo, relative):
    for script in (repo / "scripts" / relative.name, repo / "skills" / relative):
        if script.is_file():
            return script
    home = Path(os.getenv("PASEO_HOME") or Path.home() / ".paseo")
    return home.resolve() / "skills" / relative

def check(relative, *args):
    script = resolve_script(repo, Path(relative))
    command = [sys.executable, "-B", script, *args, "--repo", repo]
    fd, temp = tempfile.mkstemp(dir=out)
    with os.fdopen(fd, "wb") as log:
        result = subprocess.run(command, cwd=out, stdout=log, stderr=subprocess.STDOUT)
        log.flush()
        os.fsync(fd)
    os.replace(temp, out / (script.stem + ".log"))
    result.check_returncode()

check("release-engineering/scripts/release_tool.py", "verify", "--write-notes", notes)
check("oss-showcase/scripts/verify_showcase.py", "--release-notes", notes, "--json")
print("Preview", notes, "sha256", hashlib.sha256(notes.read_bytes()).hexdigest())
```

Run real installation and applicable channel checks. Skip nonexistent `.zip.sha256` files on non-archive channels. Attach the final rendered preview path, `sha256` and raw logs.

### Red-Team

Feature, minor, major and flagship releases also require a read-only independent Red-Team. Read the final rendered notes without codebase context. Can a newcomer understand the value in three seconds? Challenge the visual hierarchy, install entry points, pre-release boundaries and bilingual editorial parity.

### Reviewer

Every release, including routine patches and hotfixes, requires independent review after the Worker. Audit the final preview, worktree diff, raw installation and verification logs and reviewed `sha256`. Check each item's factual and semantic parity across locales, including install commands, version/tag, pre-release limits and applicable links. Matching counts alone never suffice.

## Publication gate

Preview evidence adds no confirmation stop beyond existing release authorization. Bind automated checks (`--expect-sha256` / `--match-file`), independent review, preview evidence and post-publish live `body` read-back to the exact same artifact. Any failed gate forbids tagging and publishing.
