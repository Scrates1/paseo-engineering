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
