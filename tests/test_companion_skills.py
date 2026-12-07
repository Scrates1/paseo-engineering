from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check_privacy = load_module(
    REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "check_privacy.py",
    "check_privacy",
)
release_tool = load_module(
    REPO_ROOT / "skills" / "release-engineering" / "scripts" / "release_tool.py",
    "release_tool",
)
verify_showcase = load_module(
    REPO_ROOT / "skills" / "oss-showcase" / "scripts" / "verify_showcase.py",
    "verify_showcase",
)


def init_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)


class PrivacyScannerTest(unittest.TestCase):
    def test_clean_repo_passes_and_allows_env_example_and_doc_ips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            (repo / ".env.example").write_text("API_HOST=203.0.113.10\n", encoding="utf-8")
            (repo / "README.md").write_text("Docs use 198.51.100.8 and linux.example.com.\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)

            res = check_privacy.scan_repository(repo)
            self.assertTrue(res["ok"], f"Unexpected findings: {res['findings']}")
            self.assertEqual(res["scannedFiles"], 2)

    def test_detects_sensitive_files_tokens_private_ips_and_home_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            (repo / ".env").write_text("KEY=1\n", encoding="utf-8")
            (repo / "leaks.txt").write_text(
                "\n".join([
                    "-----BEG" + "IN OPENSSH PRIVATE KEY-----",
                    "token = " + "ghp_" + ("X" * 24),
                    "host = " + "192." + "168.10.5",
                    "path = " + "/" + "home/alice/project",
                ]) + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)

            res = check_privacy.scan_repository(repo)
            self.assertFalse(res["ok"])
            rules = {item["rule"] for item in res["findings"]}
            self.assertIn("sensitive_path", rules)
            self.assertIn("private_key_header", rules)
            self.assertIn("github_token", rules)
            self.assertIn("private_ipv4", rules)
            self.assertIn("absolute_home_path", rules)

            # Verify --allow-private-ips and --allow-home-paths flags
            res_relaxed = check_privacy.scan_repository(
                repo,
                allow_private_ips=True,
                allow_home_paths=True,
                exclude_paths={".env"},
            )
            relaxed_rules = {item["rule"] for item in res_relaxed["findings"]}
            self.assertNotIn("sensitive_path", relaxed_rules)
            self.assertNotIn("private_ipv4", relaxed_rules)
            self.assertNotIn("absolute_home_path", relaxed_rules)
            self.assertIn("github_token", relaxed_rules)

    def test_cli_runs_cleanly_on_this_repository(self) -> None:
        script = REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "check_privacy.py"
        res = subprocess.run(
            [sys.executable, str(script), "--repo", str(REPO_ROOT), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])


class ReleaseToolTest(unittest.TestCase):
    def test_parse_release_tag(self) -> None:
        stable = release_tool.parse_release_tag("v1.5.0", project_name="Demo App")
        self.assertEqual(stable["baseVersion"], "1.5.0")
        self.assertEqual(stable["releaseVersion"], "1.5.0")
        self.assertFalse(stable["isPrerelease"])
        self.assertEqual(stable["title"], "Demo App 1.5.0")

        rc = release_tool.parse_release_tag("v1.6.0-rc.2", project_name="Demo App")
        self.assertEqual(rc["baseVersion"], "1.6.0")
        self.assertEqual(rc["releaseVersion"], "1.6.0-rc.2")
        self.assertTrue(rc["isPrerelease"])
        self.assertEqual(rc["title"], "Demo App 1.6.0-rc.2 (Pre-release)")

        for bad in ("", "1.5.0", "v1.5", "v1.5.0-rc.0", "v1.5.0-beta.1"):
            with self.assertRaises(ValueError):
                release_tool.parse_release_tag(bad)

    def test_prepare_and_verify_config_driven_release_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            (repo / "VERSION").write_text("1.0.0\n", encoding="utf-8")
            (repo / "package.json").write_text(
                json.dumps({"name": "demo", "version": "1.0.0"}, indent=2) + "\n",
                encoding="utf-8",
            )
            (repo / "package-lock.json").write_text(
                json.dumps({"name": "demo", "version": "1.0.0", "packages": {"": {"name": "demo", "version": "1.0.0"}}}, indent=2) + "\n",
                encoding="utf-8",
            )
            (repo / "README.md").write_text(
                "Download https://github.com/example/demo/releases/download/v1.0.0/demo-1.0.0.zip\n",
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## Unreleased\n\n## 1.0.0 - 2026-01-01\n\n- Initial release.\n",
                encoding="utf-8",
            )
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Demo",
                    "repoSlug": "example/demo",
                    "archivePrefix": "demo",
                    "changelog": "CHANGELOG.md",
                    "versionFiles": [
                        {"path": "VERSION", "type": "raw"},
                        {"path": "package.json", "type": "json", "keys": ["version"]},
                        {"path": "package-lock.json", "type": "json", "keys": ["version", "packages..version"]},
                        {
                            "path": "README.md",
                            "type": "regex",
                            "pattern": r"(releases/download/v)\d+\.\d+\.\d+(/demo-)\d+\.\d+\.\d+(\.zip)",
                            "replacement": r"\g<1>{version}\g<2>{version}\g<3>",
                            "count": 1,
                        },
                    ],
                }, indent=2) + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "chore: init"], cwd=repo, check=True, capture_output=True)

            # Refuses prepare directly on main
            rc_main = release_tool.main(["prepare", "1.1.0", "--repo", str(repo)])
            self.assertEqual(rc_main, 1)

            # Switch to release branch and prepare 1.1.0
            subprocess.run(["git", "checkout", "-b", "release/v1.1.0"], cwd=repo, check=True, capture_output=True)
            rc_prep = release_tool.main(["prepare", "1.1.0", "--repo", str(repo), "--date", "2026-12-03"])
            self.assertEqual(rc_prep, 0)

            # Placeholder CHANGELOG must fail verification
            placeholder_check = release_tool.verify_release_metadata(repo, tag="v1.1.0")
            self.assertFalse(placeholder_check["ok"])
            self.assertTrue(any("placeholder" in err.lower() for err in placeholder_check["errors"]))

            # Fill in CHANGELOG and verify both stable and RC tags + notes + github_env
            cl_text = (repo / "CHANGELOG.md").read_text(encoding="utf-8").replace(
                release_tool.CHANGELOG_PLACEHOLDER,
                "Add automated startup setting and hardened release pipeline.",
            )
            (repo / "CHANGELOG.md").write_text(cl_text, encoding="utf-8")

            notes_file = repo / "notes.md"
            env_file = repo / "github.env"
            rc_ver = release_tool.main([
                "verify",
                "--repo", str(repo),
                "--tag", "v1.1.0-rc.1",
                "--write-notes", str(notes_file),
                "--github-env", str(env_file),
            ])
            self.assertEqual(rc_ver, 0)
            notes_text = notes_file.read_text(encoding="utf-8")
            self.assertIn("pre-release candidate", notes_text)
            self.assertIn("demo-1.1.0-rc.1.zip.sha256", notes_text)
            self.assertIn("Add automated startup setting", notes_text)

            env_text = env_file.read_text(encoding="utf-8")
            self.assertIn("BASE_VERSION=1.1.0", env_text)
            self.assertIn("RELEASE_VERSION=1.1.0-rc.1", env_text)
            self.assertIn("IS_PRERELEASE=true", env_text)

            # Stable tag check passes and mismatched tag fails
            self.assertEqual(release_tool.main(["verify", "--repo", str(repo), "--tag", "v1.1.0"]), 0)
            self.assertEqual(release_tool.main(["verify", "--repo", str(repo), "--tag", "v2.0.0"]), 1)


