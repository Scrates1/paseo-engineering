from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import install

EXPECTED_SKILL_MD_FILES = {
    "paseo-engineering": {
        Path("SKILL.md"),
        Path("references/lens-bug-precision.md"),
        Path("references/lens-performance.md"),
        Path("references/lens-refactor-arch.md"),
        Path("references/mode-deep-solve.md"),
        Path("references/mode-explore-spike.md"),
    },
    "repo-hardening": {
        Path("SKILL.md"),
        Path("references/stack-checks.md"),
    },
    "release-engineering": {
        Path("SKILL.md"),
        Path("references/release-workflow.md"),
    },
}

EXPECTED_SKILL_SCRIPTS = {
    "paseo-engineering": {"flow.py"},
    "repo-hardening": {"check_privacy.py"},
    "release-engineering": {"release_tool.py"},
}

FORBIDDEN_PATTERNS = [
    re.compile(r"(?<![A-Za-z0-9])/(?:Users|home|data)/[A-Za-z0-9._-]+/"),
    re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b"),
    re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{12,}\b"),
]

# Verified SHA-256 digests of non-public environment/project tokens so this test file stays 100% generic
FORBIDDEN_TOKEN_SHA256 = {
    "68d5ebb80c409e543c5aa5f5cc7500a2e1a2e4f349391747d739dca8e0a727db",
    "8d47e4b4255b3190cf999eea3fd3d4aac797c865e514f51d26d73fa46a101f5d",
    "b9d7b147c23ed3959eb32985022418185b20c00d138da6714ed4b062fabacd42",
    "be769620fd8efdb25c2b352ecd20a6338c481cf674a6d3d759451dc181b15b47",
}
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{3,}")


def scan_text_violations(text: str) -> list[str]:
    hits: list[str] = []
    for pat in FORBIDDEN_PATTERNS:
        if pat.search(text):
            hits.append(f"pattern:{pat.pattern}")
    for tok in TOKEN_RE.findall(text):
        digest = hashlib.sha256(tok.lower().encode("utf-8")).hexdigest()
        if digest in FORBIDDEN_TOKEN_SHA256:
            hits.append(f"token_sha256:{digest[:12]}")
    return hits


