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
            escape_link.symlink_to(outside_secret)
            for malicious_spec in (
                {"path": "../outside-secret.txt", "type": "raw"},
                {"path": str(outside_secret), "type": "raw"},
                {"path": "evil_link.txt", "type": "raw"},
                {"glob": "../*.txt", "type": "raw"},
            ):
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