class ShowcaseVerifierTest(unittest.TestCase):
    def test_clean_flagship_showcase_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "docs" / "assets").mkdir(parents=True)
            (repo / "docs" / "assets" / "hero.png").write_bytes(b"\x89PNG\r\n" + (b"\0" * (260 * 1024)))
            (repo / ".gitattributes").write_text("docs/assets export-ignore\n", encoding="utf-8")
            (repo / "README.md").write_text(
                "# Demo\n\n**English** · [简体中文](README_zh.md)\n\n"
                "```mermaid\nflowchart LR\n  A[\"Main Host (1 PC)\"] --> B[\"Peer PC\"]\n```\n\n"
                "<details><summary>Schema</summary>\n\n```json\n{}\n```\n</details>\n",
                encoding="utf-8",
            )
            (repo / "README_zh.md").write_text(
                "# 演示\n\n[English](README.md) · **简体中文**\n",
                encoding="utf-8",
            )
            (repo / "docs" / "index.html").write_text(
                "<!DOCTYPE html><html><head><style>"
                "body { font-synthesis: none; } "
                'html[lang="zh-CN"] .hero h1 { font-weight: 700; letter-spacing: 0.015em; }'
                "</style></head><body>"
                '<img src="assets/hero.png" />'
                '<h1 data-i18n="hero_title">Hello</h1>'
                "<script>"
                'const I18N = { en: { hero_title: "Hello" }, zh: { hero_title: "你好" } }; '
                'function safeGet(k) { try { return window.localStorage.getItem(k); } catch { return null; } }'
                "</script></body></html>\n",
                encoding="utf-8",
            )
            res = verify_showcase.verify_repository_showcase(repo, require_docs_site=True)
            self.assertTrue(res["ok"], f"Unexpected errors: {res['errors']}")

    def test_catches_sandbox_storage_i18n_typography_mermaid_and_packaging_regressions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "docs" / "assets").mkdir(parents=True)
            (repo / "docs" / "assets" / "demo.webm").write_bytes(b"\0" * (300 * 1024))
            (repo / ".gitattributes").write_text("* text=auto\n", encoding="utf-8")
            (repo / "README.md").write_text(
                "# Demo\n\nSee [missing](nope.md) and path " + "/" + "home/alice/secret/\n\n"
                "```mermaid\nflowchart TD\n  A[Unquoted (Label)] --> B[Done]\n```\n\n<details>\n",
                encoding="utf-8",
            )
            (repo / "README_zh.md").write_text("# 演示（未互链）\n", encoding="utf-8")
            (repo / "docs" / "index.html").write_text(
                "<!DOCTYPE html><html><head><style>"
                'html[lang="zh-CN"] .hero h1 { letter-spacing: -0.03em; }'
                "</style></head><body>"
                '<img src="assets/missing.png" />'
                '<h1 data-i18n="hero_title">Hi</h1><p data-i18n="ghost_key">x</p>'
                "<script>"
                'let lang = localStorage.getItem("lang"); '
                'const I18N = { en: { hero_title: "Hi", only_en: "1" }, zh: { hero_title: "你好" } };'
                "</script></body></html>\n",
                encoding="utf-8",
            )
            res = verify_showcase.verify_repository_showcase(repo, require_docs_site=True)
            self.assertFalse(res["ok"])
            rules = {item["rule"] for item in res["errors"]}
            self.assertIn("privacy_home_path", rules)
            self.assertIn("broken_relative_link", rules)
            self.assertIn("unquoted_mermaid_label", rules)
            self.assertIn("unbalanced_details_tag", rules)
            self.assertIn("missing_lang_switch_link", rules)
            self.assertIn("broken_asset_path", rules)
            self.assertIn("unguarded_local_storage", rules)
            self.assertIn("i18n_key_mismatch", rules)
            self.assertIn("missing_data_i18n_key", rules)
            self.assertIn("missing_font_synthesis_none", rules)
            self.assertIn("negative_zh_heading_letter_spacing", rules)
            self.assertIn("missing_assets_export_ignore", rules)

    def test_cli_runs_cleanly_on_this_repository(self) -> None:
        script = REPO_ROOT / "skills" / "oss-showcase" / "scripts" / "verify_showcase.py"
        res = subprocess.run(
            [sys.executable, str(script), "--repo", str(REPO_ROOT), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()