class RepoValidationTest(unittest.TestCase):
    def test_en_and_zh_skill_file_parity(self) -> None:
        for skill_name, expected_files in EXPECTED_SKILL_MD_FILES.items():
            en_root = REPO_ROOT / "skills" / skill_name
            zh_root = REPO_ROOT / "skills" / "zh-CN" / skill_name
            en_files = {p.relative_to(en_root) for p in en_root.rglob("*.md")}
            zh_files = {p.relative_to(zh_root) for p in zh_root.rglob("*.md")}
            self.assertEqual(en_files, expected_files, f"EN markdown mismatch for {skill_name}")
            self.assertEqual(zh_files, expected_files, f"zh-CN markdown mismatch for {skill_name}")

    def test_skill_frontmatter(self) -> None:
        for skill_name in EXPECTED_SKILL_MD_FILES:
            for skill_md in [
                REPO_ROOT / "skills" / skill_name / "SKILL.md",
                REPO_ROOT / "skills" / "zh-CN" / skill_name / "SKILL.md",
            ]:
                content = skill_md.read_text(encoding="utf-8")
                self.assertTrue(
                    content.startswith(f"---\nname: {skill_name}\ndescription:"),
                    f"Invalid frontmatter in {skill_md}",
                )

    def test_all_relative_markdown_links_resolve(self) -> None:
        md_files = list(REPO_ROOT.rglob("*.md"))
        self.assertGreaterEqual(len(md_files), 14)
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        for md in md_files:
            text = md.read_text(encoding="utf-8")
            for match in link_re.finditer(text):
                target = match.group(1).split("#", 1)[0].strip()
                if not target or target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (md.parent / target).resolve()
                self.assertTrue(resolved.exists(), f"Broken link '{target}' in {md.relative_to(REPO_ROOT)}")

    def test_privacy_scanner_catches_synthetic_violations(self) -> None:
        for bad in [
            "path /" + "home/alice/work",
            "mount /" + "data/runner/cache",
            "host 192.168" + ".10.25",
            "secret ghp_" + ("A" * 28),
        ]:
            self.assertTrue(scan_text_violations(bad), f"Scanner failed to flag: {bad}")

    def test_no_private_paths_or_internal_identifiers_across_all_files(self) -> None:
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            violations = scan_text_violations(path.read_text(encoding="utf-8"))
            self.assertEqual(violations, [], f"Privacy violation {violations} in {path.relative_to(REPO_ROOT)}")

    def test_scripts_byte_parity_between_en_and_zh(self) -> None:
        for skill_name, expected_scripts in EXPECTED_SKILL_SCRIPTS.items():
            en_dir = REPO_ROOT / "skills" / skill_name / "scripts"
            zh_dir = REPO_ROOT / "skills" / "zh-CN" / skill_name / "scripts"
            en_scripts = {p.name for p in en_dir.glob("*.py")}
            zh_scripts = {p.name for p in zh_dir.glob("*.py")}
            self.assertEqual(en_scripts, expected_scripts, f"Unexpected EN scripts for {skill_name}")
            self.assertEqual(en_scripts, zh_scripts, f"EN/zh-CN scripts differ for {skill_name}")
            for name in sorted(en_scripts):
                self.assertEqual(
                    (en_dir / name).read_bytes(),
                    (zh_dir / name).read_bytes(),
                    f"{skill_name}/scripts/{name} differs between EN and zh-CN",
                )
                if os.name != "nt":
                    self.assertTrue(os.access(str(en_dir / name), os.X_OK), f"skills/{skill_name}/scripts/{name} not executable")
                    self.assertTrue(os.access(str(zh_dir / name), os.X_OK), f"zh-CN {skill_name}/scripts/{name} not executable")

    def test_copy_skill_tree_ignores_bytecode_and_marks_scripts_executable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            (src / "scripts" / "__pycache__").mkdir(parents=True)
            (src / "SKILL.md").write_text("x\n", encoding="utf-8")
            (src / "scripts" / "flow.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            (src / "scripts" / "flow.py").chmod(0o644)
            (src / "scripts" / "__pycache__" / "flow.cpython-38.pyc").write_bytes(b"\0")
            (src / "scripts" / "stale.pyc").write_bytes(b"\0")
            (src / "scripts" / "stale.pyo").write_bytes(b"\0")
            for idx, copier in enumerate((
                lambda d: install.copy_skill_tree(src, d, False),
                lambda d: install.link_or_copy(src, d, True, False),
            )):
                dst = Path(tmp) / f"dst{idx}" / "paseo-engineering"
                copier(dst)
                self.assertTrue((dst / "scripts" / "flow.py").is_file())
                self.assertFalse(list(dst.rglob("__pycache__")))
                self.assertFalse(list(dst.rglob("*.pyc")) + list(dst.rglob("*.pyo")))
                if os.name != "nt":
                    self.assertEqual(stat.S_IMODE((dst / "scripts" / "flow.py").stat().st_mode), 0o755)

    def test_installer_in_isolated_temp_home_and_preserves_existing_config(self) -> None:
        for lang in ("en", "zh-CN"):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp) / "home"
                paseo_dir = home / ".paseo"
                paseo_dir.mkdir(parents=True)
                cfg = paseo_dir / "config.json"
                initial = {
                    "version": 1,
                    "daemon": {
                        "listen": "127.0.0.1:6767",
                        "appendSystemPrompt": "<!-- paseo-engineering:start -->\nbroken unclosed\n<!-- paseo-shared:start -->\nexisting shared rule\n<!-- paseo-shared:end -->",
                        "agentProfiles": [
                            {"id": "user_custom", "name": "Custom", "provider": "codex", "model": "gpt-6.1-sol"},
                            {"id": "paseo_auto_dev_worker", "name": "Shared Worker", "provider": "codex", "model": "gpt-6.1-sol"},
                        ],
                    },
                }
                cfg.write_text(json.dumps(initial), encoding="utf-8")
                cfg.chmod(0o600)

                rc = install.main(["--lang", lang, "--home", str(home), "--no-reload"])
                self.assertEqual(rc, 0)
                rc2 = install.main(["--lang", lang, "--home", str(home), "--no-reload"])
                self.assertEqual(rc2, 0)

                canonical = paseo_dir / "skills" / "paseo-engineering" / "SKILL.md"
                self.assertTrue(canonical.is_file())
                for skill_name, scripts in EXPECTED_SKILL_SCRIPTS.items():
                    skill_md = paseo_dir / "skills" / skill_name / "SKILL.md"
                    self.assertTrue(skill_md.is_file(), f"Missing canonical {skill_name}/SKILL.md")
                    for script_name in scripts:
                        installed_script = skill_md.parent / "scripts" / script_name
                        self.assertTrue(installed_script.is_file(), f"Missing {skill_name}/scripts/{script_name}")
                        if os.name != "nt":
                            self.assertEqual(stat.S_IMODE(installed_script.stat().st_mode), 0o755)
                    self.assertFalse(list(skill_md.parent.rglob("__pycache__")))
                    for rel_root in (".gemini/config/skills", ".codex/skills", ".agents/skills"):
                        self.assertTrue((home / rel_root / skill_name / "SKILL.md").is_file(), f"Missing {rel_root}/{skill_name}")

                updated = json.loads(cfg.read_text(encoding="utf-8"))
                prompt = updated["daemon"]["appendSystemPrompt"]
                self.assertEqual(prompt.count("<!-- paseo-engineering:start -->"), 1)
                self.assertEqual(prompt.count("<!-- paseo-engineering:end -->"), 1)
                self.assertIn("<!-- paseo-shared:start -->\nexisting shared rule\n<!-- paseo-shared:end -->", prompt)
                self.assertIn(str(canonical), prompt)

                profile_ids = [p["id"] for p in updated["daemon"]["agentProfiles"]]
                self.assertEqual(len(profile_ids), len(set(profile_ids)))
                self.assertIn("user_custom", profile_ids)
                self.assertIn("paseo_auto_dev_worker", profile_ids)
                self.assertEqual(len(profile_ids), 10)
                self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)

    def test_installer_overlapping_paseo_home_does_not_self_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            codex_home = home / ".codex"
            rc = install.main(["--lang", "en", "--home", str(home), "--paseo-home", str(codex_home), "--no-reload"])
            self.assertEqual(rc, 0)
            target = codex_home / "skills" / "paseo-engineering"
            self.assertFalse(target.is_symlink())
            self.assertTrue((target / "SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
