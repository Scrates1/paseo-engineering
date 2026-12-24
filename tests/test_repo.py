from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import install

EXPECTED_SKILL_MD_FILES = {
    "paseo-engineering": {
        Path("SKILL.md"),
        Path("references/child-ledger.md"),
        Path("references/release-handoff.md"),
        Path("references/dispatch.md"),
        Path("references/watchdog.md"),
        Path("references/lens-bug-precision.md"),
        Path("references/lens-performance.md"),
        Path("references/lens-refactor-arch.md"),
        Path("references/mode-deep-solve.md"),
        Path("references/mode-explore-spike.md"),
    },
    "autoresearch-loop": {
        Path("SKILL.md"),
        Path("references/ab-and-anti-drift-protocol.md"),
    },
    "formal-spec-guard": {
        Path("SKILL.md"),
        Path("references/tla-small-model-patterns.md"),
        Path("references/zero-overhead-trace-emitters.md"),
    },
    "repo-hardening": {
        Path("SKILL.md"),
        Path("references/stack-checks.md"),
    },
    "oss-showcase": {
        Path("SKILL.md"),
        Path("references/web-and-typography.md"),
        Path("references/media-pipeline.md"),
    },
    "release-engineering": {
        Path("SKILL.md"),
        Path("references/release-workflow.md"),
        Path("references/update-notifier.md"),
    },
}

EXPECTED_SKILL_SCRIPTS = {
    "paseo-engineering": {
        "flow.py", "agent_archive.py", "review_evidence.py", "select_roles.py", "agy_quota.py", "dispatch.py",
        "quota_cache.py", "quota_status.py", "watch_local.py", "watch_quota.py", "watch_timeline.py", "watchdog.py",
        "deepseek_quota.py", "worker_assessment.py",
    },
    "autoresearch-loop": {"autoresearch_tool.py"},
    "formal-spec-guard": {"spec_guard.py"},
    "repo-hardening": {"check_privacy.py", "check_code_health.py", "sync_branch_rules.py"},
    "oss-showcase": {"verify_showcase.py"},
    "release-engineering": {"release_tool.py"},
}

