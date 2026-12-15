from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
check_code_health = load_module(
    REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "check_code_health.py",
    "check_code_health",
)
sync_branch_rules = load_module(
    REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "sync_branch_rules.py",
    "sync_branch_rules",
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

    def test_non_ascii_paths_env_example_content_utf16_bom_and_parent_venv_dir(self) -> None:
        fine_pat = "github" + "_pat_" + ("K" * 24)
        pgp_hdr = "-----BEG" + "IN PGP PRIVATE KEY BLOCK-----"
        win_user_path = "C:\\" + "Users\\alice\\project"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            (repo / "配置").mkdir(parents=True)
            (repo / "配置" / ".env").write_text("SECRET=1\n", encoding="utf-8")
            (repo / ".env.example").write_text(
                f"GITHUB_PAT={fine_pat}\nWIN_DIR={win_user_path}\nRUNNER_DOC=C:\\Users\\RUNNER~1\\Temp\\\n",
                encoding="utf-8",
            )
            (repo / "文档").mkdir(parents=True)
            (repo / "文档" / "utf16_leak.txt").write_bytes(
                f"{pgp_hdr}\n".encode("utf-16-le")
                if False
                else b"\xff\xfe" + f"{pgp_hdr}\n".encode("utf-16-le")
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)

            res = check_privacy.scan_repository(repo)
            self.assertFalse(res["ok"])
            by_path_rule = {(f["path"], f["rule"]) for f in res["findings"]}
            self.assertIn(("配置/.env", "sensitive_path"), by_path_rule)
            self.assertNotIn((".env.example", "sensitive_path"), by_path_rule)
            self.assertIn((".env.example", "github_fine_grained_pat"), by_path_rule)
            self.assertIn((".env.example", "absolute_home_path"), by_path_rule)
            self.assertIn(("文档/utf16_leak.txt", "private_key_header"), by_path_rule)
            # Confirm RUNNER~1 line (line 3) did not trigger absolute_home_path
            home_lines = [
                f["line"]
                for f in res["findings"]
                if f["path"] == ".env.example" and f["rule"] == "absolute_home_path"
            ]
            self.assertEqual(home_lines, [2])

        # Non-git directory nested under a parent named `venv` must still scan its own files
        with tempfile.TemporaryDirectory() as tmp_parent:
            nested_repo = Path(tmp_parent) / "venv" / "subproject"
            nested_repo.mkdir(parents=True)
            (nested_repo / "config.txt").write_text(f"TOKEN={fine_pat}\n", encoding="utf-8")
            nested_res = check_privacy.scan_repository(nested_repo)
            self.assertFalse(nested_res["ok"])
            self.assertEqual(nested_res["scannedFiles"], 1)

    def test_cli_runs_cleanly_on_this_repository(self) -> None:
        script = REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "check_privacy.py"
        res = subprocess.run(
            [sys.executable, str(script), "--repo", str(REPO_ROOT), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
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

        alpha = release_tool.parse_release_tag("v1.6.0-alpha.1", project_name="Demo App")
        self.assertEqual(alpha["baseVersion"], "1.6.0")
        self.assertEqual(alpha["releaseVersion"], "1.6.0-alpha.1")
        self.assertEqual(alpha["pep440Version"], "1.6.0a1")
        self.assertEqual(alpha["prereleaseType"], "alpha")
        self.assertEqual(alpha["npmDistTag"], "alpha")
        self.assertIsNone(alpha["rcNumber"])
        self.assertTrue(alpha["isPrerelease"])

        beta = release_tool.parse_release_tag("v1.6.0-beta.2", project_name="Demo App")
        self.assertEqual(beta["releaseVersion"], "1.6.0-beta.2")
        self.assertEqual(beta["pep440Version"], "1.6.0b2")
        self.assertEqual(beta["prereleaseType"], "beta")
        self.assertEqual(beta["npmDistTag"], "beta")
        self.assertIsNone(beta["rcNumber"])
        self.assertTrue(beta["isPrerelease"])

        rc = release_tool.parse_release_tag("v1.6.0-rc.2", project_name="Demo App")
        self.assertEqual(rc["baseVersion"], "1.6.0")
        self.assertEqual(rc["releaseVersion"], "1.6.0-rc.2")
        self.assertEqual(rc["pep440Version"], "1.6.0rc2")
        self.assertEqual(rc["rcNumber"], 2)
        self.assertEqual(rc["npmDistTag"], "next")
        self.assertTrue(rc["isPrerelease"])
        self.assertEqual(rc["title"], "Demo App 1.6.0-rc.2 (Pre-release)")

        for bad in (
            "",
            "1.5.0",
            "v1.5",
            "v1.5.0-rc.0",
            "v1.5.0-alpha.0",
            "v1.5.0-beta.0",
            "v1.5.0-gamma.1",
            "v1.5.0+build1",
        ):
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

    def test_toml_handler_preserves_comments_quotes_crlf_and_skips_dependencies_and_multiline_strings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            pyproject_raw = (
                '[build-system]\r\nrequires = ["hatchling"]\r\n\r\n'
                '[project]\r\nname = "acme-tool"\r\n'
                'description = """\r\n[dependencies]\r\nversion = "9.9.9"\r\n"""\r\n'
                "version = '1.0.0' # keep comment\r\n"
                'dependencies = ["requests==2.31.0"]\r\n\r\n'
                '[tool.other]\r\nversion = "0.0.1"\r\n'
            )
            cargo_raw = (
                '[workspace]\nmembers = ["crates/a"]\n\n'
                '[workspace.package]\nversion = "1.0.0"\nedition = "2021"\n\n'
                '[workspace.dependencies]\nserde = { version = "1.0.197", features = ["derive"] }\n'
            )
            (repo / "pyproject.toml").write_bytes(pyproject_raw.encode("utf-8"))
            (repo / "Cargo.toml").write_text(cargo_raw, encoding="utf-8")
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n", encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Acme",
                    "versionFiles": [
                        {"path": "pyproject.toml", "type": "toml", "section": "project", "key": "version", "pep440": True},
                        {"path": "Cargo.toml", "type": "toml", "section": "workspace.package", "key": "version"},
                    ],
                }),
                encoding="utf-8",
            )

            release_tool.prepare_release_files(repo, "1.2.0", date_str="2026-12-07")
            py_after = (repo / "pyproject.toml").read_bytes().decode("utf-8")
            self.assertIn("\r\n", py_after)
            self.assertIn("version = '1.2.0' # keep comment\r\n", py_after)
            self.assertIn('version = "9.9.9"', py_after)
            self.assertIn('[tool.other]\r\nversion = "0.0.1"', py_after)

            cargo_after = (repo / "Cargo.toml").read_text(encoding="utf-8")
            self.assertIn('[workspace.package]\nversion = "1.2.0"', cargo_after)
            self.assertIn('serde = { version = "1.0.197"', cargo_after)

    def test_toml_autodetect_skips_dynamic_version_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "pyproject.toml").write_text(
                '[project]\nname = "dyn-pkg"\ndynamic = ["version"]\n',
                encoding="utf-8",
            )
            (repo / "src" / "dyn_pkg").mkdir(parents=True)
            (repo / "src" / "dyn_pkg" / "_version.py").write_text('__version__ = "0.4.0"\n', encoding="utf-8")

            report = release_tool.inspect_repository(repo)
            paths = [s["path"] for s in report["versionFiles"]]
            self.assertNotIn("pyproject.toml", paths)
            self.assertIn("src/dyn_pkg/_version.py", paths)
            self.assertEqual(report["detectedPrimaryVersion"], "0.4.0")

    def test_yaml_and_xml_handlers_preserve_structure_bom_and_skip_nested_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            chart_yaml = (
                "apiVersion: v2\n"
                "name: acme-service\n"
                "description: |\n"
                "  version: 9.9.9\n"
                "dependencies:\n"
                "  - name: postgresql\n"
                "    version: 12.1.0\n"
                "version: 0.3.0 # chart ver\n"
                'appVersion: "0.3.0"\n'
            )
            pom_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
                "  <!-- top comment -->\n"
                "  <parent>\n"
                "    <groupId>com.example</groupId>\n"
                "    <artifactId>parent-pom</artifactId>\n"
                "    <version>3.1.0</version>\n"
                "  </parent>\n"
                "  <artifactId>acme-lib</artifactId>\n"
                "  <version>0.3.0</version>\n"
                "  <dependencies>\n"
                "    <dependency><version>4.13.2</version></dependency>\n"
                "  </dependencies>\n"
                "</project>\n"
            )
            csproj_xml = (
                "\ufeff<Project Sdk=\"Microsoft.NET.Sdk\">\n"
                "  <PropertyGroup>\n"
                "    <TargetFramework>net8.0</TargetFramework>\n"
                "    <Version>0.3.0</Version>\n"
                "  </PropertyGroup>\n"
                "  <ItemGroup>\n"
                "    <PackageReference Include=\"Newtonsoft.Json\">\n"
                "      <Version>13.0.3</Version>\n"
                "    </PackageReference>\n"
                "  </ItemGroup>\n"
                "</Project>\n"
            )
            (repo / "Chart.yaml").write_text(chart_yaml, encoding="utf-8")
            (repo / "pom.xml").write_text(pom_xml, encoding="utf-8")
            (repo / "Acme.csproj").write_text(csproj_xml, encoding="utf-8")
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 0.4.0 - 2026-12-07\n\n- Upgrade release.\n", encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Acme Polyglot",
                    "versionFiles": [
                        {"path": "Chart.yaml", "type": "yaml", "key": "version"},
                        {"path": "Chart.yaml", "type": "yaml", "key": "appVersion"},
                        {"path": "pom.xml", "type": "xml", "tag": "version"},
                        {"path": "Acme.csproj", "type": "xml", "tag": "Version"},
                    ],
                }),
                encoding="utf-8",
            )

            release_tool.prepare_release_files(repo, "0.4.0", date_str="2026-12-07")
            ver_res = release_tool.verify_release_metadata(repo, tag="v0.4.0")
            self.assertTrue(ver_res["ok"], f"Errors: {ver_res['errors']}")

            chart_after = (repo / "Chart.yaml").read_text(encoding="utf-8")
            self.assertIn("  version: 9.9.9\n", chart_after)
            self.assertIn("    version: 12.1.0\n", chart_after)
            self.assertIn("version: 0.4.0 # chart ver\n", chart_after)
            self.assertIn('appVersion: "0.4.0"\n', chart_after)

            pom_after = (repo / "pom.xml").read_text(encoding="utf-8")
            self.assertIn("<!-- top comment -->", pom_after)
            self.assertIn("<version>3.1.0</version>", pom_after)
            self.assertIn("<version>4.13.2</version>", pom_after)
            self.assertIn("  <version>0.4.0</version>", pom_after)

            csproj_after = (repo / "Acme.csproj").read_text(encoding="utf-8")
            self.assertTrue(csproj_after.startswith("\ufeff"))
            self.assertIn("<Version>0.4.0</Version>", csproj_after)
            self.assertIn("<Version>13.0.3</Version>", csproj_after)

    def test_prerelease_mode_manifest_pep440_semver_and_rc_to_stable_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "package.json").write_text('{"name": "hybrid", "version": "1.1.0"}\n', encoding="utf-8")
            (repo / "pyproject.toml").write_text('[project]\nname = "hybrid"\nversion = "1.1.0"\n', encoding="utf-8")
            (repo / "version.ts").write_text('export const PLUGIN_VERSION = "1.1.0";\n', encoding="utf-8")
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n", encoding="utf-8")

            # Default tag-only mode rejects prepare 1.2.0-rc.1
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Hybrid",
                    "prereleaseMode": "tag-only",
                    "versionFiles": [{"path": "package.json", "type": "json", "keys": ["version"]}],
                }),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                release_tool.prepare_release_files(repo, "1.2.0-rc.1")

            # Switch to manifest mode: stamps SemVer 1.2.0-rc.1 in npm/TS and PEP 440 1.2.0rc1 in pyproject.toml
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Hybrid",
                    "prereleaseMode": "manifest",
                    "versionFiles": [
                        {"path": "package.json", "type": "json", "keys": ["version"]},
                        {"path": "pyproject.toml", "type": "toml", "section": "project", "key": "version", "pep440": True},
                        {
                            "path": "version.ts",
                            "type": "regex",
                            "pattern": r'export const PLUGIN_VERSION = "\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?";',
                            "replacement": 'export const PLUGIN_VERSION = "{version}";',
                            "count": 1,
                        },
                    ],
                }),
                encoding="utf-8",
            )
            release_tool.prepare_release_files(repo, "1.2.0-rc.1", date_str="2026-12-07")
            self.assertEqual(json.loads((repo / "package.json").read_text(encoding="utf-8"))["version"], "1.2.0-rc.1")
            self.assertIn('version = "1.2.0rc1"', (repo / "pyproject.toml").read_text(encoding="utf-8"))
            self.assertIn('"1.2.0-rc.1"', (repo / "version.ts").read_text(encoding="utf-8"))

            cl_filled = (repo / "CHANGELOG.md").read_text(encoding="utf-8").replace(
                release_tool.CHANGELOG_PLACEHOLDER,
                "Ship universal multi-stack release engine.",
            )
            (repo / "CHANGELOG.md").write_text(cl_filled, encoding="utf-8")

            env_file = repo / "gh.env"
            self.assertEqual(
                release_tool.main(["verify", "--repo", str(repo), "--tag", "v1.2.0-rc.1", "--github-env", str(env_file)]),
                0,
            )
            env_out = env_file.read_text(encoding="utf-8")
            self.assertIn("PEP440_VERSION=1.2.0rc1", env_out)
            self.assertIn("NPM_DIST_TAG=next", env_out)

            # Tagging stable v1.2.0 while manifests still hold 1.2.0-rc.1 MUST fail in manifest mode!
            mismatch = release_tool.verify_release_metadata(repo, tag="v1.2.0")
            self.assertFalse(mismatch["ok"])

            # Promote to stable 1.2.0 -> reuses ## 1.2.0 changelog section cleanly
            release_tool.prepare_release_files(repo, "1.2.0", date_str="2026-12-07")
            stable_check = release_tool.verify_release_metadata(repo, tag="v1.2.0")
            self.assertTrue(stable_check["ok"], f"Errors: {stable_check['errors']}")
            self.assertIn('version = "1.2.0"', (repo / "pyproject.toml").read_text(encoding="utf-8"))

    def test_monorepo_tag_prefix_inspect_roles_and_static_version_manifest_rc_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Pure library -> updateNotifier.recommended == False
            lib_repo = Path(tmp) / "pure-lib"
            lib_repo.mkdir()
            (lib_repo / "package.json").write_text('{"name": "@acme/sdk", "version": "2.0.0"}\n', encoding="utf-8")
            lib_report = release_tool.inspect_repository(lib_repo)
            self.assertEqual(lib_report["projectRole"], "library")
            self.assertFalse(lib_report["updateNotifier"]["recommended"])

            # 2. CLI + Tauri v1 desktop + monorepo tagPrefix + static version.json double-lock
            app_repo = Path(tmp) / "cli-repo"
            (app_repo / "cmd" / "acme").mkdir(parents=True)
            (app_repo / "cmd" / "acme" / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")
            (app_repo / "go.mod").write_text("module example.com/acme\n\ngo 1.22\n", encoding="utf-8")
            (app_repo / "internal" / "version").mkdir(parents=True)
            (app_repo / "internal" / "version" / "version.go").write_text(
                'package version\n\nconst Version = "2.1.0"\n',
                encoding="utf-8",
            )
            (app_repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 2.1.0 - 2026-12-07\n\n- Add zero-rate-limit tag check.\n",
                encoding="utf-8",
            )

            cli_report = release_tool.inspect_repository(app_repo)
            self.assertEqual(cli_report["projectRole"], "cli")
            self.assertTrue(cli_report["updateNotifier"]["recommended"])
            self.assertEqual(release_tool.main(["inspect", "--repo", str(app_repo), "--write-config"]), 0)
            # Refuses overwriting release.config.json without --force
            self.assertEqual(release_tool.main(["inspect", "--repo", str(app_repo), "--write-config"]), 1)

            cfg = json.loads((app_repo / "release.config.json").read_text(encoding="utf-8"))
            cfg["repoSlug"] = "example/acme"
            cfg["tagPrefix"] = "cli/"
            (app_repo / "release.config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

            manifest_out = app_repo / "version.json"
            # Pre-release tag MUST fail closed when emitting static version.json by default!
            self.assertEqual(
                release_tool.main([
                    "emit-manifest",
                    "--repo", str(app_repo),
                    "--tag", "cli/v2.1.0-rc.1",
                    "--output", str(manifest_out),
                ]),
                1,
            )
            self.assertFalse(manifest_out.exists())

            # Preview opt-in leaves latestStable = None
            self.assertEqual(
                release_tool.main([
                    "emit-manifest",
                    "--repo", str(app_repo),
                    "--tag", "cli/v2.1.0-rc.1",
                    "--allow-prerelease",
                    "--output", str(manifest_out),
                ]),
                0,
            )
            rc_manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
            self.assertEqual(rc_manifest["channel"], "prerelease")
            self.assertIsNone(rc_manifest["latestStable"])

            # Stable tag writes latestStable = "2.1.0"
            self.assertEqual(
                release_tool.main([
                    "verify",
                    "--repo", str(app_repo),
                    "--tag", "cli/v2.1.0",
                    "--write-version-manifest", str(manifest_out),
                    "--published-at", "2026-12-07T10:00:00Z",
                ]),
                0,
            )
            stable_manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
            self.assertEqual(stable_manifest["channel"], "stable")
            self.assertEqual(stable_manifest["latestStable"], "2.1.0")
            self.assertEqual(stable_manifest["releaseUrl"], "https://github.com/example/acme/releases/tag/cli/v2.1.0")

    def test_e2e_archetype_1_pure_go_v2_tag_only_and_keep_a_changelog_brackets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # Unborn Git HEAD on release branch must not crash cmd_prepare
            init_git_repo(repo)
            subprocess.run(["git", "checkout", "-b", "release/v2.0.0"], cwd=repo, check=True, capture_output=True)

            (repo / "go.mod").write_text("module example.com/router\n\ngo 1.22\n", encoding="utf-8")
            (repo / "router.go").write_text("package router\n", encoding="utf-8")
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n"
                "## [Unreleased]\n\n"
                "- Shipped zero-allocation stream router.\n\n"
                "## [1.9.0] - 2026-06-01\n\n"
                "- Previous stable release.\n\n"
                "[Unreleased]: https://github.com/example/router/compare/v1.9.0...HEAD\n"
                "[1.9.0]: https://github.com/example/router/releases/tag/v1.9.0\n",
                encoding="utf-8",
            )

            report = release_tool.inspect_repository(repo)
            self.assertEqual(report["suggestedConfig"].get("versionSource"), "git-tag")
            self.assertEqual(report["versionFiles"], [])
            self.assertEqual(release_tool.main(["inspect", "--repo", str(repo), "--write-config"]), 0)

            # Prepare 2.0.0 promotes [Unreleased] bullets and updates Keep-a-Changelog compare links
            self.assertEqual(
                release_tool.main(["prepare", "2.0.0", "--repo", str(repo), "--date", "2026-12-07", "--allow-dirty"]),
                0,
            )
            cl_after = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertIn("## [Unreleased]\n\n## [2.0.0] - 2026-12-07\n\n- Shipped zero-allocation stream router.", cl_after)
            self.assertIn("[Unreleased]: https://github.com/example/router/compare/v2.0.0...HEAD", cl_after)
            self.assertIn("[2.0.0]: https://github.com/example/router/compare/v1.9.0...v2.0.0", cl_after)

            # Missing /v2 suffix in go.mod MUST fail verification for v2.0.0
            bad_go = release_tool.verify_release_metadata(repo, tag="v2.0.0")
            self.assertFalse(bad_go["ok"])
            self.assertTrue(any("/v2" in err for err in bad_go["errors"]), f"Expected /v2 error, got {bad_go['errors']}")

            # Fix go.mod to /v2 -> verify succeeds and release notes strip footer link definitions
            (repo / "go.mod").write_text("module example.com/router/v2\n\ngo 1.22\n", encoding="utf-8")
            notes_path = repo / "out" / "notes.md"
            self.assertEqual(
                release_tool.main(["verify", "--repo", str(repo), "--tag", "v2.0.0", "--write-notes", str(notes_path)]),
                0,
            )
            notes_txt = notes_path.read_text(encoding="utf-8")
            self.assertIn("Shipped zero-allocation stream router.", notes_txt)
            self.assertNotIn("[Unreleased]:", notes_txt)
            self.assertNotIn("[1.9.0]:", notes_txt)

    def test_e2e_archetype_2_rust_cargo_workspace_and_cargo_lock_drift_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "crates" / "core").mkdir(parents=True)
            (repo / "crates" / "cli").mkdir(parents=True)
            (repo / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["crates/core", "crates/cli"]\n\n'
                '[workspace.package]\nversion = "0.8.0"\nedition = "2021"\n',
                encoding="utf-8",
            )
            (repo / "crates" / "core" / "Cargo.toml").write_text(
                '[package]\nname = "acme-core"\nversion.workspace = true\n',
                encoding="utf-8",
            )
            (repo / "crates" / "cli" / "Cargo.toml").write_text(
                '[package]\nname = "acme-cli"\nversion = "0.8.0"\n',
                encoding="utf-8",
            )
            (repo / "Cargo.lock").write_text(
                "# Automatically generated\nversion = 3\n\n"
                '[[package]]\nname = "acme-cli"\nversion = "0.8.0"\ndependencies = [\n "acme-core",\n]\n\n'
                '[[package]]\nname = "acme-core"\nversion = "0.8.0"\ndependencies = [\n "serde",\n]\n\n'
                '[[package]]\nname = "serde"\nversion = "1.0.197"\n'
                'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [Unreleased]\n\n- Workspace lockstep release.\n",
                encoding="utf-8",
            )

            self.assertEqual(release_tool.main(["inspect", "--repo", str(repo), "--write-config"]), 0)
            prep = release_tool.prepare_release_files(repo, "0.9.0", date_str="2026-12-07")
            self.assertIn("Cargo.lock", prep["updatedFiles"])

            lock_after = (repo / "Cargo.lock").read_text(encoding="utf-8")
            self.assertIn('name = "acme-core"\nversion = "0.9.0"', lock_after)
            self.assertIn('name = "acme-cli"\nversion = "0.9.0"', lock_after)
            self.assertIn('name = "serde"\nversion = "1.0.197"', lock_after)

            ok_res = release_tool.verify_release_metadata(repo, tag="v0.9.0")
            self.assertTrue(ok_res["ok"], f"Errors: {ok_res['errors']}")

            # Simulate Cargo.lock drift -> verify must fail closed
            (repo / "Cargo.lock").write_text(
                lock_after.replace('name = "acme-core"\nversion = "0.9.0"', 'name = "acme-core"\nversion = "0.8.0"'),
                encoding="utf-8",
            )
            drift_res = release_tool.verify_release_metadata(repo, tag="v0.9.0")
            self.assertFalse(drift_res["ok"])
            self.assertTrue(any("Cargo.lock" in e and "acme-core" in e for e in drift_res["errors"]))

    def test_e2e_archetype_3_python_pep621_uv_lock_alpha_beta_rc_and_mcp_stdio_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src" / "acme_mcp").mkdir(parents=True)
            (repo / "pyproject.toml").write_text(
                '[project]\nname = "Acme_MCP"\nversion = "1.0.0"\n'
                'dependencies = ["fastmcp>=0.4.0"]\n\n'
                '[project.scripts]\nacme-mcp = "acme_mcp:main"\n',
                encoding="utf-8",
            )
            (repo / "src" / "acme_mcp" / "_version.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
            (repo / "uv.lock").write_text(
                'version = 1\n\n'
                '[[package]]\nname = "acme-mcp"\nversion = "1.0.0"\nsource = { virtual = "." }\n\n'
                '[[package]]\nname = "fastmcp"\nversion = "0.4.1"\nsource = { registry = "https://pypi.org/simple" }\n',
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## Unreleased\n\n- Added streaming tool transport.\n",
                encoding="utf-8",
            )

            insp = release_tool.inspect_repository(repo)
            self.assertTrue(insp["isStdioProtocolServer"])
            self.assertFalse(insp["updateNotifier"]["recommended"])
            self.assertEqual(
                release_tool.main(["inspect", "--repo", str(repo), "--prerelease-mode", "manifest", "--write-config"]),
                0,
            )

            for sem_ver, pep_ver, tag, exp_dist_tag in (
                ("1.1.0-alpha.1", "1.1.0a1", "v1.1.0-alpha.1", "alpha"),
                ("1.1.0-beta.2", "1.1.0b2", "v1.1.0-beta.2", "beta"),
                ("1.1.0-rc.1", "1.1.0rc1", "v1.1.0-rc.1", "next"),
                ("1.1.0", "1.1.0", "v1.1.0", "latest"),
            ):
                release_tool.prepare_release_files(repo, sem_ver, date_str="2026-12-07")
                self.assertIn(f'version = "{pep_ver}"', (repo / "pyproject.toml").read_text(encoding="utf-8"))
                self.assertIn(f'__version__ = "{pep_ver}"', (repo / "src" / "acme_mcp" / "_version.py").read_text(encoding="utf-8"))
                self.assertIn(f'name = "acme-mcp"\nversion = "{pep_ver}"', (repo / "uv.lock").read_text(encoding="utf-8"))

                gh_out = repo / "out" / f"gh-{exp_dist_tag}.out"
                self.assertEqual(
                    release_tool.main(["verify", "--repo", str(repo), "--tag", tag, "--github-output", str(gh_out)]),
                    0,
                )
                out_txt = gh_out.read_text(encoding="utf-8")
                self.assertIn(f"pep440_version={pep_ver}", out_txt)
                self.assertIn(f"npm_dist_tag={exp_dist_tag}", out_txt)

            # Simulate uv.lock drift -> verify fails closed
            (repo / "uv.lock").write_text(
                (repo / "uv.lock").read_text(encoding="utf-8").replace('version = "1.1.0"', 'version = "1.0.0"'),
                encoding="utf-8",
            )
            uv_drift = release_tool.verify_release_metadata(repo, tag="v1.1.0")
            self.assertFalse(uv_drift["ok"])
            self.assertTrue(any("uv.lock" in e for e in uv_drift["errors"]))

    def test_e2e_archetype_4_node_monorepo_glob_json_styles_and_package_lock_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "packages" / "core").mkdir(parents=True)
            (repo / "packages" / "cli").mkdir(parents=True)
            (repo / "packages" / "internal-bench").mkdir(parents=True)

            (repo / "pnpm-workspace.yaml").write_text("packages:\n  - 'packages/*'\n", encoding="utf-8")
            # 4-space indented root package.json
            (repo / "package.json").write_text('{\n    "name": "acme-root",\n    "version": "2.0.0"\n}\n', encoding="utf-8")
            # Tab-indented core package.json
            (repo / "packages" / "core" / "package.json").write_text(
                '{\n\t"name": "@acme/core",\n\t"version": "2.0.0"\n}\n',
                encoding="utf-8",
            )
            # Compact single-line cli package.json without trailing newline
            (repo / "packages" / "cli" / "package.json").write_text(
                '{"name": "@acme/cli", "version": "2.0.0"}',
                encoding="utf-8",
            )
            # Excluded benchmark package
            (repo / "packages" / "internal-bench" / "package.json").write_text(
                '{\n  "name": "@acme/bench",\n  "version": "0.0.1"\n}\n',
                encoding="utf-8",
            )
            (repo / "package-lock.json").write_text(
                json.dumps({
                    "name": "acme-root",
                    "version": "2.0.0",
                    "lockfileVersion": 3,
                    "packages": {
                        "": {"name": "acme-root", "version": "2.0.0"},
                        "packages/core": {"name": "@acme/core", "version": "2.0.0"},
                        "packages/cli": {"name": "@acme/cli", "version": "2.0.0"},
                        "packages/internal-bench": {"name": "@acme/bench", "version": "0.0.1"},
                    },
                }, indent=2) + "\n",
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 2.3.0 - 2026-12-07\n\n- Monorepo release.\n", encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Acme Monorepo",
                    "versionFiles": [
                        {"path": "package.json", "type": "json", "keys": ["version"]},
                        {
                            "glob": "packages/*/package.json",
                            "type": "json",
                            "keys": ["version"],
                            "exclude": ["packages/internal-bench/*"],
                        },
                    ],
                }, indent=2) + "\n",
                encoding="utf-8",
            )

            insp = release_tool.inspect_repository(repo)
            self.assertIn("monorepo", insp["ecosystems"])

            prep = release_tool.prepare_release_files(repo, "2.3.0", date_str="2026-12-07")
            self.assertIn("package-lock.json", prep["updatedFiles"])

            # Verify JSON formatting styles preserved verbatim
            root_raw = (repo / "package.json").read_text(encoding="utf-8")
            self.assertTrue(root_raw.startswith('{\n    "name":'))
            core_raw = (repo / "packages" / "core" / "package.json").read_text(encoding="utf-8")
            self.assertIn('\n\t"version": "2.3.0"\n', core_raw)
            cli_raw = (repo / "packages" / "cli" / "package.json").read_text(encoding="utf-8")
            self.assertEqual(cli_raw, '{"name": "@acme/cli", "version": "2.3.0"}')
            self.assertEqual(
                json.loads((repo / "packages" / "internal-bench" / "package.json").read_text(encoding="utf-8"))["version"],
                "0.0.1",
            )

            ver_ok = release_tool.verify_release_metadata(repo, tag="v2.3.0")
            self.assertTrue(ver_ok["ok"], f"Errors: {ver_ok['errors']}")

            # Drift in workspace member entry inside package-lock.json must fail verify
            lock_obj = json.loads((repo / "package-lock.json").read_text(encoding="utf-8"))
            lock_obj["packages"]["packages/core"]["version"] = "2.0.0"
            (repo / "package-lock.json").write_text(json.dumps(lock_obj, indent=2) + "\n", encoding="utf-8")
            ver_drift = release_tool.verify_release_metadata(repo, tag="v2.3.0")
            self.assertFalse(ver_drift["ok"])
            self.assertTrue(any("packages.packages/core.version" in e for e in ver_drift["errors"]))

    def test_e2e_archetype_5_flutter_pubspec_build_metadata_preserve_and_bump(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "pubspec.yaml").write_text(
                "name: acme_mobile\ndescription: Flutter app\nversion: 1.2.3+45 # store build\n",
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 1.2.3 - 2026-11-01\n\n- Initial mobile build.\n",
                encoding="utf-8",
            )

            insp = release_tool.inspect_repository(repo)
            self.assertEqual(insp["detectedPrimaryVersion"], "1.2.3")
            ver_initial = release_tool.verify_release_metadata(repo, tag="v1.2.3")
            self.assertTrue(ver_initial["ok"], f"Errors: {ver_initial['errors']}")
            self.assertEqual(ver_initial["buildMetadata"], "45")

            # Default prepare preserves +45
            release_tool.prepare_release_files(repo, "1.3.0", date_str="2026-12-07")
            self.assertIn("version: 1.3.0+45 # store build", (repo / "pubspec.yaml").read_text(encoding="utf-8"))

            # --bump-build increments +45 -> +46
            release_tool.prepare_release_files(repo, "1.3.0", date_str="2026-12-07", bump_build=True)
            self.assertIn("version: 1.3.0+46 # store build", (repo / "pubspec.yaml").read_text(encoding="utf-8"))

            # --build-number sets explicit +100
            release_tool.prepare_release_files(repo, "1.3.0", date_str="2026-12-07", build_number="100")
            self.assertIn("version: 1.3.0+100 # store build", (repo / "pubspec.yaml").read_text(encoding="utf-8"))

            cl_filled = (repo / "CHANGELOG.md").read_text(encoding="utf-8").replace(
                release_tool.CHANGELOG_PLACEHOLDER,
                "Added offline sync and tablet layout.",
            )
            (repo / "CHANGELOG.md").write_text(cl_filled, encoding="utf-8")
            gh_out = repo / "flutter.out"
            self.assertEqual(
                release_tool.main(["verify", "--repo", str(repo), "--tag", "v1.3.0", "--github-output", str(gh_out)]),
                0,
            )
            self.assertIn("build_metadata=100", gh_out.read_text(encoding="utf-8"))

    def test_e2e_archetype_6_java_kotlin_gradle_properties_kts_and_maven(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "gradle.properties").write_text(
                "# Project properties\n"
                "! Legacy comment\n"
                "org.gradle.jvmargs=-Xmx2g \\\n"
                "  version=9.9.9\n"
                "version = 1.4.0\n"
                "VERSION_NAME: 1.4.0\n",
                encoding="utf-8",
            )
            (repo / "build.gradle.kts").write_text(
                'plugins {\n    kotlin("jvm") version "1.9.24"\n}\n\n'
                'group = "com.example"\n'
                'version = "1.4.0"\n',
                encoding="utf-8",
            )
            (repo / "pom.xml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                "<project>\n"
                "  <parent><groupId>com.example</groupId><artifactId>root</artifactId><version>3.2.0</version></parent>\n"
                "  <artifactId>service</artifactId>\n"
                "  <version>1.4.0</version>\n"
                "  <build><plugins><plugin><version>3.11.0</version></plugin></plugins></build>\n"
                "</project>\n",
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 1.5.0 - 2026-12-07\n\n- JVM release.\n",
                encoding="utf-8",
            )

            self.assertEqual(release_tool.main(["inspect", "--repo", str(repo), "--write-config"]), 0)
            release_tool.prepare_release_files(repo, "1.5.0", date_str="2026-12-07")
            ver = release_tool.verify_release_metadata(repo, tag="v1.5.0")
            self.assertTrue(ver["ok"], f"Errors: {ver['errors']}")

            gp_after = (repo / "gradle.properties").read_text(encoding="utf-8")
            self.assertIn("  version=9.9.9\n", gp_after)
            self.assertIn("version = 1.5.0\n", gp_after)
            self.assertIn("VERSION_NAME: 1.5.0\n", gp_after)

            kts_after = (repo / "build.gradle.kts").read_text(encoding="utf-8")
            self.assertIn('kotlin("jvm") version "1.9.24"', kts_after)
            self.assertIn('\nversion = "1.5.0"\n', kts_after)

            pom_after = (repo / "pom.xml").read_text(encoding="utf-8")
            self.assertIn("<version>3.2.0</version>", pom_after)
            self.assertIn("<version>3.11.0</version>", pom_after)
            self.assertIn("  <version>1.5.0</version>", pom_after)

    def test_e2e_archetype_7_dotnet_solution_bom_and_crlf_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            props_raw = (
                "\ufeff<Project>\r\n"
                "  <PropertyGroup>\r\n"
                "    <Version>2.4.0</Version>\r\n"
                "  </PropertyGroup>\r\n"
                "</Project>\r\n"
            )
            csproj_raw = (
                "\ufeff<Project Sdk=\"Microsoft.NET.Sdk\">\r\n"
                "  <PropertyGroup>\r\n"
                "    <Version>2.4.0</Version>\r\n"
                "  </PropertyGroup>\r\n"
                "  <ItemGroup>\r\n"
                "    <PackageReference Include=\"Serilog\"><Version>4.0.0</Version></PackageReference>\r\n"
                "  </ItemGroup>\r\n"
                "</Project>\r\n"
            )
            (repo / "Directory.Build.props").write_bytes(props_raw.encode("utf-8"))
            (repo / "Acme.Service.csproj").write_bytes(csproj_raw.encode("utf-8"))
            (repo / "CHANGELOG.md").write_bytes(
                "\ufeff# Changelog\r\n\r\n## 3.0.0 - 2026-12-07\r\n\r\n- .NET 9 upgrade.\r\n".encode("utf-8")
            )

            self.assertEqual(release_tool.main(["inspect", "--repo", str(repo), "--write-config"]), 0)
            release_tool.prepare_release_files(repo, "3.0.0", date_str="2026-12-07")
            ver = release_tool.verify_release_metadata(repo, tag="v3.0.0")
            self.assertTrue(ver["ok"], f"Errors: {ver['errors']}")

            for fname in ("Directory.Build.props", "Acme.Service.csproj"):
                content = (repo / fname).read_bytes().decode("utf-8")
                self.assertTrue(content.startswith("\ufeff"))
                self.assertIn("\r\n", content)
                self.assertIn("<Version>3.0.0</Version>", content)
            self.assertIn("<Version>4.0.0</Version>", (repo / "Acme.Service.csproj").read_bytes().decode("utf-8"))

    def test_e2e_archetype_8_tauri_helm_mode_preservation_and_adversarial_security_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside_secret = base / "outside-secret.txt"
            outside_secret.write_text("DO_NOT_TOUCH\n", encoding="utf-8")

            repo = base / "app-repo"
            (repo / "src-tauri").mkdir(parents=True)
            (repo / "package.json").write_text("\ufeff{\n  \"name\": \"acme-desktop\",\n  \"version\": \"1.1.0\"\n}\n", encoding="utf-8")
            (repo / "src-tauri" / "tauri.conf.json").write_text(
                '{\n  "productName": "Acme",\n  "version": "1.1.0"\n}\n',
                encoding="utf-8",
            )
            (repo / "src-tauri" / "Cargo.toml").write_text(
                '[tool."custom[meta]"]\nversion = "9.9.9"\n\n'
                '[package]\nname = "acme-desktop"\n'
                'metadata = {\n  version = "8.8.8"\n}\n'
                'description = """inline # not comment""" # real comment\n'
                'version = "1.1.0" # pkg comment\n',
                encoding="utf-8",
            )
            (repo / "Chart.yaml").write_text(
                "---\n"
                "apiVersion: v2\n"
                "annotations:\n"
                '  "helm.sh/hook": |\n'
                "    version: 9.9.9\n"
                "name: acme-chart\n"
                "version: 1.1.0 # chart comment\n",
                encoding="utf-8",
            )
            ver_script = repo / "version.sh"
            ver_script.write_text('#!/usr/bin/env bash\nAPP_VERSION="1.1.0"\n', encoding="utf-8")
            ver_script.chmod(0o755)
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 1.2.0 - 2026-12-07\n\n- Hardened desktop release.\n",
                encoding="utf-8",
            )
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Acme Desktop",
                    "versionFiles": [
                        {"path": "package.json", "type": "json", "keys": ["version"]},
                        {"path": "src-tauri/tauri.conf.json", "type": "json", "keys": ["version"]},
                        {"path": "src-tauri/Cargo.toml", "type": "toml", "section": "package", "key": "version"},
                        {"path": "Chart.yaml", "type": "yaml", "key": "version"},
                        {
                            "path": "version.sh",
                            "type": "regex",
                            "pattern": r'APP_VERSION="[^"]+"',
                            "replacement": 'APP_VERSION="{version}"',
                            "count": 1,
                        },
                    ],
                }, indent=2) + "\n",
                encoding="utf-8",
            )

            release_tool.prepare_release_files(repo, "1.2.0", date_str="2026-12-07")
            self.assertTrue((repo / "package.json").read_bytes().decode("utf-8").startswith("\ufeff"))
            if sys.platform != "win32":
                self.assertEqual(ver_script.stat().st_mode & 0o777, 0o755)

            cargo_after = (repo / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
            self.assertIn('version = "9.9.9"', cargo_after)
            self.assertIn('  version = "8.8.8"', cargo_after)
            self.assertIn('version = "1.2.0" # pkg comment', cargo_after)

            chart_after = (repo / "Chart.yaml").read_text(encoding="utf-8")
            self.assertIn("    version: 9.9.9\n", chart_after)
            self.assertIn("version: 1.2.0 # chart comment\n", chart_after)
            self.assertTrue(release_tool.verify_release_metadata(repo, tag="v1.2.0")["ok"])

            # Dirty pre-release/build suffix MUST fail stable v1.2.0 verification!
            for dirty_ver in ("1.2.0-canary.1", "1.2.0+dirty"):
                ver_script.write_text(f'#!/usr/bin/env bash\nAPP_VERSION="{dirty_ver}"\n', encoding="utf-8")
                dirty_res = release_tool.verify_release_metadata(repo, tag="v1.2.0")
                self.assertFalse(dirty_res["ok"], f"Dirty version {dirty_ver} falsely passed stable verify!")
            ver_script.write_text('#!/usr/bin/env bash\nAPP_VERSION="1.2.0"\n', encoding="utf-8")

            # Path traversal & symlink escape MUST fail closed without touching outside file!
            escape_link = repo / "evil_link.txt"
            can_symlink = True
            try:
                escape_link.symlink_to(outside_secret)
            except OSError:
                can_symlink = False
            malicious_specs = [
                {"path": "../outside-secret.txt", "type": "raw"},
                {"path": str(outside_secret), "type": "raw"},
                {"glob": "../*.txt", "type": "raw"},
            ]
            if can_symlink:
                malicious_specs.append({"path": "evil_link.txt", "type": "raw"})
            for malicious_spec in malicious_specs:
                bad_cfg = repo / "bad.config.json"
                bad_cfg.write_text(
                    json.dumps({"projectName": "Evil", "versionFiles": [malicious_spec]}),
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    release_tool.prepare_release_files(repo, "1.2.0", config_path=bad_cfg)
                v_bad = release_tool.verify_release_metadata(repo, tag="v1.2.0", config_path=bad_cfg)
                self.assertFalse(v_bad["ok"])
                self.assertEqual(outside_secret.read_text(encoding="utf-8"), "DO_NOT_TOUCH\n")

    def test_p0_1_strict_dot_git_intra_repo_symlink_and_backslash_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            (repo / "VERSION").write_text("1.0.0\n", encoding="utf-8")
            (repo / "real_dir").mkdir()
            (repo / "real_dir" / "target.txt").write_text("UNTOUCHED\n", encoding="utf-8")
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 1.0.0 - 2026-12-07\n\n- Init.\n", encoding="utf-8")

            intra_file_link = repo / "intra_file_link.txt"
            intra_dir_link = repo / "linked_dir"
            dangling_link = repo / "dangling_link.txt"
            can_symlink = True
            try:
                intra_file_link.symlink_to(repo / "real_dir" / "target.txt")
                intra_dir_link.symlink_to(repo / "real_dir", target_is_directory=True)
                dangling_link.symlink_to(repo / "does_not_exist.txt")
            except OSError:
                can_symlink = False

            git_cfg_before = (repo / ".git" / "config").read_text(encoding="utf-8")

            bad_specs = [
                {"path": ".git/config", "type": "raw"},
                {"path": "sub/.git/hooks/pre-commit", "type": "raw"},
                {"path": "..\\outside.txt", "type": "raw"},
                {"path": "real_dir\\target.txt", "type": "raw"},
                {"glob": ".git/*", "type": "raw"},
                {"glob": "real_dir\\*.txt", "type": "raw"},
            ]
            if can_symlink:
                bad_specs.extend([
                    {"path": "intra_file_link.txt", "type": "raw"},
                    {"path": "linked_dir/target.txt", "type": "raw"},
                    {"path": "dangling_link.txt", "type": "raw"},
                ])
            for bad_spec in bad_specs:
                cfg_path = repo / "bad_containment.json"
                cfg_path.write_text(
                    json.dumps({"projectName": "Guard", "versionFiles": [bad_spec]}),
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_spec}"):
                    release_tool.prepare_release_files(repo, "1.1.0", config_path=cfg_path)
                ver = release_tool.verify_release_metadata(repo, tag="v1.0.0", config_path=cfg_path)
                self.assertFalse(ver["ok"], msg=f"Expected verify failure for {bad_spec}")

            # Also reject symlinked or .git changelog path
            bad_changelogs = [".git/COMMIT_EDITMSG", "sub\\CHANGELOG.md"]
            if can_symlink:
                bad_changelogs.extend(["intra_file_link.txt", "linked_dir/CHANGELOG.md"])
            for bad_cl in bad_changelogs:
                cfg_path = repo / "bad_cl.json"
                cfg_path.write_text(
                    json.dumps({
                        "projectName": "Guard",
                        "changelog": bad_cl,
                        "versionFiles": [{"path": "VERSION", "type": "raw"}],
                    }),
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError, msg=f"Expected ValueError for changelog={bad_cl}"):
                    release_tool.prepare_release_files(repo, "1.1.0", config_path=cfg_path)

            self.assertEqual((repo / "real_dir" / "target.txt").read_text(encoding="utf-8"), "UNTOUCHED\n")
            self.assertEqual((repo / ".git" / "config").read_text(encoding="utf-8"), git_cfg_before)
            self.assertEqual((repo / "VERSION").read_text(encoding="utf-8"), "1.0.0\n")

    def test_p0_2_yaml_nested_indentless_sequences_and_quoted_whitespace_strictness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            indentless_yaml = (
                "package:\n"
                "  dependencies:\n"
                "  - name: dep1\n"
                "    tags:\n"
                "    - a\n"
                "    version: 9.9.9\n"
                "  version: 1.0.0\n"
            )
            indented_yaml = (
                "dependencies:\n"
                "  - name: postgresql\n"
                "    version: 12.1.0\n"
                "version: 1.0.0\n"
            )
            (repo / "indentless.yaml").write_text(indentless_yaml, encoding="utf-8")
            (repo / "Chart.yaml").write_text(indented_yaml, encoding="utf-8")
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.0 - 2026-12-07\n\n- YAML fix.\n", encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "YamlPkg",
                    "versionFiles": [
                        {"path": "indentless.yaml", "type": "yaml", "section": "package", "key": "version"},
                        {"path": "Chart.yaml", "type": "yaml", "key": "version"},
                    ],
                }),
                encoding="utf-8",
            )

            release_tool.prepare_release_files(repo, "1.2.0", date_str="2026-12-07")
            after_indentless = (repo / "indentless.yaml").read_text(encoding="utf-8")
            self.assertIn("    version: 9.9.9\n", after_indentless)
            self.assertIn("  version: 1.2.0\n", after_indentless)
            after_chart = (repo / "Chart.yaml").read_text(encoding="utf-8")
            self.assertIn("    version: 12.1.0\n", after_chart)
            self.assertIn("\nversion: 1.2.0\n", after_chart)
            self.assertTrue(release_tool.verify_release_metadata(repo, tag="v1.2.0")["ok"])

            # Padded whitespace inside quoted YAML, TOML, JSON, and pubspec +build scalars MUST fail verify!
            (repo / "Chart.yaml").write_text('version: " 1.2.0 "\n', encoding="utf-8")
            self.assertFalse(release_tool.verify_release_metadata(repo, tag="v1.2.0")["ok"])
            (repo / "Chart.yaml").write_text("version: ' 1.2.0 '\n", encoding="utf-8")
            self.assertFalse(release_tool.verify_release_metadata(repo, tag="v1.2.0")["ok"])
            (repo / "Chart.yaml").write_text("version: 1.2.0\n", encoding="utf-8")

            (repo / "pyproject.toml").write_text('[project]\nname = "p"\nversion = " 1.2.0 "\n', encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "PadCheck",
                    "versionFiles": [
                        {"path": "Chart.yaml", "type": "yaml", "key": "version"},
                        {"path": "pyproject.toml", "type": "toml", "section": "project", "key": "version"},
                    ],
                }),
                encoding="utf-8",
            )
            self.assertFalse(release_tool.verify_release_metadata(repo, tag="v1.2.0")["ok"])

            # Single-file padded TOML and padded pubspec.yaml +build must also fail
            (repo / "pubspec.yaml").write_text('name: app\nversion: " 1.2.0+45 "\n', encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "PadPubspec",
                    "versionFiles": [
                        {"path": "pubspec.yaml", "type": "yaml", "key": "version", "preserveBuildMetadata": True},
                    ],
                }),
                encoding="utf-8",
            )
            self.assertFalse(release_tool.verify_release_metadata(repo, tag="v1.2.0")["ok"])

    def test_p0_3_atomic_multi_file_staging_rolls_back_all_writes_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            orig_chart = 'apiVersion: v2\nname: demo\nversion: 1.0.0\nappVersion: "1.0.0"\n'
            orig_gp = "version=1.0.0\nVERSION_NAME=1.0.0\n"
            orig_pkg = '{\n  "name": "demo",\n  "version": "1.0.0"\n}\n'
            orig_lock = '{\n  "name": "demo",\n  "version": "1.0.0",\n  "packages": {"": {"version": "1.0.0"}}\n}\n'
            orig_cl = "# Changelog\n\n## Unreleased\n\n- Ready to ship.\n"

            (repo / "Chart.yaml").write_text(orig_chart, encoding="utf-8")
            (repo / "gradle.properties").write_text(orig_gp, encoding="utf-8")
            (repo / "package.json").write_text(orig_pkg, encoding="utf-8")
            (repo / "package-lock.json").write_text(orig_lock, encoding="utf-8")
            (repo / "CHANGELOG.md").write_text(orig_cl, encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "AtomicDemo",
                    "versionFiles": [
                        {"path": "Chart.yaml", "type": "yaml", "key": "version"},
                        {"path": "Chart.yaml", "type": "yaml", "key": "appVersion"},
                        {"path": "gradle.properties", "type": "properties", "key": "version"},
                        {"path": "gradle.properties", "type": "properties", "key": "VERSION_NAME"},
                        {"path": "package.json", "type": "json", "keys": ["version", "nonexistentKey"]},
                    ],
                }),
                encoding="utf-8",
            )

            with self.assertRaises(ValueError):
                release_tool.prepare_release_files(repo, "2.0.0", date_str="2026-12-07")

            # Every single file on disk must remain 100% untouched byte-for-byte
            self.assertEqual((repo / "Chart.yaml").read_text(encoding="utf-8"), orig_chart)
            self.assertEqual((repo / "gradle.properties").read_text(encoding="utf-8"), orig_gp)
            self.assertEqual((repo / "package.json").read_text(encoding="utf-8"), orig_pkg)
            self.assertEqual((repo / "package-lock.json").read_text(encoding="utf-8"), orig_lock)
            self.assertEqual((repo / "CHANGELOG.md").read_text(encoding="utf-8"), orig_cl)

            # Fix the 5th spec -> multi-spec same-file updates + lockfile + changelog compose & flush cleanly
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "AtomicDemo",
                    "versionFiles": [
                        {"path": "Chart.yaml", "type": "yaml", "key": "version"},
                        {"path": "Chart.yaml", "type": "yaml", "key": "appVersion"},
                        {"path": "gradle.properties", "type": "properties", "key": "version"},
                        {"path": "gradle.properties", "type": "properties", "key": "VERSION_NAME"},
                        {"path": "package.json", "type": "json", "keys": ["version"]},
                    ],
                }),
                encoding="utf-8",
            )
            release_tool.prepare_release_files(repo, "2.0.0", date_str="2026-12-07")
            self.assertIn("version: 2.0.0\nappVersion: \"2.0.0\"\n", (repo / "Chart.yaml").read_text(encoding="utf-8"))
            self.assertEqual((repo / "gradle.properties").read_text(encoding="utf-8"), "version=2.0.0\nVERSION_NAME=2.0.0\n")
            self.assertTrue(release_tool.verify_release_metadata(repo, tag="v2.0.0")["ok"])

    def test_p1_1_extracted_ver_re_os_arch_suffixes_and_multi_named_version_groups(self) -> None:
        cases = [
            ("acme-1.2.0-rc.1-linux-amd64.tar.gz", ["1.2.0-rc.1"]),
            ("acme-1.2.0-x64.msi", ["1.2.0"]),
            ("acme-1.2.0-apple-darwin.tar.gz", ["1.2.0"]),
            ("acme-1.2.0-alpha.2-apple-darwin.tar.gz", ["1.2.0-alpha.2"]),
            ("acme-1.2.0-beta.3-x86_64-unknown-linux-musl.tar.gz", ["1.2.0-beta.3"]),
            ("acme-1.2.0-rc.2-x86_64-pc-windows-msvc.zip", ["1.2.0-rc.2"]),
            ("acme-1.2.0-alpine-armhf.apk", ["1.2.0"]),
        ]
        for sample, expected in cases:
            got = [m.group(0) for m in release_tool.EXTRACTED_VER_RE.finditer(sample)]
            self.assertEqual(got, expected, f"Mismatch on {sample}")

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "INSTALL.txt").write_text(
                "url = https://example.com/dl/v1.2.0-rc.1/acme-1.2.0-rc.1-linux-amd64.tar.gz\n"
                "msi = https://example.com/dl/v1.2.0-rc.1/acme-1.2.0-rc.1-x64.msi\n",
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.0 - 2026-12-07\n\n- RC build.\n", encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "AcmeBin",
                    "prereleaseMode": "manifest",
                    "versionFiles": [
                        {
                            "path": "INSTALL.txt",
                            "type": "regex",
                            "pattern": (
                                r"https://example\.com/dl/v(?P<version_1>[^/]+)/"
                                r"acme-(?P<version_2>\d+\.\d+\.\d+(?:-rc\.\d+)?)-(?:linux-amd64\.tar\.gz|x64\.msi)"
                            ),
                            "replacement": "placeholder",
                            "count": 2,
                        },
                    ],
                }),
                encoding="utf-8",
            )
            ver_ok = release_tool.verify_release_metadata(repo, tag="v1.2.0-rc.1")
            self.assertTrue(ver_ok["ok"], f"Unexpected errors: {ver_ok['errors']}")

            # Drift in version_2 must be caught!
            (repo / "INSTALL.txt").write_text(
                "url = https://example.com/dl/v1.2.0-rc.1/acme-1.2.0-rc.1-linux-amd64.tar.gz\n"
                "msi = https://example.com/dl/v1.2.0-rc.1/acme-1.1.0-x64.msi\n",
                encoding="utf-8",
            )
            ver_drift = release_tool.verify_release_metadata(repo, tag="v1.2.0-rc.1")
            self.assertFalse(ver_drift["ok"])
            self.assertTrue(any("1.1.0" in e for e in ver_drift["errors"]))

    def test_p1_2_nested_lockfiles_cargo_inline_workspace_dynamic_uv_and_pypi_virtual_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Part A: Tauri nested src-tauri/Cargo.lock + plugin/package-lock.json + inline workspace inheritance
            repo = Path(tmp) / "nested"
            (repo / "src-tauri").mkdir(parents=True)
            (repo / "plugin").mkdir(parents=True)
            (repo / "crates" / "helper").mkdir(parents=True)

            (repo / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["crates/helper"]\n\n[workspace.package]\nversion = "0.5.0"\n',
                encoding="utf-8",
            )
            (repo / "crates" / "helper" / "Cargo.toml").write_text(
                '[package]\nname = "acme-helper"\nversion = { workspace = true }\n',
                encoding="utf-8",
            )
            (repo / "Cargo.lock").write_text(
                'version = 3\n\n[[package]]\nname = "acme-helper"\nversion = "0.5.0"\n',
                encoding="utf-8",
            )
            (repo / "src-tauri" / "Cargo.toml").write_text(
                '[package]\nname = "acme-tauri"\nversion = "0.5.0"\n',
                encoding="utf-8",
            )
            (repo / "src-tauri" / "Cargo.lock").write_text(
                'version = 3\n\n[[package]]\nname = "acme-tauri"\nversion = "0.5.0"\n',
                encoding="utf-8",
            )
            (repo / "plugin" / "package.json").write_text(
                '{\n  "name": "acme-plugin",\n  "version": "0.5.0"\n}\n',
                encoding="utf-8",
            )
            (repo / "plugin" / "package-lock.json").write_text(
                json.dumps(
                    {"name": "acme-plugin", "version": "0.5.0", "packages": {"": {"version": "0.5.0"}}},
                    indent=2,
                ) + "\n",
                encoding="utf-8",
            )
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 0.6.0 - 2026-12-07\n\n- Nested sync.\n", encoding="utf-8")
            (repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "NestedLocks",
                    "versionFiles": [
                        {"path": "Cargo.toml", "type": "toml", "section": "workspace.package", "key": "version"},
                        {"path": "src-tauri/Cargo.toml", "type": "toml", "section": "package", "key": "version"},
                        {"path": "plugin/package.json", "type": "json", "keys": ["version"]},
                    ],
                }),
                encoding="utf-8",
            )

            prep = release_tool.prepare_release_files(repo, "0.6.0", date_str="2026-12-07")
            self.assertIn("Cargo.lock", prep["updatedFiles"])
            self.assertIn("src-tauri/Cargo.lock", prep["updatedFiles"])
            self.assertIn("plugin/package-lock.json", prep["updatedFiles"])
            self.assertIn('version = "0.6.0"', (repo / "Cargo.lock").read_text(encoding="utf-8"))
            self.assertIn('version = "0.6.0"', (repo / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8"))
            self.assertEqual(
                json.loads((repo / "plugin" / "package-lock.json").read_text(encoding="utf-8"))["packages"][""]["version"],
                "0.6.0",
            )
            self.assertTrue(release_tool.verify_release_metadata(repo, tag="v0.6.0")["ok"])

            # Drift in src-tauri/Cargo.lock or plugin/package-lock.json must fail verify!
            (repo / "src-tauri" / "Cargo.lock").write_text(
                'version = 3\n\n[[package]]\nname = "acme-tauri"\nversion = "0.5.0"\n',
                encoding="utf-8",
            )
            v_tauri_drift = release_tool.verify_release_metadata(repo, tag="v0.6.0")
            self.assertFalse(v_tauri_drift["ok"])
            self.assertTrue(any("src-tauri/Cargo.lock" in e for e in v_tauri_drift["errors"]))

            # Part B: dynamic = ["version"] pyproject.toml + uv.lock with pypi-virtual mirror & [package.metadata]
            py_repo = Path(tmp) / "dyn-uv"
            (py_repo / "src" / "dyn_uv").mkdir(parents=True)
            (py_repo / "pyproject.toml").write_text(
                '[project]\nname = "dyn-uv"\ndynamic = ["version"]\n',
                encoding="utf-8",
            )
            (py_repo / "src" / "dyn_uv" / "_version.py").write_text('__version__ = "0.4.0"\n', encoding="utf-8")
            (py_repo / "uv.lock").write_text(
                "version = 1\n\n"
                '[[package]]\nname = "dyn-uv"\nversion = "0.4.0"\nsource = { editable = "." }\n'
                '[package.metadata]\nrequires-dist = [{ name = "other", specifier = "==0.1.0" }]\n\n'
                # Remote mirror named pypi-virtual with same or other name MUST NOT be treated as local!
                '[[package]]\nname = "dyn-uv"\nversion = "0.1.0"\n'
                'source = { registry = "https://artifactory.corp.example/api/pypi/pypi-virtual/simple" }\n',
                encoding="utf-8",
            )
            (py_repo / "CHANGELOG.md").write_text("# Changelog\n\n## 0.5.0 - 2026-12-07\n\n- UV sync.\n", encoding="utf-8")

            self.assertEqual(release_tool.main(["inspect", "--repo", str(py_repo), "--write-config"]), 0)
            prep_uv = release_tool.prepare_release_files(py_repo, "0.5.0", date_str="2026-12-07")
            self.assertIn("uv.lock", prep_uv["updatedFiles"])
            uv_after = (py_repo / "uv.lock").read_text(encoding="utf-8")
            self.assertIn('name = "dyn-uv"\nversion = "0.5.0"\nsource = { editable = "." }', uv_after)
            # Remote pypi-virtual package version 0.1.0 must remain untouched and pass verify!
            self.assertIn('name = "dyn-uv"\nversion = "0.1.0"\nsource = { registry =', uv_after)
            ver_uv = release_tool.verify_release_metadata(py_repo, tag="v0.5.0")
            self.assertTrue(ver_uv["ok"], f"Unexpected errors: {ver_uv['errors']}")

    def test_p1_3_archive_prefix_exports_non_archive_default_and_prefixed_release_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Non-archive Python library -> archivePrefix defaults to "" and omits .zip.sha256 note
            py_lib = Path(tmp) / "pure-py"
            py_lib.mkdir()
            (py_lib / "pyproject.toml").write_text('[project]\nname = "pure-py"\nversion = "1.0.0"\n', encoding="utf-8")
            (py_lib / "CHANGELOG.md").write_text("# Changelog\n\n## 1.0.0 - 2026-12-07\n\n- Initial.\n", encoding="utf-8")

            insp = release_tool.inspect_repository(py_lib)
            self.assertEqual(insp["suggestedConfig"]["archivePrefix"], "")

            notes_path = py_lib / "notes.md"
            gh_env = py_lib / "gh.env"
            gh_out = py_lib / "gh.out"
            rc = release_tool.main([
                "verify",
                "--repo", str(py_lib),
                "--tag", "sdk/v1.0.0-rc.1",
                "--tag-prefix", "sdk/",
                "--write-notes", str(notes_path),
                "--github-env", str(gh_env),
                "--github-output", str(gh_out),
            ])
            self.assertEqual(rc, 0)
            notes_txt = notes_path.read_text(encoding="utf-8")
            self.assertIn("before `sdk/v1.0.0`", notes_txt)
            self.assertNotIn(".zip.sha256", notes_txt)
            self.assertIn("ARCHIVE_PREFIX=\n", gh_env.read_text(encoding="utf-8"))
            self.assertIn("archive_prefix=\n", gh_out.read_text(encoding="utf-8"))

    def test_p1_4_toml_four_and_five_quote_multiline_closing_delimiters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            toml_raw = (
                '[project]\n'
                'name = "quote-torture"\n'
                'desc4 = """\n'
                'version = "8.8.8"\n'
                'Ends with one quote"""" # comment after 4 quotes\n'
                'desc5 = """\n'
                'version = "9.9.9"\n'
                'Ends with two quotes""""" # comment after 5 quotes\n'
                "lit4 = '''\n"
                "version = '7.7.7'\n"
                "Ends with one single quote'''' # comment after 4 single quotes\n"
                "lit5 = '''\n"
                "version = '6.6.6'\n"
                "Ends with two single quotes''''' # comment after 5 single quotes\n"
                'version = "1.0.0"\n'
            )
            (repo / "pyproject.toml").write_text(toml_raw, encoding="utf-8")
            (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 1.1.0 - 2026-12-07\n\n- Quotes.\n", encoding="utf-8")

            release_tool.prepare_release_files(repo, "1.1.0", date_str="2026-12-07")
            after = (repo / "pyproject.toml").read_text(encoding="utf-8")
            self.assertIn('version = "8.8.8"', after)
            self.assertIn('version = "9.9.9"', after)
            self.assertIn("version = '7.7.7'", after)
            self.assertIn("version = '6.6.6'", after)
            self.assertTrue(after.endswith('version = "1.1.0"\n'))
            self.assertTrue(release_tool.verify_release_metadata(repo, tag="v1.1.0")["ok"])

    def test_p1_5_changelog_fenced_blocks_inline_linked_headings_and_surgical_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "VERSION").write_text("1.1.0\n", encoding="utf-8")
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n"
                "## [Unreleased](https://github.com/example/app/compare/v1.1.0...HEAD)\n\n"
                "- Fix false positive in `TODO` comment parser and `TBD` token lexer.\n"
                "- Fix todo list sync crash on offline reload.\n\n"
                "```markdown\n"
                "## [0.0.1] - 2020-01-01\n"
                "- TODO: fenced example must not split section or fail placeholder check\n"
                "```\n\n"
                "## [1.1.0](https://github.com/example/app/compare/v1.0.0...v1.1.0) (2026-11-01)\n\n"
                "- Previous inline-linked release.\n",
                encoding="utf-8",
            )

            # Existing inline-linked 1.1.0 (YYYY-MM-DD) verifies cleanly
            ver_110 = release_tool.verify_release_metadata(repo, tag="v1.1.0")
            self.assertTrue(ver_110["ok"], f"Errors: {ver_110['errors']}")
            self.assertEqual(ver_110["changelog"]["date"], "2026-11-01")

            # Prepare 1.2.0 promotes [Unreleased](https://...) including its fenced ## block without splitting!
            prep = release_tool.prepare_release_files(repo, "1.2.0", date_str="2026-12-07")
            self.assertFalse(prep["changelogCreated"])
            cl_after = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertIn("## [Unreleased](https://github.com/example/app/compare/v1.2.0...HEAD)", cl_after)
            self.assertIn(
                "## [1.2.0](https://github.com/example/app/compare/v1.1.0...v1.2.0) - 2026-12-07",
                cl_after,
            )

            ver_120 = release_tool.verify_release_metadata(repo, tag="v1.2.0")
            self.assertTrue(ver_120["ok"], f"Errors: {ver_120['errors']}")
            self.assertIn("## [0.0.1] - 2020-01-01", ver_120["changelog"]["body"])

            # Genuine placeholders MUST still fail validate_changelog_body!
            for bad_body in (
                "- TODO: Summarize user-facing changes.",
                "- TODO",
                "- TBD",
                "- TBD: details pending",
                "- [TODO] write migration guide",
                "- <TODO: fill>",
                "- Fill in release notes before tagging.",
            ):
                errs = release_tool.validate_changelog_body(bad_body)
                self.assertTrue(errs, f"Expected placeholder error for: {bad_body}")

    def test_p1_6_monorepo_shape_6b_subdir_git_worktree_go_v2_and_prepare_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mono = Path(tmp)
            init_git_repo(mono)
            subprocess.run(
                ["git", "remote", "add", "origin", "https://github.com/example/mono-kit.git"],
                cwd=mono,
                check=True,
                capture_output=True,
            )
            sdk_dir = mono / "packages" / "sdk"
            sdk_dir.mkdir(parents=True)
            (sdk_dir / "go.mod").write_text("module example.com/mono-kit/packages/sdk\n\ngo 1.22\n", encoding="utf-8")
            (sdk_dir / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n", encoding="utf-8")
            (sdk_dir / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Mono SDK",
                    "repoSlug": "example/mono-kit",
                    "tagPrefix": "sdk/",
                    "versionSource": "git-tag",
                    "versionFiles": [],
                }),
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=mono, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "chore: init monorepo"], cwd=mono, check=True, capture_output=True)

            # inspect on subdir infers git repoSlug from parent worktree
            insp = release_tool.inspect_repository(sdk_dir)
            self.assertEqual(insp["suggestedConfig"]["repoSlug"], "example/mono-kit")

            # cmd_prepare on subdir detects main branch and prints prefixed branch hint
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc_main = release_tool.main(["prepare", "2.0.0", "--repo", str(sdk_dir)])
            self.assertEqual(rc_main, 1)
            self.assertIn("release/sdk/v2.0.0", err_buf.getvalue())

            # Checkout release branch and run prepare -> prints sdk/v2.0.0 in summary and verify hint
            subprocess.run(["git", "checkout", "-b", "release/sdk-v2.0.0"], cwd=mono, check=True, capture_output=True)
            out_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf):
                rc_prep = release_tool.main(["prepare", "2.0.0", "--repo", str(sdk_dir), "--date", "2026-12-07"])
            self.assertEqual(rc_prep, 0)
            prep_stdout = out_buf.getvalue()
            self.assertIn("for sdk/v2.0.0:", prep_stdout)
            self.assertIn("--tag sdk/v2.0.0", prep_stdout)

            # Fill changelog; Go /v2 check must fail on packages/sdk/go.mod until /v2 is added!
            (sdk_dir / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 2.0.0 - 2026-12-07\n\n- Major SDK v2.\n",
                encoding="utf-8",
            )
            bad_go = release_tool.verify_release_metadata(sdk_dir, tag="sdk/v2.0.0")
            self.assertFalse(bad_go["ok"])
            self.assertTrue(any("/v2" in e for e in bad_go["errors"]))

            (sdk_dir / "go.mod").write_text("module example.com/mono-kit/packages/sdk/v2\n\ngo 1.22\n", encoding="utf-8")
            good_go = release_tool.verify_release_metadata(sdk_dir, tag="sdk/v2.0.0")
            self.assertTrue(good_go["ok"], f"Errors: {good_go['errors']}")

    def test_p1_7_mcp_detection_across_python_rust_go_and_dart_flutter_role_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Python PEP 508 'mcp' dependency
            py_mcp = base / "py-mcp"
            py_mcp.mkdir()
            (py_mcp / "pyproject.toml").write_text(
                '[project]\nname = "helper-srv"\nversion = "0.1.0"\n'
                'dependencies = ["mcp[cli]>=1.2.0"]\n[project.scripts]\nsrv = "srv:main"\n',
                encoding="utf-8",
            )
            r_py = release_tool.inspect_repository(py_mcp)
            self.assertTrue(r_py["isStdioProtocolServer"])
            self.assertFalse(r_py["updateNotifier"]["recommended"])

            # 2. Rust 'rmcp' dependency
            rs_mcp = base / "rs-mcp"
            (rs_mcp / "src").mkdir(parents=True)
            (rs_mcp / "Cargo.toml").write_text(
                '[package]\nname = "helper-rs"\nversion = "0.1.0"\n[dependencies]\nrmcp = "0.1.5"\n',
                encoding="utf-8",
            )
            (rs_mcp / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
            r_rs = release_tool.inspect_repository(rs_mcp)
            self.assertTrue(r_rs["isStdioProtocolServer"])
            self.assertFalse(r_rs["updateNotifier"]["recommended"])

            # 3. Go 'mcp-go' dependency
            go_mcp = base / "go-mcp"
            (go_mcp / "cmd" / "srv").mkdir(parents=True)
            (go_mcp / "go.mod").write_text(
                "module example.com/srv\n\ngo 1.22\n\nrequire github.com/mark3labs/mcp-go v0.18.0\n",
                encoding="utf-8",
            )
            (go_mcp / "cmd" / "srv" / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")
            r_go = release_tool.inspect_repository(go_mcp)
            self.assertTrue(r_go["isStdioProtocolServer"])
            self.assertFalse(r_go["updateNotifier"]["recommended"])

            # 4. Dart pure library vs Dart CLI vs Flutter desktop/mobile app
            dart_lib = base / "dart-lib"
            (dart_lib / "lib").mkdir(parents=True)
            (dart_lib / "pubspec.yaml").write_text("name: dart_collection_ext\nversion: 1.0.0\n", encoding="utf-8")
            (dart_lib / "lib" / "ext.dart").write_text("class Ext {}\n", encoding="utf-8")
            r_dlib = release_tool.inspect_repository(dart_lib)
            self.assertEqual(r_dlib["projectRole"], "library")
            self.assertIn("registry_library", r_dlib["distributionShapes"])
            self.assertFalse(r_dlib["updateNotifier"]["recommended"])

            dart_cli = base / "dart-cli"
            (dart_cli / "bin").mkdir(parents=True)
            (dart_cli / "pubspec.yaml").write_text(
                "name: dart_linter_cli\nversion: 1.0.0\nexecutables:\n  dlinter:\n",
                encoding="utf-8",
            )
            (dart_cli / "bin" / "dlinter.dart").write_text("void main() {}\n", encoding="utf-8")
            r_dcli = release_tool.inspect_repository(dart_cli)
            self.assertEqual(r_dcli["projectRole"], "cli")
            self.assertIn("cli_binary", r_dcli["distributionShapes"])
            self.assertTrue(r_dcli["updateNotifier"]["recommended"])

            flutter_app = base / "flutter-app"
            (flutter_app / "lib").mkdir(parents=True)
            (flutter_app / "macos").mkdir(parents=True)
            (flutter_app / "pubspec.yaml").write_text("name: acme_studio\nversion: 1.0.0+1\n", encoding="utf-8")
            (flutter_app / "lib" / "main.dart").write_text("void main() {}\n", encoding="utf-8")
            r_fapp = release_tool.inspect_repository(flutter_app)
            self.assertEqual(r_fapp["projectRole"], "desktop")
            self.assertIn("desktop_app", r_fapp["distributionShapes"])

    def test_p2_strict_semver_csproj_subdirs_skill_packs_explicit_glob_and_json_errors(self) -> None:
        # 1. Strict SemVer rejects leading zeros & empty build metadata segments
        for bad_ver in ("01.2.0", "1.02.0", "1.2.03", "01.2.0a1", "1.2.0+1..2", "1.2.0+.1", "1.2.0+1."):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for target version {bad_ver}"):
                release_tool.parse_target_version(bad_ver)
        for bad_tag in ("v01.2.0", "v1.02.0", "v1.2.03", "v01.2.0-rc.1"):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for tag {bad_tag}"):
                release_tool.parse_release_tag(bad_tag)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 2. Nested .csproj up to depth 3 + <OutputType>Exe</OutputType> CLI role + test .csproj exclusion
            dotnet_cli = base / "dotnet-cli"
            (dotnet_cli / "src" / "Acme.Cli").mkdir(parents=True)
            (dotnet_cli / "tests" / "Acme.Cli.Tests").mkdir(parents=True)
            (dotnet_cli / "src" / "Acme.Cli" / "Acme.Cli.csproj").write_text(
                "<Project Sdk=\"Microsoft.NET.Sdk\">\n"
                "  <PropertyGroup>\n"
                "    <OutputType>Exe</OutputType>\n"
                "    <Version>1.0.0</Version>\n"
                "  </PropertyGroup>\n"
                "</Project>\n",
                encoding="utf-8",
            )
            (dotnet_cli / "tests" / "Acme.Cli.Tests" / "Acme.Cli.Tests.csproj").write_text(
                "<Project Sdk=\"Microsoft.NET.Sdk\"><PropertyGroup><Version>9.9.9</Version></PropertyGroup></Project>\n",
                encoding="utf-8",
            )
            r_dn = release_tool.inspect_repository(dotnet_cli)
            self.assertEqual(r_dn["projectRole"], "cli")
            dn_paths = [s["path"] for s in r_dn["versionFiles"]]
            self.assertEqual(dn_paths, ["src/Acme.Cli/Acme.Cli.csproj"])

            # 3. Static Skill Pack / .claude-plugin/plugin.json -> plugin_archive + library (notifier ineligible)
            skill_pack = base / "my-skills"
            (skill_pack / "skills" / "demo-skill").mkdir(parents=True)
            (skill_pack / ".claude-plugin").mkdir(parents=True)
            (skill_pack / "skills" / "demo-skill" / "SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
            (skill_pack / ".claude-plugin" / "plugin.json").write_text(
                '{"name": "my-skills", "version": "0.2.0"}\n',
                encoding="utf-8",
            )
            r_sp = release_tool.inspect_repository(skill_pack)
            self.assertEqual(r_sp["projectRole"], "library")
            self.assertIn("plugin_archive", r_sp["distributionShapes"])
            self.assertFalse(r_sp["updateNotifier"]["recommended"])
            self.assertEqual(r_sp["suggestedConfig"]["archivePrefix"], "my-skills")
            self.assertIn(".claude-plugin/plugin.json", [s["path"] for s in r_sp["versionFiles"]])

            claude_only = base / "claude-only-pack"
            (claude_only / ".claude-plugin").mkdir(parents=True)
            (claude_only / ".claude-plugin" / "plugin.json").write_text(
                '{"name": "claude-only-pack", "version": "0.1.0"}\n',
                encoding="utf-8",
            )
            r_co = release_tool.inspect_repository(claude_only)
            self.assertEqual(r_co["projectRole"], "library")
            self.assertIn("plugin_archive", r_co["distributionShapes"])
            self.assertFalse(r_co["updateNotifier"]["recommended"])

            # 4. Explicit user glob segment ('bin/*/version.txt') works while wildcard glob skips 'build/'
            glob_repo = base / "glob-repo"
            (glob_repo / "bin" / "runner").mkdir(parents=True)
            (glob_repo / "build" / "cache").mkdir(parents=True)
            (glob_repo / "bin" / "runner" / "VERSION").write_text("1.0.0\n", encoding="utf-8")
            (glob_repo / "build" / "cache" / "VERSION").write_text("9.9.9\n", encoding="utf-8")
            (glob_repo / "CHANGELOG.md").write_text("# Changelog\n\n## 1.1.0 - 2026-12-07\n\n- Glob.\n", encoding="utf-8")
            (glob_repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "GlobRepo",
                    "versionFiles": [{"glob": "bin/*/VERSION", "type": "raw"}],
                }),
                encoding="utf-8",
            )
            release_tool.prepare_release_files(glob_repo, "1.1.0", date_str="2026-12-07")
            self.assertEqual((glob_repo / "bin" / "runner" / "VERSION").read_text(encoding="utf-8"), "1.1.0\n")
            self.assertEqual((glob_repo / "build" / "cache" / "VERSION").read_text(encoding="utf-8"), "9.9.9\n")

            # 5. Malformed config types & --json error contract on verify and emit-manifest
            err_repo = base / "err-repo"
            err_repo.mkdir()
            (err_repo / "VERSION").write_text("1.0.0\n", encoding="utf-8")
            (err_repo / "CHANGELOG.md").write_text("# Changelog\n\n## 1.0.0 - 2026-12-07\n\n- Ok.\n", encoding="utf-8")

            for bad_cfg_payload in (
                [],
                {"versionFiles": "VERSION"},
                {"versionFiles": [{"path": "VERSION", "type": "regex", "pattern": 123}]},
            ):
                (err_repo / "release.config.json").write_text(json.dumps(bad_cfg_payload), encoding="utf-8")
                out_json = io.StringIO()
                with contextlib.redirect_stdout(out_json):
                    rc_v = release_tool.main(["verify", "--repo", str(err_repo), "--tag", "v1.0.0", "--json"])
                self.assertEqual(rc_v, 1)
                parsed_v = json.loads(out_json.getvalue())
                self.assertFalse(parsed_v["ok"])
                self.assertTrue(parsed_v["errors"])

                out_emit = io.StringIO()
                with contextlib.redirect_stdout(out_emit):
                    rc_e = release_tool.main([
                        "emit-manifest",
                        "--repo", str(err_repo),
                        "--tag", "v1.0.0",
                        "--output", str(err_repo / "version.json"),
                        "--json",
                    ])
                self.assertEqual(rc_e, 1)
                parsed_e = json.loads(out_emit.getvalue())
                self.assertFalse(parsed_e["ok"])
                self.assertTrue(parsed_e["errors"])

            # Also test pre-release manifest refusal with --json on both verify and emit-manifest
            (err_repo / "release.config.json").write_text(
                json.dumps({"projectName": "ErrRepo", "versionFiles": [{"path": "VERSION", "type": "raw"}]}),
                encoding="utf-8",
            )
            for argv in (
                [
                    "verify",
                    "--repo", str(err_repo),
                    "--tag", "v1.0.0-rc.1",
                    "--write-version-manifest", str(err_repo / "v1.json"),
                    "--json",
                ],
                [
                    "emit-manifest",
                    "--repo", str(err_repo),
                    "--tag", "v1.0.0-rc.1",
                    "--output", str(err_repo / "v2.json"),
                    "--json",
                ],
            ):
                out_pre = io.StringIO()
                with contextlib.redirect_stdout(out_pre):
                    rc_pre = release_tool.main(argv)
                self.assertEqual(rc_pre, 1)
                parsed_pre = json.loads(out_pre.getvalue())
                self.assertFalse(parsed_pre["ok"])
                self.assertTrue(any("pre-release" in e.lower() for e in parsed_pre["errors"]))
                self.assertTrue(any("--allow-prerelease" in e for e in parsed_pre["errors"]))
                self.assertFalse(any("--allow-prerelease-manifest" in e for e in parsed_pre["errors"]))

    def test_hardening_write_config_symlinks_repo_slug_authority_and_rc_to_stable_promotion(self) -> None:
        # 1. _infer_git_repo_slug / URL host authority anchoring
        for remote_url, expected_slug in (
            ("https://github.com/acme/widget.git", "acme/widget"),
            ("https://github.com/acme/widget.git/", "acme/widget"),
            ("https://github.com/acme/acme.github.io/", "acme/acme.github.io"),
            ("git@github.com:360/widget.git", "360/widget"),
            ("ssh://git@github.com:22/acme/widget.git", "acme/widget"),
            ("ssh://git@github.com:22/acme/widget/", "acme/widget"),
            ("https://gitlab.example.com/mirrors/github.com/acme/widget.git", ""),
            ("https://evil-github.com/acme/widget.git", ""),
            ("git@evil-github.com:acme/widget.git", ""),
            ("git@gitlab.com:github.com/widget.git", ""),
        ):
            with tempfile.TemporaryDirectory() as tmp_git:
                g_repo = Path(tmp_git)
                init_git_repo(g_repo)
                subprocess.run(
                    ["git", "remote", "add", "origin", remote_url],
                    cwd=g_repo,
                    check=True,
                    capture_output=True,
                )
                self.assertEqual(
                    release_tool._infer_git_repo_slug(g_repo),
                    expected_slug,
                    f"Unexpected slug for {remote_url}",
                )

        # 2. Symlink rejection on inspect --write-config (default, --force, dangling, and symlinked parent dir)
        with tempfile.TemporaryDirectory() as tmp_sym:
            base = Path(tmp_sym)
            outside_target = base / "outside.json"
            outside_target.write_text('{"untouched": true}\n', encoding="utf-8")

            repo = base / "repo"
            repo.mkdir()
            (repo / "VERSION").write_text("1.0.0\n", encoding="utf-8")
            (repo / "release.config.json").symlink_to(outside_target)

            for extra_args in ([], ["--force"]):
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    rc = release_tool.main(["inspect", "--repo", str(repo), "--write-config", *extra_args])
                self.assertEqual(rc, 1)
                self.assertEqual(json.loads(outside_target.read_text(encoding="utf-8")), {"untouched": True})

            # Dangling symlink at release.config.json must also be rejected
            (repo / "release.config.json").unlink()
            dangling_target = base / "does-not-exist.json"
            (repo / "release.config.json").symlink_to(dangling_target)
            for extra_args in ([], ["--force"]):
                out_buf = io.StringIO()
                with contextlib.redirect_stdout(out_buf):
                    rc_d = release_tool.main(["inspect", "--repo", str(repo), "--write-config", "--json", *extra_args])
                self.assertEqual(rc_d, 1)
                self.assertFalse(dangling_target.exists())

            # Symlinked parent directory passed via --config must also be rejected
            (repo / "release.config.json").unlink()
            outside_dir = base / "outside_dir"
            outside_dir.mkdir()
            sym_parent = base / "sym_parent"
            sym_parent.symlink_to(outside_dir, target_is_directory=True)
            err_p = io.StringIO()
            with contextlib.redirect_stderr(err_p):
                rc_p = release_tool.main([
                    "inspect",
                    "--repo", str(repo),
                    "--config", str(sym_parent / "release.config.json"),
                    "--write-config",
                    "--force",
                ])
            self.assertEqual(rc_p, 1)
            self.assertFalse((outside_dir / "release.config.json").exists())

        # 3. RC -> stable promotion folds new Unreleased bullets and updates release date
        with tempfile.TemporaryDirectory() as tmp_rc:
            rc_repo = Path(tmp_rc)
            (rc_repo / "package.json").write_text('{"name": "rc-app", "version": "1.1.0"}\n', encoding="utf-8")
            (rc_repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [Unreleased]\n\n- Add multi-region failover.\n\n## [1.1.0] - 2026-10-01\n\n- Base.\n",
                encoding="utf-8",
            )
            (rc_repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "RC App",
                    "prereleaseMode": "manifest",
                    "versionFiles": [{"path": "package.json", "type": "json", "keys": ["version"]}],
                }),
                encoding="utf-8",
            )

            # Cut 1.2.0-rc.1 on 2026-12-01
            release_tool.prepare_release_files(rc_repo, "1.2.0-rc.1", date_str="2026-12-01")
            cl_rc1 = (rc_repo / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertIn("## [1.2.0] - 2026-12-01", cl_rc1)

            # Simulate bugfix added under ## [Unreleased] during RC stabilization
            cl_with_fix = cl_rc1.replace(
                "## [Unreleased]\n\n",
                "## [Unreleased]\n\n- Fix RC failover race condition.\n\n",
                1,
            )
            (rc_repo / "CHANGELOG.md").write_text(cl_with_fix, encoding="utf-8")

            # Promote to stable 1.2.0 on 2026-12-08
            prep_stable = release_tool.prepare_release_files(rc_repo, "1.2.0", date_str="2026-12-08")
            self.assertIn("CHANGELOG.md", prep_stable["updatedFiles"])
            cl_stable = (rc_repo / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertIn("## [Unreleased]\n\n## [1.2.0] - 2026-12-08", cl_stable)
            self.assertNotIn("2026-12-01", cl_stable)

            ver_stable = release_tool.verify_release_metadata(rc_repo, tag="v1.2.0")
            self.assertTrue(ver_stable["ok"], f"Unexpected errors: {ver_stable['errors']}")
            self.assertEqual(ver_stable["changelog"]["date"], "2026-12-08")
            self.assertIn("Fix RC failover race condition.", ver_stable["changelog"]["body"])
            self.assertIn("Add multi-region failover.", ver_stable["changelog"]["body"])

    def test_relative_config_external_outputs_symlink_guards_and_git_plus_slugs(self) -> None:
        self.assertEqual(
            release_tool._extract_github_repo_slug_from_url("git+https://github.com/acme/tool.git"),
            "acme/tool",
        )
        self.assertEqual(
            release_tool._extract_github_repo_slug_from_url("git://github.com/acme/tool.git"),
            "acme/tool",
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            ext_cwd = base / "ext_cwd"
            out_dir = base / "ci_out"
            repo.mkdir()
            ext_cwd.mkdir()
            out_dir.mkdir()

            (repo / "VERSION").write_text("1.0.0\n", encoding="utf-8")
            (repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 1.0.0 - 2026-12-08\n\n- Stable release.\n",
                encoding="utf-8",
            )
            cfg_payload = json.dumps({
                "projectName": "Tool",
                "versionFiles": [{"path": "VERSION", "type": "raw"}],
            })
            (repo / "release.config.json").write_text(cfg_payload, encoding="utf-8")

            ext_notes = out_dir / "release_notes.md"
            ext_env = out_dir / "github.env"
            prev_cwd = Path.cwd()
            try:
                os.chdir(ext_cwd)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc_ok = release_tool.main([
                        "verify",
                        "--repo", str(repo),
                        "--config", "release.config.json",
                        "--write-notes", str(ext_notes),
                        "--github-env", str(ext_env),
                    ])
                self.assertEqual(rc_ok, 0)
                self.assertTrue(ext_notes.is_file())
                self.assertIn("BASE_VERSION=1.0.0", ext_env.read_text(encoding="utf-8"))

                sym_env = out_dir / "sym.env"
                sym_env.symlink_to(base / "target.env")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc_sym_env = release_tool.main([
                        "verify",
                        "--repo", str(repo),
                        "--config", "release.config.json",
                        "--github-env", str(sym_env),
                    ])
                self.assertEqual(rc_sym_env, 1)

                outside_cfg = base / "outside.config.json"
                outside_cfg.write_text(cfg_payload, encoding="utf-8")
                (repo / "release.config.json").unlink()
                (repo / "release.config.json").symlink_to(outside_cfg)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc_sym_cfg = release_tool.main([
                        "verify",
                        "--repo", str(repo),
                        "--config", "release.config.json",
                    ])
                self.assertEqual(rc_sym_cfg, 1)
            finally:
                os.chdir(prev_cwd)

    @staticmethod
    def _write_raw_version_repo(repo: Path, changelog_bytes: bytes) -> None:
        repo.mkdir(parents=True, exist_ok=True)
        (repo / "VERSION").write_text("1.0.0\n", encoding="utf-8")
        (repo / "CHANGELOG.md").write_bytes(changelog_bytes)
        (repo / "release.config.json").write_text(
            json.dumps({"projectName": "Tool", "versionFiles": [{"path": "VERSION", "type": "raw"}]}),
            encoding="utf-8",
        )

    @staticmethod
    def _run_release_cli_json(argv: list[str]) -> tuple[int, dict]:
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(io.StringIO()):
            rc = release_tool.main(argv)
        return rc, json.loads(out_buf.getvalue())

    def test_zero_byte_changelog_fails_verify_write_notes_and_emit_manifest_without_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            self._write_raw_version_repo(repo, b"")
            missing_msg = "CHANGELOG.md is missing a '## 1.0.0 - YYYY-MM-DD' section."

            for tag in ("", "v1.0.0", "v1.0.0-rc.1"):
                res = release_tool.verify_release_metadata(repo, tag=tag)
                self.assertFalse(res["ok"], f"0-byte CHANGELOG.md must fail verify for tag={tag!r}")
                self.assertIn(missing_msg, res["errors"])
                self.assertIsNone(res["changelog"])

            notes_path = base / "out" / "notes.md"
            notes_path.parent.mkdir()
            rc_notes, payload_notes = self._run_release_cli_json([
                "verify",
                "--repo", str(repo),
                "--tag", "v1.0.0",
                "--write-notes", str(notes_path),
                "--json",
            ])
            self.assertEqual(rc_notes, 1)
            self.assertIs(payload_notes["ok"], False)
            self.assertIn(missing_msg, payload_notes["errors"])
            self.assertFalse(any("NoneType" in err for err in payload_notes["errors"]))
            self.assertFalse(notes_path.exists())

            manifest_path = base / "out" / "version.json"
            rc_emit, payload_emit = self._run_release_cli_json([
                "emit-manifest",
                "--repo", str(repo),
                "--tag", "v1.0.0",
                "--output", str(manifest_path),
                "--json",
            ])
            self.assertEqual(rc_emit, 1)
            self.assertIs(payload_emit["ok"], False)
            self.assertIn(missing_msg, payload_emit["errors"])
            self.assertFalse(manifest_path.exists())

    def test_invalid_utf8_changelog_reports_read_error_without_spurious_missing_section(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            self._write_raw_version_repo(repo, b"\xff\xfe\x80")
            for tag in ("", "v1.0.0"):
                res = release_tool.verify_release_metadata(repo, tag=tag)
                self.assertFalse(res["ok"])
                self.assertIsNone(res["changelog"])
                read_errors = [err for err in res["errors"] if err.startswith("Failed to read CHANGELOG.md")]
                self.assertEqual(len(read_errors), 1, f"Unexpected errors: {res['errors']}")
                self.assertFalse(
                    any("missing a '## " in err for err in res["errors"]),
                    f"Spurious missing-section error: {res['errors']}",
                )

    def test_cmd_verify_write_notes_guard_rejects_missing_changelog_section(self) -> None:
        fake_result = {
            "ok": True,
            "errors": [],
            "version": "1.0.0",
            "buildMetadata": "",
            "releaseInfo": release_tool.parse_release_tag("v1.0.0", project_name="Tool"),
            "changelog": None,
            "config": {
                "projectName": "Tool",
                "repoSlug": "acme/tool",
                "archivePrefix": "tool",
                "changelog": "CHANGELOG.md",
                "prereleaseMode": "tag-only",
                "tagPrefix": "",
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            notes_path = Path(tmp) / "notes.md"
            with mock.patch.object(release_tool, "verify_release_metadata", return_value=fake_result) as fake_verify:
                rc, payload = self._run_release_cli_json([
                    "verify",
                    "--repo", str(repo),
                    "--tag", "v1.0.0",
                    "--write-notes", str(notes_path),
                    "--json",
                ])
            fake_verify.assert_called_once()
            self.assertEqual(rc, 1)
            self.assertIs(payload["ok"], False)
            self.assertEqual(payload["errors"], ["Missing validated CHANGELOG section for release notes."])
            self.assertIsNone(payload["changelog"])
            self.assertFalse(notes_path.exists())

    def test_blocks_legacy_mixed_language_try_changelog_and_formats_zh_and_bilingual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Legacy mixed-language Try changelog MUST be blocked before writing notes
            bad_repo = base / "bad-mixed"
            bad_repo.mkdir()
            (bad_repo / "VERSION").write_text("0.2.0\n", encoding="utf-8")
            (bad_repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 0.2.0 - 2026-12-15\n\n"
                "### 新增\n- 支持多机自动同步配置。\n\n"
                "### 安装\n```bash\npaseo plugin install example/demo\n```\n\n"
                "### Multi-device Try\n"
                "- Install on desktop A.\n"
                "- Run sync on laptop B.\n"
                "- Verify status on server C.\n",
                encoding="utf-8",
            )
            bad_notes = base / "bad-notes.md"
            rc_bad, payload_bad = self._run_release_cli_json([
                "verify", "--repo", str(bad_repo), "--tag", "v0.2.0",
                "--write-notes", str(bad_notes), "--json",
            ])
            self.assertEqual(rc_bad, 1)
            self.assertFalse(payload_bad["ok"])
            self.assertFalse(bad_notes.exists())
            self.assertTrue(any("mixes Chinese and English" in e for e in payload_bad["errors"]))

            # 2. Pure Chinese with product names, CLI, URLs, code fences & technical terms MUST pass without English shell
            zh_repo = base / "zh-clean"
            zh_repo.mkdir()
            (zh_repo / "VERSION").write_text("0.2.0\n", encoding="utf-8")
            (zh_repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Demo Sync",
                    "repoSlug": "example/demo",
                    "archivePrefix": "demo",
                    "changelog": "CHANGELOG.md",
                    "prereleaseMode": "tag-only",
                    "versionFiles": [{"path": "VERSION", "type": "raw"}],
                }),
                encoding="utf-8",
            )
            (zh_repo / "CHANGELOG.md").write_text(
                "# 更新日志\n\n## 0.2.0 - 2026-12-15\n\n"
                "### 新增\n"
                "- **Paseo Fleet**：支持在 macOS / Linux / Windows 通过 GitHub Actions 执行 OIDC 与 SLSA 发布。\n"
                "- 新增 `verify_showcase.py --release-notes` 独立验收入口，参考 [CHANGELOG.md](https://github.com/example/demo/blob/v0.2.0/CHANGELOG.md)。\n\n"
                "### 安装\n"
                "```bash\n"
                "# Install on desktop A and verify status\n"
                "python3 scripts/install.py --lang zh-CN\n"
                "```\n"
                "- 安装完成后执行 `paseo status` 检查同步状态。\n",
                encoding="utf-8",
            )
            zh_notes = base / "zh-rc-notes.md"
            rc_zh, _ = self._run_release_cli_json([
                "verify", "--repo", str(zh_repo), "--tag", "v0.2.0-rc.1",
                "--write-notes", str(zh_notes), "--json",
            ])
            self.assertEqual(rc_zh, 0)
            zh_txt = zh_notes.read_text(encoding="utf-8")
            self.assertIn("## 0.2.0-rc.1 更新内容", zh_txt)
            self.assertIn("本版本为**预发布候选版**", zh_txt)
            self.assertIn("## 校验与历史", zh_txt)
            self.assertIn("`demo-0.2.0-rc.1.zip.sha256`", zh_txt)
            self.assertNotIn("What's Changed", zh_txt)
            self.assertNotIn("## Verification", zh_txt)
            self.assertNotIn("pre-release candidate", zh_txt)
            self.assertTrue(verify_showcase.verify_release_notes_file(zh_notes)["ok"])

            # 3. Partitioned bilingual (both ### 中文 first and ### English first, with #### subsections)
            for idx, body_cl in enumerate((
                "### 中文\n\n- 新增多机配置同步。\n- 修复压缩包校验。\n\n### English\n\n- Added multi-device config sync.\n- Fixed archive checksum.\n",
                "### English\n\n#### Added\n- Added multi-device config sync.\n\n### 中文\n\n#### 新增\n- 新增多机配置同步。\n",
            )):
                bi_repo = base / f"bi-{idx}"
                bi_repo.mkdir()
                (bi_repo / "VERSION").write_text("0.3.0\n", encoding="utf-8")
                (bi_repo / "release.config.json").write_text(
                    json.dumps({
                        "projectName": "Demo Sync",
                        "repoSlug": "example/demo",
                        "archivePrefix": "demo",
                        "changelog": "CHANGELOG.md",
                        "prereleaseMode": "tag-only",
                        "versionFiles": [{"path": "VERSION", "type": "raw"}],
                    }),
                    encoding="utf-8",
                )
                (bi_repo / "CHANGELOG.md").write_text(f"# Changelog\n\n## 0.3.0 - 2026-12-15\n\n{body_cl}", encoding="utf-8")
                bi_notes = base / f"bi-{idx}-notes.md"
                rc_bi, _ = self._run_release_cli_json([
                    "verify", "--repo", str(bi_repo), "--tag", "v0.3.0-rc.1",
                    "--write-notes", str(bi_notes), "--json",
                ])
                self.assertEqual(rc_bi, 0)
                bi_txt = bi_notes.read_text(encoding="utf-8")
                self.assertTrue(bi_txt.startswith("## 0.3.0-rc.1\n"))
                self.assertIn("### 中文", bi_txt)
                self.assertIn("### English", bi_txt)
                self.assertIn("本版本为**预发布候选版**", bi_txt)
                self.assertIn("This is a **pre-release candidate**", bi_txt)
                self.assertIn("#### 校验与历史", bi_txt)
                self.assertIn("#### Verification", bi_txt)
                vs_bi = verify_showcase.verify_release_notes_file(bi_notes)
                self.assertTrue(vs_bi["ok"], f"Bilingual notes failed showcase gate: {vs_bi['errors']}")
                self.assertEqual(vs_bi["locale"], "bilingual")

    def test_bilingual_and_mixed_language_counterexamples_rejected_by_release_tool(self) -> None:
        bad_cases = [
            ("missing_en", "### 中文\n\n- 新增功能。\n"),
            ("missing_zh", "### English\n\n- Added feature.\n"),
            ("dup_zh", "### 中文\n\n- 一。\n\n### English\n\n- One.\n\n### 中文\n\n- 二。\n"),
            ("empty_zh", "### 中文\n\n### English\n\n- Added feature.\n"),
            ("unequal_counts", "### 中文\n\n- 第一项。\n- 第二项。\n\n### English\n\n- First item.\n"),
            ("stray_before", "Intro sentence.\n\n### 中文\n\n- 第一项。\n\n### English\n\n- First item.\n"),
            ("stray_h3", "### 中文\n\n- 第一项。\n\n### English\n\n- First item.\n\n### Multi-device Try\n- Install on desktop A.\n"),
            ("en_in_zh", "### 中文\n\n- Install on desktop A.\n\n### English\n\n- Install on desktop A.\n"),
            ("zh_in_en", "### 中文\n\n- 支持多机同步。\n\n### English\n\n- 支持多机同步。\n"),
            ("short_en_in_zh", "- 修复启动失败。Try it.\n"),
            ("short_en_in_zh_ascii_dot", "- 修复启动失败. Try it.\n"),
            ("short_en_in_bilingual_zh", "### 中文\n\n- 修复启动失败。Try it.\n\n### English\n\n- Fixed startup failure.\n"),
            ("short_en_after_url_in_zh", "- 详见 https://docs.example.com/指南。Try it.\n"),
            ("trailing_en_sentence", "- 支持多机同步。Install on desktop A and run sync now.\n"),
        ]
        for label, body in bad_cases:
            with self.subTest(case=label):
                errs = release_tool.validate_changelog_body(body)
                self.assertTrue(errs, f"Expected validation error for {label}")
                with self.assertRaises(ValueError):
                    release_tool.format_release_notes(
                        base_version="0.2.0",
                        release_version="0.2.0",
                        is_prerelease=False,
                        changelog_body=body,
                    )

        # Benign proper-noun / acronym terms after Chinese sentence boundary must NOT false-positive
        benign_zh = "- 修复启动失败。GitHub Actions / Paseo Fleet / SHA-256 / macOS / Keep a Changelog。\n"
        self.assertEqual(release_tool.validate_changelog_body(benign_zh), [])

        # Fenced code block containing '### 中文' inside an English changelog must NOT trigger false positive
        en_with_fence = (
            "- Documented bilingual partition syntax.\n\n"
            "```markdown\n"
            "### 中文\n"
            "- 示例条目。\n"
            "```\n"
        )
        self.assertEqual(release_tool.validate_changelog_body(en_with_fence), [])
        rendered = release_tool.format_release_notes(
            base_version="0.2.0",
            release_version="0.2.0",
            is_prerelease=False,
            changelog_body=en_with_fence,
        )
        self.assertIn("## What's Changed in 0.2.0", rendered)

    def test_bidirectional_zh_en_sentence_boundaries_and_internal_dots(self) -> None:
        bad_cases = [
            ("leading_try_it", "- Try it. 修复启动失败。\n"),
            ("leading_install_desktop", "- Install on desktop A. 新增多机同步。\n"),
            ("leading_try_it_no_space", "- Try it.修复启动失败。\n"),
            ("leading_install_no_space", "- Install on desktop A.新增多机同步。\n"),
            ("trailing_try_it_no_space", "- 修复启动失败.Try it.\n"),
            ("trailing_install_no_space", "- 新增多机同步.Install on desktop A.\n"),
            ("leading_excl_no_space", "- Try it!修复启动失败。\n"),
            ("leading_qmark_no_space", "- Try it?修复启动失败。\n"),
            ("trailing_excl_no_space", "- 修复启动失败!Try it!\n"),
            ("trailing_qmark_no_space", "- 修复启动失败?Try it?\n"),
            ("middle_try_it", "- 前置说明。Try it. 修复启动失败。\n"),
            ("middle_try_it_no_space", "- 前置说明.Try it.修复启动失败。\n"),
            ("middle_install", "- 前置说明。Install on desktop A. 后续说明。\n"),
            ("quoted_ascii_leading", '- "Try it." 修复启动失败。\n'),
            ("quoted_ascii_leading_no_space", '- "Try it."修复启动失败。\n'),
            ("quoted_curly_leading_no_space", "- “Try it.”修复启动失败。\n"),
            ("quoted_single_leading", "- 'Try it.' 修复启动失败。\n"),
            ("quoted_cjk_leading_no_space", "- 「Try it.」修复启动失败。\n"),
            ("paren_leading", "- (Try it.) 修复启动失败。\n"),
            ("quoted_trailing_no_space", '- 修复启动失败."Try it."\n'),
            ("quoted_curly_trailing", "- 修复启动失败。“Try it.”\n"),
            ("quoted_both_no_space", "- “修复启动失败.”“Try it.”\n"),
            ("quoted_cjk_before_dot_no_space", "- 「修复启动失败」.Try it.\n"),
            ("quoted_middle_no_space", '- 前置说明."Try it."后续说明。\n'),
            ("quoted_excl_after_quote", '- "Try it"! 修复启动失败。\n'),
            ("multiline_leading_try_it", "- Try it.\n  修复启动失败。\n"),
            ("multiline_leading_install", "- Install on desktop A.\n  新增多机同步。\n"),
            ("multiline_trailing_try_it", "- 修复启动失败。\n  Try it.\n"),
            (
                "bilingual_leading_try_it",
                "### 中文\n\n- Try it. 修复启动失败。\n\n### English\n\n- Try it. Fixed startup failure.\n",
            ),
            (
                "bilingual_leading_install",
                "### 中文\n\n- Install on desktop A. 新增多机同步。\n\n### English\n\n- Install on desktop A. Added multi-device sync.\n",
            ),
            (
                "bilingual_middle_try_it",
                "### 中文\n\n- 前置说明。Try it. 修复启动失败。\n\n### English\n\n- Prefix. Fixed startup failure.\n",
            ),
            (
                "bilingual_quoted_no_space",
                '### 中文\n\n- "Try it."修复启动失败。\n\n### English\n\n- Fixed startup failure.\n',
            ),
        ]
        for label, body in bad_cases:
            with self.subTest(bad_case=label):
                errs = release_tool.validate_changelog_body(body)
                self.assertTrue(errs, f"Expected validation error for {label}")
                with self.assertRaises(ValueError):
                    release_tool.format_release_notes(
                        base_version="0.2.0",
                        release_version="0.2.0",
                        is_prerelease=False,
                        changelog_body=body,
                    )

        for nl_case in (
            "Try it.\n修复启动失败。",
            "修复启动失败。\r\nTry it.",
            "Try it\n修复启动失败。",
        ):
            with self.subTest(newline_direct=nl_case):
                self.assertTrue(release_tool._find_english_leak_in_zh_lines([nl_case]))

        good_cases = [
            ("internal_eg_nodejs", "- macOS / npm（e.g. Node.js）支持多机同步。\n"),
            ("internal_eg_paren", "- macOS / npm (e.g. Linux) 修复启动失败。\n"),
            ("internal_eg_ie", "- 修复启动失败，e.g. macOS / npm 与 i.e. Node.js 20。\n"),
            ("internal_dotted_tech", "- 支持 Node.js、ASP.NET、Socket.IO 与 Python 3.12（v1.2）运行。\n"),
            ("internal_dotfile_ellipsis", "- macOS / npm .env 配置与 ... 省略提示修复。\n"),
            ("leading_proper_nouns", "- GitHub Actions / Paseo Fleet. 修复启动失败。\n"),
            ("leading_acronyms", "- SHA-256 / OIDC / SLSA. 修复启动失败。\n"),
            ("leading_keep_a_changelog", "- Keep a Changelog. 修复启动失败。\n"),
            ("trailing_proper_nouns_ascii_dot", "- 修复启动失败. GitHub Actions / Paseo Fleet.\n"),
            (
                "version_cli_url",
                "- 升级至 v1.2.3-rc.1 并执行 --write-notes 与 release_tool.py，详见 [指南](https://docs.example.com/try-it)。\n",
            ),
            ("inline_code_en_sentences", "- 使用 `Try it.` 与 `Install on desktop A.` 示例命令完成验证。\n"),
        ]
        for label, body in good_cases:
            with self.subTest(good_case=label):
                self.assertEqual(release_tool.validate_changelog_body(body), [])

        bi_benign = (
            "### 中文\n\n"
            "- 支持 macOS / npm（e.g. Node.js）并通过 --write-notes 校验 v1.2.3，详见 [指南](https://docs.example.com/guide)。\n\n"
            "### English\n\n"
            "- Support macOS / npm (e.g. Node.js) and verify v1.2.3 via --write-notes; see [guide](https://docs.example.com/guide).\n"
        )
        self.assertEqual(release_tool.validate_changelog_body(bi_benign), [])
        rendered = release_tool.format_release_notes(
            base_version="0.2.0",
            release_version="0.2.0",
            is_prerelease=False,
            changelog_body=bi_benign,
        )
        with tempfile.TemporaryDirectory() as tmp:
            notes_p = Path(tmp) / "notes.md"
            notes_p.write_text(rendered, encoding="utf-8")
            vs_res = verify_showcase.verify_release_notes_file(notes_p)
            self.assertTrue(vs_res["ok"], f"Unexpected showcase failure: {vs_res['errors']}")

    def test_cleaned_token_trailing_sentence_boundaries_and_url_dots(self) -> None:
        bad_cases = [
            ("zh_url_read_guide", "- Read the guide at https://docs.example.com. 修复启动失败。\n"),
            ("zh_url_try_it", "- Try it at https://docs.example.com. 修复启动失败。\n"),
            ("zh_url_excl", "- Try it at https://docs.example.com! 修复启动失败。\n"),
            ("zh_url_qmark", "- Try it at https://docs.example.com? 修复启动失败。\n"),
            ("zh_url_no_space_cjk", "- Try it at https://docs.example.com.修复启动失败。\n"),
            ("zh_url_quoted_inside", '- Read the guide at "https://docs.example.com." 修复启动失败。\n'),
            ("zh_url_quoted_outside", '- Read the guide at "https://docs.example.com". 修复启动失败。\n'),
            ("zh_url_quoted_no_space", '- Try it at "https://docs.example.com."修复启动失败。\n'),
            ("zh_url_bold", "- **Read the guide at https://docs.example.com.** 修复启动失败。\n"),
            ("zh_url_trailing_en", "- 详见 https://docs.example.com. Try it.\n"),
            ("zh_mailto_leading_en", "- Contact us at mailto:ops@example.com. 修复启动失败。\n"),
            ("zh_rel_path_dot", "- Check the scripts/install.py. 修复启动失败。\n"),
            ("zh_rel_path_no_space", "- Check the docs/guide.修复启动失败。\n"),
            ("zh_rel_path_trailing_en", "- 详见 docs/guide. Try it.\n"),
            ("zh_filename_dot", "- Check the README.md. 修复启动失败。\n"),
            ("zh_semver_dot", "- Upgrade to v1.2.3-rc.1. 修复启动失败。\n"),
            ("zh_cli_flag_dot", "- Run with --write-notes. 修复启动失败。\n"),
            ("zh_inline_code_dot", "- Run the command `paseo sync`. 修复启动失败。\n"),
            (
                "bi_url_read_guide",
                "### 中文\n\n- Read the guide at https://docs.example.com. 修复启动失败。\n\n"
                "### English\n\n- Read the guide at https://docs.example.com. Fixed startup failure.\n",
            ),
            (
                "bi_url_try_it",
                "### 中文\n\n- Try it at https://docs.example.com. 修复启动失败。\n\n"
                "### English\n\n- Try it at https://docs.example.com. Fixed startup failure.\n",
            ),
            (
                "bi_rel_path_dot",
                "### 中文\n\n- Check the scripts/install.py. 修复启动失败。\n\n"
                "### English\n\n- Check the scripts/install.py. Fixed startup failure.\n",
            ),
            (
                "bi_url_trailing_en",
                "### 中文\n\n- 详见 https://docs.example.com. Try it.\n\n"
                "### English\n\n- See https://docs.example.com. Try it.\n",
            ),
        ]
        for label, body in bad_cases:
            with self.subTest(bad_case=label):
                errs = release_tool.validate_changelog_body(body)
                self.assertTrue(errs, f"Expected validation error for {label}")
                with self.assertRaises(ValueError):
                    release_tool.format_release_notes(
                        base_version="0.2.0",
                        release_version="0.2.0",
                        is_prerelease=False,
                        changelog_body=body,
                    )

        good_cases = [
            ("zh_url_period_benign", "- 详见 https://docs.example.com. 修复启动失败。\n"),
            ("zh_url_internal_dots_query", "- 详见 https://docs.example.com/v1.2.3/guide.html?a=1&b=2，支持多机同步。\n"),
            ("zh_url_paren_internal_dots", "- macOS / npm（https://docs.example.com/node.js/guide）修复启动失败。\n"),
            ("zh_url_cjk_path_cli_ver", "- 详见 https://docs.example.com/指南，升级至 v1.2.3-rc.1 并执行 --write-notes。\n"),
            ("zh_path_filename_code", "- 查看 scripts/install.py、README.md 与 `paseo sync` 完成配置。\n"),
        ]
        for label, body in good_cases:
            with self.subTest(good_case=label):
                self.assertEqual(release_tool.validate_changelog_body(body), [])

        bi_good = (
            "### 中文\n\n"
            "- 详见 https://docs.example.com/v1.2.3/guide.html，运行 scripts/install.py（--write-notes）与 `paseo sync`。\n\n"
            "### English\n\n"
            "- See https://docs.example.com/v1.2.3/guide.html and run scripts/install.py (--write-notes) with `paseo sync`.\n"
        )
        self.assertEqual(release_tool.validate_changelog_body(bi_good), [])
        rendered = release_tool.format_release_notes(
            base_version="0.2.0",
            release_version="0.2.0",
            is_prerelease=False,
            changelog_body=bi_good,
        )
        with tempfile.TemporaryDirectory() as tmp:
            notes_p = Path(tmp) / "notes.md"
            notes_p.write_text(rendered, encoding="utf-8")
            vs_res = verify_showcase.verify_release_notes_file(notes_p)
            self.assertTrue(vs_res["ok"], f"Unexpected showcase failure: {vs_res['errors']}")

    def test_unicode_whitespace_sentence_boundaries_in_zh_notes(self) -> None:
        ws_variants = (
            ("u3000", "\u3000"),
            ("u00a0", "\u00a0"),
            ("u202f", "\u202f"),
            ("space", " "),
            ("tab", "\t"),
            ("lf", "\n"),
            ("crlf", "\r\n"),
            ("vt", "\v"),
            ("ff", "\f"),
        )
        bad_cases = []
        for ws_name, ws in ws_variants:
            leading_line = f"- Try it.{ws}修复启动失败。"
            trailing_line = f"- 修复启动失败.{ws}Try it."
            bad_cases.extend(
                [
                    (f"mono_leading_{ws_name}", f"{leading_line}\n"),
                    (f"mono_trailing_{ws_name}", f"{trailing_line}\n"),
                    (
                        f"bi_leading_{ws_name}",
                        f"### 中文\n\n{leading_line}\n\n### English\n\n- Fixed startup failure.\n",
                    ),
                    (
                        f"bi_trailing_{ws_name}",
                        f"### 中文\n\n{trailing_line}\n\n### English\n\n- Fixed startup failure.\n",
                    ),
                ]
            )
            with self.subTest(direct_leading=ws_name):
                self.assertTrue(release_tool._find_english_leak_in_zh_lines([leading_line]))
            with self.subTest(direct_trailing=ws_name):
                self.assertTrue(release_tool._find_english_leak_in_zh_lines([trailing_line]))

        bad_cases.extend(
            [
                ("mono_quoted_u3000", '- "Try it."\u3000修复启动失败。\n'),
                ("mono_excl_u00a0", "- Try it!\u00a0修复启动失败。\n"),
                ("mono_qmark_u202f", "- Try it?\u202f修复启动失败。\n"),
                ("mono_middle_u3000", "- 前置说明。Try it.\u3000修复启动失败。\n"),
                (
                    "bi_quoted_u3000",
                    '### 中文\n\n- "Try it."\u3000修复启动失败。\n\n### English\n\n- Fixed startup failure.\n',
                ),
            ]
        )

        for label, body in bad_cases:
            with self.subTest(bad_case=label):
                errs = release_tool.validate_changelog_body(body)
                self.assertTrue(errs, f"Expected validation error for {label}")
                with self.assertRaises(ValueError):
                    release_tool.format_release_notes(
                        base_version="0.2.0",
                        release_version="0.2.0",
                        is_prerelease=False,
                        changelog_body=body,
                    )

        good_cases = [
            ("mono_benign_eg_u3000", "- macOS / npm（e.g.\u3000Node.js）修复启动失败。\n"),
            ("mono_benign_proper_u00a0", "- GitHub Actions / Paseo Fleet.\u00a0修复启动失败。\n"),
            ("mono_benign_url_u202f", "- 详见 https://docs.example.com.\u202f修复启动失败。\n"),
            ("mono_benign_code_tab", "- 使用 `Try it.`\t完成验证。\n"),
            (
                "bi_benign_unicode_ws",
                "### 中文\n\n"
                "- macOS / npm（e.g.\u3000Node.js）修复启动失败。\n"
                "- GitHub Actions / Paseo Fleet.\u00a0支持多机同步。\n"
                "- 详见 https://docs.example.com.\u202f升级至 v1.2.3。\n\n"
                "### English\n\n"
                "- Fixed startup failure on macOS / npm (e.g. Node.js).\n"
                "- Added multi-device sync for GitHub Actions / Paseo Fleet.\n"
                "- See https://docs.example.com. Upgrade to v1.2.3.\n",
            ),
        ]
        for label, body in good_cases:
            with self.subTest(good_case=label):
                self.assertEqual(release_tool.validate_changelog_body(body), [])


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

    def test_commonmark_fences_mermaid_shapes_badges_url_encoding_and_js_lexing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "docs" / "assets").mkdir(parents=True)
            (repo / "docs" / "assets" / "arch diagram.svg").write_text("<svg/>", encoding="utf-8")
            (repo / "docs" / "assets" / "架构.svg").write_text("<svg/>", encoding="utf-8")
            (repo / "docs" / "assets" / "hero.png").write_bytes(b"\x89PNG\r\n" + (b"\0" * (260 * 1024)))
            (repo / ".gitattributes").write_text("docs export-ignore\n", encoding="utf-8")

            # UTF-8 BOM + ``` inside Python string + inline `<details>` + HTML comment + cylinder/stadium Mermaid + linked badge
            (repo / "README.md").write_bytes(
                (
                    "\ufeff# Flagship\n\n"
                    "**English** · [简体中文](README_zh.md)\n\n"
                    "[![Architecture](docs/assets/arch%20diagram.svg)](<docs/assets/arch diagram.svg> \"Diagram\")\n"
                    "![CJK](docs/assets/%E6%9E%B6%E6%9E%84.svg?v=1#top)\n"
                    '<a href="docs/index.html">Studio</a> · <a href="//cdn.example.com/pkg.js">CDN</a>\n\n'
                    "Inline `<details>` and `[fake](missing.md)` must not trigger errors.\n"
                    "<!-- <details> [commented](nope.md) <a href=\"nope.html\">x</a> -->\n\n"
                    "```python\n"
                    'fence_in_str = "```"\n'
                    'js_in_str = "```mermaid\\ninvalid\\n```"\n'
                    "# [uninverted](does_not_exist.md) <details>\n"
                    "```\n\n"
                    "````markdown\n"
                    "```\n"
                    "[nested_fence](does_not_exist_2.md)\n"
                    "<details>\n"
                    "```\n"
                    "````\n\n"
                    "```mermaid\n"
                    "flowchart LR\n"
                    "  db[(PostgreSQL)] --> primary[(\"Database (Primary)\")]\n"
                    "  primary --> st([Stadium]) --> sub[[Worker]] --> cir((Hub))\n"
                    "```\n"
                ).encode("utf-8")
            )
            (repo / "README_zh.md").write_text(
                "# 旗舰项目\n\n[English](README.md) · **简体中文**\n",
                encoding="utf-8",
            )
            long_padding = "const step = 1;\n" * 30  # > 450 chars between `try {` and `localStorage`
            (repo / "docs" / "index.html").write_text(
                "<!DOCTYPE html><html><head>"
                '<link rel="icon" href="assets/arch%20diagram.svg" />'
                "<style>"
                "body { font-synthesis: none; } "
                'html[lang="zh-CN"] .hero h1 { font-weight: 700; letter-spacing: 0.01em; }'
                "</style></head><body>"
                '<!-- <a href="nonexistent.html">old</a> <p data-i18n="commented_key">x</p> -->'
                '<a href="../README.md">Docs</a>'
                '<a href="//example.com/ mirror">Protocol-relative</a>'
                '<img src="assets/hero.png" />'
                '<h1 data-i18n="hero_title">Hello</h1>'
                "<script>\n"
                '// const I18N = { en: { ghost: "1" }, zh: {} };\n'
                "/* zh: { broken_comment_locale: 'x' } */\n"
                "const I18N = {\n"
                "  // zh: { commented_out: '1' },\n"
                '  en: { hero_title: "Uses localStorage safely" },\n'
                '  zh: { hero_title: "安全使用 localStorage" }\n'
                "};\n"
                "function loadPref() {\n"
                "  // localStorage.getItem('commented');\n"
                "  try {\n"
                f"{long_padding}"
                "    return window.localStorage.getItem('lang');\n"
                "  } catch (err) {\n"
                "    return 'en';\n"
                "  }\n"
                "}\n"
                "</script></body></html>\n",
                encoding="utf-8",
            )
            res = verify_showcase.verify_repository_showcase(repo, require_docs_site=True)
            self.assertTrue(res["ok"], f"Unexpected errors: {res['errors']}")

    def test_catches_traversal_root_relative_symlinks_missing_gitattributes_and_adjacent_try_bypass(self) -> None:
        fine_pat = "github" + "_pat_" + ("Q" * 24)
        aws_key = "AK" + "IA" + ("9" * 16)
        win_home = "C:\\" + "Users\\alice\\secret\\"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside_secret = base / "outside_secret.md"
            outside_secret.write_text("outside\n", encoding="utf-8")

            repo = base / "nested" / "repo"
            (repo / "docs" / "assets").mkdir(parents=True)
            # Large asset with NO .gitattributes file at all
            (repo / "docs" / "assets" / "walkthrough.mp4").write_bytes(b"\0" * (270 * 1024))
            (repo / "docs" / "assets" / "badge.svg").write_text("<svg/>", encoding="utf-8")
            (repo / "docs" / "assets" / "ext_link.svg").symlink_to(outside_secret)

            # ../../outside_secret.md exists on disk outside repo_root, MUST still be rejected!
            (repo / "README.md").write_text(
                "# Demo\n\n"
                "[escape](../../outside_secret.md)\n"
                "[rootrel](/docs/assets/badge.svg)\n"
                "[![Badge](docs/assets/badge.svg)](missing_badge_target.md)\n"
                f"Token {fine_pat} and {aws_key} at {win_home}\n",
                encoding="utf-8",
            )
            (repo / "README_zh.md").symlink_to(outside_secret)
            (repo / "docs" / "index.html").write_text(
                "<!DOCTYPE html><html><head>"
                '<link rel="stylesheet" href="missing.css" />'
                "</head><body>"
                '<a href="../../../outside_secret.md">Escape</a>'
                '<img src="/assets/badge.svg" />'
                "<script>"
                "try { Math.random(); } catch (e) {} "
                "const leaked = localStorage.getItem('theme');"
                "</script></body></html>\n",
                encoding="utf-8",
            )

            res = verify_showcase.verify_repository_showcase(repo, require_docs_site=True)
            self.assertFalse(res["ok"])
            by_rule_path = [(e["rule"], e["path"]) for e in res["errors"]]
            rules = {r for r, _ in by_rule_path}

            self.assertIn("missing_assets_export_ignore", rules)
            self.assertIn("privacy_secret_token", rules)
            self.assertIn("privacy_home_path", rules)
            self.assertIn("unguarded_local_storage", rules)
            self.assertIn(("symlink_target", "README_zh.md"), by_rule_path)
            self.assertIn(("symlink_target", "docs/assets/ext_link.svg"), by_rule_path)
            self.assertIn(("broken_asset_path", "docs/index.html"), by_rule_path)
            self.assertIn(("broken_relative_link", "docs/index.html"), by_rule_path)

            readme_broken = [
                e["message"]
                for e in res["errors"]
                if e["rule"] == "broken_relative_link" and e["path"] == "README.md"
            ]
            self.assertEqual(len(readme_broken), 3, f"Expected 3 broken links in README.md, got: {readme_broken}")

    def test_cli_runs_cleanly_on_this_repository(self) -> None:
        script = REPO_ROOT / "skills" / "oss-showcase" / "scripts" / "verify_showcase.py"
        res = subprocess.run(
            [sys.executable, str(script), "--repo", str(REPO_ROOT), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])

    def test_frozen_i18n_js_regex_prose_attrs_and_indented_mermaid_html_hazards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clean_repo = base / "clean"
            (clean_repo / "docs").mkdir(parents=True)
            (clean_repo / ".gitattributes").write_text("docs export-ignore\n", encoding="utf-8")
            (clean_repo / "README.md").write_text(
                "# App\n\n**English** · [简体中文](README_zh.md)\n",
                encoding="utf-8",
            )
            (clean_repo / "README_zh.md").write_text(
                "# 应用\n\n[English](README.md) · **简体中文**\n",
                encoding="utf-8",
            )
            (clean_repo / "docs" / "index.html").write_text(
                "<!DOCTYPE html><html><head><style>"
                "body { font-synthesis: none; } "
                'html[lang="zh-CN"] .hero h1 { font-weight: 700; letter-spacing: 0.01em; }'
                "</style></head><body>"
                '<h1 data-i18n="hero_title">Hi</h1>'
                '<p>Set src="virtual:main" and href="virtual:doc" in config.</p>'
                "<script>\n"
                'const I18N = Object.freeze({ en: { hero_title: "Hi" }, zh: { hero_title: "你好" } });\n'
                "function readStore() {\n"
                "  try {\n"
                "    const r1 = /[{]/g; const r2 = /`/g;\n"
                "    void [r1, r2];\n"
                '    return window.localStorage.getItem("k");\n'
                "  } catch {\n"
                "    return null;\n"
                "  }\n"
                "}\n"
                "</script></body></html>\n",
                encoding="utf-8",
            )
            ok_res = verify_showcase.verify_repository_showcase(clean_repo, require_docs_site=True)
            self.assertTrue(ok_res["ok"], f"Unexpected errors: {ok_res['errors']}")

            bad_repo = base / "bad"
            bad_repo.mkdir()
            (bad_repo / "README.md").write_text(
                "# Bad\n\n**English** · [简体中文](README_zh.md)\n\n"
                "<!-- TODO: fill before launch -->\n"
                '<a title="A -> B" href="missing.md">x</a>\n\n'
                "- item\n\n"
                "  ```mermaid\n"
                "  flowchart TD\n"
                "    A(Rounded (Unquoted)) --> B[Done]\n"
                "  ```\n",
                encoding="utf-8",
            )
            (bad_repo / "README_zh.md").write_text(
                "# 坏示例\n\n[English](README.md) · **简体中文**\n",
                encoding="utf-8",
            )
            bad_res = verify_showcase.verify_repository_showcase(bad_repo, require_docs_site=False)
            self.assertFalse(bad_res["ok"])
            bad_rules = {e["rule"] for e in bad_res["errors"]}
            self.assertIn("unfinished_placeholder", bad_rules)
            self.assertIn("broken_relative_link", bad_rules)
            self.assertIn("unquoted_mermaid_label", bad_rules)

    def _run_showcase_cli_json(self, argv: list[str]) -> tuple[int, dict[str, object]]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = verify_showcase.main(argv)
        return rc, json.loads(buf.getvalue())

    def test_release_notes_cli_blocks_legacy_mixed_shell_and_passes_clean_locales(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Exact legacy bad format: English What's Changed + Chinese body/install + ### Multi-device Try (3 EN) + English Verification
            legacy_bad = base / "legacy-mixed-notes.md"
            legacy_bad.write_text(
                "## What's Changed in 0.2.0\n\n"
                "### 新增\n"
                "- 支持多机自动同步配置。\n\n"
                "### 安装\n"
                "```bash\n"
                "paseo plugin install example/demo\n"
                "```\n\n"
                "### Multi-device Try\n"
                "- Install on desktop A.\n"
                "- Run sync on laptop B.\n"
                "- Verify status on server C.\n\n"
                "## Verification\n\n"
                "- Verify the downloaded archive against `demo-0.2.0.zip.sha256`.\n"
                "- Full release history: [CHANGELOG.md](https://github.com/example/demo/blob/v0.2.0/CHANGELOG.md).\n",
                encoding="utf-8",
            )
            rc_bad, res_bad = self._run_showcase_cli_json(["--release-notes", str(legacy_bad), "--json"])
            self.assertEqual(rc_bad, 1)
            self.assertFalse(res_bad["ok"])
            self.assertIn("mixed_language_release_notes", {e["rule"] for e in res_bad["errors"]})

            # 2. Notes-only CLI passes without any README.md or docs/index.html for en, zh, and bilingual
            samples = [
                ("en", "## What's Changed in 0.2.0\n\n- Added standalone release notes verification.\n\n## Verification\n\n- Full release history: [CHANGELOG.md](https://github.com/example/demo/blob/v0.2.0/CHANGELOG.md).\n"),
                ("zh", "> [!WARNING]\n> 本版本为**预发布候选版**（`v0.2.0-rc.1`），用于正式发布前验证。\n\n## 0.2.0-rc.1 更新内容\n\n- 支持 **Paseo Fleet** 与 GitHub Actions，运行 `paseo status` 验证。\n\n```bash\n# Install on desktop A\npython3 scripts/install.py --lang zh-CN\n```\n\n## 校验与历史\n\n- 请使用 `demo-0.2.0-rc.1.zip.sha256` 校验压缩包。\n"),
                ("bilingual", "## 0.2.0\n\n### 中文\n\n#### 0.2.0 更新内容\n\n- 新增发布页验收门禁。\n\n### English\n\n#### What's Changed in 0.2.0\n\n- Added release-page showcase gate.\n"),
            ]
            for expected_locale, text in samples:
                p = base / f"clean-{expected_locale}.md"
                p.write_text(text, encoding="utf-8")
                rc, res = self._run_showcase_cli_json(["--release-notes", str(p), "--json"])
                self.assertEqual(rc, 0, f"Expected pass for {expected_locale}: {res}")
                self.assertEqual(res["locale"], expected_locale)
                self.assertEqual(res["mode"], "release-notes")

            # 3. Reject invalid CLI combinations
            rc_combo, res_combo = self._run_showcase_cli_json([
                "--release-notes", str(base / "clean-en.md"), "--require-docs-site", "--json",
            ])
            self.assertEqual(rc_combo, 1)
            self.assertIn("invalid_cli_combination", {e["rule"] for e in res_combo["errors"]})

            rc_orphan, res_orphan = self._run_showcase_cli_json(["--expect-sha256", "a" * 64, "--json"])
            self.assertEqual(rc_orphan, 1)
            self.assertIn("invalid_cli_combination", {e["rule"] for e in res_orphan["errors"]})

            # 4. Anti-tamper --expect-sha256 & --match-file checks
            en_file = base / "clean-en.md"
            _, en_res = self._run_showcase_cli_json(["--release-notes", str(en_file), "--json"])
            expected_sha = str(en_res["sha256"])
            self.assertEqual(len(expected_sha), 64)
            rc_sha_ok, _ = self._run_showcase_cli_json([
                "--release-notes", str(en_file), "--expect-sha256", expected_sha, "--json",
            ])
            self.assertEqual(rc_sha_ok, 0)

            rc_sha_bad, res_sha_bad = self._run_showcase_cli_json([
                "--release-notes", str(en_file), "--expect-sha256", "0" * 64, "--json",
            ])
            self.assertEqual(rc_sha_bad, 1)
            self.assertIn("release_notes_sha256_mismatch", {e["rule"] for e in res_sha_bad["errors"]})

            rc_sha_inv, res_sha_inv = self._run_showcase_cli_json([
                "--release-notes", str(en_file), "--expect-sha256", "not-a-sha", "--json",
            ])
            self.assertEqual(rc_sha_inv, 1)
            self.assertIn("invalid_expected_sha256", {e["rule"] for e in res_sha_inv["errors"]})

            crlf_copy = base / "clean-en-crlf.md"
            crlf_copy.write_bytes(en_file.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
            rc_match_ok, _ = self._run_showcase_cli_json([
                "--release-notes", str(crlf_copy), "--match-file", str(en_file), "--json",
            ])
            self.assertEqual(rc_match_ok, 0)

            drifted = base / "drifted.md"
            drifted.write_text(en_file.read_text(encoding="utf-8") + "- Extra unreviewed line.\n", encoding="utf-8")
            rc_match_bad, res_match_bad = self._run_showcase_cli_json([
                "--release-notes", str(drifted), "--match-file", str(en_file), "--json",
            ])
            self.assertEqual(rc_match_bad, 1)
            self.assertIn("release_notes_content_mismatch", {e["rule"] for e in res_match_bad["errors"]})

    def test_release_notes_cli_counterexamples_hygiene_and_bilingual_symmetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            missing = base / "does-not-exist.md"
            self.assertEqual(verify_showcase.verify_release_notes_file(missing)["errors"][0]["rule"], "missing_release_notes")

            empty = base / "empty.md"
            empty.write_text("   \n", encoding="utf-8")
            self.assertEqual(verify_showcase.verify_release_notes_file(empty)["errors"][0]["rule"], "empty_release_notes")

            bad_utf8 = base / "bad-utf8.md"
            bad_utf8.write_bytes(b"\xff\xfe\x00")
            self.assertEqual(verify_showcase.verify_release_notes_file(bad_utf8)["errors"][0]["rule"], "unreadable_release_notes")

            target = base / "real.md"
            target.write_text("## 0.1.0\n\n- Ok.\n", encoding="utf-8")
            sym = base / "link.md"
            sym.symlink_to(target)
            self.assertEqual(verify_showcase.verify_release_notes_file(sym)["errors"][0]["rule"], "symlink_target")

            bad_cases = [
                ("relative_link", "## What's Changed in 0.2.0\n\n- See [CHANGELOG.md](CHANGELOG.md).\n", "relative_link_in_release_notes"),
                ("placeholder", "## What's Changed in 0.2.0\n\n- TBD: fill later.\n", "unfinished_placeholder"),
                ("privacy", "## What's Changed in 0.2.0\n\n- Built at /" + "home/alice/project on 192.168" + ".1.9.\n", "privacy_home_path"),
                ("details", "## What's Changed in 0.2.0\n\n- Added feature.\n\n<details><summary>More</summary>\n", "unbalanced_details_tag"),
                ("no_bullets", "## What's Changed in 0.2.0\n\nJust a paragraph without any bullet.\n", "missing_release_notes_bullets"),
                ("asymmetric_warn", "## 0.2.0-rc.1\n\n### 中文\n\n> [!WARNING]\n> 本版本为预发布候选版。\n\n- 新增功能。\n\n### English\n\n- Added feature.\n", "bilingual_warning_mismatch"),
                ("mixed_level", "## 中文\n\n- 新增功能。\n\n### English\n\n- Added feature.\n", "inconsistent_bilingual_heading_level"),
                ("outer_shell", "## What's Changed in 0.2.0\n\n### 中文\n\n- 新增功能。\n\n### English\n\n- Added feature.\n\n## Verification\n\n- Verify archive.\n", "unpartitioned_release_notes_content"),
                ("count_mismatch", "## 0.2.0\n\n### 中文\n\n- 一。\n- 二。\n\n### English\n\n- One.\n", "bilingual_item_count_mismatch"),
                ("cjk_visible_label_in_en", "## 0.2.0\n\n### 中文\n\n- 阅读 [指南](https://docs.example.com/guide)。\n\n### English\n\n- Read [中文指南](https://docs.example.com/guide).\n", "mixed_language_release_notes"),
            ]
            for name, content, expected_rule in bad_cases:
                with self.subTest(case=name):
                    p = base / f"{name}.md"
                    p.write_text(content, encoding="utf-8")
                    res = verify_showcase.verify_release_notes_file(p)
                    self.assertFalse(res["ok"], f"Expected failure for {name}")
                    self.assertIn(expected_rule, {e["rule"] for e in res["errors"]})

            # Chained release_tool -> verify_showcase regression: URLs with CJK/ASCII targets never distort locale detection
            chained_cases = [
                ("en", "- Read [guide](https://docs.example.com/指南).\n"),
                ("en", "- See https://docs.example.com/指南 and <https://docs.example.com/安装>.\n"),
                ("zh", "- 阅读 [指南](https://docs.example.com/getting-started) 与 https://docs.example.com/what-is-changed。\n"),
                (
                    "bilingual",
                    "### 中文\n\n- 阅读 [指南](https://docs.example.com/getting-started)。\n\n"
                    "### English\n\n- Read [guide](https://docs.example.com/指南).\n",
                ),
            ]
            for idx, (exp_locale, cl_body) in enumerate(chained_cases):
                with self.subTest(chained=idx, expected_locale=exp_locale):
                    self.assertEqual(release_tool.validate_changelog_body(cl_body), [])
                    rendered = release_tool.format_release_notes(
                        base_version="0.2.0",
                        release_version="0.2.0",
                        is_prerelease=False,
                        changelog_body=cl_body,
                        archive_prefix="demo",
                        repo_slug="example/demo",
                        tag="v0.2.0",
                    )
                    out_p = base / f"chained-url-{idx}.md"
                    out_p.write_text(rendered, encoding="utf-8")
                    rc_c, res_c = self._run_showcase_cli_json(["--release-notes", str(out_p), "--json"])
                    self.assertEqual(rc_c, 0, f"Unexpected failure for {exp_locale}: {res_c}")
                    self.assertEqual(res_c["locale"], exp_locale)

    def test_offline_vendored_scripts_standalone_and_simulated_ci_publish_gate(self) -> None:
        rt_src = REPO_ROOT / "skills" / "release-engineering" / "scripts" / "release_tool.py"
        vs_src = REPO_ROOT / "skills" / "oss-showcase" / "scripts" / "verify_showcase.py"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Legacy single-script offline repo (ONLY release_tool.py)
            legacy_rt_repo = base / "legacy-rt-only"
            (legacy_rt_repo / "scripts").mkdir(parents=True)
            shutil.copy2(rt_src, legacy_rt_repo / "scripts" / "release_tool.py")
            (legacy_rt_repo / "VERSION").write_text("0.1.0\n", encoding="utf-8")
            (legacy_rt_repo / "CHANGELOG.md").write_text("# Changelog\n\n## 0.1.0 - 2026-12-15\n\n- Initial release.\n", encoding="utf-8")
            notes_only_rt = base / "legacy-rt-notes.md"
            proc_rt = subprocess.run(
                [sys.executable, "-B", str(legacy_rt_repo / "scripts" / "release_tool.py"),
                 "verify", "--repo", str(legacy_rt_repo), "--tag", "v0.1.0", "--write-notes", str(notes_only_rt)],
                cwd=legacy_rt_repo, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_rt.returncode, 0, proc_rt.stderr)
            self.assertTrue(notes_only_rt.is_file())

            # 2. Standalone single-script offline dir (ONLY verify_showcase.py, no README.md)
            legacy_vs_dir = base / "legacy-vs-only"
            (legacy_vs_dir / "scripts").mkdir(parents=True)
            shutil.copy2(vs_src, legacy_vs_dir / "scripts" / "verify_showcase.py")
            proc_vs = subprocess.run(
                [sys.executable, "-B", str(legacy_vs_dir / "scripts" / "verify_showcase.py"),
                 "--release-notes", str(notes_only_rt)],
                cwd=legacy_vs_dir, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_vs.returncode, 0, proc_vs.stderr)

            # 3. Mode A dual-script offline repo + simulated CI publish gate (zero writes on fail; new/rerun/prerelease + body read-back)
            dual_repo = base / "dual-vendor-repo"
            (dual_repo / "scripts").mkdir(parents=True)
            shutil.copy2(rt_src, dual_repo / "scripts" / "release_tool.py")
            shutil.copy2(vs_src, dual_repo / "scripts" / "verify_showcase.py")
            (dual_repo / "VERSION").write_text("0.2.0\n", encoding="utf-8")
            (dual_repo / "release.config.json").write_text(
                json.dumps({
                    "projectName": "Offline App",
                    "repoSlug": "example/offline-app",
                    "archivePrefix": "offline-app",
                    "changelog": "CHANGELOG.md",
                    "prereleaseMode": "tag-only",
                    "versionFiles": [{"path": "VERSION", "type": "raw"}],
                }),
                encoding="utf-8",
            )
            (dual_repo / "CHANGELOG.md").write_text(
                "# Changelog\n\n## 0.2.0 - 2026-12-15\n\n"
                "### 中文\n\n- 支持离线双脚本发布验收。\n\n"
                "### English\n\n- Added offline dual-script release-page verification.\n",
                encoding="utf-8",
            )

            gh_log = base / "gh-calls.log"
            gh_state = base / "gh-releases.json"
            gh_state.write_text("{}", encoding="utf-8")

            def run_publish_sim(tag: str, notes_file: Path, *, tamper_notes: str = "") -> tuple[int, list[str]]:
                gh_log.write_text("", encoding="utf-8")
                proc_v = subprocess.run(
                    [sys.executable, "-B", str(dual_repo / "scripts" / "release_tool.py"),
                     "verify", "--repo", str(dual_repo), "--tag", tag, "--write-notes", str(notes_file)],
                    cwd=dual_repo, capture_output=True, text=True, check=False,
                )
                if proc_v.returncode != 0:
                    return proc_v.returncode, []
                if tamper_notes:
                    notes_file.write_text(tamper_notes, encoding="utf-8")
                proc_gate = subprocess.run(
                    [sys.executable, "-B", str(dual_repo / "scripts" / "verify_showcase.py"),
                     "--release-notes", str(notes_file)],
                    cwd=dual_repo, capture_output=True, text=True, check=False,
                )
                if proc_gate.returncode != 0:
                    return proc_gate.returncode, [ln for ln in gh_log.read_text(encoding="utf-8").splitlines() if ln]

                state = json.loads(gh_state.read_text(encoding="utf-8"))
                calls: list[str] = []
                is_pre = "-rc." in tag
                if tag in state:
                    calls.append(f"upload {tag} --clobber")
                    calls.append(f"edit {tag} --draft=false --notes-file {notes_file} {'--prerelease' if is_pre else '--prerelease=false'}")
                else:
                    calls.append(f"create {tag} --verify-tag --notes-file {notes_file} {'--prerelease' if is_pre else '--latest'}")
                state[tag] = {"body": notes_file.read_text(encoding="utf-8"), "isPrerelease": is_pre}
                gh_state.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                gh_log.write_text("\n".join(calls) + "\n", encoding="utf-8")

                readback = base / f"readback-{tag}.md"
                readback.write_text(state[tag]["body"], encoding="utf-8")
                proc_rb = subprocess.run(
                    [sys.executable, "-B", str(dual_repo / "scripts" / "verify_showcase.py"),
                     "--release-notes", str(readback), "--match-file", str(notes_file)],
                    cwd=dual_repo, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc_rb.returncode, 0, proc_rb.stderr)
                return 0, calls

            # Failure blocks ALL writes (0 gh calls!)
            rc_fail, calls_fail = run_publish_sim(
                "v0.2.0", base / "tampered.md",
                tamper_notes="## What's Changed in 0.2.0\n\n### 新增\n- 中文。\n\n### Multi-device Try\n- Install on desktop A.\n",
            )
            self.assertEqual(rc_fail, 1)
            self.assertEqual(calls_fail, [])

            # New pre-release, new stable release, and rerun of stable release (without --latest)
            rc_pre, calls_pre = run_publish_sim("v0.2.0-rc.1", base / "same-pre.md")
            self.assertEqual(rc_pre, 0)
            self.assertTrue(calls_pre[0].startswith("create v0.2.0-rc.1") and "--prerelease" in calls_pre[0])

            rc_new, calls_new = run_publish_sim("v0.2.0", base / "same-stable.md")
            self.assertEqual(rc_new, 0)
            self.assertTrue(calls_new[0].startswith("create v0.2.0") and "--latest" in calls_new[0])

            rc_rerun, calls_rerun = run_publish_sim("v0.2.0", base / "same-stable.md")
            self.assertEqual(rc_rerun, 0)
            self.assertEqual(calls_rerun[0], "upload v0.2.0 --clobber")
            self.assertIn("--draft=false", calls_rerun[1])
            self.assertNotIn("--latest", calls_rerun[1])


class BranchRulesEngineTest(unittest.TestCase):
    def _write_governance_baseline(self, repo: Path) -> None:
        (repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
        for rel in ("AGENTS.md", "CONTRIBUTING.md", "SECURITY.md", ".editorconfig", ".gitattributes"):
            (repo / rel).write_text(f"# {rel}\n", encoding="utf-8")
        (repo / ".github" / "CODEOWNERS").write_text("* @acme-admin\n", encoding="utf-8")
        (repo / ".github" / "dependabot.yml").write_text(
            'version: 2\nupdates:\n  - package-ecosystem: "github-actions"\n    directory: "/"\n    schedule:\n      interval: "weekly"\n',
            encoding="utf-8",
        )

    def test_parse_git_remote_url_across_providers(self) -> None:
        gh_https = sync_branch_rules.parse_git_remote_url("https://github.com/acme/widget.git")
        self.assertEqual(gh_https["provider"], "github")
        self.assertEqual(gh_https["repoSlug"], "acme/widget")

        gh_ssh = sync_branch_rules.parse_git_remote_url("git@github.com:acme/widget.git")
        self.assertEqual(gh_ssh["provider"], "github")
        self.assertEqual(gh_ssh["repoSlug"], "acme/widget")

        gh_ssh_port = sync_branch_rules.parse_git_remote_url("ssh://git@github.com:22/acme/widget.git")
        self.assertEqual(gh_ssh_port["provider"], "github")
        self.assertEqual(gh_ssh_port["repoSlug"], "acme/widget")

        gl = sync_branch_rules.parse_git_remote_url("git@gitlab.com:org/team/service.git")
        self.assertEqual(gl["provider"], "gitlab")
        self.assertEqual(gl["repoSlug"], "org/team/service")

        cb = sync_branch_rules.parse_git_remote_url("https://codeberg.org/dev/tool.git")
        self.assertEqual(cb["provider"], "gitea")
        self.assertEqual(cb["repoSlug"], "dev/tool")

        custom = sync_branch_rules.parse_git_remote_url("https://git.example.com/team/core.git")
        self.assertEqual(custom["provider"], "other")
        self.assertEqual(custom["repoSlug"], "team/core")

        gh_git_plus_https = sync_branch_rules.parse_git_remote_url("git+https://tok@github.com/acme/widget.git")
        self.assertEqual(gh_git_plus_https["provider"], "github")
        self.assertEqual(gh_git_plus_https["repoSlug"], "acme/widget")
        self.assertNotIn("tok@", gh_git_plus_https["remoteUrl"])

        gh_git_plus_ssh = sync_branch_rules.parse_git_remote_url("git+ssh://git@github.com:22/acme/widget.git")
        self.assertEqual(gh_git_plus_ssh["provider"], "github")
        self.assertEqual(gh_git_plus_ssh["repoSlug"], "acme/widget")

        gh_git_proto = sync_branch_rules.parse_git_remote_url("git://github.com/acme/widget.git")
        self.assertEqual(gh_git_proto["provider"], "github")
        self.assertEqual(gh_git_proto["repoSlug"], "acme/widget")

        empty = sync_branch_rules.parse_git_remote_url("")
        self.assertEqual(empty["provider"], "none")
        self.assertEqual(empty["repoSlug"], "")

    def test_audit_catches_supply_chain_and_release_hazards_and_supports_indentless_yaml(self) -> None:
        pinned_checkout = "actions/checkout@" + ("a" * 40)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "dependabot.yml").write_text(
                'version: 2\nupdates:\n  - package-ecosystem: "npm"\n    directory: "/"\n',
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "insecure.yml").write_text(
                "name: Insecure\n"
                "on: [push, pull_request]\n"
                "jobs:\n"
                "  build:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - uses: actions/checkout@v4\n",
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "release.yml").write_text(
                "name: Release\n"
                "on:\n"
                "  push:\n"
                "    tags:\n"
                "    - v*\n"
                "permissions:\n"
                "  contents: read\n"
                "concurrency:\n"
                "  group: release-${{ github.ref }}\n"
                "  cancel-in-progress: true\n"
                "jobs:\n"
                "  publish:\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 20\n"
                "    steps:\n"
                f"      - uses: {pinned_checkout}\n"
                "        with:\n"
                "          persist-credentials: false\n",
                encoding="utf-8",
            )

            bad_report = sync_branch_rules.audit_repository_hardening(repo)
            self.assertFalse(bad_report["ok"])
            rules = {item["rule"] for item in bad_report["findings"]}
            self.assertIn("missing_governance_file", rules)
            self.assertIn("missing_least_privilege_permissions", rules)
            self.assertIn("unpinned_github_action", rules)
            self.assertIn("checkout_persist_credentials", rules)
            self.assertIn("missing_job_timeout", rules)
            self.assertIn("unsafe_release_cancel_in_progress", rules)
            self.assertIn("missing_dependabot_github_actions", rules)

        with tempfile.TemporaryDirectory() as tmp_clean:
            clean_repo = Path(tmp_clean)
            init_git_repo(clean_repo)
            self._write_governance_baseline(clean_repo)
            (clean_repo / ".github" / "workflows" / "ci.yml").write_text(
                "name: Clean CI\n"
                "on:\n"
                "- push\n"
                "- pull_request\n"
                "permissions: {}\n"
                "jobs:\n"
                "  verify:\n"
                "    name: Verify Suite\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 10\n"
                "    steps:\n"
                "    - name: Checkout\n"
                f"      uses: {pinned_checkout}\n"
                "      with:\n"
                "        persist-credentials: false\n"
                "    - uses: ./.github/actions/local-helper\n"
                "    - uses: docker://alpine:3.20\n",
                encoding="utf-8",
            )
            clean_report = sync_branch_rules.audit_repository_hardening(clean_repo)
            self.assertTrue(clean_report["ok"], f"Unexpected findings: {clean_report['findings']}")
            self.assertEqual([c["name"] for c in clean_report["candidateRequiredChecks"]], ["Verify Suite"])

    def test_anti_deadlock_required_check_selection(self) -> None:
        pinned_checkout = "actions/checkout@" + ("b" * 40)
        common_job = (
            "permissions:\n  contents: read\n"
            "jobs:\n"
            "  job1:\n"
            "    name: {job_name}\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            f"      - uses: {pinned_checkout}\n"
            "        with:\n"
            "          persist-credentials: false\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            self._write_governance_baseline(repo)

            (repo / ".github" / "workflows" / "ci.yml").write_text(
                "name: Main CI\non:\n  push:\n    branches: [main]\n  pull_request:\n    branches: [main]\n"
                + common_job.format(job_name="Core Verification"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "release.yml").write_text(
                "name: Release\non:\n  push:\n    tags: ['v*']\n"
                + common_job.format(job_name="Release Gate"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "docs.yml").write_text(
                "name: Docs\non:\n  pull_request:\n    paths:\n      - 'docs/**'\n"
                + common_job.format(job_name="Docs Check"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "dev.yml").write_text(
                "name: Dev\non:\n  pull_request:\n    branches: [develop]\n"
                + common_job.format(job_name="Dev Branch Check"),
                encoding="utf-8",
            )

            report = sync_branch_rules.audit_repository_hardening(repo)
            self.assertTrue(report["ok"], f"Unexpected findings: {report['findings']}")
            self.assertEqual(
                [c["name"] for c in report["candidateRequiredChecks"]],
                ["Core Verification"],
            )
            excluded_paths = {item["workflow"] for item in report["excludedWorkflows"]}
            self.assertEqual(
                excluded_paths,
                {
                    ".github/workflows/release.yml",
                    ".github/workflows/docs.yml",
                    ".github/workflows/dev.yml",
                },
            )

    def test_live_matrix_expansion_green_cloud_gate_and_idempotent_two_layer_rulesets(self) -> None:
        pinned_checkout = "actions/checkout@" + ("c" * 40)
        head_sha = "d" * 40
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            self._write_governance_baseline(repo)
            (repo / ".github" / "workflows" / "ci.yml").write_text(
                "name: Matrix CI\n"
                "on: [push, pull_request]\n"
                "permissions:\n  contents: read\n"
                "jobs:\n"
                "  test:\n"
                "    name: Test (${{ matrix.os }})\n"
                "    runs-on: ${{ matrix.os }}\n"
                "    timeout-minutes: 15\n"
                "    strategy:\n"
                "      matrix:\n"
                "        os: [ubuntu-latest, windows-latest]\n"
                "    steps:\n"
                f"      - uses: {pinned_checkout}\n"
                "        with:\n"
                "          persist-credentials: false\n",
                encoding="utf-8",
            )
            report = sync_branch_rules.audit_repository_hardening(repo)
            self.assertTrue(report["ok"])
            self.assertTrue(report["candidateRequiredChecks"][0]["needsLiveMatrixExpansion"])

            stored_rulesets: list[dict] = []
            windows_conclusion = "failure"

            def fake_github_api(method: str, path: str, *, token: str = "", api_base: str = "", payload=None):
                if path.startswith(f"/repos/acme/widget/commits/{head_sha}/check-runs"):
                    return 200, {
                        "check_runs": [
                            {
                                "name": "Test (ubuntu-latest)",
                                "status": "completed",
                                "conclusion": "success",
                                "app": {"id": 15368},
                            },
                            {
                                "name": "Test (windows-latest)",
                                "status": "completed",
                                "conclusion": windows_conclusion,
                                "app": {"id": 15368},
                            },
                            {
                                "name": "Dependabot",
                                "status": "completed",
                                "conclusion": "success",
                                "app": {"id": 29110},
                            },
                            {
                                "name": "deploy",
                                "status": "completed",
                                "conclusion": "success",
                                "app": {"id": 15368},
                            },
                        ]
                    }
                if path.startswith("/repos/acme/widget/actions/runs?"):
                    return 200, {"workflow_runs": [{"id": 501, "path": ".github/workflows/ci.yml"}]}
                if path.startswith("/repos/acme/widget/actions/runs/501/jobs"):
                    return 200, {
                        "jobs": [
                            {"name": "Test (ubuntu-latest)"},
                            {"name": "Test (windows-latest)"},
                            {"name": "pages-build-deployment"},
                        ]
                    }
                if method == "GET" and path.startswith("/repos/acme/widget/rulesets"):
                    return 200, list(stored_rulesets)
                if method == "POST" and path == "/repos/acme/widget/rulesets":
                    created = dict(payload)
                    created["id"] = 9000 + len(stored_rulesets) + 1
                    stored_rulesets.append(created)
                    return 201, created
                if method == "PUT" and path.startswith("/repos/acme/widget/rulesets/"):
                    rid = int(path.rsplit("/", 1)[-1])
                    for idx, existing in enumerate(stored_rulesets):
                        if existing["id"] == rid:
                            updated = dict(payload)
                            updated["id"] = rid
                            stored_rulesets[idx] = updated
                            return 200, updated
                    return 404, {"message": "Not Found"}
                if method == "GET" and path == "/repos/acme/widget/rules/branches/main":
                    return 200, [
                        {"type": "deletion"},
                        {"type": "non_fast_forward"},
                        {"type": "pull_request"},
                        {"type": "required_status_checks"},
                    ]
                return 500, {"message": f"Unhandled {method} {path}"}

            # 1. Refuses to lock when Windows check-run failed on HEAD
            blocked = sync_branch_rules.apply_github_rulesets(
                repo_slug="acme/widget",
                default_branch="main",
                ref=head_sha,
                mode="solo",
                audit_report=report,
                token="tok",
                api_caller=fake_github_api,
            )
            self.assertFalse(blocked["ok"])
            self.assertFalse(blocked["applied"])
            self.assertIn("Test (windows-latest)", blocked["error"])
            self.assertEqual(len(stored_rulesets), 0)

            # 2. Once cloud CI is green, solo mode creates 2 layered rulesets cleanly
            windows_conclusion = "success"
            created_res = sync_branch_rules.apply_github_rulesets(
                repo_slug="acme/widget",
                default_branch="main",
                ref=head_sha,
                mode="solo",
                audit_report=report,
                token="tok",
                api_caller=fake_github_api,
            )
            self.assertTrue(created_res["ok"], f"Error: {created_res}")
            self.assertTrue(created_res["applied"])
            self.assertEqual(
                created_res["requiredChecks"],
                ["Test (ubuntu-latest)", "Test (windows-latest)"],
            )
            self.assertEqual([op["action"] for op in created_res["operations"]], ["created", "created"])
            self.assertEqual(len(stored_rulesets), 2)
            # Layer 1: zero bypass actors, blocks force-push & deletion even for admin
            self.assertEqual(stored_rulesets[0]["bypass_actors"], [])
            self.assertEqual([r["type"] for r in stored_rulesets[0]["rules"]], ["deletion", "non_fast_forward"])
            # Layer 2 (solo): Repository admin bypass (actor_id=5), 0 required approvals, checks pinned to app_id=15368
            self.assertEqual(stored_rulesets[1]["bypass_actors"][0]["actor_id"], 5)
            pr_params_solo = stored_rulesets[1]["rules"][0]["parameters"]
            self.assertEqual(pr_params_solo["required_approving_review_count"], 0)
            self.assertFalse(pr_params_solo["require_code_owner_review"])
            chk_params_solo = stored_rulesets[1]["rules"][1]["parameters"]
            self.assertFalse(chk_params_solo["strict_required_status_checks_policy"])
            self.assertEqual(
                chk_params_solo["required_status_checks"],
                [
                    {"context": "Test (ubuntu-latest)", "integration_id": 15368},
                    {"context": "Test (windows-latest)", "integration_id": 15368},
                ],
            )

            # 3. Re-running in team mode updates existing ruleset IDs in place (idempotent PUT, zero duplicates)
            updated_res = sync_branch_rules.apply_github_rulesets(
                repo_slug="acme/widget",
                default_branch="main",
                ref=head_sha,
                mode="team",
                audit_report=report,
                token="tok",
                api_caller=fake_github_api,
            )
            self.assertTrue(updated_res["ok"])
            self.assertEqual([op["action"] for op in updated_res["operations"]], ["updated", "updated"])
            self.assertEqual(len(stored_rulesets), 2)
            self.assertEqual(stored_rulesets[1]["bypass_actors"], [])
            pr_params_team = stored_rulesets[1]["rules"][0]["parameters"]
            self.assertEqual(pr_params_team["required_approving_review_count"], 1)
            self.assertTrue(pr_params_team["require_code_owner_review"])
            self.assertTrue(stored_rulesets[1]["rules"][1]["parameters"]["strict_required_status_checks_policy"])

    def test_graceful_fallback_and_token_redaction(self) -> None:
        synthetic_gh = "gh" + "p_" + ("Z" * 24)
        synthetic_pat = "github" + "_pat_" + ("Y" * 24)
        synthetic_gl = "gl" + "pat-" + ("W" * 16)
        raw_secret_msg = (
            f"Authorization: Bearer {synthetic_gh} / {synthetic_pat} / {synthetic_gl} "
            "at https://bot:topsecret@github.com/acme/private.git"
        )
        redacted = sync_branch_rules._redact_text(raw_secret_msg)
        self.assertNotIn(synthetic_gh, redacted)
        self.assertNotIn(synthetic_pat, redacted)
        self.assertNotIn(synthetic_gl, redacted)
        self.assertNotIn("topsecret", redacted)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            self._write_governance_baseline(repo)
            subprocess.run(
                ["git", "remote", "add", "origin", "git@gitlab.com:acme/platform.git"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sync_branch_rules.main(["apply", "--repo", str(repo), "--mode", "team", "--json"])
            self.assertEqual(rc, 0)
            gl_guide = json.loads(buf.getvalue())
            self.assertTrue(gl_guide["ok"])
            self.assertTrue(gl_guide["fallback"])
            self.assertEqual(gl_guide["provider"], "gitlab")

            # GitHub 403 (e.g. GitHub Free private repo) also degrades cleanly with ok=True & manualSteps
            report = sync_branch_rules.audit_repository_hardening(repo)

            def forbidden_api(method: str, path: str, *, token: str = "", api_base: str = "", payload=None):
                if "/check-runs" in path:
                    return 200, {"check_runs": []}
                return 403, {"message": f"Upgrade to GitHub Pro or make this repository public ({synthetic_gh})"}

            gh_fallback = sync_branch_rules.apply_github_rulesets(
                repo_slug="acme/private",
                default_branch="main",
                ref="main",
                mode="solo",
                audit_report=report,
                token="tok",
                api_caller=forbidden_api,
            )
            self.assertTrue(gh_fallback["ok"])
            self.assertTrue(gh_fallback["fallback"])
            self.assertNotIn(synthetic_gh, gh_fallback["reason"])
            self.assertEqual(len(gh_fallback["manualSteps"]), 3)

    def test_cli_audit_inspect_and_dry_run_on_this_repository(self) -> None:
        script = REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "sync_branch_rules.py"
        for subcmd in (
            ["audit", "--repo", str(REPO_ROOT), "--json"],
            ["inspect", "--repo", str(REPO_ROOT), "--json"],
            ["apply", "--repo", str(REPO_ROOT), "--dry-run", "--no-network", "--json"],
        ):
            res = subprocess.run(
                [sys.executable, "-B", str(script), *subcmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"cmd={subcmd}\nstderr={res.stderr}\nstdout={res.stdout}")
            payload = json.loads(res.stdout)
            self.assertTrue(payload["ok"], f"Payload not ok for {subcmd}: {payload}")
            if subcmd[0] == "inspect":
                check_names = [c["name"] for c in payload["candidateRequiredChecks"]]
                self.assertIn("Verify Skills, Hygiene & Gatekeeper (Linux)", check_names)
                self.assertIn("Verify Cross-Platform Installer & Release Engine (Windows)", check_names)

    def test_host_routing_numeric_scp_slug_validation_and_cleartext_rejection(self) -> None:
        # Numeric SCP org (`360/widget`) must not be eaten as a port
        scp_num = sync_branch_rules.parse_git_remote_url("git@github.com:360/widget.git")
        self.assertEqual(scp_num["provider"], "github")
        self.assertEqual(scp_num["repoSlug"], "360/widget")

        # Embedded token in remote URL is redacted in `remoteUrl`
        tok = "gh" + "s_" + ("R" * 24)
        with_cred = sync_branch_rules.parse_git_remote_url(f"https://x-access-token:{tok}@github.com/acme/app.git")
        self.assertNotIn(tok, with_cred["remoteUrl"])

        # Spoofed substring domain (`evil-github.attacker.example.com`) must NOT classify as github
        spoof = sync_branch_rules.parse_git_remote_url("https://evil-github.attacker.example.com/acme/app.git")
        self.assertEqual(spoof["provider"], "other")

        # Self-hosted GHES & GHEC route API calls to their own host, never leaking tokens to api.github.com
        ghes = sync_branch_rules.parse_git_remote_url("https://github.corp.example.com/sec/core.git")
        self.assertEqual(ghes["provider"], "github")
        self.assertEqual(
            sync_branch_rules.resolve_github_api_base(ghes["host"]),
            "https://github.corp.example.com/api/v3",
        )
        self.assertFalse(
            sync_branch_rules._api_base_matches_git_host("github.corp.example.com", "https://api.github.com")
        )
        self.assertTrue(
            sync_branch_rules._api_base_matches_git_host(
                "github.corp.example.com", "https://github.corp.example.com/api/v3"
            )
        )
        self.assertEqual(
            sync_branch_rules.resolve_github_api_base("acme.ghe.com"),
            "https://api.acme.ghe.com",
        )

        # Cleartext HTTP rejected for non-loopback hosts
        with self.assertRaises(ValueError):
            sync_branch_rules.resolve_github_api_base("github.com", "http://api.github.com")
        self.assertEqual(
            sync_branch_rules.resolve_github_api_base("github.com", "http://127.0.0.1:9000"),
            "http://127.0.0.1:9000",
        )
        st_clear, err_clear = sync_branch_rules.github_api_request(
            "GET", "/repos/acme/app/rulesets", token="secret-token", api_base="http://api.github.com"
        )
        self.assertEqual(st_clear, 0)
        self.assertIn("non-HTTPS", err_clear["message"])

        # Path-traversal repo_slugs rejected before any API call
        for bad_slug in ("", "acme", "acme/app/extra", "../../user/keys", "acme/..", "../repo", "acme/app?x=1"):
            self.assertFalse(sync_branch_rules.validate_github_repo_slug(bad_slug), f"Accepted bad slug: {bad_slug}")

    def test_yaml_parser_torture_and_cross_skill_blueprints(self) -> None:
        sha_co = "actions/checkout@" + ("1" * 40)
        sha_att = "actions/attest-build-provenance@" + ("2" * 40)
        sha_cfg = "actions/configure-pages@" + ("3" * 40)
        sha_upl = "actions/upload-pages-artifact@" + ("4" * 40)
        sha_dep = "actions/deploy-pages@" + ("5" * 40)

        # 1. Cross-skill harmony: ci.yml (flow-map, 4-space indent, `with:` before `uses:`, `run: |` with `uses:`)
        #    + release-engineering's `release.yml` + oss-showcase's `pages.yml`
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            self._write_governance_baseline(repo)
            (repo / ".github" / "workflows" / "ci.yml").write_text(
                "name: Builder's Suite # apostrophe before comment\n"
                "on: [push, pull_request]\n"
                "permissions: { contents: read }\n"
                "jobs:\n"
                '    "verify":\n'
                "        name: Builder's Verify # inline comment\n"
                "        runs-on: ubuntu-latest\n"
                "        timeout-minutes: 15\n"
                '        "steps":\n'
                "          - name: Flow-map checkout\n"
                f"            uses: {sha_co}\n"
                "            with: { persist-credentials: false }\n"
                "          - name: With-before-uses checkout\n"
                "            with:\n"
                "              persist-credentials: false\n"
                f"            uses: {sha_co}\n"
                "          - name: Multiline script mentioning unpinned uses\n"
                "            run: |\n"
                "              cat <<'EOF'\n"
                "              uses: evil/unpinned@v1\n"
                "              matrix:\n"
                "              permissions: write-all\n"
                "              EOF\n",
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "release.yml").write_text(
                "name: Release\n"
                "on:\n"
                "  push:\n"
                "    tags: ['v*']\n"
                "  workflow_dispatch:\n"
                "permissions:\n  contents: read\n"
                "concurrency: { group: release-${{ github.ref }}, cancel-in-progress: false }\n"
                "jobs:\n"
                "  validate:\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 15\n"
                "    steps:\n"
                f"      - uses: {sha_co}\n"
                "        with: { persist-credentials: false }\n"
                "  publish:\n"
                "    needs: [validate]\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 20\n"
                "    permissions:\n"
                "      contents: write\n"
                "      id-token: write\n"
                "      attestations: write\n"
                "    steps:\n"
                f"      - uses: {sha_co}\n"
                "        with:\n"
                "          persist-credentials: false\n"
                f"      - uses: {sha_att}\n",
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "pages.yml").write_text(
                "name: Pages\n"
                "on:\n"
                "  push:\n"
                "    branches: ['main']\n"
                "    paths: ['docs/**']\n"
                "  workflow_dispatch:\n"
                "permissions:\n  contents: read\n"
                "concurrency:\n  group: pages\n  cancel-in-progress: false\n"
                "jobs:\n"
                "  deploy:\n"
                "    name: Deploy GitHub Pages\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 10\n"
                "    permissions:\n      pages: write\n      id-token: write\n"
                "    steps:\n"
                f"      - uses: {sha_co}\n"
                "        with:\n          persist-credentials: false\n"
                f"      - uses: {sha_cfg}\n"
                f"      - uses: {sha_upl}\n"
                f"      - uses: {sha_dep}\n",
                encoding="utf-8",
            )

            harmony = sync_branch_rules.audit_repository_hardening(repo)
            self.assertTrue(harmony["ok"], f"Unexpected findings: {harmony['findings']}")
            self.assertEqual(
                [c["name"] for c in harmony["candidateRequiredChecks"]],
                ["Builder's Verify"],
            )
            rel_wf = next(w for w in harmony["workflows"] if w["path"].endswith("release.yml"))
            self.assertTrue(rel_wf["pushTagsOnly"])

        # 2. Adversarial bypass attempts MUST all be caught
        with tempfile.TemporaryDirectory() as tmp_adv:
            adv = Path(tmp_adv)
            init_git_repo(adv)
            self._write_governance_baseline(adv)
            (adv / ".github" / "workflows" / "bypasses.yml").write_text(
                "name: Bypasses\n"
                "on:\n"
                "  push:\n"
                "    tags: ['v*']\n"
                "permissions: { contents: read, pull-requests: write }\n"
                "jobs:\n"
                "  job1:\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 10\n"
                "    steps:\n"
                f"    - uses: {sha_co}\n"
                "      with:\n"
                "        persist-credentials: false\n"
                "  job2:\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 0\n"
                "    concurrency: { group: rel, cancel-in-progress: true }\n"
                "    steps:\n"
                "      - name: Unscoped env fake persist-credentials + mixed-case Actions/Checkout\n"
                f"        uses: Actions/Checkout@{'1' * 40}\n"
                "        env:\n"
                "          persist-credentials: false\n"
                "      - { name: Flow unpinned, uses: evil/pwn@v1 }\n",
                encoding="utf-8",
            )
            adv_rep = sync_branch_rules.audit_repository_hardening(adv)
            self.assertFalse(adv_rep["ok"])
            adv_rules = [f["rule"] for f in adv_rep["findings"]]
            self.assertIn("missing_least_privilege_permissions", adv_rules)
            self.assertIn("unsafe_release_cancel_in_progress", adv_rules)
            self.assertIn("checkout_persist_credentials", adv_rules)
            self.assertIn("unpinned_github_action", adv_rules)
            self.assertIn("missing_job_timeout", adv_rules)

    def test_anti_deadlock_branches_ignore_negation_pr_types_and_merge_group(self) -> None:
        sha_co = "actions/checkout@" + ("6" * 40)
        job_body = (
            "permissions: {{ contents: read }}\n"
            "jobs:\n"
            "  j:\n"
            "    name: {name}\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            f"      - uses: {sha_co}\n"
            "        with: {{ persist-credentials: false }}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            self._write_governance_baseline(repo)
            (repo / ".github" / "workflows" / "ok.yml").write_text(
                "on:\n  pull_request:\n    branches: ['**', '!experimental']\n" + job_body.format(name="KeepMe"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "ign.yml").write_text(
                "on:\n  pull_request:\n    branches-ignore: [main]\n" + job_body.format(name="SkipBranchesIgnore"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "neg.yml").write_text(
                "on:\n  pull_request:\n    branches: ['**', '!main']\n" + job_body.format(name="SkipNegatedMain"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "closed.yml").write_text(
                "on:\n  pull_request:\n    types: [closed]\n" + job_body.format(name="SkipClosedOnly"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "mg.yml").write_text(
                "on: [merge_group]\n" + job_body.format(name="SkipMergeGroupOnly"),
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "inline_path.yml").write_text(
                "on:\n  pull_request: { paths: ['docs/**'] }\n" + job_body.format(name="SkipInlinePath"),
                encoding="utf-8",
            )
            rep = sync_branch_rules.audit_repository_hardening(repo)
            self.assertTrue(rep["ok"], f"Unexpected findings: {rep['findings']}")
            self.assertEqual([c["name"] for c in rep["candidateRequiredChecks"]], ["KeepMe"])
            self.assertEqual(len(rep["excludedWorkflows"]), 5)

    def test_rerun_ordering_multi_workflow_build_job_org_rulesets_approvals_and_private_fallback(self) -> None:
        sha_co = "actions/checkout@" + ("7" * 40)
        head_sha = "e" * 40
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            self._write_governance_baseline(repo)
            (repo / ".github" / "workflows" / "ci.yml").write_text(
                "on: [push, pull_request]\n"
                "permissions: { contents: read }\n"
                "jobs:\n"
                "  build:\n"
                "    name: build\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 10\n"
                "    steps:\n"
                f"      - uses: {sha_co}\n"
                "        with: { persist-credentials: false }\n"
                "  test:\n"
                "    name: Test (${{ matrix.os }})\n"
                "    runs-on: ${{ matrix.os }}\n"
                "    timeout-minutes: 10\n"
                "    strategy:\n"
                "      matrix:\n"
                "        os: [ubuntu-latest, windows-latest]\n"
                "    steps:\n"
                f"      - uses: {sha_co}\n"
                "        with: { persist-credentials: false }\n",
                encoding="utf-8",
            )
            (repo / ".github" / "workflows" / "lint.yml").write_text(
                "on: [pull_request]\n"
                "permissions: { contents: read }\n"
                "jobs:\n"
                "  lint:\n"
                "    name: Lint Gate\n"
                "    runs-on: ubuntu-latest\n"
                "    timeout-minutes: 10\n"
                "    steps:\n"
                f"      - uses: {sha_co}\n"
                "        with: { persist-credentials: false }\n",
                encoding="utf-8",
            )
            report = sync_branch_rules.audit_repository_hardening(repo)
            self.assertTrue(report["ok"])

            # 1. Invalid `--approvals` rejected before any API call
            api_calls = 0

            def counting_api(*args, **kwargs):
                nonlocal api_calls
                api_calls += 1
                return 500, {}

            for bad_app in (-1, 11):
                bad_res = sync_branch_rules.apply_github_rulesets(
                    repo_slug="acme/widget",
                    default_branch="main",
                    ref=head_sha,
                    mode="team",
                    approvals=bad_app,
                    audit_report=report,
                    token="tok",
                    api_caller=counting_api,
                )
                self.assertFalse(bad_res["ok"])
            self.assertEqual(api_calls, 0)

            # 2. Private/offline repo with `token=""` degrades to manual fallback without calling `/check-runs`
            no_tok_res = sync_branch_rules.apply_github_rulesets(
                repo_slug="acme/private-widget",
                default_branch="main",
                ref=head_sha,
                mode="solo",
                audit_report=report,
                token="",
                api_caller=counting_api,
            )
            self.assertTrue(no_tok_res["ok"])
            self.assertTrue(no_tok_res["fallback"])
            self.assertEqual(api_calls, 0)

            # 3. Re-run ordering (newest attempt id=200 success beats older attempt id=100 failure),
            #    preserves `build` job, keeps sibling `Lint Gate` workflow, and ignores Org-level ruleset IDs!
            repo_rulesets: list[dict] = []
            newest_win_conclusion = "success"

            def multi_api(method: str, path: str, *, token: str = "", api_base: str = "", payload=None):
                if "/check-runs" in path:
                    return 200, {
                        "total_count": 5,
                        "check_runs": [
                            # Newest re-run first (GitHub descending default)
                            {"id": 200, "name": "Test (windows-latest)", "status": "completed", "conclusion": newest_win_conclusion, "app": {"id": 15368}},
                            {"id": 100, "name": "Test (windows-latest)", "status": "completed", "conclusion": "failure" if newest_win_conclusion == "success" else "success", "app": {"id": 15368}},
                            {"id": 150, "name": "Test (ubuntu-latest)", "status": "completed", "conclusion": "success", "app": {"id": 15368}},
                            {"id": 140, "name": "build", "status": "completed", "conclusion": "success", "app": {"id": 15368}},
                            {"id": 130, "name": "Lint Gate", "status": "completed", "conclusion": "success", "app": {"id": 15368}},
                        ],
                    }
                if "/actions/runs?" in path:
                    # Only `ci.yml` ran on push; `lint.yml` (`pull_request` only) has no workflow_run here
                    return 200, {"workflow_runs": [{"id": 701, "path": ".github/workflows/ci.yml"}]}
                if "/actions/runs/701/jobs" in path:
                    return 200, {
                        "jobs": [
                            {"name": "build"},
                            {"name": "Test (ubuntu-latest)"},
                            {"name": "Test (windows-latest)"},
                        ]
                    }
                if method == "GET" and path.startswith("/repos/acme/widget/rulesets"):
                    # Org-level ruleset with same name must be ignored, never PUT!
                    org_rs = {"id": 1111, "name": sync_branch_rules.SAFETY_RULESET_NAME, "source_type": "Organization"}
                    return 200, [org_rs, *repo_rulesets]
                if method == "POST" and path == "/repos/acme/widget/rulesets":
                    item = dict(payload)
                    item["id"] = 8000 + len(repo_rulesets) + 1
                    item["source_type"] = "Repository"
                    repo_rulesets.append(item)
                    return 201, item
                if method == "PUT" and path.startswith("/repos/acme/widget/rulesets/1111"):
                    return 404, {"message": "Must not PUT org ruleset"}
                if method == "GET" and path.startswith("/repos/acme/widget/rules/branches/main"):
                    return 200, [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "pull_request"}, {"type": "required_status_checks"}]
                return 500, {"message": f"Unexpected {method} {path}"}

            ok_res = sync_branch_rules.apply_github_rulesets(
                repo_slug="acme/widget",
                default_branch="main",
                ref=head_sha,
                mode="solo",
                audit_report=report,
                token="tok",
                api_caller=multi_api,
            )
            self.assertTrue(ok_res["ok"], f"Unexpected error: {ok_res}")
            self.assertEqual(
                ok_res["requiredChecks"],
                ["build", "Test (ubuntu-latest)", "Test (windows-latest)", "Lint Gate"],
            )
            self.assertEqual([op["action"] for op in ok_res["operations"]], ["created", "created"])

            # Now flip newest rerun (id=200) to failure while older attempt (id=100) was success -> MUST block!
            newest_win_conclusion = "failure"
            fail_res = sync_branch_rules.apply_github_rulesets(
                repo_slug="acme/widget",
                default_branch="main",
                ref=head_sha,
                mode="solo",
                audit_report=report,
                token="tok",
                api_caller=multi_api,
            )
            self.assertFalse(fail_res["ok"])
            self.assertIn("Test (windows-latest)", fail_res["error"])


class CodeHealthEngineTest(unittest.TestCase):
    @staticmethod
    def _run_cli(argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = check_code_health.main(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_dogfooding_self_check_and_strict_internal_budgets(self) -> None:
        script_path = REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "check_code_health.py"
        src = script_path.read_text(encoding="utf-8")

        # 1. Verify every function inside check_code_health.py satisfies strict new-code budgets
        analysis = check_code_health._analyze_python_file(
            "skills/repo-hardening/scripts/check_code_health.py",
            src,
        )
        self.assertGreater(len(analysis.functions), 30)
        self.assertEqual(analysis.suppression_lines, [])
        self.assertEqual(analysis.empty_catch_lines, [])
        for fn in analysis.functions:
            self.assertLessEqual(fn.lines, 120, f"{fn.symbol} exceeded 120 lines ({fn.lines})")
            self.assertLessEqual(fn.params, 5, f"{fn.symbol} exceeded 5 positional params ({fn.params})")
            self.assertLessEqual(fn.depth, 4, f"{fn.symbol} exceeded depth 4 ({fn.depth})")
            self.assertLessEqual(fn.branches, 25, f"{fn.symbol} exceeded 25 branches ({fn.branches})")

        # 2. Standalone CLI verify (-B, no bytecode) on check_code_health.py with 0 ratchet entries
        with tempfile.TemporaryDirectory() as tmp:
            isolated = Path(tmp) / "repo"
            target = isolated / "skills" / "repo-hardening" / "scripts" / "check_code_health.py"
            target.parent.mkdir(parents=True)
            target.write_text(src, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", str(script_path), "verify", "--repo", str(isolated), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["violations"], [])

            # 3. Full REPO_ROOT inferred ratchet + verify needs 0 ratchet entries for check_code_health.py
            inferred_cfg, rel_files = check_code_health.infer_repository_config(REPO_ROOT)
            repo_analyses = check_code_health.analyze_source_files(REPO_ROOT, rel_files)
            ratchet = check_code_health.build_ratchet_from_analyses(repo_analyses, inferred_cfg)
            rel_key = "skills/repo-hardening/scripts/check_code_health.py"
            self.assertNotIn(rel_key, ratchet["fileLines"])
            self.assertNotIn(rel_key, ratchet["suppressionsByFile"])
            self.assertNotIn(rel_key, ratchet["explicitAnyByFile"])
            self.assertEqual([k for k in ratchet["functions"] if k.startswith(rel_key + "::")], [])

            in_mem_cfg = dict(inferred_cfg)
            in_mem_cfg["ratchet"] = ratchet
            ver_res = check_code_health.verify_repository(REPO_ROOT, config=in_mem_cfg)
            self.assertTrue(ver_res["ok"], f"Unexpected REPO_ROOT violations: {ver_res['violations']}")

    def test_python_ast_params_elif_depth_exceptions_suppressions_and_layers(self) -> None:
        # Custom glob compiler with **/, /**, *, ?, and {a,b,c} brace expansion
        self.assertTrue(check_code_health.glob_match("plugin/client/ui/View.tsx", "plugin/{client,shared}/**/*.{ts,tsx}"))
        self.assertTrue(check_code_health.glob_match("plugin/shared/types.ts", "plugin/{client,shared}/**/*.{ts,tsx}"))
        self.assertFalse(check_code_health.glob_match("plugin/server/db.ts", "plugin/{client,shared}/**/*.{ts,tsx}"))
        self.assertTrue(check_code_health.glob_match("tests/unit/a.py", "**/tests/**"))
        self.assertTrue(check_code_health.glob_match("pkg/tests/a.py", "**/tests/**"))

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "skills" / "alpha" / "scripts").mkdir(parents=True)
            (repo / "skills" / "beta" / "scripts").mkdir(parents=True)
            (repo / "scripts").mkdir(parents=True)
            (repo / "skills" / "beta" / "scripts" / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
            (repo / "scripts" / "root_util.py").write_text("ROOT = 1\n", encoding="utf-8")

            # Clean Python file: keyword-only `*` args, flat if/elif/elif chain, narrow except OSError, fake noqa in string
            clean_py = (
                '"""Docstring mentioning # noqa and # type: ignore must not trigger."""\n'
                "import os\n\n"
                "FAKE_DIRECTIVE = '# noqa: F401  # type: ignore'\n\n"
                "def configure(a: int, b: int, c: int, *, opt1: bool = True, opt2: str = '', opt3: int = 0, opt4: int = 1) -> int:\n"
                "    if a == 1:\n"
                "        return 10\n"
                "    elif a == 2:\n"
                "        return 20\n"
                "    elif a == 3:\n"
                "        return 30\n"
                "    elif a == 4:\n"
                "        return 40\n"
                "    elif a == 5:\n"
                "        return 50\n"
                "    else:\n"
                "        try:\n"
                "            os.stat('missing')\n"
                "        except OSError:\n"
                "            pass\n"
                "        return b + c + opt3 + opt4\n\n"
                "class Handler:\n"
                "    def run(self, p1: int, p2: int, p3: int, p4: int, p5: int) -> int:\n"
                "        return p1 + p2 + p3 + p4 + p5\n"
            )
            (repo / "skills" / "beta" / "scripts" / "clean.py").write_text(clean_py, encoding="utf-8")
            clean_fa = check_code_health._analyze_python_file("skills/beta/scripts/clean.py", clean_py)
            by_sym = {fn.symbol: fn for fn in clean_fa.functions}
            self.assertEqual(by_sym["configure"].params, 3)
            # if/elif/elif/else has depth 1, and try/except inside else brings max depth to 2 (NOT 6+)
            self.assertEqual(by_sym["configure"].depth, 2)
            self.assertEqual(by_sym["Handler.run"].params, 5)
            self.assertEqual(clean_fa.suppression_lines, [])
            self.assertEqual(clean_fa.empty_catch_lines, [])

            # Violating Python file: cross-skill relative & absolute imports, >5 positional params, >5 depth, broad except, # noqa/# type: ignore
            bad_py = (
                "from ...beta.scripts import helper\n"
                "import skills.beta.scripts.clean\n"
                "from scripts import root_util\n\n"
                "X = 1  # noqa: F401\n"
                "Y = 2  # type: ignore[assignment]\n\n"
                "class BadService:\n"
                "    def overloaded(self, a, b, c, d, e, f):\n"
                "        if a:\n"
                "            for item in b:\n"
                "                while c:\n"
                "                    with d:\n"
                "                        try:\n"
                "                            if e and item:\n"
                "                                return f\n"
                "                        except Exception:\n"
                "                            pass\n"
                "        try:\n"
                "            return helper.VALUE + root_util.ROOT\n"
                "        except:\n"
                "            ...\n"
            )
            (repo / "skills" / "alpha" / "scripts" / "bad.py").write_text(bad_py, encoding="utf-8")

            self.assertEqual(self._run_cli(["init", "--repo", str(repo)])[0], 0)
            ver = check_code_health.verify_repository(repo)
            self.assertFalse(ver["ok"])

            # Clean file had 0 violations
            clean_violations = [v for v in ver["violations"] if v["path"] == "skills/beta/scripts/clean.py"]
            self.assertEqual(clean_violations, [])

            bad_violations = [v for v in ver["violations"] if v["path"] == "skills/alpha/scripts/bad.py"]
            rules = [v["rule"] for v in bad_violations]
            self.assertEqual(rules.count("layer_violation"), 3)
            self.assertIn("suppression_ratchet", rules)
            self.assertIn("max_positional_params", rules)
            self.assertIn("max_function_depth", rules)
            self.assertEqual(rules.count("empty_catch"), 2)
            for v in bad_violations:
                self.assertTrue(v.get("remediation"), f"Missing remediation on {v}")

    def test_typescript_tsx_lexer_layers_components_and_forbidden_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "plugin" / "client").mkdir(parents=True)
            (repo / "plugin" / "server").mkdir(parents=True)
            (repo / "plugin" / "shared").mkdir(parents=True)
            (repo / "tests").mkdir(parents=True)

            (repo / "plugin" / "shared" / "contracts.ts").write_text(
                "export interface CardProps { a: string; b: string; c: string; d: string; e: string; f: string; }\n",
                encoding="utf-8",
            )
            (repo / "plugin" / "server" / "secret.ts").write_text(
                "export const SECRET_KEY = 'server-only';\n",
                encoding="utf-8",
            )

            # Clean TS file filled with fake imports, fake `: any`, fake `@ts-ignore`, and fake `writeFileSync` in comments/strings/templates/regex
            clean_ts = (
                '// import { SECRET_KEY } from "../server/secret";\n'
                "/*\n"
                ' * import "../server/secret";\n'
                " * const commentAny: any = 1;\n"
                " */\n"
                'import type { CardProps } from "../shared/contracts";\n'
                'const strFake = \'import "../server/secret"; const s: any = 1; // @ts-ignore\';\n'
                "const rxFake = /import\\s+['\"]\\.\\.\\/server\\/secret['\"]|: any/g;\n"
                "const tplFake = `\n"
                '  import "../server/secret";\n'
                "  const t: any = ${strFake.length};\n"
                "  // @ts-ignore\n"
                '  writeFileSync("fake.txt", "noop");\n'
                "`;\n"
                "// Prose comment explaining why we never use @ts-ignore in client code.\n"
                "export function useClean({ a, b, c, d, e, f }: CardProps): string {\n"
                "  try {\n"
                "    if (a === '1') {\n"
                "      return b;\n"
                "    } else if (a === '2') {\n"
                "      return c;\n"
                "    } else if (a === '3') {\n"
                "      return d;\n"
                "    }\n"
                "    return e + f + String(rxFake.source.length) + tplFake.slice(0, 1);\n"
                "  } catch (err) {\n"
                "    /* Documented fallback when regex slice fails */\n"
                "    return '';\n"
                "  }\n"
                "}\n"
            )
            (repo / "plugin" / "client" / "clean.ts").write_text(clean_ts, encoding="utf-8")

            # PascalCase TSX component (185 lines: >140 maxFunctionLines, <=220 maxComponentLines -> PASSES!)
            tsx_body = "\n".join([f"      <span>Line {idx}: Don't break JSX apostrophes</span>" for idx in range(175)])
            clean_tsx = (
                'import type { CardProps } from "../shared/contracts";\n\n'
                "export function DashboardView({ a, b, c, d, e, f }: CardProps) {\n"
                "  return (\n"
                "    <section>\n"
                f"{tsx_body}\n"
                "      <footer>{a}{b}{c}{d}{e}{f}</footer>\n"
                "    </section>\n"
                "  );\n"
                "}\n"
            )
            (repo / "plugin" / "client" / "DashboardView.tsx").write_text(clean_tsx, encoding="utf-8")

            # Oversized TSX cases: camelCase helper >140 fails at 140; PascalCase component >220 fails at 220
            camel_lines = "\n".join([f"  const c{i} = {i};" for i in range(145)])
            pascal_lines = "\n".join([f"      <div>Row {i}</div>" for i in range(220)])
            (repo / "plugin" / "client" / "Oversized.tsx").write_text(
                f"export function helperInTsx() {{\n{camel_lines}\n  return 1;\n}}\n\n"
                f"export function HugeWidget() {{\n  return (\n    <div>\n{pascal_lines}\n    </div>\n  );\n}}\n",
                encoding="utf-8",
            )

            # Bad client TS: real server & node:fs imports, 6 positional params, explicit any (: any, as any, <any>), @ts-ignore, empty catch, duplicate symbol max
            bad_client_ts = (
                'import { SECRET_KEY } from "../server/secret";\n'
                'import fs from "node:fs";\n\n'
                "// @ts-ignore\n"
                "export const unsafeCast = (x: any): Array<any> => {\n"
                "  try {\n"
                "    return [(x as any) ?? SECRET_KEY ?? typeof fs];\n"
                "  } catch (e) {}\n"
                "};\n\n"
                "export function sixParams(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
                "  return a + b + c + d + e + f;\n"
                "}\n\n"
                "function dupSymbol(a: number) {\n"
                "  return a;\n"
                "}\n"
                "function dupSymbol(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
                "  return a + b + c + d + e + f;\n"
                "}\n"
            )
            (repo / "plugin" / "client" / "bad.ts").write_text(bad_client_ts, encoding="utf-8")

            # Forbidden writeFileSync in plugin/server/io.ts vs allowed in tests/io.test.ts
            (repo / "plugin" / "server" / "io.ts").write_text(
                'import { writeFileSync } from "node:fs";\n'
                'export function save() { writeFileSync("out.txt", "x"); }\n',
                encoding="utf-8",
            )
            (repo / "tests" / "io.test.ts").write_text(
                'import { writeFileSync } from "node:fs";\n'
                'writeFileSync("fixture.txt", "ok");\n',
                encoding="utf-8",
            )

            init_out = check_code_health.init_config(repo)
            cfg = init_out["config"]
            layer_names = {r["name"] for r in cfg["layerRules"]}
            self.assertIn("client-no-server-plugin", layer_names)
            self.assertIn("server-no-client-plugin", layer_names)
            self.assertIn("shared-no-client-or-server-plugin", layer_names)

            # Customize client layer remediation and add writeFileSync forbiddenPattern
            for rule in cfg["layerRules"]:
                if rule["name"] == "client-no-server-plugin":
                    rule["remediation"] = "Use typed RPC defined in plugin/shared instead of server or node:* imports."
            cfg["forbiddenPatterns"] = [
                {
                    "id": "no-sync-write",
                    "globs": ["**/*.ts"],
                    "excludeGlobs": ["tests/**"],
                    "regex": r"\bwriteFileSync\s*\(",
                    "scanStrippedCode": True,
                    "remediation": "Use atomic async temp-file rename helper instead of writeFileSync.",
                }
            ]
            check_code_health.write_json_atomic(repo / "code-health.json", cfg, repo_root=repo)

            ver = check_code_health.verify_repository(repo)
            self.assertFalse(ver["ok"])
            by_file: dict[str, list[dict]] = {}
            for v in ver["violations"]:
                by_file.setdefault(v["path"], []).append(v)

            self.assertNotIn("plugin/client/clean.ts", by_file)
            self.assertNotIn("plugin/client/DashboardView.tsx", by_file)
            self.assertNotIn("tests/io.test.ts", by_file)

            oversized_limits = {
                v["symbol"]: v["limit"]
                for v in by_file["plugin/client/Oversized.tsx"]
                if v["rule"] == "max_function_lines"
            }
            self.assertEqual(oversized_limits, {"helperInTsx": 140, "HugeWidget": 220})

            bad_v = by_file["plugin/client/bad.ts"]
            layer_v = [v for v in bad_v if v["rule"] == "layer_violation"]
            self.assertEqual(len(layer_v), 2)
            self.assertEqual(
                layer_v[0]["remediation"],
                "Use typed RPC defined in plugin/shared instead of server or node:* imports.",
            )
            self.assertTrue(any(v["rule"] == "explicit_any_ratchet" and v["actual"] == 3 for v in bad_v))
            self.assertTrue(any(v["rule"] == "suppression_ratchet" and v["actual"] == 1 for v in bad_v))
            self.assertTrue(any(v["rule"] == "empty_catch" for v in bad_v))
            param_syms = {(v["symbol"], v["line"]) for v in bad_v if v["rule"] == "max_positional_params"}
            self.assertIn(("sixParams", 11), param_syms)
            self.assertIn(("dupSymbol", 18), param_syms)

            io_v = by_file["plugin/server/io.ts"]
            self.assertEqual(len(io_v), 1)
            self.assertEqual(io_v[0]["rule"], "forbidden_pattern")
            self.assertEqual(io_v[0]["remediation"], "Use atomic async temp-file rename helper instead of writeFileSync.")

    def test_go_and_rust_analyzers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "client").mkdir(parents=True)
            (repo / "server").mkdir(parents=True)
            (repo / "src" / "client").mkdir(parents=True)
            (repo / "src" / "server").mkdir(parents=True)
            (repo / "tests").mkdir(parents=True)

            (repo / "go.mod").write_text("module example.com/mesh\n\ngo 1.22\n", encoding="utf-8")
            (repo / "server" / "store.go").write_text("package server\n", encoding="utf-8")
            go_client = (
                "package client\n\n"
                "import (\n"
                '\t"fmt"\n'
                '\t"example.com/mesh/server"\n'
                ")\n\n"
                'const rawDoc = `import "example.com/mesh/server"`\n\n'
                "//nolint:cyclop\n"
                "type Client struct{}\n\n"
                "func (c *Client) Send(a, b, d, e, f, g int) int {\n"
                "\tif err := a; err > 0 {\n"
                "\t\tfor i := 0; i < b; i++ {\n"
                "\t\t\tif d > 0 {\n"
                "\t\t\t\tswitch e {\n"
                "\t\t\t\tcase 1:\n"
                "\t\t\t\t\tif f > 0 {\n"
                "\t\t\t\t\t\tif g > 0 {\n"
                "\t\t\t\t\t\t\treturn fmt.Sprint(rawDoc) != \"\" && true ? 1 : 0\n"
                "\t\t\t\t\t\t}\n"
                "\t\t\t\t\t}\n"
                "\t\t\t\t}\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t}\n"
                "\treturn 0\n"
                "}\n"
            ).replace("? 1 : 0", "; return 1")
            (repo / "client" / "cli.go").write_text(go_client, encoding="utf-8")

            rust_client = (
                "use crate::server::{auth, db};\n\n"
                'const RAW_RS: &str = r#"use crate::server::hidden; #[allow(dead_code)] val.unwrap()"#;\n\n'
                "#[allow(clippy::too_many_arguments)]\n"
                "pub struct Session;\n\n"
                "impl Session {\n"
                "    pub fn borrow<'a, 'b>(&'a self, x: &'a str, y: &'b str, z: Option<i32>) -> &'a str {\n"
                "        let _ = (y, RAW_RS, z.unwrap());\n"
                "        x\n"
                "    }\n"
                "}\n\n"
                "#[cfg(test)]\n"
                "mod tests {\n"
                "    #[test]\n"
                "    fn allows_test_unwrap() {\n"
                "        let v: Option<i32> = Some(1);\n"
                "        assert_eq!(v.unwrap(), 1);\n"
                "    }\n"
                "}\n"
            )
            (repo / "src" / "client" / "mod.rs").write_text(rust_client, encoding="utf-8")
            (repo / "tests" / "integration.rs").write_text(
                "fn test_only() { let x: Option<i32> = Some(2); let _ = x.unwrap(); }\n",
                encoding="utf-8",
            )

            cfg = check_code_health.default_config()
            cfg["antiBypass"]["forbidRustUnwrap"] = True
            cfg["layerRules"] = [
                {
                    "name": "go-client-no-server",
                    "from": ["client/**"],
                    "forbid": ["server/**"],
                    "remediation": "Call server via gRPC/HTTP client interface instead of importing server packages.",
                },
                {
                    "name": "rust-client-no-server",
                    "from": ["src/client/**"],
                    "forbid": ["src/server/**"],
                    "remediation": "Depend on crate::shared traits instead of crate::server internals.",
                },
            ]
            check_code_health.write_json_atomic(repo / "code-health.json", cfg, repo_root=repo)

            ver = check_code_health.verify_repository(repo)
            self.assertFalse(ver["ok"])
            go_v = [v for v in ver["violations"] if v["path"] == "client/cli.go"]
            go_rules = {v["rule"] for v in go_v}
            self.assertIn("layer_violation", go_rules)
            self.assertIn("suppression_ratchet", go_rules)
            self.assertIn("max_positional_params", go_rules)
            self.assertIn("max_function_depth", go_rules)

            rs_v = [v for v in ver["violations"] if v["path"] == "src/client/mod.rs"]
            self.assertEqual(len([v for v in rs_v if v["rule"] == "layer_violation"]), 2)
            self.assertEqual(len([v for v in rs_v if v["rule"] == "suppression_ratchet"]), 1)
            # Only the production .unwrap() on line 10 is flagged; raw string & #[cfg(test)] unwraps are ignored!
            unwrap_v = [v for v in rs_v if v["rule"] == "rust_unwrap"]
            self.assertEqual(len(unwrap_v), 1)
            self.assertEqual(unwrap_v[0]["line"], 10)
            # &'a self + 3 args = 3 positional params (<= 5 -> not flagged!)
            self.assertFalse(any(v["rule"] == "max_positional_params" for v in rs_v))
            # tests/integration.rs .unwrap() is excluded
            self.assertEqual([v for v in ver["violations"] if v["path"] == "tests/integration.rs"], [])

    def test_ratchet_lifecycle_and_symlink_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            (repo / "src").mkdir(parents=True)

            def make_legacy_ts(*, total_lines: int, fn_lines: int, any_count: int, suppress: bool, params: int) -> str:
                header: list[str] = []
                if suppress:
                    header.append("// eslint-disable-next-line @typescript-eslint/no-explicit-any")
                for idx in range(any_count):
                    header.append(f"export const anyVal{idx}: any = {idx};")
                arg_list = ", ".join(f"p{i}: number" for i in range(params))
                fn_body_count = max(1, fn_lines - 2)
                fn_block = [f"export function legacyFn({arg_list}): number {{"]
                fn_block.extend([f"  const step{i} = {i};" for i in range(fn_body_count - 1)])
                fn_block.append("  return 1;")
                fn_block.append("}")
                used = len(header) + len(fn_block)
                pad = [f"export const pad{i} = {i};" for i in range(max(0, total_lines - used))]
                return "\n".join(header + fn_block + pad) + "\n"

            legacy_file = repo / "src" / "legacy.ts"
            legacy_file.write_text(
                make_legacy_ts(total_lines=920, fn_lines=155, any_count=2, suppress=True, params=6),
                encoding="utf-8",
            )
            (repo / "src" / "clean.ts").write_text("export const ok = 1;\n", encoding="utf-8")

            # 1. inspect exits 0 and detects TypeScript hotspots
            insp = check_code_health.inspect_repository(repo)
            self.assertEqual(insp["languages"], ["typescript"])
            self.assertEqual(insp["metrics"]["filesOverLineBudget"], 1)
            self.assertEqual(insp["metrics"]["functionsOverBudget"], 1)
            self.assertEqual(self._run_cli(["inspect", "--repo", str(repo)])[0], 0)

            # 2. init --write-ratchet records exact ceilings ONLY for exceeding metrics
            self.assertEqual(self._run_cli(["init", "--repo", str(repo), "--write-ratchet"])[0], 0)
            # Refuses overwrite without --force
            self.assertEqual(self._run_cli(["init", "--repo", str(repo)])[0], 1)

            cfg = json.loads((repo / "code-health.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["ratchet"]["fileLines"], {"src/legacy.ts": 920})
            self.assertEqual(cfg["ratchet"]["explicitAnyByFile"], {"src/legacy.ts": 2})
            self.assertEqual(cfg["ratchet"]["suppressionsByFile"], {"src/legacy.ts": 1})
            self.assertEqual(
                cfg["ratchet"]["functions"],
                {"src/legacy.ts::legacyFn": {"lines": 155, "params": 6}},
            )

            # 3. verify passes at watermark
            self.assertEqual(self._run_cli(["verify", "--repo", str(repo)])[0], 0)

            # 4. +1 explicit `any` OR +1 line fails verify, emits remediation, and refuses ratchet update
            legacy_file.write_text(
                make_legacy_ts(total_lines=920, fn_lines=155, any_count=3, suppress=True, params=6),
                encoding="utf-8",
            )
            rc_any, _, err_any = self._run_cli(["verify", "--repo", str(repo), "--update-ratchet-down"])
            self.assertEqual(rc_any, 1)
            self.assertIn("Remediation:", err_any)
            legacy_file.write_text(
                make_legacy_ts(total_lines=921, fn_lines=155, any_count=2, suppress=True, params=6),
                encoding="utf-8",
            )
            self.assertEqual(self._run_cli(["verify", "--repo", str(repo)])[0], 1)

            # 5. Partial refactor -> verify --update-ratchet-down shrinks ceilings & prunes fixed entries without raising others
            legacy_file.write_text(
                make_legacy_ts(total_lines=905, fn_lines=120, any_count=1, suppress=False, params=4),
                encoding="utf-8",
            )
            (repo / "src" / "clean.ts").write_text("export const ok = 1;\nexport const ok2 = 2;\n", encoding="utf-8")
            self.assertEqual(
                self._run_cli(["verify", "--repo", str(repo), "--update-ratchet-down"])[0],
                0,
            )
            cfg_mid = json.loads((repo / "code-health.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg_mid["ratchet"]["fileLines"], {"src/legacy.ts": 905})
            self.assertEqual(cfg_mid["ratchet"]["explicitAnyByFile"], {"src/legacy.ts": 1})
            self.assertEqual(cfg_mid["ratchet"]["suppressionsByFile"], {})
            self.assertEqual(cfg_mid["ratchet"]["functions"], {})

            # 6. Full refactor below budgets -> prunes all remaining ratchet entries to {}
            legacy_file.write_text(
                make_legacy_ts(total_lines=200, fn_lines=30, any_count=0, suppress=False, params=2),
                encoding="utf-8",
            )
            self.assertEqual(
                self._run_cli(["verify", "--repo", str(repo), "--update-ratchet-down"])[0],
                0,
            )
            cfg_clean = json.loads((repo / "code-health.json").read_text(encoding="utf-8"))
            self.assertEqual(
                cfg_clean["ratchet"],
                {"fileLines": {}, "explicitAnyByFile": {}, "suppressionsByFile": {}, "functions": {}},
            )

            # 7. Symlink containment: skip external symlinked source files & reject symlinked config/parent
            outside_ts = base / "outside_bad.ts"
            outside_ts.write_text("export const leak: any = 1; // @ts-ignore\n", encoding="utf-8")
            (repo / "src" / "sym_leak.ts").symlink_to(outside_ts)
            self.assertEqual(self._run_cli(["verify", "--repo", str(repo)])[0], 0)

            # Dangling symlink at code-health.json must fail init (with and without --force) and verify
            (repo / "code-health.json").unlink()
            (repo / "code-health.json").symlink_to(base / "nonexistent-target.json")
            self.assertEqual(self._run_cli(["init", "--repo", str(repo)])[0], 1)
            self.assertEqual(self._run_cli(["init", "--repo", str(repo), "--force"])[0], 1)
            self.assertEqual(self._run_cli(["verify", "--repo", str(repo)])[0], 1)

            # Symlinked parent directory for --config must also be rejected
            sym_dir = base / "sym_cfg_dir"
            real_cfg_dir = base / "real_cfg_dir"
            real_cfg_dir.mkdir()
            sym_dir.symlink_to(real_cfg_dir, target_is_directory=True)
            self.assertEqual(
                self._run_cli(["init", "--repo", str(repo), "--config", str(sym_dir / "code-health.json")])[0],
                1,
            )

    def test_redteam_schema_validation_string_globs_and_config_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            (repo / "src" / "client").mkdir(parents=True)
            (repo / "src" / "server").mkdir(parents=True)
            (repo / "tests").mkdir(parents=True)
            (repo / ".next").mkdir(parents=True)
            (repo / "coverage").mkdir(parents=True)
            (repo / "out").mkdir(parents=True)

            # Ignored build/coverage directories must not be scanned
            for ignored_dir in (".next", "coverage", "out"):
                (repo / ignored_dir / "bundle.ts").write_text("export const x: any = 1; // @ts-ignore\n", encoding="utf-8")

            (repo / "src" / "server" / "db.ts").write_text("export const DB = 1;\n", encoding="utf-8")
            (repo / "src" / "client" / "ui.ts").write_text(
                'import { DB } from "../server/db";\nexport function f() { eval("1"); return DB; }\n',
                encoding="utf-8",
            )
            (repo / "tests" / "ui.test.ts").write_text('eval("allowed in tests");\n', encoding="utf-8")

            # P0-1: Single-string globs (instead of lists) + `./` and `\` ratchet path normalization
            string_glob_cfg = {
                "version": 1,
                "ignoreGlobs": ["**/.next/**", "**/coverage/**", "**/out/**"],
                "fileLineExemptGlobs": "tests/**",
                "layerRules": [
                    {
                        "name": "single-str-rule",
                        "from": "src/client/**",
                        "forbid": "src/server/**",
                        "remediation": "Do not import server in client.",
                    }
                ],
                "forbiddenPatterns": [
                    {
                        "id": "no-eval",
                        "globs": "**/*.ts",
                        "excludeGlobs": "tests/**",
                        "regex": r"\beval\s*\(",
                        "remediation": "Never call eval.",
                    }
                ],
                "ratchet": {
                    "fileLines": {"./src\\client\\ui.ts": 950},
                    "functions": {"./src\\client\\ui.ts::f": {"lines": 150}},
                },
            }
            merged = check_code_health._merge_config(string_glob_cfg)
            self.assertIn("src/client/ui.ts", merged["ratchet"]["fileLines"])
            self.assertIn("src/client/ui.ts::f", merged["ratchet"]["functions"])

            res = check_code_health.verify_repository(repo, config=string_glob_cfg)
            self.assertFalse(res["ok"])
            self.assertEqual(res["scannedSourceFiles"], 3)
            matched_rules = [v["rule"] for v in res["violations"]]
            self.assertEqual(sorted(matched_rules), ["forbidden_pattern", "layer_violation"])

            # P1-4: Strict schema validation rejects malformed configs & invalid regex cleanly with --json
            invalid_payloads = [
                {"unknownTop": 1},
                {"version": 2},
                {"version": True},
                {"budgets": {"maxFileLines": True}},
                {"budgets": {"maxFileLines": 0}},
                {"budgets": {"unknownBudget": 10}},
                {"antiBypass": {"trackExplicitAny": 1}},
                {"antiBypass": {"unknownFlag": True}},
                {"ratchet": {"fileLines": {"src/a.ts": -1}}},
                {"ratchet": {"fileLines": {"src/a.ts": True}}},
                {"ratchet": {"unknownBucket": {}}},
                {"ratchet": {"functions": {"bad_key_without_sep": {"lines": 10}}}},
                {"ratchet": {"functions": {"src/a.ts::fn": {"unknownMetric": 10}}}},
                {"forbiddenPatterns": [{"id": "broken-rx", "regex": "[unclosed"}]},
            ]
            cfg_file = repo / "code-health.json"
            for bad_cfg in invalid_payloads:
                cfg_file.write_text(json.dumps(bad_cfg), encoding="utf-8")
                rc, out_json, _ = self._run_cli(["verify", "--repo", str(repo), "--json"])
                self.assertEqual(rc, 1, f"Expected exit 1 for {bad_cfg}")
                err_obj = json.loads(out_json)
                self.assertFalse(err_obj["ok"])
                self.assertTrue(err_obj["error"])

            # External --config outside repo_root must be rejected
            ext_cfg = base / "outside-code-health.json"
            ext_cfg.write_text(json.dumps(check_code_health.default_config()), encoding="utf-8")
            rc_ext, out_ext, _ = self._run_cli(
                ["verify", "--repo", str(repo), "--config", str(ext_cfg), "--json"]
            )
            self.assertEqual(rc_ext, 1)
            self.assertIn("must reside within repository root", json.loads(out_ext)["error"])

    def test_redteam_js_ts_regex_vs_division_lexer_and_semicolon_free_asi(self) -> None:
        # P0-2: `=> /`/.test(s)`, `count++ / total`, `x! / y`, `if (cond) /[/*]/.test(s)`, `!/re/.test(s)`
        tricky_ts = (
            "const hasBacktick = (s: string) => /`/.test(s);\n"
            "export function mathDivs(x: number | null, count: number, total: number, s: string): number {\n"
            "  let c = count;\n"
            "  const r1 = c++ / total;\n"
            "  const r2 = c-- / total;\n"
            "  const r3 = x! / total;\n"
            "  const r4 = (r1 + r2) / (r3 || 1);\n"
            "  if (total > 0) /[/*]/.test(s);\n"
            "  const neg = !/import/.test(s);\n"
            "  return neg ? r4 : 0;\n"
            "}\n"
            "// Top-level call followed by standalone block must NOT be misparsed as a 6-param method!\n"
            "mathDivs(1, 2, 3, 'ok');\n"
            "const passthrough = (a: number, b: number, c: number, d: number, e: number, f: number) => a + f;\n"
            "passthrough(1, 2, 3, 4, 5, 6)\n"
            "{\n"
            "  const blockScoped = 1;\n"
            "  void blockScoped;\n"
            "}\n"
            "// P1-3: 6 flat semicolon-free guard clauses must measure depth == 1, NOT 6!\n"
            "export function flatAsiGuards(a: number): number {\n"
            "  if (a === 1) return 10\n"
            "  if (a === 2) return 20\n"
            "  if (a === 3) return 30\n"
            "  if (a === 4) return 40\n"
            "  if (a === 5) return 50\n"
            "  if (a === 6) return 60\n"
            "  return 0\n"
            "}\n"
            "// Real violation AFTER all tricky division/regex constructs must still be caught!\n"
            "export class Store<T extends { id: string }> {\n"
            "  saveItem(a: T, b: number, c: number, d: number, e: number, f: number) {\n"
            "    return [a, b, c, d, e, f];\n"
            "  }\n"
            "}\n"
        )
        fa = check_code_health._analyze_polyglot_file("src/tricky.ts", "typescript", ".ts", tricky_ts)
        by_sym = {fn.symbol: fn for fn in fa.functions}
        self.assertIn("mathDivs", by_sym)
        self.assertIn("flatAsiGuards", by_sym)
        self.assertEqual(by_sym["flatAsiGuards"].depth, 1)
        self.assertNotIn("passthrough", [fn.symbol for fn in fa.functions if fn.lines > 2])
        self.assertIn("Store.saveItem", by_sym)
        self.assertEqual(by_sym["Store.saveItem"].params, 6)

    def test_redteam_utf8_bom_python_syntax_error_compound_defs_and_exact_elif(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "pkg").mkdir()

            # P0-3: UTF-8 BOM on code-health.json and Python source
            bom_cfg = "\ufeff" + json.dumps(check_code_health.default_config(), indent=2)
            (repo / "code-health.json").write_bytes(bom_cfg.encode("utf-8"))

            # Compound-block `def`, `# ruff: noqa`, `# mypy: ignore-errors`, and spoofed `else: \ if`
            compound_py = (
                "\ufeffimport sys\n"
                "# ruff: noqa: F401\n"
                "# mypy: ignore-errors\n\n"
                "if sys.platform != 'never':\n"
                "    def platform_fn(a, b, c, d, e, f):\n"
                "        try:\n"
                "            return a\n"
                "        except:\n"
                "            pass\n\n"
                "def spoofed_else_if(a: bool, b: bool) -> int:\n"
                "\x0c    if a:\n"
                "        return 1\n"
                "    else:\n"
                "     if b:\n"
                "         return 2\n"
                "    return 0\n"
            )
            (repo / "pkg" / "compound.py").write_bytes(compound_py.encode("utf-8"))
            fa_comp = check_code_health._analyze_python_file("pkg/compound.py", compound_py)
            by_sym = {fn.symbol: fn for fn in fa_comp.functions}
            self.assertIn("platform_fn", by_sym)
            self.assertEqual(by_sym["platform_fn"].params, 6)
            # Genuine `elif` would have depth 1; spoofed `else:\n \\\nif b:` MUST have depth 2!
            self.assertEqual(by_sym["spoofed_else_if"].depth, 2)
            self.assertEqual(len(fa_comp.suppression_lines), 2)
            self.assertEqual(len(fa_comp.empty_catch_lines), 1)

            # P0-4: SyntaxError file emits `syntax_error` violation and NEVER wipes existing ratchet entries
            (repo / "pkg" / "broken.py").write_text("def broken(a, b:\n    pass\n", encoding="utf-8")
            ver = check_code_health.verify_repository(repo)
            self.assertFalse(ver["ok"])
            self.assertTrue(any(v["rule"] == "syntax_error" and v["path"] == "pkg/broken.py" for v in ver["violations"]))

            cfg_with_ratchet = check_code_health.default_config()
            cfg_with_ratchet["ratchet"]["functions"] = {"pkg/broken.py::broken": {"lines": 200}}
            cfg_with_ratchet["ratchet"]["fileLines"] = {"pkg/broken.py": 980}
            analyses = check_code_health.analyze_source_files(repo, ["pkg/broken.py"])
            tightened, _ = check_code_health.tighten_ratchet_down(analyses, cfg_with_ratchet)
            self.assertEqual(tightened["functions"], {"pkg/broken.py::broken": {"lines": 200}})
            self.assertEqual(tightened["fileLines"], {"pkg/broken.py": 980})

    def test_redteam_rust_escapes_nested_comments_cfg_test_scoping_and_polyglot_signatures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            init_git_repo(repo)
            sub = repo / "packages" / "app"
            (sub / "src" / "client").mkdir(parents=True)
            (sub / "src" / "server").mkdir(parents=True)
            (sub / "go_pkg" / "client").mkdir(parents=True)
            (sub / "go_pkg" / "server").mkdir(parents=True)

            # JSONC tsconfig.json with comments, trailing commas, and path aliases
            (sub / "tsconfig.json").write_text(
                "{\n"
                "  // JSONC comment\n"
                '  "compilerOptions": {\n'
                '    "baseUrl": ".",\n'
                '    "paths": {\n'
                '      "@server/*": ["src/server/*"],\n'
                "    },\n"
                "  },\n"
                "}\n",
                encoding="utf-8",
            )
            (sub / "src" / "server" / "db.ts").write_text("export const DB = 1;\n", encoding="utf-8")

            # P1-1 & P1-2: TS complex types, paren-less JSX, dynamic backtick import, alias import, expanded `any` & suppressions
            adv_tsx = (
                "export const A = 1\n"
                'import { DB } from "@server/db"\n'
                "async function dynLoad() {\n"
                "  return import(`../server/db`)\n"
                "}\n"
                "/**\n"
                " * Multiline JSDoc\n"
                " * @ts-ignore\n"
                " */\n"
                "// oxlint-disable-next-line no-explicit-any\n"
                "// @ts-nocheck\n"
                "type LooseAlias = any;\n"
                "export type MapAny = Record<string, any>;\n"
                "export type ArrAny = Promise<any[]>;\n"
                "export type TupAny = [string, any];\n"
                "const anyValue = 'anyone';\n"
                "void Promise.any([Promise.resolve(anyValue), dynLoad()]);\n"
                "export function retArr<T extends { id: string; n: number }>(a: T, b: number, c: number, d: number, e: number, f: number): { id: string }[] {\n"
                "  void [b, c, d, e, f, DB];\n"
                "  return [{ id: a.id }];\n"
                "}\n"
                "export const retFn = (a: number, b: number, c: number, d: number, e: number, f: number): (x: number) => number => {\n"
                "  return (x: number) => a + b + c + d + e + f + x;\n"
                "};\n"
                "export const InlineComp: React.FC<{ a: string; b: number }> = (p1, p2, p3, p4, p5, p6) => <div><span>{String(p1)}{String(p6)}</span></div>;\n"
            )
            (sub / "src" / "client" / "View.tsx").write_text(adv_tsx, encoding="utf-8")

            # Go spaceless `import _"..."`, `//lint:ignore`, `interface { ... }` return type, and `Receiver.Method` qualification
            (sub / "go.mod").write_text("\ufeffmodule example.com/sub\n\ngo 1.22\n", encoding="utf-8")
            (sub / "go_pkg" / "server" / "s.go").write_text("package server\n", encoding="utf-8")
            (sub / "go_pkg" / "client" / "c.go").write_text(
                "package client\n\n"
                'import _"example.com/sub/go_pkg/server"\n\n'
                "//lint:ignore U1000 keep\n"
                "type Transport struct{}\n\n"
                "func (t *Transport) Call(a, b, c, d, e, f int) interface { Close() error } {\n"
                "\treturn nil\n"
                "}\n",
                encoding="utf-8",
            )

            # P0-5: Rust `'\\'` escape, nested `/* /* */ */` block comments, `cr#"..."#`, item-scoped `#[cfg(test)]`, `[u8; 32]`, `impl` qualification
            adv_rs = (
                "/* Outer comment /* nested inner val.unwrap() #[allow(dead_code)] */ still in outer val.unwrap() */\n"
                'const C_RAW: &core::ffi::CStr = cr#"val.unwrap() #[allow(dead_code)]"#;\n'
                "#[cfg_attr(not(test), allow(dead_code))]\n"
                "pub struct Engine;\n\n"
                "#[cfg(test)]\n"
                "fn test_only_helper() {\n"
                "    let x: Option<i32> = Some(1);\n"
                "    let _ = x.unwrap();\n"
                "}\n\n"
                "impl Engine {\n"
                "    pub fn digest(&self, a: u8, b: u8, c: u8, d: u8, e: u8, f: u8) -> [u8; 32] {\n"
                "        let slash = '\\\\';\n"
                '        let label = "quote_sync";\n'
                "        let opt: Option<u8> = Some(a);\n"
                "        let v = opt.unwrap();\n"
                "        let _ = (slash, label, C_RAW, b, c, d, e, f, v);\n"
                "        [0u8; 32]\n"
                "    }\n"
                "}\n"
            )
            (sub / "src" / "lib.rs").write_text(adv_rs, encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)

            # P2-3: Monorepo subdirectory inspect via `git -C <sub> ls-files` + new metrics
            insp = check_code_health.inspect_repository(sub)
            self.assertEqual(insp["languages"], ["typescript", "go", "rust"])
            self.assertEqual(insp["metrics"]["rustUnwrapCount"], 1)
            self.assertIn("emptyCatchCount", insp["metrics"])

            cfg = check_code_health.default_config()
            cfg["antiBypass"]["forbidRustUnwrap"] = True
            cfg["layerRules"] = [
                {"name": "ts-no-server", "from": "src/client/**", "forbid": "src/server/**"},
                {"name": "go-no-server", "from": "go_pkg/client/**", "forbid": "go_pkg/server/**"},
            ]
            ver = check_code_health.verify_repository(sub, config=cfg)
            self.assertFalse(ver["ok"])

            by_file: dict[str, list[dict]] = {}
            for v in ver["violations"]:
                by_file.setdefault(v["path"], []).append(v)

            # View.tsx: line 2 `@server/db` + line 4 `` `../server/db` `` layer violations, 4 explicit anys (0 on Promise.any/anyValue), 3 suppressions, 3 6-param functions
            tsx_v = by_file["src/client/View.tsx"]
            tsx_layers = [v["line"] for v in tsx_v if v["rule"] == "layer_violation"]
            self.assertEqual(tsx_layers, [2, 4])
            self.assertTrue(any(v["rule"] == "explicit_any_ratchet" and v["actual"] == 4 for v in tsx_v))
            self.assertTrue(any(v["rule"] == "suppression_ratchet" and v["actual"] == 3 for v in tsx_v))
            tsx_param_syms = {v["symbol"] for v in tsx_v if v["rule"] == "max_positional_params"}
            self.assertEqual(tsx_param_syms, {"retArr", "retFn", "InlineComp"})

            # Go: spaceless `import _"..."` caught, `//lint:ignore` caught, `Transport.Call` qualified & 6 params caught
            go_v = by_file["go_pkg/client/c.go"]
            self.assertTrue(any(v["rule"] == "layer_violation" for v in go_v))
            self.assertTrue(any(v["rule"] == "suppression_ratchet" for v in go_v))
            self.assertTrue(any(v["rule"] == "max_positional_params" and v["symbol"] == "Transport.Call" for v in go_v))

            # Rust: production .unwrap() AFTER #[cfg(test)] item caught (exactly 1!), cfg_attr allow caught, Engine.digest qualified & 6 params caught
            rs_v = by_file["src/lib.rs"]
            rs_unwraps = [v for v in rs_v if v["rule"] == "rust_unwrap"]
            self.assertEqual(len(rs_unwraps), 1)
            self.assertTrue(any(v["rule"] == "suppression_ratchet" and v["actual"] == 1 for v in rs_v))
            self.assertTrue(any(v["rule"] == "max_positional_params" and v["symbol"] == "Engine.digest" for v in rs_v))

    def test_p0_1_lexer_regex_after_brace_member_keywords_jsx_masking_and_unbalanced_ratchet_guard(self) -> None:
        # 1. Regex after statement-closing `}` + member `.in`/`.delete`/`.return` divisions + JSX prose masking
        tsx_src = (
            "interface Box { in: number; out: number; delete: number; return: number }\n"
            "type GenericId = <T>(x: T) => T;\n"
            "export const keepGeneric = <T,>(x: T): T => x;\n"
            "export function computeMid(s: string, box: Box): number {\n"
            "  if (!s) { return 0; }\n"
            "  /[{]/.test(s);\n"
            "  const a = (box.in / 2) + (box.out / 2);\n"
            "  const b = (box.delete / 2) + (box.return / 2) + ((box?.in ?? 0) / 2);\n"
            "  return a + b;\n"
            "}\n"
            "export function HelpPanel({ ok }: { ok: boolean }) {\n"
            "  return (\n"
            "    <section data-url=\"https://example.com\">\n"
            "      <code>Url: /users/list and https://example.com/api/*</code>\n"
            "      <p>Filter: any — Select any user from 15\" monitor, don't blink</p>\n"
            "      <>{ok ? <span>Note (1): any status</span> : null}</>\n"
            "    </section>\n"
            "  );\n"
            "}\n"
            "export function afterJsxMustStillParse(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
            "  return a + b + c + d + e + f;\n"
            "}\n"
        )
        fa = check_code_health._analyze_polyglot_file("src/Panel.tsx", "typescript", ".tsx", tsx_src)
        self.assertIsNone(fa.syntax_error)
        self.assertEqual(fa.explicit_any_lines, [])
        by_sym = {fn.symbol: fn for fn in fa.functions}
        self.assertIn("computeMid", by_sym)
        self.assertIn("HelpPanel", by_sym)
        self.assertTrue(by_sym["HelpPanel"].is_component)
        self.assertIn("afterJsxMustStillParse", by_sym)
        self.assertEqual(by_sym["afterJsxMustStillParse"].params, 6)

        # Real explicit `any` inside JSX `{...}` expression must still be caught
        real_any_tsx = "export const Bad = ({ x }: { x: unknown }) => <div>{String(x as any)}</div>;\n"
        fa_any = check_code_health._analyze_polyglot_file("src/Bad.tsx", "typescript", ".tsx", real_any_tsx)
        self.assertEqual(len(fa_any.explicit_any_lines), 1)

        # 2. Unbalanced braces / unclosed literals emit `syntax_error` and protect `ratchet["functions"]`
        broken_samples = [
            ("src/broken_brace.ts", "typescript", ".ts", "export function bigFn(a, b, c, d, e, f) {\n  if (a) {\n"),
            ("src/extra_close.go", "go", ".go", "package p\nfunc run() {\n}\n}\n"),
            ("src/unclosed_comment.rs", "rust", ".rs", "fn run() {}\n/* unclosed comment\n"),
            ("src/unclosed_str.ts", "typescript", ".ts", 'export const s = "unclosed\nexport function f() {}\n'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src").mkdir()
            ratchet_fns: dict[str, dict[str, int]] = {}
            rel_list: list[str] = []
            for rel, _, _, content in broken_samples:
                (repo / rel).write_text(content, encoding="utf-8")
                ratchet_fns[f"{rel}::bigFn"] = {"lines": 250, "params": 7}
                rel_list.append(rel)

            cfg = check_code_health.default_config()
            cfg["ratchet"]["functions"] = dict(ratchet_fns)
            cfg["ratchet"]["fileLines"] = {"src/broken_brace.ts": 999}
            check_code_health.write_json_atomic(repo / "code-health.json", cfg, repo_root=repo)

            ver = check_code_health.verify_repository(repo, update_ratchet_down=True)
            self.assertFalse(ver["ok"])
            syn_paths = {v["path"] for v in ver["violations"] if v["rule"] == "syntax_error"}
            self.assertEqual(syn_paths, set(rel_list))

            analyses = check_code_health.analyze_source_files(repo, rel_list)
            tightened, _ = check_code_health.tighten_ratchet_down(analyses, cfg)
            self.assertEqual(tightened["functions"], ratchet_fns)
            self.assertEqual(tightened["fileLines"], {"src/broken_brace.ts": 999})

    def test_p1_1_relative_config_from_different_cwd_and_repo_root_target_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "target-repo"
            other_cwd = base / "other-cwd"
            (repo / "src").mkdir(parents=True)
            other_cwd.mkdir(parents=True)
            (repo / "src" / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")

            prev_cwd = Path.cwd()
            try:
                os.chdir(other_cwd)
                rel_cfg = Path("configs/code-health.json")
                rc_init, _, err_init = self._run_cli(
                    ["init", "--repo", str(repo), "--config", str(rel_cfg)]
                )
                self.assertEqual(rc_init, 0, f"init failed: {err_init}")
                self.assertTrue((repo / "configs" / "code-health.json").is_file())

                rc_insp, out_insp, _ = self._run_cli(
                    ["inspect", "--repo", str(repo), "--config", str(rel_cfg), "--json"]
                )
                self.assertEqual(rc_insp, 0)
                self.assertTrue(json.loads(out_insp)["configPresent"])

                rc_ver, out_ver, _ = self._run_cli(
                    ["verify", "--repo", str(repo), "--config", str(rel_cfg), "--json"]
                )
                self.assertEqual(rc_ver, 0)
                self.assertTrue(json.loads(out_ver)["ok"])

                # `--config .` and `--config <repo>` MUST fail with ValueError instead of overwriting directory
                for bad_target in (".", str(repo), "src"):
                    rc_bad, out_bad, _ = self._run_cli(
                        ["init", "--repo", str(repo), "--config", bad_target, "--force", "--json"]
                    )
                    self.assertEqual(rc_bad, 1, f"Expected failure for --config {bad_target}")
                    self.assertFalse(json.loads(out_bad)["ok"])
            finally:
                os.chdir(prev_cwd)

    def test_p1_2_rule_schema_keys_and_brace_depth_tracker_precision(self) -> None:
        for bad_rule_cfg in (
            {"layerRules": [{"name": "typo", "from": "src/a/**", "forbids": "src/b/**"}]},
            {"layerRules": [{"name": "missing-forbid", "from": "src/a/**"}]},
            {"forbiddenPatterns": [{"id": "typo", "regex": "eval", "pattern": "wrong"}]},
            {"forbiddenPatterns": [{"id": "bad-bool", "regex": "eval", "scanStrippedCode": "yes"}]},
        ):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_rule_cfg}"):
                check_code_health._merge_config(bad_rule_cfg)

        js_member_ctrl = (
            "function check(s: string, p: Promise<number>) {\n"
            "  const m = match(s) || s.match(/a/);\n"
            "  const k = Symbol.for('k');\n"
            "  void p.catch(() => 0);\n"
            "  return [m, k];\n"
            "}\n"
        )
        fa_js_ctrl = check_code_health._analyze_polyglot_file("src/ctrl.ts", "typescript", ".ts", js_member_ctrl)
        fn_check = {fn.symbol: fn for fn in fa_js_ctrl.functions}["check"]
        self.assertEqual(fn_check.depth, 0)
        self.assertEqual(fn_check.branches, 1)

        go_comp_hdr = (
            "package p\n"
            "type T struct{ v int }\n"
            "func walk() int {\n"
            "\tfor _, item := range []T{{1}, {2}} {\n"
            "\t\tif cfg := (T{v: item.v}); cfg.v > 0 {\n"
            "\t\t\tif sub := T{v: 3}; sub.v > 0 {\n"
            "\t\t\t\treturn 1\n"
            "\t\t\t}\n"
            "\t\t}\n"
            "\t}\n"
            "\treturn 0\n"
            "}\n"
        )
        fa_go_hdr = check_code_health._analyze_polyglot_file("walk.go", "go", ".go", go_comp_hdr)
        self.assertEqual(fa_go_hdr.functions[0].depth, 3)

        rs_comp_hdr = (
            "# [allow(dead_code)]\n"
            "fn eval_items(x: Option<i32>) -> i32 {\n"
            "    for item in [Some(1), x] {\n"
            "        match item {\n"
            "            Some(v) => {\n"
            "                if v > 0 {\n"
            "                    return v;\n"
            "                }\n"
            "            }\n"
            "            None => {}\n"
            "        }\n"
            "    }\n"
            "    0\n"
            "}\n"
        )
        fa_rs_hdr = check_code_health._analyze_polyglot_file("src/eval.rs", "rust", ".rs", rs_comp_hdr)
        self.assertEqual(fa_rs_hdr.functions[0].depth, 3)
        self.assertEqual(fa_rs_hdr.suppression_lines, [1])

    def test_p1_2_and_p2_1_js_forms_suppressions_py_src_crlf_and_jsonc(self) -> None:
        forms_tsx = (
            "/*\r\n"
            "  Legacy header\r\n"
            "  @ts-nocheck\r\n"
            "*/\r\n"
            'const crlfStr = "line1 \\\r\nconst fake: any = 1;";\r\n'
            "export const conciseTernary = (a: number, b: number, c: number, d: number, e: number, f: number) =>\r\n"
            "  a > 0 ? <span>{crlfStr}</span> : null;\r\n"
            "export const WrappedComp = React.memo(React.forwardRef((a: number, b: number, c: number, d: number, e: number, f: number) => (\r\n"
            "  <div>{a + f}</div>\r\n"
            ")));\r\n"
            "export class Service {\r\n"
            "  fieldArrow = (a: number, b: number, c: number, d: number, e: number, f: number) => a + f;\r\n"
            "  #privMethod(a: number, b: number, c: number, d: number, e: number, f: number) { return a + f; }\r\n"
            "  *genMethod(a: number, b: number, c: number, d: number, e: number, f: number) { yield a + f; }\r\n"
            "}\r\n"
            "export default (a: number, b: number, c: number, d: number, e: number, f: number) => a + b + c + d + e + f;\r\n"
        )
        fa_forms = check_code_health._analyze_polyglot_file("src/Forms.tsx", "typescript", ".tsx", forms_tsx)
        self.assertIsNone(fa_forms.syntax_error)
        self.assertEqual(fa_forms.explicit_any_lines, [])
        self.assertEqual(fa_forms.suppression_lines, [3])
        six_param_syms = {fn.symbol for fn in fa_forms.functions if fn.params == 6}
        self.assertEqual(
            six_param_syms,
            {
                "conciseTernary",
                "WrappedComp",
                "Service.fieldArrow",
                "Service.#privMethod",
                "Service.genMethod",
                "default",
            },
        )
        by_form_sym = {fn.symbol: fn for fn in fa_forms.functions}
        self.assertEqual(by_form_sym["conciseTernary"].lines, 2)
        self.assertEqual(by_form_sym["conciseTernary"].branches, 1)

        anon_def_js = "export default function(a, b, c, d, e, f) {\n  return a + f;\n}\n"
        fa_def = check_code_health._analyze_polyglot_file("src/def.js", "javascript", ".js", anon_def_js)
        self.assertEqual([(fn.symbol, fn.params) for fn in fa_def.functions], [("default", 6)])

        # Python src/-layout import resolution + mypy disable-error-code + JSONC \u002f escapes
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src" / "client").mkdir(parents=True)
            (repo / "src" / "server").mkdir(parents=True)
            (repo / "src" / "server" / "db.py").write_text("DB = 1\n", encoding="utf-8")
            (repo / "src" / "client" / "app.py").write_text(
                "from server import db  # mypy: disable-error-code=\"import-not-found\"\n"
                "import server.db\n",
                encoding="utf-8",
            )
            (repo / "src" / "server" / "api.ts").write_text("export const API = 1;\n", encoding="utf-8")
            (repo / "src" / "client" / "web.ts").write_text('import { API } from "@srv/api";\nvoid API;\n', encoding="utf-8")
            (repo / "tsconfig.json").write_text(
                "{\n"
                '  // Preserve \\u002f and ", }" inside raw JSONC strings\n'
                '  " description ": "keep , } and // intact",\n'
                '  "compilerOptions": {\n'
                '    "baseUrl": ".",\n'
                '    "paths": {\n'
                '      "@srv\\u002f*": ["src\\u002fserver\\u002f*"], /* comment before brace */\n'
                "    },\n"
                "  },\n"
                "}\n",
                encoding="utf-8",
            )
            cfg = check_code_health.default_config()
            cfg["layerRules"] = [
                {"name": "no-server-in-client", "from": ["src/client/**"], "forbid": ["src/server/**"]},
            ]
            ver = check_code_health.verify_repository(repo, config=cfg)
            self.assertFalse(ver["ok"])
            py_layers = [v for v in ver["violations"] if v["path"] == "src/client/app.py" and v["rule"] == "layer_violation"]
            self.assertEqual(len(py_layers), 2)
            py_supps = [v for v in ver["violations"] if v["path"] == "src/client/app.py" and v["rule"] == "suppression_ratchet"]
            self.assertEqual(len(py_supps), 1)
            ts_layers = [v for v in ver["violations"] if v["path"] == "src/client/web.ts" and v["rule"] == "layer_violation"]
            self.assertEqual(len(ts_layers), 1)


if __name__ == "__main__":
    unittest.main()