FORBIDDEN_PATTERNS = [
    re.compile(r"(?<![A-Za-z0-9])/(?:Users|home|data)/[A-Za-z0-9._-]+/"),
    re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b"),
    re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"),
    re.compile(r"\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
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


def _load_release_tool():
    script = REPO_ROOT / "skills" / "release-engineering" / "scripts" / "release_tool.py"
    spec = importlib.util.spec_from_file_location("repo_release_tool", str(script))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


def dispatch_anchors(markdown: str) -> set[str]:
    """Collect GitHub-style ATX heading IDs and explicit HTML anchors."""
    headings = set()
    for title in re.findall(r"^ {0,3}#{1,6}[ \t]+(.+)$", markdown, re.MULTILINE):
        title = re.sub(r"[ \t]+#+$", "", title).strip()
        slug = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
        anchor = slug
        suffix = 0
        while anchor in headings:
            suffix += 1
            anchor = f"{slug}-{suffix}"
        headings.add(anchor)
    explicit = re.findall(r"""<a\b[^>]*?\s(?:id|name)\s*=\s*["']([^"']+)["']""", markdown, re.I)
    return headings.union(explicit)


class RepoValidationTest(unittest.TestCase):
    def test_canonical_single_track_skill_layout(self) -> None:
        self.assertFalse((REPO_ROOT / "skills" / "zh-CN").exists(), "Duplicate skills/zh-CN tree must not exist")
        for skill_name, expected_files in EXPECTED_SKILL_MD_FILES.items():
            skill_root = REPO_ROOT / "skills" / skill_name
            actual_files = {p.relative_to(skill_root) for p in skill_root.rglob("*.md")}
            self.assertEqual(actual_files, expected_files, f"Markdown layout mismatch for {skill_name}")

    def test_dispatch_entry_routes_to_scoped_instructions(self) -> None:
        root = REPO_ROOT / "skills" / "paseo-engineering"
        entry = (root / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("### 4.4 Local Paseo child ledger", entry)
        self.assertIn("### 4.3 The Five Steps", entry)
        ledger = (root / "references/child-ledger.md").read_text(encoding="utf-8")
        for section in ("registration", "release-checkpoints", "recovery"):
            self.assertIn(f"](references/child-ledger.md#{section})", entry)
            heading = section.replace("-", " ").capitalize()
            self.assertIn(f"## {heading}\n", ledger)
        self.assertIn("](references/release-handoff.md)", entry)
        for filename, markers in (
            ("child-ledger.md", ("flow-epoch", "--confirm-update", "--legacy-backup")),
            ("release-handoff.md", ("--write-notes", "--expect-sha256", "--match-file")),
        ):
            reference = (root / "references" / filename).read_text(encoding="utf-8")
            for marker in markers:
                self.assertIn(marker, reference)
                self.assertNotIn(marker, entry)
        for mode in ("mode-deep-solve", "mode-explore-spike"):
            guide = (root / "references" / (mode + ".md")).read_text(encoding="utf-8")
            self.assertIn("](child-ledger.md#registration)", guide)
            self.assertIn("](../SKILL.md#43-the-five-steps)", guide)

    def test_dispatch_examples_exclude_suspended_routes(self) -> None:
        root = REPO_ROOT / "skills" / "paseo-engineering"
        for filename in ("dispatch.md", "watchdog.md"):
            guide = (root / "references" / filename).read_text(encoding="utf-8")
            self.assertNotRegex(guide, r"(?im)^[ \t]*python3 .*\b(?:claude|anthropic)\b")

    def test_dispatch_markdown_fragments_resolve(self) -> None:
        root = (REPO_ROOT / "skills" / "paseo-engineering").resolve()
        pages = {}
        for path in root.rglob("*.md"):
            text = path.read_text(encoding="utf-8")
            pages[path.resolve()] = re.sub(r"^ *(```|~~~).*?^ *\1 *$", "", text, flags=re.M | re.S)
        anchors = {path: dispatch_anchors(text) for path, text in pages.items()}
        for source, text in pages.items():
            for link in re.findall(r"\]\(([^)\s]+)(?:\s+[^)]*)?\)", text):
                parts = urlsplit(link)
                if parts.scheme or parts.netloc or "#" not in link:
                    continue
                target = (source.parent / unquote(parts.path)).resolve() if parts.path else source
                with self.subTest(source=source.relative_to(root), link=link):
                    self.assertIn(target, anchors, "Missing dispatch Markdown target")
                    self.assertIn(unquote(parts.fragment), anchors[target], f"Missing anchor in {target.name}")

    def test_release_handoff_script_precedence(self) -> None:
        guide = REPO_ROOT / "skills/paseo-engineering/references/release-handoff.md"
        example = guide.read_text(encoding="utf-8").split("```python", 1)[1].split("```", 1)[0]
        # Exercise only the resolver, without launching the documented checks.
        functions = {node.name: node for node in ast.parse(example).body if isinstance(node, ast.FunctionDef)}
        self.assertIn("resolve_script", functions)
        module = ast.Module(body=[functions["resolve_script"]], type_ignores=[])
        env = {"PASEO_HOME": ""}
        namespace = {"__builtins__": {}, "Path": Path, "os": SimpleNamespace(getenv=env.get)}
        exec(compile(module, str(guide), "exec"), namespace)
        resolve = namespace["resolve_script"]
        release = Path("release-engineering/scripts/release_tool.py")
        showcase = Path("oss-showcase/scripts/verify_showcase.py")
        with tempfile.TemporaryDirectory(prefix="release layout ") as tmp:
            repo = Path(tmp).resolve() / "repo"
            home = repo.parent / "home"
            custom = repo.parent / "custom"
            local = repo / "scripts" / release.name
            other = repo / "scripts" / showcase.name
            bundled = repo / "skills" / showcase
            files = {local, other}
            with patch.object(Path, "home", return_value=home), patch.object(Path, "is_file", lambda path: path in files):
                self.assertEqual(resolve(repo, release), local)
                self.assertEqual(resolve(repo, showcase), other)

                files.remove(other)
                for root in (home / ".paseo", custom, repo):
                    files.update(root / "skills" / item for item in (release, showcase))
                self.assertEqual(resolve(repo, release), local)
                self.assertEqual(resolve(repo, showcase), bundled)
                files.remove(bundled)
                self.assertEqual(resolve(repo, showcase), home / ".paseo/skills" / showcase)
                env["PASEO_HOME"] = str(custom)
                self.assertEqual(resolve(repo, showcase), custom / "skills" / showcase)
                self.assertEqual(resolve(repo, release), local)

    def test_skill_frontmatter(self) -> None:
        for skill_name in EXPECTED_SKILL_MD_FILES:
            skill_md = REPO_ROOT / "skills" / skill_name / "SKILL.md"
            content = skill_md.read_text(encoding="utf-8")
            self.assertTrue(
                content.startswith(f"---\nname: {skill_name}\ndescription:"),
                f"Invalid frontmatter in {skill_md}",
            )

    def test_all_relative_markdown_links_resolve(self) -> None:
        md_files = list(REPO_ROOT.rglob("*.md"))
        self.assertGreaterEqual(len(md_files), 12)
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
            "fine_pat github" + "_pat_" + ("B" * 24),
        ]:
            self.assertTrue(scan_text_violations(bad), f"Scanner failed to flag: {bad}")

    def test_no_private_paths_or_internal_identifiers_across_all_files(self) -> None:
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            violations = scan_text_violations(path.read_text(encoding="utf-8"))
            self.assertEqual(violations, [], f"Privacy violation {violations} in {path.relative_to(REPO_ROOT)}")

    def test_skill_scripts_are_present_and_executable(self) -> None:
        for skill_name, expected_scripts in EXPECTED_SKILL_SCRIPTS.items():
            scripts_dir = REPO_ROOT / "skills" / skill_name / "scripts"
            actual_scripts = {p.name for p in scripts_dir.glob("*.py")}
            self.assertEqual(actual_scripts, expected_scripts, f"Unexpected scripts for {skill_name}")
            if os.name != "nt":
                for name in sorted(actual_scripts):
                    self.assertTrue(
                        os.access(str(scripts_dir / name), os.X_OK),
                        f"skills/{skill_name}/scripts/{name} not executable",
                    )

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
                        "appendSystemPrompt": "<!-- paseo-engineering:start -->\nold\n<!-- paseo-engineering:end -->\n<!-- paseo-shared:start -->\nexisting shared rule\n<!-- paseo-shared:end -->",
                        "agentProfiles": [
                            {"id": "paseo_eng_redteam_claude", "provider": "antigravity", "model": "claude-opus-5-5"},
                            {"id": "paseo_eng_worker_claude", "provider": "antigravity", "model": "claude-opus-5-5"},
                            {"id": "user_custom", "name": "Custom", "provider": "codex", "model": "gpt-6.1-sol"},
                            {"id": "paseo_auto_dev_worker", "name": "Shared Worker", "provider": "codex", "model": "gpt-6.1-sol"},
                        ],
                    },
                }
                cfg.write_text(json.dumps(initial), encoding="utf-8")
                cfg.chmod(0o600)

                rc = install.main(["--lang", lang, "--home", str(home), "--no-reload"])
                self.assertEqual(rc, 0)
                bak_after_first = list(paseo_dir.glob("config.json.before-*.bak"))
                self.assertEqual(len(bak_after_first), 1)
                rc2 = install.main(["--lang", lang, "--home", str(home), "--no-reload"])
                self.assertEqual(rc2, 0)
                self.assertEqual(list(paseo_dir.glob("config.json.before-*.bak")), bak_after_first)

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
                self.assertIn(str(canonical.resolve()), prompt)

                profile_ids = [p["id"] for p in updated["daemon"]["agentProfiles"]]
                self.assertEqual(len(profile_ids), len(set(profile_ids)))
                self.assertIn("user_custom", profile_ids)
                self.assertIn("paseo_auto_dev_worker", profile_ids)
                self.assertEqual(len(profile_ids), 10)
                self.assertFalse(set(profile_ids) & install.RETIRED_PROFILES)
                self.assertEqual(0, install.main(["--lang", lang, "--home", str(home), "--check"]))
                profiles_by_id = {p["id"]: p for p in updated["daemon"]["agentProfiles"]}
                self.assertEqual(profiles_by_id["paseo_eng_redteam_codex"]["model"], "gpt-6.3-astra")
                self.assertEqual(profiles_by_id["paseo_eng_worker_gemini"]["model"], "gemini-4-carbon")
                self.assertEqual(profiles_by_id["paseo_eng_coordinator"]["model"], "gemini-4-carbon")
                self.assertEqual(profiles_by_id["paseo_eng_coordinator"]["thinkingOptionId"], "high")
                self.assertEqual(profiles_by_id["paseo_eng_reviewer_gemini"]["model"], "gemini-4-neon")
                self.assertEqual(profiles_by_id["paseo_eng_reviewer_gemini"]["thinkingOptionId"], "xhigh")
                if os.name != "nt":
                    self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)

    def test_policy_references_and_dispatch_contract(self) -> None:
        skill = REPO_ROOT / "skills" / "paseo-engineering"
        self.assertEqual(install.review_policy(skill), json.loads((skill / "review-policy.json").read_text()))
        for suffix, markers in (
            ("", ("cross-family", "exhausted", "same model", "ordinary and high-risk tasks", "architecture", "security", "concurrency")),
            (".zh-CN", ("跨族", "耗尽", "型号可相同", "普通及高风险任务", "重大架构", "安全", "并发")),
        ):
            prompt = json.loads((REPO_ROOT / f"profiles{suffix}.json").read_text(encoding="utf-8"))["append_system_prompt"]
            for marker in ("review-policy.json", "flow.py", "Gemini", "Codex/OpenAI", "Claude/Anthropic", *markers):
                self.assertIn(marker, prompt)
            self.assertNotIn("Never permit same-family review", prompt)
            self.assertNotIn("ordinary_fallback", prompt)
            self.assertNotIn("risk is ordinary", prompt)
            self.assertNotIn("concurrency changes require cross-family review", prompt)
            self.assertNotIn("普通风险已确认", prompt)
            self.assertNotIn("并发变更必须跨族", prompt)
            self.assertIn("review-policy.json", (REPO_ROOT / f"README{suffix}.md").read_text(encoding="utf-8"))
        guide = (skill / "SKILL.md").read_text(encoding="utf-8")
        for marker in ("review-policy.json", "--risk", "--risk-reason", "--disclosure", "reopen-review"):
            self.assertIn(marker, guide)
        for marker in ("Never allow same-family review", "[--agent-id", "[--reviewer-agent-id"):
            self.assertNotIn(marker, guide)

    def test_batch_role_selection_is_consistent_across_installers(self) -> None:
        skill = REPO_ROOT / "skills/paseo-engineering"
        guide = (skill / "references/child-ledger.md").read_text(encoding="utf-8")
        entry = (skill / "SKILL.md").read_text(encoding="utf-8")
        for tool in ("list_profiles", "list_providers", "list_models"):
            self.assertIn(tool, entry)
            self.assertIn(tool, guide)
        self.assertIn("usageReportIds", guide)
        self.assertIn("paseo usage --refresh --json", entry)
        for suffix, locale in (("", "en"), (".zh-CN", "zh-CN")):
            manifest = json.loads((REPO_ROOT / f"profiles{suffix}.json").read_text(encoding="utf-8"))
            legacy = json.loads((REPO_ROOT / f"profiles/paseo-profiles.{locale}.json").read_text(encoding="utf-8"))
            for prompt in (manifest["append_system_prompt"], legacy["appendSystemPromptTemplate"]):
                self.assertEqual(prompt.count("list_profiles"), 1)
            self.assertIn("list_profiles", (REPO_ROOT / f"README{suffix}.md").read_text(encoding="utf-8"))

    def test_role_pool_and_gemini_transport_guidance(self) -> None:
        skill = REPO_ROOT / "skills/paseo-engineering"
        guide = (skill / "references/child-ledger.md").read_text(encoding="utf-8")
        for role in ("worker", "reviewer"):
            for family in ("codex", "gemini"):
                self.assertIn(f"paseo_eng_{role}_{family}", guide)
        for marker in ("metadata.provider", "acp", "nativeHandle", "sessionId"):
            self.assertIn(marker, guide)
        for suffix, locale, marker in (("", "en", "eligible pools"), (".zh-CN", "zh-CN", "合格额度池")):
            manifest = json.loads((REPO_ROOT / f"profiles{suffix}.json").read_text(encoding="utf-8"))
            legacy = json.loads((REPO_ROOT / f"profiles/paseo-profiles.{locale}.json").read_text(encoding="utf-8"))
            readme = (REPO_ROOT / f"README{suffix}.md").read_text(encoding="utf-8")
            for text in (manifest["append_system_prompt"], legacy["appendSystemPromptTemplate"], readme):
                self.assertIn(marker, text)
                self.assertIn("Worker", text)
                self.assertIn("Reviewer", text)
                self.assertIn("provider/model", text)

    def test_ordered_routes_and_selector_are_shared_by_both_installers(self):
        skill = REPO_ROOT / "skills/paseo-engineering"
        roles = install.role_routes(skill)["roles"]
        self.assertEqual(set(roles), {"coordinator", "triage", "explorer", "redteam", "worker", "reviewer"})
        for suffix, locale in (("", "en"), (".zh-CN", "zh-CN")):
            manifest = json.loads((REPO_ROOT / f"profiles{suffix}.json").read_bytes())
            legacy = json.loads((REPO_ROOT / f"profiles/paseo-profiles.{locale}.json").read_bytes())
            ids = [row["id"] for row in manifest["profiles"]]
            self.assertEqual(len(ids), 8)
            for order in roles.values():
                self.assertTrue(all(ids.count(key) == 1 for key in order))
            for text in (manifest["append_system_prompt"], legacy["appendSystemPromptTemplate"],
                         (REPO_ROOT / f"README{suffix}.md").read_text(encoding="utf-8"),
                         (skill / "SKILL.md").read_text(encoding="utf-8"),
                         (skill / "references/child-ledger.md").read_text(encoding="utf-8")):
                for marker in ("role-routes.json", "select_roles.py", "--role", "--counterpart", "--json"):
                    self.assertIn(marker, text)

    def test_route_overrides_are_validated_before_any_prompt_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            paseo = home / ".paseo"
            paseo.mkdir()
            cfg = paseo / "config.json"
            cfg.write_text("{}")
            name = "paseo-engineering"
            args = ["--home", str(home), "--skills", name, "--copy", "--no-reload"]
            self.assertEqual(install.main(args), 0)
            roots = (paseo, home / ".agents", home / ".codex", home / ".gemini/config")
            entries = [root / "skills" / name for root in roots]
            paths = [entry / "role-routes.json" for entry in entries]
            routes = json.loads(paths[0].read_bytes())
            routes["roles"]["worker"].reverse()
            custom = json.dumps(routes).encode()
            for path in paths:
                path.write_bytes(custom)
            self.assertEqual(install.main(args + ["--check"]), 1)
            state = paseo / "shared-config"
            state.mkdir()
            (state / "installed.json").write_text(json.dumps({"skills": [name]}))
            for option in ("--check", "--prompt-only"):
                self.assertEqual(install.main(args + [option]), 0)
                self.assertTrue(all(path.read_bytes() == custom for path in paths))
            before = cfg.read_bytes()
            stale = (REPO_ROOT / "skills" / name / "role-routes.json").read_bytes()
            for path, value in ((paths[1], stale), (paths[2], b"{}"),
                                (entries[3] / "scripts/select_roles.py", b"raise RuntimeError()"),
                                (entries[0] / "scripts/deepseek_quota.py", b"stale"),
                                (entries[1] / "scripts/worker_assessment.py", b"stale")):
                with self.subTest(target=path):
                    original = path.read_bytes()
                    path.write_bytes(value)
                    self.assertEqual(install.main(args + ["--check"]), 1)
                    self.assertEqual(install.main(args + ["--prompt-only"]), 1)
                    self.assertEqual(cfg.read_bytes(), before)
                    path.write_bytes(original)
            for path in paths:
                path.write_bytes(b'{"version":1,"roles":{}}')
            self.assertEqual(install.main(args + ["--check"]), 1)
            self.assertEqual(install.main(args + ["--prompt-only"]), 1)
            self.assertEqual(cfg.read_bytes(), before)

    def test_fleet_preserves_managed_entries_roles_and_other_prompt(self) -> None:
        for lang in ("zh-CN", "en"):
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                paseo = home / ".paseo"
                state = paseo / "shared-config"
                state.mkdir(parents=True)
                skill = "paseo-engineering"
                all_roots = (paseo, home / ".agents", home / ".codex", home / ".gemini/config")
                entries = [root / "skills" / skill for root in all_roots]
                release = state / "releases" / ("a" * 64) / "skills" / skill
                install.copy_skill_tree(REPO_ROOT / "skills" / skill, release, False)
                for entry in entries:
                    install.link_or_copy(release, entry, os.name == "nt", False)
                original = [(e.is_symlink(), e.resolve(), e.lstat().st_mtime_ns) for e in entries]
                record = {"version": 2, "skills": [skill], "managed_profile_ids": ["paseo_eng_worker_gemini"]}
                (state / "installed.json").write_text(json.dumps(record))
                cfg = paseo / "config.json"
                shared = "<!-- paseo-shared:start -->\nKeep this shared text.\n<!-- paseo-shared:end -->"
                old = f"{install.BLOCK_START}outdated rules{install.BLOCK_END}"
                profiles = [{"id": "paseo_eng_worker_gemini", "model": "gemini-custom", "thinkingOptionId": "low"},
                            {"id": "personal-role", "custom": [1, 2]}]
                daemon = {"agentProfiles": profiles, "appendSystemPrompt": f"Personal note.\n{old}\n{shared}"}
                cfg.write_text(json.dumps({"daemon": daemon}))
                args = ["--lang", lang, "--home", str(home), "--no-reload", "--skills", skill]
                before = cfg.read_bytes()
                self.assertEqual(0, install.main(args + ["--prompt-only", "--dry-run"]))
                self.assertEqual(before, cfg.read_bytes())
                self.assertEqual(0, install.main(args + ["--prompt-only"]))
                installed = cfg.read_bytes()
                self.assertEqual(0, install.main(args))
                self.assertEqual(installed, cfg.read_bytes())
                self.assertEqual(0, install.main(args + ["--check"]))
                self.assertEqual(original, [(e.is_symlink(), e.resolve(), e.lstat().st_mtime_ns) for e in entries])
                result = json.loads(installed)["daemon"]
                self.assertEqual(result["agentProfiles"], profiles)
                self.assertNotIn(old, result["appendSystemPrompt"])
                for text in ("Personal note.", shared, "review-policy.json"):
                    self.assertIn(text, result["appendSystemPrompt"])
                stale = installed.replace(b"Keep this shared text.", b"old/paseo-engineering/SKILL.md")
                cfg.write_bytes(stale)
                self.assertEqual(1, install.main(args + ["--check"]))
                self.assertEqual(stale, cfg.read_bytes())
                cfg.write_bytes(installed)
                for invalid in ("{}", '{"version":99}', "null"):
                    (release / "review-policy.json").write_text(invalid)
                    self.assertEqual(1, install.main(args + ["--check"]))
                    self.assertEqual(1, install.main(args + ["--prompt-only"]))
                    self.assertEqual(installed, cfg.read_bytes())
                (state / "installed.json").write_text('{"skills": null}')
                self.assertEqual(1, install.main(args))
                self.assertEqual(installed, cfg.read_bytes())

    def test_prompt_inner_marker_damage_preserves_personal_rules(self):
        for kind in ("engineering", "shared"):
            start, end = (f"<!-- paseo-{kind}:{edge} -->" for edge in ("start", "end"))
            for sep in ("_", "", "-"):
                broken = start + "A" + end.replace(":", sep) + "PERSONAL" + start.replace(":", sep) + "B" + end
                with self.subTest(kind=kind, sep=sep), self.assertRaises(ValueError):
                    install.upsert_system_prompt(broken, "new")
        for rule in ("主会话不得覆写用户未提交的文件。", "主会话不得写入全局配置。",
                     "The Coordinator must not write to global configuration.",
                     "The primary session must not overwrite user files.",
                     "Read paseo-engineering/SKILL.md before using select_roles.py."):
            self.assertEqual(install.upsert_system_prompt(rule, "new"), "new\n\n" + rule)
        for ban in ("协调官严禁\n写业务代码或手工解冲突。", "The Coordinator never\nwrites production code."):
            with self.subTest(ban=ban), self.assertRaises(ValueError):
                install.upsert_system_prompt(ban, "new")

    def test_ambiguous_prompt_body_is_never_replaced(self):
        for kind in ("engineering", "shared"):
            start, end = (f"<!-- paseo-{kind}:{edge} -->" for edge in ("start", "end"))
            for inner in ("<!-- unrelated -->", "<!--", "-->", "paseo_engineering:end", "paseo-\nshared:start"):
                with self.subTest(kind=kind, inner=inner), self.assertRaises(ValueError):
                    install.upsert_system_prompt(start + "A" + inner + "PERSONAL" + "B" + end, "new")
        old = install.BLOCK_START + "old" + install.BLOCK_END
        personal = "<!-- unrelated -->\n仅在 L3 时，主会话不得写业务代码。\n"
        self.assertEqual(install.upsert_system_prompt(old + personal + old, "new"), "new" + personal)

    def test_personal_prompt_limits_are_not_blanket_bans(self):
        for rule in ("仅在 L3 时，主会话不得写业务代码。", "主会话不得写业务代码，除非获准。",
                     "The Coordinator must not write production code during L3.",
                     "仅在 L3 时，\n主会话不得写业务代码。",
                     "The Coordinator must not write production code\nduring L3.",
                     "For this task the Coordinator never writes production code.",
                     "Gear 1 uses an isolated workspace for this project."):
            with self.subTest(rule=rule):
                self.assertEqual(install.upsert_system_prompt(rule, "new"), "new\n\n" + rule)
        for ban in ("主会话不得写业务代码。", "The Coordinator must not write production code.",
                    "The Coordinator never\nwrites production code or resolves conflicts manually."):
            with self.subTest(ban=ban), self.assertRaises(ValueError):
                install.upsert_system_prompt("Personal. " + ban + " More.", "new")

    def test_markdown_legacy_rules_in_shared_prompt(self):
        for suffix, ban, scoped in (
            ("", "The Coordinator never writes production code or resolves conflicts manually.",
             "The Coordinator must not write production code\nduring L3."),
            (".zh-CN", "协调官严禁写业务代码或手工解冲突。", "仅在 L3 时，\n主会话不得写业务代码。"),
        ):
            body = json.loads((REPO_ROOT / f"profiles{suffix}.json").read_bytes())["append_system_prompt"]
            start = f"<!-- paseo-shared:start -->\n{body}\nPersonal notes without punctuation\n"
            end = "\n<!-- paseo-shared:end -->"
            wrapped = ban.replace("never ", "never\n  ").replace("严禁", "严禁\n  ")
            for item in ("- " + ban, ban, wrapped, "* **" + wrapped + "**", "  + _" + ban + "_",
                         "1. **" + ban[:-1] + "**" + ban[-1], "2) " + wrapped, "> - " + ban,
                         "### " + ban, "（3）" + ban, "一、" + ban, "- [ ] " + ban, "• " + ban,
                         "2）" + ban, "**- " + ban + "**", "1. " + wrapped.replace("\n", "  \r\n"),
                         "> **" + wrapped.replace("\n", "\n> ") + "**", "- " + ban[:-1] + "\n- Other"):
                with self.subTest(item=item), self.assertRaises(ValueError):
                    install.upsert_system_prompt(start + item + end, "new")
            for item in ("- **" + scoped + "**", "1) " + scoped, "> " + scoped.replace("\n", "\n> "),
                         "* " + scoped.replace("\n", "  \r\n")):
                prompt = start + item + end
                with self.subTest(item=item):
                    self.assertEqual(install.upsert_system_prompt(prompt, "new"), "new\n\n" + prompt)

    def test_risk_prompt_conflicts_and_install_order(self):
        for lang, suffix, ban in (("en", "", "The Coordinator never writes production code."),
                                  ("zh-CN", ".zh-CN", "协调官严禁写业务代码或手工解冲突。")):
            manifest = json.loads((REPO_ROOT / f"profiles{suffix}.json").read_bytes())
            body = manifest["append_system_prompt"].replace("{{SKILL_PATH:paseo-engineering}}",
                                                            "bundle/skills/paseo-engineering/SKILL.md")
            shared = f"<!-- paseo-shared:start -->\n{body}\nOther skill.\n<!-- paseo-shared:end -->"
            full_ban = ban if suffix else "The Coordinator never writes production code or resolves conflicts manually."
            listed = shared.replace("Other skill.", "Notes\n- " + full_ban)
            old = f"bundle/paseo-engineering/SKILL.md {ban}"
            ambiguous = []
            for kind in ("engineering", "shared"):
                start, end = (f"<!-- paseo-{kind}:{edge} -->" for edge in ("start", "end"))
                for prefix in ("paseo_", "paseo-\n", ""):
                    inner = (end + "PERSONAL" + start).replace("paseo-", prefix) if prefix else "PERSONAL"
                    ambiguous.append(start + old + inner + old + end)
            for first in (True, False):
                with self.subTest(lang=lang, shared_first=first), tempfile.TemporaryDirectory() as tmp:
                    home = Path(tmp).resolve()
                    cfg = home / ".paseo" / "config.json"
                    cfg.parent.mkdir()
                    args = ["--lang", lang, "--home", str(home), "--no-reload", "--skills", "paseo-engineering"]
                    custom = ("The Coordinator must not write to global configuration." if lang == "en"
                              else "主会话不得覆写用户未提交的文件。主会话不得写入全局配置。")
                    custom += ("The Coordinator must not write production code during L3." if lang == "en"
                               else "仅在 L3 时，主会话不得写业务代码。")
                    wrapped = ban.replace("never ", "never\n").replace("严禁", "严禁\n")
                    broken = (install.BLOCK_START + "old<!-- paseo-engineering_end -->PERSONAL"
                              "<!-- paseo-engineeringstart -->old" + install.BLOCK_END)
                    bad = [install.BLOCK_START + ban, ban + install.BLOCK_END,
                           "<!-- paseo-engineering:star -->" + ban + install.BLOCK_END,
                           "<!-- paseo-shared:start -->" + ban,
                           shared.replace(body, "old/paseo-engineering/SKILL.md review-policy.json "
                                          "role-routes.json select_roles.py"),
                           shared.replace("L1", "old"), shared.replace("Other skill.", ban), listed,
                           install.BLOCK_START + shared + install.BLOCK_END, ban, broken, wrapped,
                           shared.replace("Other skill.", wrapped), broken.replace("engineering", "shared")] + ambiguous
                    for text in bad:
                        initial = json.dumps({"daemon": {"appendSystemPrompt": custom + text}}).encode()
                        cfg.write_bytes(initial)
                        self.assertEqual(install.main(args), 1)
                        self.assertEqual(cfg.read_bytes(), initial)
                        self.assertFalse((cfg.parent / "skills").exists())
                    cfg.write_text(json.dumps({"daemon": {"appendSystemPrompt": custom + (shared if first else "")}}))
                    self.assertEqual(install.main(args), 0)
                    data = json.loads(cfg.read_bytes())
                    if not first:
                        data["daemon"]["appendSystemPrompt"] += shared
                        cfg.write_text(json.dumps(data))
                    self.assertEqual(install.main(args), 0)
                    self.assertEqual(install.main(args + ["--check"]), 0)
                    prompt = data["daemon"]["appendSystemPrompt"]
                    self.assertIn(custom, prompt)
                    for text in bad:
                        data["daemon"]["appendSystemPrompt"] = prompt + text
                        conflict = json.dumps(data).encode()
                        cfg.write_bytes(conflict)
                        for option in ("--check", "--prompt-only"):
                            self.assertEqual(install.main(args + [option]), 1)
                            self.assertEqual(cfg.read_bytes(), conflict)

    def test_engineering_prompt_dedup_and_nested_block_protection(self) -> None:
        old = f"{install.BLOCK_START}old{install.BLOCK_END}"
        new = f"{install.BLOCK_START}new{install.BLOCK_END}"
        self.assertEqual(install.upsert_system_prompt(old + "keep" + old, new), new + "keep")
        with self.assertRaises(ValueError):
            install.upsert_system_prompt(old.replace("old", "<!-- paseo-shared:start -->"), new)
        with self.assertRaises(ValueError):
            install.upsert_system_prompt(f"<!-- paseo-shared:start -->{old}<!-- paseo-shared:end -->", new)

    def test_installer_overlapping_paseo_home_does_not_self_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            codex_home = home / ".codex"
            # Dry-run before ~/.codex/skills exists must also detect overlap cleanly
            rc_dry = install.main(["--lang", "en", "--home", str(home), "--paseo-home", str(codex_home), "--dry-run"])
            self.assertEqual(rc_dry, 0)
            rc = install.main(["--lang", "en", "--home", str(home), "--paseo-home", str(codex_home), "--no-reload"])
            self.assertEqual(rc, 0)
            target = codex_home / "skills" / "paseo-engineering"
            self.assertFalse(target.is_symlink())
            self.assertTrue((target / "SKILL.md").is_file())

    def test_installer_rejects_corrupt_non_dict_or_symlinked_config_and_replaces_skill_symlink(self) -> None:
        # 1. Invalid JSON and non-dict JSON structures return exit code 1 with zero orphan .bak files
        for bad_raw in ("{corrupt json", "[]\n", '{"daemon": []}\n', '{"daemon": {"appendSystemPrompt": []}}\n'):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp) / "home"
                paseo_dir = home / ".paseo"
                paseo_dir.mkdir(parents=True)
                cfg = paseo_dir / "config.json"
                cfg.write_text(bad_raw, encoding="utf-8")

                rc = install.main(["--lang", "en", "--home", str(home), "--no-reload"])
                self.assertEqual(rc, 1, f"Expected exit code 1 for config payload: {bad_raw!r}")
                self.assertEqual(cfg.read_text(encoding="utf-8"), bad_raw)
                self.assertEqual(list(paseo_dir.glob("*.bak")), [])

        # 2. Symlinked config.json returns exit code 1 without modifying symlink target
        with tempfile.TemporaryDirectory() as tmp_sym:
            base = Path(tmp_sym)
            ext_cfg = base / "external_config.json"
            ext_cfg.write_text('{"daemon": {}}\n', encoding="utf-8")
            home = base / "home"
            paseo_dir = home / ".paseo"
            paseo_dir.mkdir(parents=True)
            (paseo_dir / "config.json").symlink_to(ext_cfg)

            rc_sym = install.main(["--lang", "en", "--home", str(home), "--no-reload"])
            self.assertEqual(rc_sym, 1)
            self.assertEqual(ext_cfg.read_text(encoding="utf-8"), '{"daemon": {}}\n')
            self.assertEqual(list(paseo_dir.glob("*.bak")), [])

        # 3. Pre-existing symlink ~/.paseo/skills/<skill> -> repo/skills/<skill> is replaced by standalone directory
        with tempfile.TemporaryDirectory() as tmp_link:
            home = Path(tmp_link) / "home"
            canonical_skill = home / ".paseo" / "skills" / "paseo-engineering"
            canonical_skill.parent.mkdir(parents=True)
            canonical_skill.symlink_to(REPO_ROOT / "skills" / "paseo-engineering", target_is_directory=True)
            self.assertTrue(canonical_skill.is_symlink())

            rc_rep = install.main(["--skills", "paseo-engineering", "--home", str(home), "--no-reload"])
            self.assertEqual(rc_rep, 0)
            self.assertFalse(canonical_skill.is_symlink())
            self.assertTrue((canonical_skill / "SKILL.md").is_file())

    def test_fleet_profiles_manifests_contract_and_parity(self) -> None:
        manifest_pairs = [
            ("profiles.json", "profiles/paseo-profiles.en.json"),
            ("profiles.zh-CN.json", "profiles/paseo-profiles.zh-CN.json"),
        ]
        expected_targets = ["paseo", "antigravity", "codex", "agents"]
        expected_keys = {
            "version",
            "enable_paseo_tools",
            "append_system_prompt",
            "skill_targets",
            "profiles",
        }
        forbidden_marker_re = re.compile(r"<!--\s*paseo-(?:shared|engineering):[^>]*-->")
        skill_placeholder_re = re.compile(r"\{\{SKILL_PATH:([A-Za-z0-9._-]+)\}\}")
        any_skill_placeholder_re = re.compile(r"\{\{SKILL_PATH[^}]*\}\}")
        profile_ids_by_manifest: dict[str, list[str]] = {}

        for manifest_rel, legacy_rel in manifest_pairs:
            with self.subTest(manifest=manifest_rel):
                manifest_path = REPO_ROOT / manifest_rel
                legacy_path = REPO_ROOT / legacy_rel
                self.assertTrue(manifest_path.is_file(), f"Missing {manifest_rel}")
                self.assertTrue(legacy_path.is_file(), f"Missing {legacy_rel}")

                raw = manifest_path.read_text(encoding="utf-8")
                self.assertNotIn("\r\n", raw, f"CRLF line endings found in {manifest_rel}")
                self.assertTrue(raw.endswith("\n"), f"Missing trailing newline in {manifest_rel}")
                data = json.loads(raw)
                self.assertEqual(
                    raw,
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    f"{manifest_rel} must be formatted with 2-space indent, ensure_ascii=False, and trailing newline",
                )

                self.assertEqual(set(data.keys()), expected_keys)
                self.assertIs(type(data["version"]), int)
                self.assertEqual(data["version"], 1)
                self.assertIs(data["enable_paseo_tools"], True)
                self.assertEqual(data["skill_targets"], expected_targets)

                legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    data["profiles"],
                    legacy["agentProfiles"],
                    f"Profile drift between {manifest_rel} and {legacy_rel}",
                )
                self.assertEqual(len(data["profiles"]), 8)
                ids = [entry["id"] for entry in data["profiles"]]
                self.assertEqual(len(ids), len(set(ids)), f"Duplicate profile IDs in {manifest_rel}")
                profile_ids_by_manifest[manifest_rel] = ids

                legacy_tpl = legacy["appendSystemPromptTemplate"].strip()
                self.assertTrue(legacy_tpl.startswith(install.BLOCK_START))
                self.assertTrue(legacy_tpl.endswith(install.BLOCK_END))
                expected_prompt = (
                    legacy_tpl[len(install.BLOCK_START) : -len(install.BLOCK_END)]
                    .strip()
                    .replace("{{SKILL_PATH}}", "{{SKILL_PATH:paseo-engineering}}")
                )

                prompt = data["append_system_prompt"]
                self.assertIsInstance(prompt, str)
                self.assertEqual(prompt, expected_prompt)
                self.assertIsNone(
                    forbidden_marker_re.search(prompt),
                    f"Managed block marker leaked into append_system_prompt in {manifest_rel}",
                )
                self.assertNotIn("{{SKILL_PATH}}", prompt)

                all_tokens = any_skill_placeholder_re.findall(prompt)
                named_skills = skill_placeholder_re.findall(prompt)
                self.assertTrue(named_skills, f"Expected at least one {{{{SKILL_PATH:<name>}}}} in {manifest_rel}")
                self.assertEqual(
                    len(all_tokens),
                    len(named_skills),
                    f"Malformed SKILL_PATH placeholder in {manifest_rel}: {all_tokens}",
                )
                for skill_name in named_skills:
                    skill_md = REPO_ROOT / "skills" / skill_name / "SKILL.md"
                    self.assertTrue(
                        skill_md.is_file(),
                        f"Referenced skill '{skill_name}' missing at {skill_md.relative_to(REPO_ROOT)}",
                    )

                self.assertEqual(scan_text_violations(raw), [])

        self.assertEqual(
            profile_ids_by_manifest["profiles.json"],
            profile_ids_by_manifest["profiles.zh-CN.json"],
        )

    def test_github_workflows_sha_pinned_and_governance_baseline(self) -> None:
        for required_rel in (
            "AGENTS.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            ".editorconfig",
            ".gitattributes",
            ".github/CODEOWNERS",
            ".github/dependabot.yml",
            ".github/workflows/ci.yml",
        ):
            self.assertTrue((REPO_ROOT / required_rel).is_file(), f"Missing governance/CI file: {required_rel}")

        gitattributes = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
        for ignored_entry in (".github export-ignore", "tests export-ignore", "AGENTS.md export-ignore", "code-health.json export-ignore"):
            self.assertIn(ignored_entry, gitattributes)

        uses_re = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)", re.MULTILINE)
        sha_re = re.compile(r"^[^@]+@[0-9a-f]{40}$")
        wf_files = sorted(
            p for p in (REPO_ROOT / ".github" / "workflows").glob("*")
            if p.is_file() and p.suffix.lower() in (".yml", ".yaml")
        )
        self.assertGreater(len(wf_files), 0)
        for wf in wf_files:
            raw = wf.read_text(encoding="utf-8")
            rel = wf.relative_to(REPO_ROOT)
            self.assertRegex(
                raw,
                r"(?m)^permissions:\s*(?:\{\s*\}|\{\s*contents:\s*read\s*\}|\n\s+contents:\s*read\b)",
                f"Missing least-privilege permissions in {rel}",
            )
            self.assertIn("timeout-minutes:", raw, f"Missing timeout-minutes in {rel}")
            matches = list(uses_re.finditer(raw))
            self.assertGreater(len(matches), 0, f"Expected at least one uses: step in {rel}")
            checkout_count = 0
            for m in matches:
                ref = m.group(1).strip().strip("'\"")
                if ref.startswith(("./", "docker://")):
                    continue
                self.assertRegex(ref, sha_re, f"Unpinned GitHub Action '{ref}' in {rel}")
                if ref.lower().startswith("actions/checkout@"):
                    checkout_count += 1
            if checkout_count:
                persist_false_hits = re.findall(
                    r"(?m)(?:^\s*persist-credentials:\s*false\b|\{[^}\n]*\bpersist-credentials:\s*false\b)",
                    raw,
                )
                self.assertEqual(
                    len(persist_false_hits),
                    checkout_count,
                    f"Every actions/checkout in {rel} must set persist-credentials: false",
                )

    def test_python38_ast_compatibility_and_zero_dead_code(self) -> None:
        forbidden_39_attrs = {"removeprefix", "removesuffix", "is_relative_to"}
        forbidden_39_modules = {"tomllib", "zoneinfo", "graphlib"}
        py_files = [
            p for p in sorted(REPO_ROOT.rglob("*.py"))
            if ".git" not in p.parts and "__pycache__" not in p.parts
        ]
        self.assertGreaterEqual(len(py_files), 8)
        for py in py_files:
            rel = py.relative_to(REPO_ROOT)
            src = py.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(rel), feature_version=(3, 8))

            defined_priv: dict[str, int] = {}
            imported: dict[str, int] = {}
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("_"):
                    defined_priv[node.name] = node.lineno
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        mod_root = alias.name.split(".")[0]
                        self.assertNotIn(mod_root, forbidden_39_modules, f"Python 3.9+ module '{mod_root}' in {rel}")
                        imported[alias.asname or mod_root] = node.lineno
                elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
                    if node.module:
                        mod_root = node.module.split(".")[0]
                        self.assertNotIn(mod_root, forbidden_39_modules, f"Python 3.9+ module '{mod_root}' in {rel}")
                    for alias in node.names:
                        imported[alias.asname or alias.name] = node.lineno

            used_names: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    used_names.add(node.id)
                elif isinstance(node, ast.Attribute):
                    self.assertNotIn(
                        node.attr,
                        forbidden_39_attrs,
                        f"Python 3.9+ method '.{node.attr}' used in {rel}:{getattr(node, 'lineno', '?')}",
                    )
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("isinstance", "issubclass"):
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.BinOp) and isinstance(node.args[1].op, ast.BitOr):
                        self.fail(f"Python 3.10+ X | Y union in isinstance/issubclass at {rel}:{node.lineno}")

            for name, line in imported.items():
                self.assertIn(name, used_names, f"Unused import '{name}' in {rel}:{line}")
            for name, line in defined_priv.items():
                self.assertIn(name, used_names, f"Unused private helper '{name}' in {rel}:{line}")

    def test_code_health_harness_and_layer_isolation(self) -> None:
        script = REPO_ROOT / "skills" / "repo-hardening" / "scripts" / "check_code_health.py"
        spec = importlib.util.spec_from_file_location("repo_code_health", str(script))
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        report = mod.verify_repository(REPO_ROOT)
        self.assertTrue(report["ok"], f"Code health violations: {report['violations']}")

    def test_release_pipeline_files_and_export_ignore_contract(self) -> None:
        for rel in ("VERSION", "CHANGELOG.md", "release.config.json", ".github/workflows/release.yml"):
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing release pipeline file: {rel}")

        gitattributes = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertRegex(gitattributes, r"(?m)^release\.config\.json export-ignore$")
        self.assertNotIn("scripts export-ignore", gitattributes)
        self.assertNotRegex(gitattributes, r"(?m)^/?scripts(?:/\S*)?\s+export-ignore\b")

        release_wf = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        for needle in (
            'tags:\n      - "v*"',
            "cancel-in-progress: false",
            "needs: [verify, verify-windows]",
            'release_tool.py verify --repo . --tag "$GITHUB_REF_NAME"',
            'release_tool.py verify --repo . --tag "$env:GITHUB_REF_NAME"',
            "actions/attest-build-provenance@",
            '"git", "ls-files", "-z"',
            '"scripts/install.py"',
            'f"{prefix}/release.config.json"',
            "--draft=false",
            "--json tagName,isDraft,isPrerelease,assets",
        ):
            self.assertIn(needle, release_wf, f"release.yml missing: {needle}")
        self.assertNotIn("setup-node", release_wf)
        self.assertNotIn('f"{prefix}/scripts/"', release_wf)
        edit_block = release_wf.split("edit_args=(", 1)[1].split('gh release edit "${edit_args[@]}"', 1)[0]
        self.assertIn("--draft=false", edit_block)
        self.assertNotIn("--latest", edit_block, "Retried releases must never move /releases/latest")
        create_block = release_wf.split("create_args=(", 1)[1].split('gh release create "${create_args[@]}"', 1)[0]
        self.assertIn("--latest", create_block)

        ci_wf = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertEqual(ci_wf.count("release_tool.py verify --repo ."), 2)
        self.assertIn('"paseo-engineering/release.config.json"', ci_wf)
        self.assertIn('"git", "ls-files", "-z"', ci_wf)
        for rel, wf_text in (("release.yml", release_wf), ("ci.yml", ci_wf)):
            core_block = wf_text.split("core_required = {", 1)[1].split("}", 1)[0]
            for core in ('"LICENSE",', '"VERSION",', '"CHANGELOG.md",', '"profiles.zh-CN.json",', '"scripts/install.py",'):
                self.assertIn(core, core_block, f"{rel} static core_required missing {core}")
            self.assertNotIn("profiles.zh-CN.md", wf_text)
            self.assertIn("required_rel = sorted(core_required | tracked_shipped)", wf_text)

    def test_self_repo_release_metadata_tracks_version_file(self) -> None:
        release_tool = _load_release_tool()
        version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
        self.assertIsNotNone(match, f"VERSION must be a stable X.Y.Z SemVer, got {version!r}")
        assert match is not None

        for tag in ("", f"v{version}", f"v{version}-rc.1"):
            with self.subTest(tag=tag):
                res = release_tool.verify_release_metadata(REPO_ROOT, tag=tag)
                self.assertTrue(res["ok"], f"Self-repo release verify failed for {tag!r}: {res['errors']}")
                self.assertEqual(res["version"], version)
                self.assertTrue(res["changelog"] and res["changelog"]["body"].strip())
                self.assertEqual(res["config"]["projectName"], "Paseo Engineering")
                self.assertEqual(res["config"]["repoSlug"], "Scrates1/paseo-engineering")
                self.assertEqual(res["config"]["archivePrefix"], "paseo-engineering")
                self.assertEqual(res["config"]["prereleaseMode"], "tag-only")
                self.assertEqual(res["releaseInfo"]["isPrerelease"], tag.endswith("-rc.1"))

        wrong_tag = f"v{int(match.group(1)) + 1}.0.0"
        wrong = release_tool.verify_release_metadata(REPO_ROOT, tag=wrong_tag)
        self.assertFalse(wrong["ok"], f"Mismatched tag {wrong_tag} must fail against VERSION {version}")

        insp = release_tool.inspect_repository(REPO_ROOT)
        self.assertTrue(insp["hasReleaseConfig"])
        self.assertEqual(insp["detectedPrimaryVersion"], version)
        self.assertTrue(insp["workflows"]["hasReleaseWorkflow"])
        self.assertTrue(insp["workflows"]["hasSlsaProvenance"])
        self.assertEqual(insp["workflows"]["unpinnedActionCount"], 0)

    def test_research_delegation_policy(self) -> None:
        skill = REPO_ROOT / "skills" / "paseo-engineering"
        policy = (skill / "SKILL.md").read_text(encoding="utf-8")
        self.assertRegex(policy, r"work alone or delegate .*read-only.*Explorer")
        self.assertNotRegex(policy, r"Do not create or call any child during research|Dispatch only after")
        for mode in ("mode-deep-solve", "mode-explore-spike"):
            text = (skill / "references" / (mode + ".md")).read_text(encoding="utf-8")
            self.assertRegex(text, r"actual design authors.*record-explore --author-models")
            self.assertNotRegex(text, r"without delegation|sole author|only the actual Coordinator")

        for suffix, choice, ban in (
            ("", "work alone or delegate", "Never create or call a child|Dispatch only after|without delegation"),
            (".zh-CN", "自行调研或委派", "不创建或调用子|实施后才派单|不另派子会话"),
        ):
            with self.subTest(locale=suffix):
                fleet = json.loads((REPO_ROOT / f"profiles{suffix}.json").read_text(encoding="utf-8"))
                prompt = fleet["append_system_prompt"]
                self.assertIn(choice, prompt)
                self.assertIn("[Explorer]", prompt.split("Gear 1")[0])
                self.assertNotRegex(prompt + " ".join(p["notes"] for p in fleet["profiles"]), ban)
                readme = (REPO_ROOT / f"README{suffix}.md").read_text(encoding="utf-8")
                self.assertNotRegex(readme, r"primary session without children|不提前调用子会话|single-session discovery|主会话探源")
                diagram = readme.split("sequenceDiagram", 1)[1].split("```", 1)[0]
                self.assertRegex(diagram, r"opt .*Explorer")
                self.assertLess(diagram.index("Explorer-->>Coord"), diagram.index("record-explore"))

    def test_cross_locale_profiles_key_set_technical_fields_and_skill_path_parity(self) -> None:
        en = json.loads((REPO_ROOT / "profiles.json").read_text(encoding="utf-8"))
        zh = json.loads((REPO_ROOT / "profiles.zh-CN.json").read_text(encoding="utf-8"))
        self.assertEqual(set(en.keys()), set(zh.keys()))
        for key in ("version", "enable_paseo_tools", "skill_targets"):
            self.assertEqual(en[key], zh[key], f"Top-level technical field drift: {key}")

        self.assertEqual(len(en["profiles"]), len(zh["profiles"]))
        localized = ("name", "notes")
        for en_p, zh_p in zip(en["profiles"], zh["profiles"]):
            with self.subTest(profile=en_p.get("id")):
                self.assertEqual(set(en_p.keys()), set(zh_p.keys()))
                for key in en_p:
                    if key not in localized:
                        self.assertEqual(en_p[key], zh_p[key], f"Technical field drift on '{key}'")

        skill_path_re = re.compile(r"\{\{SKILL_PATH:([A-Za-z0-9._-]+)\}\}")
        en_skills = set(skill_path_re.findall(en["append_system_prompt"]))
        zh_skills = set(skill_path_re.findall(zh["append_system_prompt"]))
        self.assertTrue(en_skills)
        self.assertEqual(en_skills, zh_skills)

    def test_antigravity_profiles_use_canonical_model_ids_and_thinking_option_ids(self) -> None:
        suffixed_re = re.compile(r"-(?:low|medium|high|xhigh)$", re.IGNORECASE)
        allowed_thinking = {"low", "medium", "high", "xhigh"}
        expected_antigravity = {
            "paseo_eng_coordinator": ("gemini-4-carbon", "high"),
            "paseo_eng_triage": ("gemini-4-carbon", "high"),
            "paseo_eng_explorer": ("gemini-4-carbon", "high"),
            "paseo_eng_worker_gemini": ("gemini-4-carbon", "high"),
            "paseo_eng_reviewer_gemini": ("gemini-4-neon", "xhigh"),
        }
        manifests = [
            ("profiles.json", "profiles"),
            ("profiles.zh-CN.json", "profiles"),
            ("profiles/paseo-profiles.en.json", "agentProfiles"),
            ("profiles/paseo-profiles.zh-CN.json", "agentProfiles"),
        ]
        snapshots: list[dict[str, tuple[str, str]]] = []

        for rel_path, key in manifests:
            with self.subTest(manifest=rel_path):
                raw = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
                data = json.loads(raw)
                self.assertEqual(raw, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                codex = {p["id"]: (p["model"], p["thinkingOptionId"]) for p in data[key] if p["provider"] == "codex"}
                self.assertEqual(codex, {
                    "paseo_eng_redteam_codex": ("gpt-6.3-astra", "xhigh"),
                    "paseo_eng_worker_codex": ("gpt-6.3-astra", "high"),
                    "paseo_eng_reviewer_codex": ("gpt-6.3-astra", "xhigh"),
                })
                for profile in data[key]:
                    self.assertNotRegex(" ".join(profile[k] for k in ("provider", "model", "name", "notes")),
                                        r"(?i)claude|anthropic|opus|sonnet|haiku")
                ag_entries = [p for p in data[key] if p.get("provider") == "antigravity"]
                self.assertEqual(len(ag_entries), len(expected_antigravity))
                seen: dict[str, tuple[str, str]] = {}
                for entry in ag_entries:
                    pid = entry["id"]
                    model = entry.get("model", "")
                    thinking = entry.get("thinkingOptionId")
                    self.assertIsNone(
                        suffixed_re.search(model),
                        f"{rel_path}:{pid} embeds deprecated thinking suffix in model '{model}'",
                    )
                    self.assertIn(thinking, allowed_thinking, f"{rel_path}:{pid} invalid thinkingOptionId={thinking!r}")
                    seen[pid] = (model, thinking)
                self.assertEqual(seen, expected_antigravity)
                snapshots.append(seen)

        for snap in snapshots[1:]:
            self.assertEqual(snap, snapshots[0])

    def test_release_showcase_bridge_workflows_ordering_and_three_skill_handoff(self) -> None:
        release_wf = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        publish_section = release_wf.split("\n  publish:\n", 1)[1]
        pos_extract = publish_section.index('--write-notes "${RUNNER_TEMP}/release-notes.md"')
        pos_gate = publish_section.index('--release-notes "${RUNNER_TEMP}/release-notes.md"')
        pos_attest = publish_section.index("actions/attest-build-provenance@")
        pos_upload = publish_section.index("gh release upload")
        pos_edit = publish_section.index("gh release edit")
        pos_create = publish_section.index("gh release create")
        pos_readback = publish_section.index('--json body --jq \'.body\' > "${RUNNER_TEMP}/published-release-notes.md"')
        pos_readback_verify = publish_section.index('--release-notes "${RUNNER_TEMP}/published-release-notes.md"')

        self.assertLess(pos_extract, pos_gate)
        self.assertLess(pos_gate, pos_attest)
        self.assertLess(pos_gate, pos_upload)
        self.assertLess(pos_gate, pos_edit)
        self.assertLess(pos_gate, pos_create)
        self.assertLess(pos_create, pos_readback)
        self.assertLess(pos_readback, pos_readback_verify)
        self.assertIn('--match-file "${RUNNER_TEMP}/release-notes.md"', publish_section[pos_readback_verify:])
        self.assertEqual(publish_section.count('--notes-file "${RUNNER_TEMP}/release-notes.md"'), 2)

        # Verify Linux & Windows pre-publish jobs and ci.yml also run notes showcase verification
        self.assertIn('--release-notes "${RUNNER_TEMP}/release-notes.md"', release_wf.split("\n  verify-windows:\n", 1)[0])
        self.assertIn('--release-notes "$env:RUNNER_TEMP/release-notes.md"', release_wf)
        ci_wf = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn('--release-notes "${RUNNER_TEMP}/release-notes.md"', ci_wf)
        self.assertIn('--release-notes "$env:RUNNER_TEMP/release-notes.md"', ci_wf)

        # Verify release-workflow.md template enforces vendoring both scripts, pre-write gate, and live body read-back
        wf_tpl = (REPO_ROOT / "skills" / "release-engineering" / "references" / "release-workflow.md").read_text(encoding="utf-8")
        self.assertIn("scripts/release_tool.py", wf_tpl)
        self.assertIn("scripts/verify_showcase.py", wf_tpl)
        tpl_shape5_yaml = wf_tpl.split("### Shape 5", 1)[1].split("```yaml", 1)[1].split("```", 1)[0]
        pos_tpl_write = tpl_shape5_yaml.index('--write-notes "${RUNNER_TEMP}/release-notes.md"')
        pos_tpl_gate = tpl_shape5_yaml.index('scripts/verify_showcase.py --release-notes "${RUNNER_TEMP}/release-notes.md"')
        self.assertLess(pos_tpl_write, pos_tpl_gate)
        self.assertLess(pos_tpl_gate, tpl_shape5_yaml.index("gh release upload"))
        self.assertLess(pos_tpl_gate, tpl_shape5_yaml.index("gh release edit"))
        self.assertLess(pos_tpl_gate, tpl_shape5_yaml.index("gh release create"))
        self.assertIn("--json body --jq '.body'", wf_tpl)
        self.assertIn("--match-file", wf_tpl)

        # Verify verify_showcase.py does not duplicate release_tool.py's prose analyzer / term allowlist
        vs_src = (REPO_ROOT / "skills" / "oss-showcase" / "scripts" / "verify_showcase.py").read_text(encoding="utf-8")
        self.assertNotIn("NOTES_TECH_ALLOWLIST", vs_src)
        self.assertNotIn("_find_notes_english_leaks_in_zh", vs_src)

        # Verify three-skill handoff across SKILL.md files (proactive loading, role allocation, no extra user stop)
        rel_skill = (REPO_ROOT / "skills" / "release-engineering" / "SKILL.md").read_text(encoding="utf-8")
        oss_skill = (REPO_ROOT / "skills" / "oss-showcase" / "SKILL.md").read_text(encoding="utf-8")
        eng_skill = (REPO_ROOT / "skills" / "paseo-engineering" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("oss-showcase", rel_skill)
        self.assertIn("scripts/verify_showcase.py", rel_skill)
        self.assertIn("proactively load", rel_skill)
        self.assertIn("Release Page & Release Notes Acceptance Branch", oss_skill)
        self.assertIn("--expect-sha256", oss_skill)
        self.assertIn("never sufficient", oss_skill)
        self.assertIn("without adding an extra human confirmation stop", oss_skill)
        self.assertIn("Release & Showcase Three-Skill Handoff", eng_skill)
        self.assertIn("Perspective Allocation Across Existing Roles", eng_skill)
        self.assertIn("no new profile", eng_skill)
        self.assertIn("zero nested subagent dispatching", eng_skill)


if __name__ == "__main__":
    unittest.main()
