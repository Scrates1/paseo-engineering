from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
FLOW_PATH = REPO_ROOT / "skills" / "paseo-engineering" / "scripts" / "flow.py"


def _load_flow():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("paseo_gatekeeper_flow", str(FLOW_PATH))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        return module
    finally:
        sys.dont_write_bytecode = prev


def _rmtree(path: Path) -> None:
    def _recover(func, target, _exc):
        with contextlib.suppress(OSError):
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)

    if not path.exists() and not path.is_symlink():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_recover)
    else:
        shutil.rmtree(path, onerror=lambda f, p, e: _recover(f, p, e[1]))


flow = _load_flow()

MOCK_PASEO_SOURCE = r'''
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path


def rm_tree(target):
    def recover(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=recover)
    else:
        shutil.rmtree(target, onerror=lambda f, p, e: recover(f, p, e[1]))


root = Path(os.environ["MOCK_PASEO_ROOT"])
root.mkdir(parents=True, exist_ok=True)
argv = sys.argv[1:]
home = None
if len(argv) >= 2 and argv[0] == "--home":
    home = argv[1]
    argv = argv[2:]
with (root / "calls.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv, "home": home, "paseo_host": os.environ.get("PASEO_HOST")}) + "\n")
mode = os.environ.get("MOCK_PASEO_MODE", "ok")
if mode == "daemon-down":
    sys.stderr.write("Error: connect ECONNREFUSED 127.0.0.1:6767 - is the daemon running?\n")
    sys.exit(1)
if mode == "fail":
    sys.stderr.write("Error: internal workspace failure\n")
    sys.exit(1)
if mode == "garbage" and argv[:2] == ["provider", "ls"]:
    print("this is not json")
    sys.exit(0)
db_path = root / "workspaces.json"
db = json.loads(db_path.read_text(encoding="utf-8")) if db_path.exists() else {}


def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None


def out(obj):
    print(json.dumps(obj))
    sys.exit(0)


if argv[:2] == ["project", "create"]:
    out({"projectId": "prj_mock", "path": argv[-1]})
bg_path = root / "background.json"
bg_ids = json.loads(bg_path.read_text(encoding="utf-8")) if bg_path.exists() else []
if argv[:2] == ["workspace", "ls"]:
    want_bg = "--background" in argv
    items = [{"workspaceId": k, "cwd": v} for k, v in db.items() if (k in bg_ids) == want_bg]
    out({"workspaces": items} if os.environ.get("MOCK_PASEO_WS_WRAP") else items)
if argv[:2] == ["workspace", "create"]:
    repo, branch, base = opt("--path"), opt("--new-branch"), opt("--base")
    if mode in ("existing-cwd", "no-cwd-existing"):
        ws_id = "wks_%d" % (len(db) + 1)
        db[ws_id] = os.environ["MOCK_PASEO_EXISTING_CWD"]
        db_path.write_text(json.dumps(db), encoding="utf-8")
        out({"workspaceId": ws_id, "cwd": db[ws_id]} if mode == "existing-cwd" else {"workspaceId": ws_id})
    if mode == "no-cwd-rename-concurrent":
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "-b", branch, str(root / "concurrent-wt"), base])
    if mode == "concurrent-branch":
        subprocess.run(["git", "-C", repo, "branch", "other/concurrent", base])
        sys.stderr.write("Error: internal workspace failure\n")
        sys.exit(1)
    actual = branch + "-1" if mode in ("rename-branch", "no-cwd-rename-concurrent") else branch
    ws_id = "wks_%d" % (len(db) + 1)
    wt = root / "worktrees" / ws_id
    wt.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "-b", actual, str(wt), base],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0:
        sys.stderr.write(res.stderr.decode("utf-8", errors="replace"))
        sys.exit(1)
    db[ws_id] = str(wt)
    db_path.write_text(json.dumps(db), encoding="utf-8")
    if "--background" in argv:
        bg_path.write_text(json.dumps(bg_ids + [ws_id]), encoding="utf-8")
    if mode in ("no-cwd", "no-cwd-rename-concurrent"):
        out({"workspaceId": ws_id})
    out({"workspaceId": ws_id, "cwd": str(wt), "background": "--background" in argv})
if argv[:2] == ["workspace", "archive"]:
    wt = db.get(argv[2])
    if wt and Path(wt).exists():
        rm_tree(wt)
    out({"workspaceId": argv[2], "archived": True})
providers = json.loads(os.environ.get("MOCK_PASEO_PROVIDERS", "{}"))
if argv[:2] == ["provider", "ls"]:
    if "MOCK_PASEO_PROVIDER_LS" in os.environ:
        print(os.environ["MOCK_PASEO_PROVIDER_LS"])
        sys.exit(0)
    out([{"provider": p, "status": "available", "enabled": "Enabled"} for p in providers])
if argv[:2] == ["provider", "models"]:
    out([m if isinstance(m, dict) else {"id": m, "model": m} for m in providers.get(argv[2], [])])
sys.stderr.write("unsupported mock call: %r\n" % (argv,))
sys.exit(2)
'''

WORKER = "claude/opus"
REVIEWER = "codex/gpt-6.1-sol"
REVIEWER_B = "antigravity/gemini-4-neon-xhigh"


class FlowTestBase(unittest.TestCase):
    mock_source = MOCK_PASEO_SOURCE

    def setUp(self) -> None:
        self._cmd_seq = 0
        self.tmp = Path(tempfile.mkdtemp(prefix="flow-test-")).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q")
        self.git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        for key, val in (("user.name", "Flow Test"), ("user.email", "flow@example.com"),
                         ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
            self.git(self.repo, "config", key, val)
        (self.repo / "app.py").write_text(
            "def answer():\n    return 41\n\n\ndef other():\n    return 1\n", encoding="utf-8"
        )
        (self.repo / "README.md").write_text("demo\n", encoding="utf-8")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", "initial")
        self.run_dir = self.tmp / "run"
        self.paseo_home = self.tmp / "paseo-home"
        self.mock_root = self.tmp / "paseo-mock"
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        mock_py = bin_dir / "paseo.py"
        mock_py.write_text(f"#!{sys.executable}\n" + self.mock_source, encoding="utf-8")
        if os.name == "nt":
            mock_bin = bin_dir / "paseo.cmd"
            mock_bin.write_bytes(f'@echo off\r\n"{sys.executable}" -B "%~dp0paseo.py" %*\r\n'.encode("utf-8"))
        else:
            mock_bin = bin_dir / "paseo"
            mock_bin.write_text(f"#!{sys.executable} -B\n" + self.mock_source, encoding="utf-8")
            mock_bin.chmod(0o755)
        self.mock_bin_dir = bin_dir
        self.env = mock.patch.dict(os.environ, {
            "PASEO_BIN": str(mock_bin),
            "PASEO_AGENT_ID": "",  # standalone workflow, independent of the test runner's parent
            "MOCK_PASEO_ROOT": str(self.mock_root),
            "MOCK_PASEO_MODE": "ok",
            "MOCK_PASEO_PROVIDERS": "{}",
            "PASEO_HOST": "stale-host:1",
        })
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        _rmtree(self.tmp)

    # ---------------------------------------------------------------- helpers
    def git(self, cwd, *args) -> str:
        res = subprocess.run(["git", "-C", str(cwd)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if res.returncode != 0:
            raise AssertionError(f"git {args} failed: {res.stderr.decode('utf-8', errors='replace')}")
        return res.stdout.decode("utf-8", errors="replace").strip()

    def py_cmd(self, code: str) -> str:
        self._cmd_seq += 1
        cmd_dir = self.tmp / "_verify_cmds"
        cmd_dir.mkdir(exist_ok=True)
        script = cmd_dir / f"cmd_{self._cmd_seq}.py"
        script.write_text(code + "\n", encoding="utf-8")
        if os.name == "nt":
            return f'call "{sys.executable}" -B "{script}"'
        return f"{shlex.quote(sys.executable)} -B {shlex.quote(str(script))}"

    def symlink_or_skip(self, target: Path, link: Path, target_is_directory: bool = False) -> None:
        try:
            os.symlink(str(target), str(link), target_is_directory=target_is_directory)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"Windows symlink privilege unavailable: {exc}")
            raise

    def flow(self, *args, expect=0, glob=()):
        argv = ["--run-dir", str(self.run_dir), "--paseo-home", str(self.paseo_home)] + list(glob) + list(args)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = flow.main(argv)
            except SystemExit as exc:
                code = exc.code
        if expect is not None:
            self.assertEqual(code, expect, f"flow {args} -> {code}\nstdout:{out.getvalue()}\nstderr:{err.getvalue()}")
        return code, out.getvalue(), err.getvalue()

    def reject(self, *args, contains=None, glob=()):
        code, out, err = self.flow(*args, expect=None, glob=glob)
        self.assertNotEqual(code, 0, f"expected rejection for {args}: {out}")
        if contains:
            self.assertIn(contains, err + out)
        return err

    def state(self):
        return json.loads((self.run_dir / "state.json").read_text(encoding="utf-8"))

    def slice(self, sid):
        return self.state()["slices"][sid]

    def wt(self, sid) -> Path:
        return Path(self.slice(sid)["worktree"])

    def commit(self, cwd, rel, content, msg="change") -> str:
        path = Path(cwd) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git(cwd, "add", "-A")
        self.git(cwd, "commit", "-q", "-m", msg)
        return self.git(cwd, "rev-parse", "HEAD")

    def calls(self):
        log = self.mock_root / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def ledger_snapshot(self):
        return ((self.run_dir / "state.json").read_bytes(), (self.run_dir / "status.md").read_bytes(),
                self.git(self.repo, "rev-parse", "HEAD"))

    def gear1_ready(self, slices="main-fix"):
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "api returns 41", "--root", "answer() constant", "--gear", "1",
                  "--slices", slices)

    def implement(self, sid, branch, worker=WORKER, rel="app.py", content=None, backend="paseo"):
        self.flow("isolate", "--slice", sid, "--branch", branch, "--backend", backend)
        self.flow("assign-worker", "--slice", sid, "--model", worker)
        wt = self.wt(sid)
        if content is None:
            content = (wt / rel).read_text(encoding="utf-8").replace("41", "42") if (wt / rel).exists() else "x\n"
        return self.commit(wt, rel, content, f"fix {sid}")

    def use_legacy_ledger(self):
        old = self.state()
        del old["review_policy"], old["rejected_heads"]
        flow.write_private(self.run_dir / "state.json", json.dumps(old))

    def gear2_ready(self, slices="a,b", *, legacy=False):
        self.flow("init", "--repo", str(self.repo))
        if legacy:
            self.use_legacy_ledger()
        self.flow("triage", "--symptom", "slow endpoint", "--root", "n+1 query loop", "--gear", "2",
                  "--lenses", "performance")
        self.flow("record-explore", "--author-models", REVIEWER_B, "--summary", "two candidate roots")
        self.flow("record-redteam", "--model", REVIEWER, "--summary", "falsified candidate 2")
        self.flow("align", "--slices", slices, "--summary", "plan")
        self.flow("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER_B,
                  "--planned-worker-models", WORKER, "--blockers", "0")
        self.assertEqual(self.state()["state"], "EXECUTION_READY")

    def pass_gear2(self, sid):
        for lens, model in (("A", REVIEWER), ("B", REVIEWER_B)):
            self.flow("enter-review", "--slice", sid, "--reviewer-model", model, "--lens", lens)
        for lens in ("A", "B"):
            self.flow("record-review", "--slice", sid, "--verdict", "PASS", "--blockers", "0", "--lens", lens)


class NormalizeFamilyTest(unittest.TestCase):
    def test_family_table(self) -> None:
        table = {
            "antigravity/gemini-4-carbon": "google",
            "antigravity/claude-opus-5-5": "anthropic",
            "antigravity/gemini-4-neon": "google",
            "antigravity/claude-opus-5-5-high": "anthropic",
            "antigravity/gemini-4-neon-xhigh": "google",
            "claude/opus": "anthropic",
            "claude-sonnet-5-5": "anthropic",
            "anthropic/haiku": "anthropic",
            "openai/gpt-6.1-sol": "openai",
            "codex/gpt-6.1-sol": "openai",
            "  CODEX/GPT-6.1-SOL ": "openai",
            "o3-mini": "openai",
            "opencode/deepseek-v4": "deepseek",
            "qwen3-coder": "qwen",
            "antigravity/mystery-model": "other:mystery",
            "codex/default": "openai",
            "openrouter/openai/o3-mini": "openai",
            "openrouter/anthropic/claude-3.7-sonnet": "anthropic",
            "opencode/anthropic/claude-sonnet-4": "anthropic",
            "openrouter/anthropic/haiku": "anthropic",
            "openrouter/google/gemini-2.5-pro": "google",
            "chatgpt-4o-latest": "openai",
            "openrouter/openai/chatgpt-4o-latest": "openai",
            "openrouter/deepseek/deepseek-r1": "deepseek",
            "openrouter/qwen/qwen-2.5-coder-32b": "qwen",
            "openrouter/mistralai/mistral-large": "other:mistral",
            "google/gemma-3-27b": "google",
            "openrouter/gemma-3-27b": "google",
            "ollama/gemma3:27b": "google",
            "ollama/llama3:70b": "other:llama3",
            "ollama/llama3:8b": "other:llama3",
        }
        for spec, fam in table.items():
            with self.subTest(spec=spec):
                self.assertEqual(flow.normalize_family(spec), fam)
        self.assertEqual(flow.normalize_family("ollama/llama3:70b"), flow.normalize_family("ollama/llama3:8b"))
        self.assertNotEqual(flow.normalize_family("antigravity/claude-opus-5-5"),
                            flow.normalize_family("antigravity/gemini-4-neon"))
        self.assertNotEqual(flow.normalize_family("antigravity/claude-opus-5-5-high"),
                            flow.normalize_family("antigravity/gemini-4-neon-xhigh"))
        with self.assertRaises(flow.FlowError):
            flow.normalize_family("   ")
        for bad_spec in ("/", "codex/", "/gpt-5", "openrouter//o3", "openrouter/ /o3", "ollama/:70b", ":70b", "-x"):
            with self.subTest(bad_spec=bad_spec):
                with self.assertRaisesRegex(flow.FlowError, "invalid model spec"):
                    flow.normalize_family(bad_spec)


class SnapshotTest(FlowTestBase):
    def test_snapshot_detects_untracked_content_and_tracked_edits(self) -> None:
        (self.repo / "notes.txt").write_text("aaaa")
        s1 = flow.compute_repo_snapshot(self.repo)
        self.assertFalse(s1["is_clean"])
        self.assertRegex(s1["head_sha"], r"^[0-9a-f]{40}$")
        (self.repo / "notes.txt").write_text("bbbb")
        s2 = flow.compute_repo_snapshot(self.repo)
        self.assertEqual(s1["head_sha"], s2["head_sha"])
        self.assertNotEqual(s1["diff_hash"], s2["diff_hash"])
        (self.repo / "notes.txt").unlink()
        clean = flow.compute_repo_snapshot(self.repo)
        self.assertTrue(clean["is_clean"])
        (self.repo / "README.md").write_text("edited\n")
        self.assertNotEqual(flow.compute_repo_snapshot(self.repo)["diff_hash"], clean["diff_hash"])


class WorktreePreflightTest(FlowTestBase):
    def listing(self, code=129, stderr=b"error: unknown switch `z'", stdout=b""):
        real_git_raw = flow.git_raw

        def git(repo, *args, **kwargs):
            if args == ("worktree", "list", "--porcelain", "-z"):
                return subprocess.CompletedProcess(args, code, stdout, stderr)
            return real_git_raw(repo, *args, **kwargs)

        return mock.patch.object(flow, "git_raw", git)

    def test_unsupported_git_and_retry(self) -> None:
        with self.listing():
            _, _, error = self.flow("init", "--repo", str(self.repo), expect=2)
        self.assertIn("Upgrade Git or switch PATH", error)
        self.assertFalse((self.run_dir / "state.json").exists())
        self.assertFalse((self.run_dir / "status.md").exists())

        self.gear1_ready(slices="fix")
        isolate = ("isolate", "--slice", "fix", "--branch", "fix", "--backend", "git")
        before = self.ledger_snapshot()
        with self.listing():
            _, _, error = self.flow(*isolate, expect=2)
        self.assertIn("retry the same command", error)
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix"), "")
        self.flow(*isolate)
        self.assertEqual(self.slice("fix")["state"], "ISOLATED")

    def test_listing_errors(self) -> None:
        for name, code, stderr, stdout, message in (
            ("permission", 128, b"fatal: permission denied", b"", "permission denied"),
            ("non-nul", 0, b"", b"worktree path\n", "NUL-delimited"),
        ):
            with self.subTest(name=name):
                self.run_dir = self.tmp / name
                with self.listing(code, stderr, stdout):
                    _, _, error = self.flow("init", "--repo", str(self.repo), expect=2)
                self.assertIn(message, error)
                self.assertEqual("Upgrade Git" in error, code == 0)
                self.assertFalse((self.run_dir / "state.json").exists())
                self.assertFalse((self.run_dir / "status.md").exists())

    @unittest.skipIf(os.name == "nt", "Windows disallows newlines in paths")
    def test_nul_listing_preserves_newlines(self) -> None:
        wt = self.run_dir / "line\nbreak"
        self.git(self.repo, "worktree", "add", "-q", "-b", "other", str(wt))
        self.assertEqual(flow.worktree_branches(self.repo, strict=True)[wt.resolve()][0], "other")


class ReviewRoundCapTest(FlowTestBase):
    def setUp(self):
        super().setUp()
        self.ok_cmd = self.py_cmd("raise SystemExit(0)")

    def reject_twice(self, lenses):
        self.flow("isolate", "--slice", "fix", "--branch", "fix", "--backend", "git")
        worker = ("assign-worker", "--slice", "fix", "--model", WORKER)
        self.flow(*worker)
        for reason, lens in zip(("empty input crashes", "duplicate input loses data"), lenses):
            self.commit(self.wt("fix"), "change", reason, reason)
            for active in sorted(set(lenses)):
                self.flow("enter-review", "--slice", "fix", "--lens", active,
                          "--reviewer-model", REVIEWER_B if active == "B" else REVIEWER)
            self.flow("record-review", "--slice", "fix", "--verdict", "BLOCKING",
                      "--lens", lens, "--blockers", "1", "--counterexample", reason,
                      "--summary", f"{lens} blocked: {reason}, see review evidence")
        self.flow(*worker, expect=2)
        return self.state()

    def test_different_rejections_share_cap(self) -> None:
        self.gear1_ready(slices="fix")
        state = self.reject_twice(("default", "default"))
        self.assertEqual((state["gear"], state["state"]), (2, "TRIAGED"))
        sl = state["slices"]["fix"]
        self.assertEqual((sl["review_rounds"], sl["state"]), (2, "MUST_ESCALATE_GEAR2"))

    def test_different_lenses_share_cap(self) -> None:
        self.gear2_ready(slices="fix")
        sl = self.reject_twice(("A", "B"))["slices"]["fix"]
        self.assertEqual((sl["review_rounds"], sl["state"]), (2, "ROUND_CAP_REACHED"))

    def command(self, *args, expected=0):
        _, out, err = self.flow(*args, expect=expected)
        return out + err

    def align(self, *plan, slices="fix"):
        self.command("record-explore", "--author-models", "openai/gpt", "--summary", "options")
        self.command("record-redteam", "--model", "anthropic/claude", "--summary", "risks")
        self.command("align", "--slices", slices, "--auto-authorized", *plan)
        self.command("record-prereview", "--reviewer-a-model", "anthropic/claude",
                     "--reviewer-b-model", "google/gemini", "--planned-worker-models", "openai/gpt",
                     "--blockers", "0")

    def start(self, sid="fix"):
        self.command("isolate", "--slice", sid, "--branch", sid, "--backend", "git")
        self.command("assign-worker", "--slice", sid, "--model", "openai/gpt", "--agent-id", "w")
        self.sid = sid
        self.active_wt = self.run_dir / "worktrees" / sid

    def deep(self, *plan):
        self.command("init", "--repo", str(self.repo))
        self.command("triage", "--gear", "2", "--symptom", "X", "--root", "Y")
        self.align(*plan)
        self.start()

    def change(self, text, path="change", repo=None):
        return self.commit(repo or self.active_wt, path, text)

    def enter(self, lens="A", expected=0):
        return self.command("enter-review", "--slice", self.sid, "--lens", lens, "--reviewer-model",
                            "anthropic/claude" if lens == "A" else "google/gemini", expected=expected)

    def block(self, *extra, expected=0):
        self.command("record-review", "--slice", self.sid, "--verdict", "BLOCKING", "--lens", "A",
                     "--blockers", "1", "--counterexample", "case", *extra, expected=expected)

    def reject_head(self, text, *extra):
        head = self.change(text)
        self.enter()
        self.enter("B")
        self.block("--summary", f"A: {text}, B: pass", *extra)
        return head

    def approve(self):
        for lens in ("A", "B"):
            self.enter(lens)
            self.command("record-review", "--slice", self.sid, "--lens", lens,
                         "--verdict", "PASS", "--blockers", "0")

    def report(self, head, model="anthropic/claude", reviewer="r"):
        path = self.run_dir / (head + ".md")
        flow.write_private(path, f"Reviewed {head}\nAll historical cases replayed. Coverage intact.")
        return ("--head", head, "--reviewer-model", model, "--reviewer-agent-id", reviewer,
                "--report", str(path), "--acceptance-intact")

    dispute = ("resolve-dispute", "--slice", "fix", "--reason", "decision", "--action")
    ruling = ("reset-rounds", "--slice", "fix", "--reason", "explicit user ruling")

    def extension(self, *args):
        return (*self.dispute, "extend", *self.report(*args), "--replay", "empty input now safe",
                "--no-recurrence", "--scope-unchanged", "--no-major-regression", "--risk-reduced",
                "--budget-ok", "--next-step", "handle duplicates")

    def test_extension_is_pinned_and_does_not_approve(self):
        self.deep("--verify-cmd", self.ok_cmd)
        first = self.reject_head("empty")
        second = self.reject_head("duplicate")
        extend = self.extension(second)
        before = (self.run_dir / "state.json").read_bytes()
        for bad in (self.extension(first), self.extension(second, "openai/gpt-5"),
                    self.extension(second, "google/gemini", "w"), extend[:-2],
                    tuple(x for x in extend if x != "--risk-reduced")):
            self.command(*bad, expected=2)
        self.command(*self.dispute, "user-escalate", expected=2)
        self.command(*self.ruling, expected=2)
        report = self.run_dir / (second + ".md")
        original = report.read_bytes()
        report.unlink()
        self.command(*extend, expected=2)
        for bad in ("", first, second[:12], second + "0"):
            flow.write_private(report, bad)
            self.command(*extend, expected=2)
        flow.write_private(report, original.decode("utf-8"))
        flow.write_private(self.active_wt / "dirty", "")
        self.command(*extend, expected=2)
        (self.active_wt / "dirty").unlink()
        flow.git_bytes(self.active_wt, "reset", "--hard", first)
        self.command(*extend, expected=2)
        self.assertEqual(before, (self.run_dir / "state.json").read_bytes())
        flow.git_bytes(self.active_wt, "reset", "--hard", second)
        self.command(*extend)
        sl = self.state()["slices"]["fix"]
        self.assertEqual((sl["state"], sl["review_rounds"], sl["extended"]), ("CHANGES_REQUESTED", 2, True))
        self.assertEqual(sl["disputes"][0]["head"], second)
        self.assertEqual(sl["disputes"][0]["report_sha256"], flow.sha256_bytes(original))
        self.assertEqual(sl["disputes"][0]["report"], str(report.resolve()))
        self.assertNotIn("user_rulings", sl)
        self.command("integrate", "--slice", "fix", expected=2)
        for head in (first, second):
            flow.git_bytes(self.active_wt, "reset", "--hard", head)
            self.enter(expected=2)
        self.change("fix")
        self.approve()
        self.command("integrate", "--slice", "fix")
        self.command("verify-integration", "--cmd", self.ok_cmd)

    def test_fourth_stop_and_shared_budget_after_split(self):
        self.deep("--verify-cmd", self.ok_cmd, "--summary", "all cases required")
        self.reject_head("one")
        self.command(*self.extension(self.reject_head("two")))
        self.reject_head("three")
        self.command("assign-worker", "--slice", "fix", "--model", "openai/gpt-5")
        for _ in range(2):
            self.command("record-verify-fail", "--slice", "fix", "--summary", "bad build")
        self.assertEqual(self.state()["slices"]["fix"]["cap_reason"], "verify")
        self.command(*self.extension(flow.git_out(self.active_wt, "rev-parse", "HEAD")), expected=2)
        self.command(*self.dispute, "user-escalate")
        self.command(*self.ruling)
        fourth = self.reject_head("four")
        sl = self.state()["slices"]["fix"]
        self.assertEqual((sl["review_rounds"], sl["verify_fail_rounds"], sl["cap_reason"]), (4, 1, "review"))
        self.command(*self.extension(fourth), expected=2)
        self.command(*self.dispute, "user-escalate", expected=2)
        self.command(*self.ruling, expected=2)
        self.command(*self.dispute, "re-triage")
        self.align("--summary", "revised scope", slices="new,split")
        self.assertEqual(self.state()["initial_card"], "all cases required")
        self.assertEqual(self.state()["review_budget"], 4)
        self.start("new")
        self.change("different approach")
        self.assertIn("budget", self.enter(expected=2))

    def test_double_lens_and_recurrence(self):
        self.deep()
        self.change("first")
        self.enter()
        self.block("--summary", "only A", expected=2)
        self.enter("B")
        self.block(expected=2)
        self.block("--summary", "A and B both blocked, see logs")
        self.block("--summary", "duplicate", expected=2)
        head = self.reject_head("recurs", "--recurrence")
        self.command(*self.extension(head), expected=2)
        self.assertEqual(len(self.state()["rejected_heads"]), 2)
        self.assertEqual(self.state()["slices"]["fix"]["cap_reason"], "recurrence")

    def test_legacy_reset_and_unbound_verification(self):
        self.command("init", "--repo", str(self.repo))
        self.use_legacy_ledger()
        self.command("triage", "--gear", "2", "--symptom", "X", "--root", "Y")
        self.align()
        self.start()
        for text in ("first", "second"):
            self.change(text)
            self.enter()
            self.block()
        self.command(*self.dispute, "user-escalate")
        self.command(*self.ruling)
        self.assertEqual(self.state()["slices"]["fix"]["review_rounds"], 1)
        self.change("third")
        self.approve()
        self.command("integrate", "--slice", "fix")
        self.command("verify-integration", "--cmd", self.ok_cmd)

    def test_binding_and_command_drift(self):
        fail_cmd = self.py_cmd("raise SystemExit(1)")
        self.deep()
        self.assertIn("UNBOUND", self.command("status"))
        head = self.change("fix")
        self.approve()
        self.command("integrate", "--slice", "fix", expected=2)
        self.command("align", "--verify-cmd", fail_cmd, "--verify-entry", "change", expected=2)
        self.command("align", "--verify-cmd", fail_cmd)
        self.command("align", "--verify-cmd", self.ok_cmd, expected=2)
        self.command("integrate", "--slice", "fix")
        self.command("verify-integration", "--cmd", fail_cmd, expected=4)
        self.command("verify-integration", "--cmd", self.ok_cmd + " -k smoke", expected=2)
        self.command("verify-integration", "--cmd", self.ok_cmd, *self.report(head), expected=2)
        self.command("verify-integration", "--cmd", self.ok_cmd, *self.report("stale"),
                     "--equivalent", "correct environment", expected=2)
        corrected = self.py_cmd('from pathlib import Path; raise SystemExit(not Path("change").is_file())')
        self.command("verify-integration", "--cmd", corrected, *self.report(head),
                     "--equivalent", "corrected invocation for file check")
        self.assertEqual([v["exit_code"] for v in self.state()["verifications"]], [1, 0])

    def test_same_command_modified_script(self):
        original = ('from pathlib import Path\np = Path("change")\n'
                    'raise SystemExit(not (p.is_file() and p.stat().st_size))')
        self.change(original, "check.py", self.repo)
        cmd = self.py_cmd('import runpy; runpy.run_path("check.py")')
        self.deep("--verify-cmd", cmd, "--verify-entry", "check.py")
        self.change("fixed")
        head = self.change('from pathlib import Path\nraise SystemExit(not Path("change").stat().st_size)', "check.py")
        self.approve()
        self.command("integrate", "--slice", "fix")
        verify = ("verify-integration", "--cmd", cmd)
        self.command(*verify, expected=2)
        self.command(*verify, *self.report(head, "openai/gpt-5"), "--equivalent", "self", expected=2)
        self.command(*verify, *self.report(head), "--equivalent", "nonempty tracked file implies existence")
        st = self.state()
        self.assertNotEqual(st["verification_plan"]["entries"], st["verifications"][0]["entries"])
        self.assertEqual(st["verifications"][0]["reviewer_agent_id"], "r")

    def test_upgrade_preserves_gear2_window_and_bans_old_heads(self):
        self.gear1_ready(slices="fix")
        state = self.reject_twice(("default", "default"))
        old_head = state["slices"]["fix"]["last_rejected_wt_head_sha"]
        self.command("discard-slice", "--slice", "fix", "--reason", "upgrade")
        self.align("--verify-cmd", self.ok_cmd)
        self.start()
        self.assertEqual(self.state()["review_budget"], 4)
        self.assertEqual(self.state()["rejected_heads"], [])
        flow.git_bytes(self.active_wt, "reset", "--hard", old_head)
        self.enter(expected=2)
        self.reject_head("new")

    def test_last_slot_reserved_until_both_lenses_pass(self):
        self.deep("--verify-cmd", self.ok_cmd)
        self.reject_head("one")
        self.command(*self.extension(self.reject_head("two")))
        self.reject_head("three")
        self.command("triage", "--gear", "2", "--symptom", "X", "--root", "Z", "--re-triage")
        self.align(slices="left,right")
        self.start("left")
        self.change("left")
        self.enter()
        self.start("right")
        self.change("right")
        self.assertIn("reserved", self.enter(expected=2))
        self.sid = "left"
        self.enter("B")
        for lens in ("A", "B"):
            self.command("record-review", "--slice", "left", "--lens", lens,
                         "--verdict", "PASS", "--blockers", "0")
        self.sid = "right"
        self.enter()
        self.enter("B")
        self.block("--summary", "A blocked, B passed")
        self.assertEqual(self.state()["slices"]["right"]["cap_reason"], "budget")

    def test_rebase_keeps_rejections_and_requires_fresh_approval(self):
        self.command("init", "--repo", str(self.repo))
        self.command("triage", "--gear", "2", "--symptom", "X", "--root", "Y")
        self.align("--verify-cmd", self.ok_cmd, slices="left,right")
        self.start("left")
        base = self.change("left")
        self.approve()
        self.start("right")
        rejected = self.reject_head("right")
        self.change("right fixed")
        self.approve()
        self.command("integrate", "--slice", "left")
        self.command("integrate", "--slice", "right", expected=3)
        flow.git_bytes(self.active_wt, "reset", "--hard", base)
        self.change("combined")
        self.command("mark-rebased", "--slice", "right", "--new-slice-base", base)
        self.command("integrate", "--slice", "right", expected=2)
        self.assertEqual(self.state()["rejected_heads"], [rejected])
        self.assertEqual(self.state()["slices"]["right"]["review_rounds"], 1)
        self.approve()
        self.command("integrate", "--slice", "right")


class GearOneFlowTest(FlowTestBase):
    def test_gear1_happy_path_with_paseo_backend(self) -> None:
        self.gear1_ready()
        st = self.state()
        self.assertEqual((st["state"], st["gear"], st["aligned_slices"]), ("EXECUTION_READY", 1, ["main-fix"]))
        if os.name != "nt":
            for name in ("state.json", "status.md"):
                self.assertEqual((self.run_dir / name).stat().st_mode & 0o777, 0o600)
        head = self.implement("main-fix", "fix/answer")
        sl = self.slice("main-fix")
        self.assertEqual(sl["backend"], "paseo")
        self.assertEqual(sl["workspace_id"], "wks_1")
        self.assertEqual(self.git(self.wt("main-fix"), "rev-parse", "--abbrev-ref", "HEAD"), "fix/answer")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        self.assertEqual(self.slice("main-fix")["approved_head_sha"], head)
        self.flow("integrate", "--slice", "main-fix")
        st = self.state()
        self.assertEqual(st["state"], "MERGED_PENDING_VERIFY")
        self.assertEqual(st["expected_main_head_sha"], head)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), head)
        wt = self.wt("main-fix")
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; import sys; sys.exit(0 if "42" in Path("app.py").read_text(encoding="utf-8") else 1)'),
        )
        self.assertEqual(self.state()["state"], "COMPLETED")
        self.assertFalse(wt.exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")
        calls = self.calls()
        self.assertIn(["workspace", "archive", "wks_1"], [c["argv"] for c in calls])
        create = [c["argv"] for c in calls if c["argv"][:2] == ["workspace", "create"]][0]
        self.assertIn("--no-background", create)
        self.assertEqual(create[create.index("--base") + 1], st["initial_base_sha"])
        for call in calls:
            self.assertEqual(call["home"], str(self.paseo_home))
            self.assertIsNone(call["paseo_host"])
        _, out, _ = self.flow("status", "--json")
        self.assertEqual(json.loads(out)["state"], "COMPLETED")

    def test_verify_integration_failure_keeps_worktree(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        self.flow("integrate", "--slice", "main-fix")
        self.flow("verify-integration", "--cmd", self.py_cmd("import sys; sys.exit(3)"), expect=flow.EXIT_VERIFY_FAILED)
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
        self.assertTrue(self.wt("main-fix").exists())

    def test_same_family_review_blocked_and_cross_family_router_allowed(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer", worker="antigravity/claude-opus-5-5-high")
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", "claude/opus", contains="HARD GATE #2")
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", "claude-sonnet-5-5")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", "antigravity/gemini-4-neon-xhigh")
        self.assertEqual(self.slice("main-fix")["state"], "IN_REVIEW")

    def test_uncommitted_zero_commit_and_post_review_injection_blocked(self) -> None:
        self.gear1_ready()
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/answer")
        self.flow("assign-worker", "--slice", "main-fix", "--model", WORKER)
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER, contains="no commits")
        wt = self.wt("main-fix")
        (wt / "app.py").write_text("dirty\n")
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER, contains="uncommitted")
        self.git(wt, "commit", "-q", "-am", "fix")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.commit(wt, "extra.txt", "sneaky\n", "during review")
        self.reject("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0", contains="moved")
        self.git(wt, "reset", "-q", "--hard", "HEAD~1")
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        self.commit(wt, "extra.txt", "unreviewed\n", "after approval")
        self.reject("integrate", "--slice", "main-fix", contains="approved_head_sha")
        self.assertEqual(self.state()["state"], "EXECUTION_READY")

    def test_zero_fix_resubmission_and_blocking_requirements(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.reject("record-review", "--slice", "main-fix", "--verdict", "BLOCKING", "--blockers", "1")
        self.reject("record-review", "--slice", "main-fix", "--verdict", "BLOCKING", "--blockers", "0",
                    "--counterexample", "x")
        self.reject("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "2")
        self.flow("record-review", "--slice", "main-fix", "--verdict", "BLOCKING", "--blockers", "1",
                  "--counterexample", "answer(-1) crashes")
        self.assertEqual(self.slice("main-fix")["state"], "CHANGES_REQUESTED")
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER, contains="previously rejected HEAD")
        self.commit(self.wt("main-fix"), "app.py", "def answer():\n    return 42\n", "real fix")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)

    def test_gear1_two_blocking_rounds_escalate_and_assign_cannot_reset(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        for i in range(2):
            if i:
                self.commit(self.wt("main-fix"), "app.py", f"v{i}\n", f"attempt {i}")
            self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
            self.flow("record-review", "--slice", "main-fix", "--verdict", "BLOCKING", "--blockers", "1",
                      "--counterexample", f"counterexample {i}")
        st = self.state()
        self.assertEqual(st["slices"]["main-fix"]["state"], "MUST_ESCALATE_GEAR2")
        self.assertEqual((st["gear"], st["state"]), (2, "TRIAGED"))
        self.reject("assign-worker", "--slice", "main-fix", "--model", "codex/gpt-6.1-sol", contains="assign-worker is only legal")
        self.reject("integrate", "--slice", "main-fix")
        self.flow("discard-slice", "--slice", "main-fix", "--reason", "escalated")
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")

    def test_gear1_two_verify_failures_escalate(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        self.flow("record-verify-fail", "--slice", "main-fix", "--summary", "unit tests red")
        self.assertEqual(self.slice("main-fix")["state"], "IMPLEMENTING")
        self.flow("record-verify-fail", "--slice", "main-fix", "--summary", "still red")
        st = self.state()
        self.assertEqual(st["slices"]["main-fix"]["state"], "MUST_ESCALATE_GEAR2")
        self.assertEqual((st["gear"], st["state"]), (2, "TRIAGED"))

    def test_main_repo_drift_is_blocked(self) -> None:
        (self.repo / "scratch.txt").write_text("1111")
        self.gear1_ready()
        (self.repo / "scratch.txt").write_text("2222")
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/a", contains="working tree changed")
        (self.repo / "scratch.txt").write_text("1111")
        self.implement("main-fix", "fix/a")
        (self.repo / "README.md").write_text("rogue edit\n")
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER, contains="HARD GATE")
        self.git(self.repo, "checkout", "--", "README.md")
        self.commit(self.repo, "rogue.txt", "rogue\n", "rogue commit")
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER, contains="HEAD drifted")

    def test_triage_validation_and_ledger_reinit_refused(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        self.reject("init", "--repo", str(self.repo), contains="already exists")
        self.reject("triage", "--symptom", " ", "--root", "x", "--gear", "1")
        self.reject("triage", "--symptom", "same", "--root", "same", "--gear", "1", contains="same-site")
        self.flow("triage", "--symptom", "same", "--root", "same", "--gear", "1", "--same-site-justified", "config typo")
        self.reject("triage", "--symptom", "a", "--root", "b", "--gear", "2", contains="--re-triage")
        self.reject("init", "--repo", str(self.repo), glob=["--run-dir", str(self.repo / "inner")])

    def test_re_triage_supersedes_slices(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        self.flow("triage", "--symptom", "a", "--root", "b", "--gear", "2", "--re-triage")
        self.assertEqual(self.slice("main-fix")["state"], "SUPERSEDED")
        self.reject("assign-worker", "--slice", "main-fix", "--model", WORKER)
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("discard-slice", "--slice", "main-fix", "--reason", "superseded")
        self.assertFalse(Path(self.slice("main-fix")["worktree"]).exists())


class PaseoBackendTest(FlowTestBase):
    def test_existing_branch_is_refused_before_paseo_call(self) -> None:
        self.gear1_ready()
        self.git(self.repo, "branch", "fix/answer")
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", contains="already exists")
        self.assertFalse([c for c in self.calls() if c["argv"][:2] == ["workspace", "create"]])

    def test_silent_branch_rename_is_detected_and_rolled_back(self) -> None:
        self.gear1_ready()
        os.environ["MOCK_PASEO_MODE"] = "rename-branch"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", contains="silent rename")
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer*"), "")
        self.assertNotIn("main-fix", self.state()["slices"])
        self.assertFalse((self.mock_root / "worktrees" / "wks_1").exists())

    def test_paseo_backend_fails_hard_and_auto_falls_back_only_when_daemon_down(self) -> None:
        self.gear1_ready()
        os.environ["MOCK_PASEO_MODE"] = "daemon-down"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    contains="--backend paseo failed hard")
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")
        os.environ["MOCK_PASEO_MODE"] = "fail"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "auto",
                    contains="internal workspace failure")
        os.environ["MOCK_PASEO_MODE"] = "daemon-down"
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "auto")
        sl = self.slice("main-fix")
        self.assertEqual(sl["backend"], "git")
        self.assertEqual(Path(sl["worktree"]), (self.run_dir / "worktrees" / "main-fix").resolve())

    def test_isolate_rollback_preserves_foreign_worktree_and_unrelated_branches(self) -> None:
        self.gear1_ready()
        user_wt = self.tmp / "user-wip"
        self.git(self.repo, "worktree", "add", "-q", "-b", "user/wip", str(user_wt))
        (user_wt / "app.py").write_text("uncommitted user edit\n")
        (user_wt / "notes.txt").write_text("untracked user notes\n")
        self.git(self.repo, "branch", "concurrent/task")
        user_status = self.git(user_wt, "status", "--porcelain")
        branches_before = set(self.git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "git",
                    "--worktree-dir", str(user_wt), contains="already exists and is not empty")
        self.assertTrue(user_wt.is_dir())
        self.assertEqual((user_wt / "app.py").read_text(), "uncommitted user edit\n")
        self.assertEqual((user_wt / "notes.txt").read_text(), "untracked user notes\n")
        self.assertEqual(self.git(user_wt, "status", "--porcelain"), user_status)
        self.assertIn(user_wt.resolve(), flow.worktree_branches(self.repo, strict=True))
        branches_after = set(self.git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())
        self.assertEqual(branches_after, branches_before)
        self.assertNotIn("main-fix", self.state()["slices"])

        # A branch created concurrently while our paseo call fails must survive the rollback.
        os.environ["MOCK_PASEO_MODE"] = "concurrent-branch"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    contains="internal workspace failure")
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "other/concurrent"), "")
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "concurrent/task"), "")
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")

    def _race_branch_creation(self, branch):
        """Make a concurrent task create ``branch`` right after isolate's existence pre-check."""
        real = flow.branch_exists
        tree = self.git(self.repo, "rev-parse", "HEAD^{tree}")
        foreign = self.git(self.repo, "commit-tree", tree, "-p", "HEAD", "-m", "concurrent task commit")
        state = {"armed": True}

        def racing(repo, name):
            result = real(repo, name)
            if state["armed"] and name == branch and not result:
                state["armed"] = False
                self.git(self.repo, "branch", branch, foreign)
            return result

        return mock.patch.object(flow, "branch_exists", side_effect=racing), foreign

    def test_rollback_never_deletes_branch_preempted_by_concurrent_task(self) -> None:
        self.gear1_ready()
        for backend, branch in (("git", "fix/race-git"), ("paseo", "fix/race-paseo")):
            with self.subTest(backend=backend):
                patcher, foreign = self._race_branch_creation(branch)
                with patcher:
                    self.reject("isolate", "--slice", "main-fix", "--branch", branch, "--backend", backend)
                self.assertEqual(self.git(self.repo, "rev-parse", f"refs/heads/{branch}"), foreign)
                self.assertNotIn("main-fix", self.state()["slices"])
                self.assertEqual(self.git(self.repo, "worktree", "list", "--porcelain").count("worktree "), 1)
        self.assertFalse((self.run_dir / "worktrees" / "main-fix").exists())

    def test_paseo_workspace_without_cwd_is_archived_and_branch_removed(self) -> None:
        self.gear1_ready()
        os.environ["MOCK_PASEO_MODE"] = "no-cwd"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    contains="no workspaceId/cwd")
        self.assertIn(["workspace", "archive", "wks_1"], [c["argv"] for c in self.calls()])
        self.assertFalse((self.mock_root / "worktrees" / "wks_1").exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")
        self.assertNotIn("wks_1", self.git(self.repo, "worktree", "list"))
        self.assertNotIn("main-fix", self.state()["slices"])

    def test_paseo_returning_pre_existing_worktree_is_never_cleaned_up(self) -> None:
        self.gear1_ready()
        user_wt = self.tmp / "user-wip"
        self.git(self.repo, "worktree", "add", "-q", "-b", "user/wip", str(user_wt))
        (user_wt / "app.py").write_text("uncommitted user edit\n")
        (user_wt / "notes.txt").write_text("untracked notes\n")
        os.environ["MOCK_PASEO_MODE"] = "existing-cwd"
        os.environ["MOCK_PASEO_EXISTING_CWD"] = str(user_wt)
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    contains="pre-existing worktree")
        self.assertEqual((user_wt / "app.py").read_text(), "uncommitted user edit\n")
        self.assertEqual((user_wt / "notes.txt").read_text(encoding="utf-8"), "untracked notes\n")
        self.assertIn(user_wt.resolve(), flow.worktree_branches(self.repo, strict=True))
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "user/wip"), "")
        self.assertFalse([c for c in self.calls() if c["argv"][:2] == ["workspace", "archive"]])
        self.assertNotIn("main-fix", self.state()["slices"])

    def test_missing_cwd_resolved_by_workspace_id_not_by_branch_name(self) -> None:
        self.gear1_ready()
        os.environ["MOCK_PASEO_MODE"] = "no-cwd-rename-concurrent"
        os.environ["MOCK_PASEO_WS_WRAP"] = "1"
        concurrent = self.mock_root / "concurrent-wt"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    contains="no workspaceId/cwd")
        self.assertIn(["workspace", "ls", "--json"], [c["argv"] for c in self.calls()])
        self.assertIn(["workspace", "archive", "wks_1"], [c["argv"] for c in self.calls()])
        self.assertFalse((self.mock_root / "worktrees" / "wks_1").exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer-1"), "")
        # The concurrent worktree that happens to carry the requested branch name is untouched.
        self.assertTrue(concurrent.is_dir())
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")
        self.assertIn(concurrent.resolve(), flow.worktree_branches(self.repo, strict=True))

    def test_missing_cwd_unresolvable_never_archives(self) -> None:
        self.gear1_ready()
        self.git(self.repo, "branch", "unrelated/keep")
        os.environ["MOCK_PASEO_MODE"] = "no-cwd"
        with mock.patch.object(flow, "_lookup_workspace_cwd", return_value=None):
            err = self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                              contains="unverified workspace_id=wks_1 left untouched")
        self.assertIn("no workspaceId/cwd", err)
        self.assertFalse([c for c in self.calls() if c["argv"][:2] == ["workspace", "archive"]])
        self.assertTrue((self.mock_root / "worktrees" / "wks_1").is_dir())
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "unrelated/keep"), "")
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")
        self.assertNotIn("main-fix", self.state()["slices"])

    def test_missing_cwd_pointing_at_existing_user_worktree_is_left_untouched(self) -> None:
        self.gear1_ready()
        user_wt = self.tmp / "user-wip"
        self.git(self.repo, "worktree", "add", "-q", "-b", "user/wip", str(user_wt))
        (user_wt / "notes.txt").write_text("untracked notes\n")
        os.environ["MOCK_PASEO_MODE"] = "no-cwd-existing"
        os.environ["MOCK_PASEO_EXISTING_CWD"] = str(user_wt)
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    contains="unverified workspace_id=wks_1 left untouched")
        self.assertFalse([c for c in self.calls() if c["argv"][:2] == ["workspace", "archive"]])
        self.assertEqual((user_wt / "notes.txt").read_text(), "untracked notes\n")
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "user/wip"), "")

    def test_missing_cwd_background_workspace_resolved_via_background_listing(self) -> None:
        self.gear1_ready()
        os.environ["MOCK_PASEO_MODE"] = "no-cwd"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    "--background", contains="no workspaceId/cwd")
        ls_calls = [c["argv"] for c in self.calls() if c["argv"][:2] == ["workspace", "ls"]]
        self.assertEqual(ls_calls[0], ["workspace", "ls", "--background", "--json"])
        self.assertIn(["workspace", "archive", "wks_1"], [c["argv"] for c in self.calls()])
        self.assertFalse((self.mock_root / "worktrees" / "wks_1").exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")
        # The foreground listing alone hides background workspaces, so it could not have resolved wks_1.
        fg = subprocess.run([os.environ["PASEO_BIN"], "workspace", "ls", "--json"], stdout=subprocess.PIPE)
        self.assertNotIn(b"wks_1", fg.stdout)

    def test_worktree_listing_handles_newline_paths_and_strict_failure_aborts(self) -> None:
        self.gear1_ready()
        odd = self.tmp / ("odd space name" if os.name == "nt" else "odd\nname")
        self.git(self.repo, "worktree", "add", "-q", "-b", "user/odd", str(odd))
        listing = flow.worktree_branches(self.repo, strict=True)
        self.assertIn(odd.resolve(), listing)
        branch, head = listing[odd.resolve()]
        self.assertEqual(branch, "user/odd")
        self.assertEqual(head, self.git(self.repo, "rev-parse", "HEAD"))
        nl_wt = self.tmp / "synthetic\nworktree"
        nl_payload = (
            b"worktree " + os.fsencode(str(nl_wt)) + b"\0HEAD " + head.encode("ascii")
            + b"\0branch refs/heads/user/nl\0\0"
        )
        with mock.patch.object(flow, "git_raw", return_value=subprocess.CompletedProcess(["git"], 0, nl_payload, b"")):
            parsed = flow.worktree_branches(self.repo, strict=True)
        self.assertEqual(parsed.get(nl_wt.resolve()), ("user/nl", head))
        os.environ["MOCK_PASEO_MODE"] = "existing-cwd"
        os.environ["MOCK_PASEO_EXISTING_CWD"] = str(odd)
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                    contains="pre-existing worktree")
        self.assertTrue(odd.is_dir())
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "user/odd"), "")
        self.assertFalse([c for c in self.calls() if c["argv"][:2] == ["workspace", "archive"]])

        real_git_raw = flow.git_raw

        def failing(repo, *args, **kw):
            if args[:2] == ("worktree", "list"):
                return subprocess.CompletedProcess(["git"], 128, b"", b"fatal: simulated listing failure")
            return real_git_raw(repo, *args, **kw)

        os.environ["MOCK_PASEO_MODE"] = "ok"
        n_calls = len(self.calls())
        with mock.patch.object(flow, "git_raw", side_effect=failing):
            self.assertEqual(flow.worktree_branches(self.repo), {})
            with self.assertRaises(flow.FlowError):
                flow.worktree_branches(self.repo, strict=True)
            self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                        contains="simulated listing failure")
        self.assertEqual(len(self.calls()), n_calls)
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")

    def test_rollback_branch_delete_is_cas_on_recorded_oid(self) -> None:
        self.gear1_ready()
        tree = self.git(self.repo, "rev-parse", "HEAD^{tree}")
        advanced = self.git(self.repo, "commit-tree", tree, "-p", "HEAD", "-m", "concurrent advance")
        real_run_paseo = flow.run_paseo

        def racing(ctx, argv):
            out = real_run_paseo(ctx, argv)
            if argv[:2] == ["workspace", "archive"]:
                self.git(self.repo, "worktree", "prune")
                self.git(self.repo, "update-ref", "refs/heads/fix/answer-1", advanced)
            return out

        os.environ["MOCK_PASEO_MODE"] = "rename-branch"
        with mock.patch.object(flow, "run_paseo", side_effect=racing):
            self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                        contains="silent rename")
        self.assertFalse((self.mock_root / "worktrees" / "wks_1").exists())
        self.assertEqual(self.git(self.repo, "rev-parse", "refs/heads/fix/answer-1"), advanced)

        # Without a concurrent advance the owned branch is deleted.
        os.environ["MOCK_PASEO_MODE"] = "rename-branch"
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/other", "--backend", "paseo",
                    contains="silent rename")
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/other-1"), "")

    def test_rollback_keeps_branch_when_worktree_removal_fails(self) -> None:
        self.gear1_ready()
        wt = self.mock_root / "worktrees" / "wks_1"
        real_run_paseo = flow.run_paseo
        real_git_raw = flow.git_raw
        update_ref_deletes = []

        def locking_archive(ctx, argv):
            if argv[:2] == ["workspace", "archive"]:
                self.git(self.repo, "worktree", "lock", "--reason", "in use", str(wt))
                return "{}"
            return real_run_paseo(ctx, argv)

        def spying_git_raw(repo, *args, **kw):
            if args[:2] == ("update-ref", "-d"):
                update_ref_deletes.append(args)
            return real_git_raw(repo, *args, **kw)

        os.environ["MOCK_PASEO_MODE"] = "rename-branch"
        with mock.patch.object(flow, "run_paseo", side_effect=locking_archive), \
                mock.patch.object(flow, "git_raw", side_effect=spying_git_raw):
            err = self.reject("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--backend", "paseo",
                              contains="rollback cleanup incomplete")
        self.assertIn("silent rename", err)
        self.assertIn("fix/answer-1", err)
        self.assertEqual(update_ref_deletes, [])
        self.assertTrue(wt.is_dir())
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "fix/answer-1"), "")
        self.assertIn(wt.resolve(), flow.worktree_branches(self.repo, strict=True))
        self.assertNotIn("main-fix", self.state()["slices"])

        # Listing failure after cleanup is treated the same way: the branch is kept.
        self.git(self.repo, "worktree", "unlock", str(wt))
        self.git(self.repo, "worktree", "remove", "--force", str(wt))
        self.git(self.repo, "branch", "-D", "fix/answer-1")
        state = {"calls": 0}

        def flaky_listing(repo, *args, **kw):
            if args[:2] == ("worktree", "list"):
                state["calls"] += 1
                if state["calls"] >= 3:  # pre-check and ownership lookup succeed; the post-cleanup check fails
                    return subprocess.CompletedProcess(["git"], 128, b"", b"fatal: simulated listing failure")
            return real_git_raw(repo, *args, **kw)

        with mock.patch.object(flow, "git_raw", side_effect=flaky_listing):
            self.reject("isolate", "--slice", "main-fix", "--branch", "fix/other", "--backend", "paseo",
                        contains="rollback cleanup incomplete")
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "fix/other-1"), "")

    def test_missing_binary(self) -> None:
        self.gear1_ready()
        os.environ["PASEO_BIN"] = str(self.tmp / "nope" / "paseo")
        self.reject("isolate", "--slice", "main-fix", "--branch", "fix/a", "--backend", "paseo")
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/a")
        self.assertEqual(self.slice("main-fix")["backend"], "git")

    def test_discard_archives_and_deletes_branch_then_reisolate(self) -> None:
        self.gear1_ready()
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--background")
        create = [c["argv"] for c in self.calls() if c["argv"][:2] == ["workspace", "create"]][0]
        self.assertIn("--background", create)
        wt = self.wt("main-fix")
        self.reject("discard-slice", "--slice", "main-fix", "--reason", "  ")
        self.flow("discard-slice", "--slice", "main-fix", "--reason", "wrong approach")
        self.assertFalse(wt.exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")
        self.assertIn(["workspace", "archive", "wks_1"], [c["argv"] for c in self.calls()])
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/answer")
        self.assertEqual(len(self.state()["slice_archive"]), 1)

    def test_single_family_host_is_verified_not_self_reported(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"], "codex": ["gpt-6.1-sol"]})
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", "claude/sonnet", "--single-family-host",
                    contains="REJECTED")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"], "antigravity": ["gemini-4-neon-xhigh"]})
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", "claude/sonnet", "--single-family-host",
                    contains="2 distinct model families")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus", "sonnet"]})
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", "claude/sonnet", "--single-family-host")
        self.assertTrue(self.slice("main-fix")["active_lenses"]["default"]["single_family_host"])

    def test_online_models_json_flag_is_removed(self) -> None:
        self.gear1_ready()
        path = self.tmp / "fake.json"
        path.write_text(json.dumps(["claude/opus"]))
        before = (self.run_dir / "state.json").read_bytes()
        self.reject("status", glob=["--online-models-json", str(path)])
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before)
        self.assertFalse(hasattr(flow.Ctx(self.run_dir, None), "online_models_json"))

    def test_single_family_host_rejects_empty_unparseable_and_foreign_family(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        args = ("enter-review", "--slice", "main-fix", "--reviewer-model", "claude/sonnet", "--single-family-host")
        os.environ["MOCK_PASEO_PROVIDERS"] = "{}"
        self.reject(*args, contains="0 online model families")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": []})
        self.reject(*args, contains="no usable model list")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"codex": ["gpt-6.1-sol"]})
        self.reject(*args, contains="not the sole online family")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"]})
        os.environ["MOCK_PASEO_MODE"] = "garbage"
        self.reject(*args, contains="cannot verify")
        os.environ["MOCK_PASEO_MODE"] = "daemon-down"
        self.reject(*args, contains="cannot verify")
        self.assertEqual(self.slice("main-fix")["state"], "IMPLEMENTING")

    def test_single_family_host_rejects_any_broken_online_provider(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer", worker=REVIEWER)
        args = ("enter-review", "--slice", "main-fix", "--reviewer-model", "codex/gpt-6.2-astra", "--single-family-host")
        broken = [
            ({"codex": ["gpt-6.1-sol"], "antigravity": [{"error": "model listing failed"}]}, "malformed model entry"),
            ({"codex": ["gpt-6.1-sol"], "antigravity": []}, "no usable model list"),
            ({"codex": ["gpt-6.1-sol"], "antigravity": [{"id": "", "model": ""}]}, "without an id"),
            ({"codex": ["gpt-6.1-sol"], "antigravity": [{"id": "gemini-4-neon-high", "error": "quota"}]},
             "malformed model entry"),
            ({"codex": ["gpt-6.1-sol"], "antigravity": [{"id": 7}]}, "without an id"),
        ]
        for providers, needle in broken:
            with self.subTest(providers=providers):
                os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps(providers)
                self.reject(*args, contains=needle)
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"codex": ["gpt-6.1-sol"]})
        for listing, needle in (
            ('[{"provider": "codex", "status": "available", "enabled": "Enabled"}, "junk"]', "malformed provider entry"),
            ('[{"provider": "codex", "status": "available", "enabled": "Enabled"}, {"status": "available"}]', "valid string identifier"),
            ('[{"provider": "codex", "status": "available", "enabled": "Enabled"}, {"provider": 5, "status": "offline"}]',
             "valid string identifier"),
        ):
            with self.subTest(listing=listing):
                os.environ["MOCK_PASEO_PROVIDER_LS"] = listing
                self.reject(*args, contains=needle)
        del os.environ["MOCK_PASEO_PROVIDER_LS"]
        self.assertEqual(self.slice("main-fix")["state"], "IMPLEMENTING")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"codex": ["gpt-6.1-sol", "gpt-6.2-astra"]})
        self.flow(*args)
        self.assertEqual(self.slice("main-fix")["state"], "IN_REVIEW")

    def test_provider_listing_entries_are_strictly_validated(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer", worker=REVIEWER)
        args = ("enter-review", "--slice", "main-fix", "--reviewer-model", "codex/gpt-6.2-astra", "--single-family-host")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"codex": ["gpt-6.1-sol", "gpt-6.2-astra"]})
        codex = {"provider": "codex", "status": "available", "enabled": "Enabled"}
        bad = [
            ({"provider": "antigravity", "error": "provider discovery failed"}, "reports an error"),
            ({"provider": "antigravity", "status": "available", "enabled": "Enabled", "error": "x"}, "reports an error"),
            ({"provider": "antigravity"}, "missing or unknown status"),
            ({"provider": "antigravity", "status": None}, "missing or unknown status"),
            ({"provider": "antigravity", "status": 5}, "missing or unknown status"),
            ({"provider": "antigravity", "status": "  "}, "missing or unknown status"),
            ({"provider": "antigravity", "status": "degraded"}, "missing or unknown status"),
            ({"provider": "antigravity", "status": "available", "enabled": "maybe"}, "invalid enabled flag"),
            ({"provider": "antigravity", "status": "unavailable", "enabled": 1}, "invalid enabled flag"),
            ({"provider": "antigravity", "status": "unavailable", "enabled": None}, "invalid enabled flag"),
            ({"provider": "antigravity", "status": "unavailable", "enabled": ""}, "invalid enabled flag"),
            ({"provider": "antigravity", "status": "unavailable"}, "lacks an explicit enabled flag"),
            ({"provider": "antigravity", "status": "available"}, "lacks an explicit enabled flag"),
        ]
        for entry, needle in bad:
            with self.subTest(entry=entry):
                os.environ["MOCK_PASEO_PROVIDER_LS"] = json.dumps([codex, entry])
                err = self.reject(*args, contains=needle)
                self.assertIn("REJECTED", err)
        self.assertEqual(self.slice("main-fix")["state"], "IMPLEMENTING")
        os.environ["MOCK_PASEO_PROVIDER_LS"] = json.dumps([{"provider": "codex", "status": "available"}])
        self.reject(*args, contains="lacks an explicit enabled flag")
        # Real Paseo listings: unconfigured plugins report status error/unavailable or are disabled -> skipped.
        os.environ["MOCK_PASEO_PROVIDER_LS"] = json.dumps([
            codex,
            {"provider": "muse", "label": "Muse Code", "status": "error", "enabled": "Enabled", "modes": ""},
            {"provider": "claude", "status": "unavailable", "enabled": "Enabled"},
            {"provider": "gemini", "status": " Available ", "enabled": "Disabled"},
            {"provider": "antigravity", "status": "available", "enabled": False},
            {"provider": "opencode", "status": "UNAVAILABLE", "enabled": True},
        ])
        self.flow(*args)
        self.assertEqual(self.slice("main-fix")["state"], "IN_REVIEW")
        probed = [c["argv"][2] for c in self.calls() if c["argv"][:2] == ["provider", "models"]]
        self.assertEqual(set(probed), {"codex"})


class CoordinatorDiscoveryTest(FlowTestBase):
    def test_single_author_requires_independent_challenge(self) -> None:
        profiles = json.loads((REPO_ROOT / "profiles.json").read_text(encoding="utf-8"))["profiles"]
        models = {p["id"]: p["provider"] + "/" + p["model"] for p in profiles}
        author = models["paseo_eng_coordinator"]
        for gear, ready in (("2", "FALSIFIED"), ("3", "PREMORTEM_DONE")):
            with self.subTest(gear=gear):
                self.run_dir = self.tmp / ("gear-" + gear)
                self.flow("init", "--repo", str(self.repo))
                self.flow("triage", "--symptom", "slow reads", "--root", "repeated scans", "--gear", gear)
                self.flow("record-explore", "--author-models", author, "--summary", "index vs batching")
                self.assertEqual(self.state()["explore"]["models"], [author])
                self.assertFalse(self.state().get("agents"))
                self.reject("align", "--slices", "a", contains=ready)
                self.reject("record-redteam", "--model", models["paseo_eng_reviewer_gemini"],
                            "--summary", "same family", contains="heterogeneous")
                self.flow("record-redteam", "--model", models["paseo_eng_redteam_claude"],
                          "--summary", "index invalidated on each write")
                self.assertEqual(self.state()["state"], ready)


class GearTwoFlowTest(FlowTestBase):
    def test_gear2_two_slices_dual_lens_conflict_rebase_and_rereview(self) -> None:
        self.gear2_ready()
        self.reject("isolate", "--slice", "zzz", "--branch", "feat/zzz", contains="aligned_slices")
        verify = self.py_cmd(
            'from pathlib import Path; import sys; '
            'sys.exit(0 if Path("other.txt").is_file() and "42" in Path("app.py").read_text(encoding="utf-8") else 1)'
        )
        self.flow("align", "--verify-cmd", verify)
        self.implement("a", "feat/a", content="def answer():\n    return 42\n")
        self.implement("b", "feat/b", content="def answer():\n    return 43\n")
        self.reject("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "default", contains="not allowed")
        self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A")
        self.flow("record-review", "--slice", "a", "--verdict", "PASS", "--blockers", "0", "--lens", "A")
        self.assertEqual(self.slice("a")["state"], "IN_REVIEW")
        self.reject("integrate", "--slice", "a")
        self.reject("enter-review", "--slice", "a", "--reviewer-model", WORKER, "--lens", "B", contains="HARD GATE #2")
        self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER_B, "--lens", "B")
        self.flow("record-review", "--slice", "a", "--verdict", "PASS", "--blockers", "0", "--lens", "B")
        self.assertEqual(self.slice("a")["state"], "REVIEW_PASSED")
        self.pass_gear2("b")
        self.flow("integrate", "--slice", "a")
        main_after_a = self.git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(self.state()["state"], "EXECUTION_READY")
        code, _, err = self.flow("integrate", "--slice", "b", expect=flow.EXIT_CONFLICT)
        self.assertIn("NEEDS_REBASE", err)
        self.assertEqual(self.slice("b")["state"], "NEEDS_REBASE")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), main_after_a)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        self.reject("integrate", "--slice", "b")
        wtb = self.wt("b")
        self.reject("mark-rebased", "--slice", "b", "--new-slice-base", self.state()["initial_base_sha"])
        self.git(wtb, "reset", "-q", "--hard", main_after_a)
        self.commit(wtb, "other.txt", "independent\n", "rebased fix b")
        self.flow("mark-rebased", "--slice", "b", "--new-slice-base", main_after_a)
        sl = self.slice("b")
        self.assertEqual((sl["state"], sl["approved_head_sha"], sl["lens_passes"]), ("IMPLEMENTING", None, {}))
        self.reject("integrate", "--slice", "b")
        self.pass_gear2("b")
        self.flow("integrate", "--slice", "b")
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
        self.flow(
            "verify-integration",
            "--cmd",
            verify,
        )
        self.assertEqual(self.state()["state"], "COMPLETED")
        for sid, br in (("a", "feat/a"), ("b", "feat/b")):
            self.assertFalse(self.wt(sid).exists())
            self.assertEqual(self.git(self.repo, "branch", "--list", br), "")

    def test_gear2_round_cap_cannot_be_bypassed(self) -> None:
        self.gear2_ready(slices="a", legacy=True)
        self.implement("a", "feat/a")
        for i in range(2):
            if i:
                self.commit(self.wt("a"), "app.py", f"attempt {i}\n", f"attempt {i}")
            self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A")
            self.flow("record-review", "--slice", "a", "--verdict", "BLOCKING", "--blockers", "2", "--lens", "A",
                      "--counterexample", "race on concurrent calls")
        self.assertEqual(self.slice("a")["state"], "ROUND_CAP_REACHED")
        self.reject("assign-worker", "--slice", "a", "--model", WORKER, contains="round caps")
        self.reject("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A")
        self.reject("record-review", "--slice", "a", "--verdict", "PASS", "--blockers", "0", "--lens", "A")
        self.reject("resolve-dispute", "--slice", "a", "--action", "approve", "--reason", "trust me")
        self.reject("resolve-dispute", "--slice", "a", "--action", "user-escalate", "--reason", " ")
        self.flow("resolve-dispute", "--slice", "a", "--action", "user-escalate", "--reason", "need ruling")
        self.assertEqual(self.slice("a")["state"], "AWAITING_USER_RULING")
        self.reject("integrate", "--slice", "a")
        self.flow("reset-rounds", "--slice", "a", "--reason", "user grants one more round")
        sl = self.slice("a")
        self.assertEqual((sl["state"], sl["review_rounds"]), ("CHANGES_REQUESTED", 1))
        self.reject("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A", contains="zero-fix")
        self.commit(self.wt("a"), "app.py", "final\n", "final fix")
        self.pass_gear2("a")
        self.assertEqual(self.slice("a")["state"], "REVIEW_PASSED")

    def test_round_cap_discard_cannot_reset_counters_in_same_epoch(self) -> None:
        self.gear2_ready(slices="a")
        self.implement("a", "feat/a")
        for i in range(2):
            if i:
                self.commit(self.wt("a"), "app.py", f"attempt {i}\n")
            self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A")
            self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER_B, "--lens", "B")
            self.flow("record-review", "--slice", "a", "--verdict", "BLOCKING", "--blockers", "1", "--lens", "A",
                      "--summary", "A blocked on reproduction, B passed", "--counterexample", "bug")
        self.flow("resolve-dispute", "--slice", "a", "--action", "discard", "--reason", "drop")
        self.assertEqual(self.git(self.repo, "branch", "--list", "feat/a"), "")
        self.reject("isolate", "--slice", "a", "--branch", "feat/a2", contains="round cap")

    def test_round_cap_re_triage_supersedes(self) -> None:
        self.gear2_ready(slices="a")
        self.implement("a", "feat/a")
        for i in range(2):
            if i:
                self.commit(self.wt("a"), "app.py", f"attempt {i}\n")
            self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A")
            self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER_B, "--lens", "B")
            self.flow("record-review", "--slice", "a", "--verdict", "BLOCKING", "--blockers", "1", "--lens", "A",
                      "--summary", "A blocked on reproduction, B passed", "--counterexample", "bug")
        self.flow("resolve-dispute", "--slice", "a", "--action", "re-triage", "--reason", "wrong root")
        st = self.state()
        self.assertEqual((st["slices"]["a"]["state"], st["state"], st["aligned_slices"]), ("SUPERSEDED", "TRIAGED", []))
        self.reject("integrate", "--slice", "a")

    def test_redteam_and_prereview_family_gates(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2")
        self.flow("record-explore", "--author-models", "claude/opus,codex/gpt-6.1-sol", "--summary", "e")
        self.flow("record-redteam", "--model", "claude-sonnet-5-5", "--summary", "partial")
        self.assertEqual(self.state()["state"], "EXPLORED")
        self.flow("record-redteam", "--model", "antigravity/gemini-4-neon-xhigh", "--summary", "full")
        self.assertEqual(self.state()["state"], "FALSIFIED")
        self.flow("align", "--slices", "a")
        self.reject("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER_B,
                    "--planned-worker-models", WORKER, "--blockers", "1", contains="blocker")
        self.reject("record-prereview", "--reviewer-a-model", "claude-sonnet-5-5", "--reviewer-b-model", REVIEWER_B,
                    "--planned-worker-models", WORKER, "--blockers", "0", contains="HARD GATE")
        self.reject("isolate", "--slice", "a", "--branch", "feat/a", contains="EXECUTION_READY")
        self.flow("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER_B,
                  "--planned-worker-models", WORKER, "--blockers", "0")

    def test_redteam_same_single_family_rejected(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2")
        self.flow("record-explore", "--author-models", "claude/opus", "--summary", "e")
        self.reject("record-redteam", "--model", "antigravity/claude-opus-5-5-high", "--summary", "x", contains="heterogeneous")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"], "codex": ["gpt-6.1-sol"]})
        self.reject("record-redteam", "--model", "claude/sonnet", "--summary", "x", "--single-family-host",
                    contains="REJECTED")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus", "sonnet"]})
        self.flow("record-redteam", "--model", "claude/sonnet", "--summary", "x", "--single-family-host")
        self.assertEqual(self.state()["state"], "FALSIFIED")

    def test_probe_is_evidence_only(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2")
        self.reject("isolate", "--slice", "p1", "--branch", "probe/p1", "--kind", "probe")
        self.flow("record-explore", "--author-models", REVIEWER_B, "--summary", "e")
        self.reject("isolate", "--slice", "p1", "--branch", "spike/p1", "--kind", "spike")
        self.flow("isolate", "--slice", "p1", "--branch", "probe/p1", "--kind", "probe")
        self.flow("assign-worker", "--slice", "p1", "--model", WORKER)
        self.commit(self.wt("p1"), "probe.txt", "measurement\n")
        self.reject("enter-review", "--slice", "p1", "--reviewer-model", REVIEWER, "--lens", "A")
        self.flow("enter-review", "--slice", "p1", "--reviewer-model", REVIEWER, "--lens", "audit")
        self.flow("record-review", "--slice", "p1", "--verdict", "PASS", "--blockers", "0", "--lens", "audit")
        self.assertEqual(self.slice("p1")["state"], "SPIKE_AUDITED")
        self.reject("integrate", "--slice", "p1", contains="never be merged")
        self.flow("discard-slice", "--slice", "p1", "--reason", "evidence captured")
        self.assertEqual(self.git(self.repo, "branch", "--list", "probe/p1"), "")

    def test_user_override_only_bypasses_routing(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2")
        self.reject("isolate", "--slice", "a", "--branch", "feat/a")
        self.reject("isolate", "--slice", "a", "--branch", "feat/a", "--user-override", "   ")
        self.flow("isolate", "--slice", "a", "--branch", "feat/a", "--user-override", "user said run directly")
        st = self.state()
        self.assertEqual((st["state"], st["aligned_slices"]), ("EXECUTION_READY", ["a"]))
        self.assertEqual(st["overrides"][0]["reason"], "user said run directly")
        self.flow("assign-worker", "--slice", "a", "--model", WORKER)
        self.commit(self.wt("a"), "app.py", "x\n")
        self.reject("enter-review", "--slice", "a", "--reviewer-model", "claude/sonnet", "--lens", "A",
                    "--user-override", "please")
        self.reject("enter-review", "--slice", "a", "--reviewer-model", "claude/sonnet", "--lens", "A")
        self.reject("integrate", "--slice", "a", "--user-override", "please")

    def test_dirty_main_requires_into_worktree_and_cherry_picks(self) -> None:
        (self.repo / "README.md").write_text("user wip\n")
        (self.repo / "local.cfg").write_text("secret=1\n")
        self.gear1_ready()
        self.assertFalse(self.state()["main_initially_clean"])
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--apply-dirty-patch")
        sl = self.slice("main-fix")
        wt = Path(sl["worktree"])
        self.assertTrue(sl["has_dirty_patch"])
        self.assertNotEqual(sl["slice_base"], sl["base_sha"])
        self.assertEqual(
            self.git(wt, "log", "-1", "--format=%s", sl["slice_base"]),
            "chore(flow): replicate uncommitted working-tree state",
        )
        self.assertEqual((wt / "local.cfg").read_text(), "secret=1\n")
        self.assertEqual((wt / "README.md").read_text(), "user wip\n")
        self.flow("assign-worker", "--slice", "main-fix", "--model", WORKER)
        self.commit(wt, "app.py", "def answer():\n    return 42\n", "fix")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        self.reject("integrate", "--slice", "main-fix", contains="--into-worktree")
        integ = self.tmp / "integration"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(integ), self.state()["expected_main_head_sha"])
        self.flow("integrate", "--slice", "main-fix", "--into-worktree", str(integ))
        self.assertIn("42", (integ / "app.py").read_text())
        self.assertFalse((integ / "local.cfg").exists())
        self.assertEqual((integ / "README.md").read_text(), "demo\n")
        self.assertEqual((self.repo / "README.md").read_text(), "user wip\n")
        self.assertIn("41", (self.repo / "app.py").read_text())
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; import sys; sys.exit(0 if "42" in Path("app.py").read_text(encoding="utf-8") else 1)'),
        )
        self.assertEqual(self.state()["state"], "COMPLETED")
        self.assertFalse(wt.exists())


class GearThreeFlowTest(FlowTestBase):
    def spike_audited(self, tag, sid="s1", extra=()):
        self.run_dir = self.tmp / f"run-{tag}"
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "unknown perf ceiling", "--root", "unknown", "--gear", "3")
        self.flow("record-explore", "--author-models", WORKER, "--summary", "recon")
        self.flow("record-redteam", "--model", REVIEWER_B, "--summary", "premortem")
        self.reject("align", "--slices", sid)
        self.flow("align", "--slices", ",".join((sid,) + tuple(extra)), "--spike-hypothesis", "cache helps",
                  "--spike-samples", "3 runs", "--go-criteria", ">20% faster")
        for idx, other in enumerate(extra):
            self.flow("isolate", "--slice", other, "--branch", f"spike/{tag}-x{idx}", "--kind", "spike")
            self.flow("discard-slice", "--slice", other, "--reason", "occupies the default name")
        self.reject("isolate", "--slice", sid, "--branch", f"spike/{tag}", "--kind", "production")
        self.flow("isolate", "--slice", sid, "--branch", f"spike/{tag}", "--kind", "spike")
        self.flow("assign-worker", "--slice", sid, "--model", WORKER)
        self.commit(self.wt(sid), "bench.txt", "numbers\n")
        self.flow("enter-review", "--slice", sid, "--reviewer-model", REVIEWER_B, "--lens", "audit")
        self.flow("record-review", "--slice", sid, "--verdict", "PASS", "--blockers", "0", "--lens", "audit")
        self.assertEqual(self.slice(sid)["state"], "SPIKE_AUDITED")
        self.reject("integrate", "--slice", sid, contains="never be merged")

    def test_spike_go_default_id_for_long_and_colliding_spike_ids(self) -> None:
        cases = [
            ("len59", "a" * 59, None),
            ("len60", "b" * 60, None),
            ("len64", "c" * 63 + "-", None),
            ("len64x", "d-" * 32, None),
            ("collide", "short", ("short-prod",)),
        ]
        for tag, sid, extra in cases:
            with self.subTest(tag=tag):
                self.spike_audited(tag, sid=sid, extra=extra or ())
                self.flow("decide-spike", "--slice", sid, "--decision", "go", "--summary", "win")
                st = self.state()
                prod = st["aligned_slices"]
                self.assertEqual((st["gear"], st["state"], len(prod)), (2, "ALIGNED", 1))
                self.assertLessEqual(len(prod[0]), 64)
                self.assertEqual(flow.validate_id(prod[0]), prod[0])
                self.assertNotIn(prod[0], st["slices"])
                self.assertTrue(prod[0].endswith("-prod"))
                if tag == "len59":
                    self.assertEqual(prod[0], sid + "-prod")
                else:
                    self.assertNotEqual(prod[0], sid + "-prod")
                    self.assertRegex(prod[0], r"-[0-9a-f]{6}-prod$")
                self.assertEqual(flow.default_prod_slice_id(st, sid), prod[0])
                self.flow("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER_B,
                          "--planned-worker-models", WORKER, "--blockers", "0")
                self.flow("isolate", "--slice", prod[0], "--branch", f"feat/{tag}")

    def test_spike_go(self) -> None:
        self.spike_audited("go")
        wt = self.wt("s1")
        self.flow("decide-spike", "--slice", "s1", "--decision", "go", "--summary", "win", "--slices", "prod")
        st = self.state()
        self.assertEqual((st["gear"], st["state"], st["aligned_slices"]), (2, "ALIGNED", ["prod"]))
        self.assertFalse(wt.exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "spike/go"), "")
        self.reject("isolate", "--slice", "prod", "--branch", "feat/prod")
        self.flow("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER_B,
                  "--planned-worker-models", WORKER, "--blockers", "0")
        self.flow("isolate", "--slice", "prod", "--branch", "feat/prod")

    def test_spike_go_default_slices_and_realign_in_aligned(self) -> None:
        self.spike_audited("godefault")
        self.flow("decide-spike", "--slice", "s1", "--decision", "go", "--summary", "win")
        st = self.state()
        self.assertEqual((st["gear"], st["state"], st["aligned_slices"]), (2, "ALIGNED", ["s1-prod"]))
        self.flow("align", "--slices", "api,db", "--summary", "split production work")
        st = self.state()
        self.assertEqual((st["state"], st["aligned_slices"]), ("ALIGNED", ["api", "db"]))
        self.flow("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER_B,
                  "--planned-worker-models", WORKER, "--blockers", "0")
        self.reject("isolate", "--slice", "s1-prod", "--branch", "feat/old")
        self.flow("isolate", "--slice", "api", "--branch", "feat/api")

    def test_spike_pivot(self) -> None:
        self.spike_audited("pivot")
        self.flow("decide-spike", "--slice", "s1", "--decision", "pivot", "--summary", "try other")
        self.assertEqual(self.state()["state"], "PREMORTEM_DONE")
        self.assertEqual(self.git(self.repo, "branch", "--list", "spike/pivot"), "")

    def test_spike_kill(self) -> None:
        self.spike_audited("kill")
        self.flow("decide-spike", "--slice", "s1", "--decision", "kill", "--summary", "dead end")
        self.assertEqual(self.state()["state"], "DISCARDED")
        self.assertEqual(self.git(self.repo, "branch", "--list", "spike/kill"), "")

    def test_closed_slice_ids_rejected_in_decide_spike_and_align(self) -> None:
        # 1. decide-spike --decision go cannot reuse the spike slice id being closed right now.
        self.spike_audited("closed-self", sid="s1")
        wt_s1 = self.wt("s1")
        self.reject("decide-spike", "--slice", "s1", "--decision", "go", "--summary", "win", "--slices", "s1",
                    contains="already SPIKE_CLOSED")
        self.assertEqual(self.slice("s1")["state"], "SPIKE_AUDITED")
        self.assertTrue(wt_s1.is_dir())

        # 2. After pivot closes s1 -> SPIKE_CLOSED, neither align nor a subsequent decide-spike --slices can reuse s1.
        self.flow("decide-spike", "--slice", "s1", "--decision", "pivot", "--summary", "try s2")
        self.assertEqual(self.slice("s1")["state"], "SPIKE_CLOSED")
        self.reject("align", "--slices", "s1", "--spike-hypothesis", "h", "--spike-samples", "3",
                    "--go-criteria", "g", contains="already SPIKE_CLOSED")
        self.flow("align", "--slices", "s2", "--spike-hypothesis", "h", "--spike-samples", "3", "--go-criteria", "g")
        self.flow("isolate", "--slice", "s2", "--branch", "spike/s2", "--kind", "spike")
        self.flow("assign-worker", "--slice", "s2", "--model", WORKER)
        self.commit(self.wt("s2"), "bench2.txt", "numbers2\n")
        self.flow("enter-review", "--slice", "s2", "--reviewer-model", REVIEWER_B, "--lens", "audit")
        self.flow("record-review", "--slice", "s2", "--verdict", "PASS", "--blockers", "0", "--lens", "audit")
        self.reject("decide-spike", "--slice", "s2", "--decision", "go", "--summary", "win", "--slices", "s1",
                    contains="already SPIKE_CLOSED")
        self.flow("decide-spike", "--slice", "s2", "--decision", "go", "--summary", "win")
        self.assertEqual(self.state()["aligned_slices"], ["s2-prod"])
        self.reject("align", "--slices", "s1", "--summary", "bad reuse", contains="already SPIKE_CLOSED")
        self.reject("align", "--slices", "s2", "--summary", "bad reuse", contains="already SPIKE_CLOSED")

        # 3. INTEGRATED slice ids are also rejected by align (and Gear-1 re-triage).
        self.flow("align", "--slices", "prod-a,prod-b", "--summary", "two prod slices",
                  "--verify-cmd", self.py_cmd('from pathlib import Path; assert Path("a.txt").is_file()'))
        self.flow("record-prereview", "--reviewer-a-model", REVIEWER, "--reviewer-b-model", REVIEWER_B,
                  "--planned-worker-models", WORKER, "--blockers", "0")
        self.implement("prod-a", "feat/prod-a", rel="a.txt", content="a\n")
        self.pass_gear2("prod-a")
        self.flow("integrate", "--slice", "prod-a")
        self.assertEqual(self.slice("prod-a")["state"], "INTEGRATED")
        self.reject("triage", "--symptom", "s", "--root", "r", "--gear", "1", "--re-triage", "--slices", "prod-a",
                    contains="already INTEGRATED")
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2", "--re-triage")
        self.reject("align", "--slices", "prod-a", "--user-override", "re-plan", contains="already INTEGRATED")


class PostReviewHardeningTest(FlowTestBase):
    """Regression suite for the cross-model post-review blockers on the first gatekeeper commit."""

    def test_every_mutating_command_rechecks_main_snapshot(self) -> None:
        (self.repo / "notes.txt").write_text("a")
        self.flow("init", "--repo", str(self.repo))
        before = self.ledger_snapshot()
        (self.repo / "notes.txt").write_text("ab")
        self.reject("triage", "--symptom", "s", "--root", "r", "--gear", "2", contains="working tree changed")
        self.assertEqual(self.ledger_snapshot(), before)
        (self.repo / "notes.txt").write_text("a")
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2")
        before = self.ledger_snapshot()
        (self.repo / "notes.txt").write_text("ab")
        self.reject("record-explore", "--author-models", WORKER, "--summary", "e", contains="working tree changed")
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.state()["state"], "TRIAGED")
        (self.repo / "notes.txt").write_text("a")
        self.commit(self.repo, "rogue.txt", "rogue\n", "rogue")
        before = self.ledger_snapshot()
        self.reject("record-explore", "--author-models", WORKER, "--summary", "e", contains="HEAD drifted")
        self.reject("triage", "--symptom", "s", "--root", "r", "--gear", "1", "--re-triage", contains="HEAD drifted")
        self.assertEqual(self.ledger_snapshot(), before)
        self.flow("status")

    def test_gear2_worker_family_bound_to_prereview_credentials(self) -> None:
        self.gear2_ready(slices="a")
        self.assertEqual(self.state()["prereview_reviewer_families"], ["google", "openai"])
        self.flow("isolate", "--slice", "a", "--branch", "feat/a")
        for model in (REVIEWER, "codex/gpt-6.2-astra", REVIEWER_B, "gemini-4-carbon-high"):
            self.reject("assign-worker", "--slice", "a", "--model", model, contains="pre-reviewer families")
        self.reject("assign-worker", "--slice", "a", "--model", "gpt-6.1-sol", "--provider", "codex")
        self.assertEqual(self.slice("a")["state"], "ISOLATED")
        self.flow("assign-worker", "--slice", "a", "--model", WORKER)
        self.reject("assign-worker", "--slice", "a", "--model", REVIEWER, contains="pre-reviewer families")
        self.assertEqual(self.slice("a")["worker_family"], "anthropic")
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2", "--re-triage")
        st = self.state()
        for key in ("prereview", "prereview_reviewer_families", "prereview_single_family"):
            self.assertNotIn(key, st)

    def test_prereview_single_family_exemption_is_verified(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2")
        self.flow("align", "--slices", "a", "--user-override", "user said run directly")
        self.flow("align", "--slices", "a,b")
        args = ("record-prereview", "--reviewer-a-model", "claude/sonnet", "--reviewer-b-model", "claude-haiku-5",
                "--planned-worker-models", WORKER, "--blockers", "0")
        self.reject(*args, contains="HARD GATE")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"], "codex": ["gpt-6.1-sol"]})
        self.reject(*args, "--single-family-host", contains="REJECTED")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus", "sonnet", "haiku"]})
        self.flow(*args, "--single-family-host")
        st = self.state()
        self.assertEqual((st["prereview_reviewer_families"], st["prereview_single_family"]), (["anthropic"], True))
        self.flow("isolate", "--slice", "a", "--branch", "feat/a")

        def probes():
            return sum(1 for c in self.calls() if c["argv"][:2] == ["provider", "ls"])

        # Codex comes back online after the pre-review: the cached exemption must be re-probed and refused.
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"], "codex": ["gpt-6.1-sol"]})
        n = probes()
        self.reject("assign-worker", "--slice", "a", "--model", WORKER, contains="REJECTED")
        self.assertEqual(probes(), n + 1)
        self.assertEqual((self.slice("a")["state"], self.slice("a")["worker_model"]), ("ISOLATED", None))
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"], "antigravity": [{"error": "down"}]})
        self.reject("assign-worker", "--slice", "a", "--model", WORKER, contains="REJECTED")
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus", "sonnet"]})
        self.flow("assign-worker", "--slice", "a", "--model", WORKER)
        self.assertEqual(probes(), n + 3)
        # Mid-flight relay to another same-family worker is re-probed as well.
        os.environ["MOCK_PASEO_PROVIDERS"] = json.dumps({"claude": ["opus"], "codex": ["gpt-6.1-sol"]})
        self.reject("assign-worker", "--slice", "a", "--model", "claude/sonnet", contains="REJECTED")
        self.assertEqual(self.slice("a")["worker_model"], WORKER)

    def _dirty_main_integrated_into_worktree(self):
        (self.repo / "README.md").write_text("user wip\n")
        (self.repo / "local.cfg").write_text("secret=1\n")
        self.gear1_ready()
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/answer", "--apply-dirty-patch")
        self.flow("assign-worker", "--slice", "main-fix", "--model", WORKER)
        self.commit(self.wt("main-fix"), "app.py", "def answer():\n    return 42\n", "fix")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        integ = self.tmp / "integration"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(integ), self.state()["expected_main_head_sha"])
        self.flow("integrate", "--slice", "main-fix", "--into-worktree", str(integ))
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
        return integ

    def test_verify_integration_into_worktree_integrity_before_and_after_cmd(self) -> None:
        integ = self._dirty_main_integrated_into_worktree()
        wt = self.wt("main-fix")

        def assert_pending():
            self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
            self.assertTrue(wt.exists())
            self.assertNotEqual(self.git(self.repo, "branch", "--list", "fix/answer"), "")

        (integ / "junk.txt").write_text("x", encoding="utf-8")
        before = self.ledger_snapshot()
        self.reject("verify-integration", "--cmd", self.py_cmd("import sys; sys.exit(0)"), contains="untracked")
        self.assertEqual(self.ledger_snapshot(), before)
        (integ / "junk.txt").unlink()
        (integ / "app.py").write_text("tampered\n", encoding="utf-8")
        self.reject("verify-integration", "--cmd", self.py_cmd("import sys; sys.exit(0)"), contains="before --cmd")
        self.git(integ, "checkout", "--", "app.py")
        (self.repo / "local.cfg").write_text("secret=2\n", encoding="utf-8")
        self.reject("verify-integration", "--cmd", self.py_cmd("import sys; sys.exit(0)"), contains="working tree changed")
        (self.repo / "local.cfg").write_text("secret=1\n", encoding="utf-8")
        assert_pending()
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; Path("leftover.txt").write_text("", encoding="utf-8")'),
            expect=flow.EXIT_VERIFY_FAILED,
        )
        assert_pending()
        self.assertIn("after --cmd", self.state()["verifications"][-1]["integrity_failure"])
        (integ / "leftover.txt").unlink()
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; p = Path("app.py"); p.write_text(p.read_text(encoding="utf-8") + "more\\n", encoding="utf-8")'),
            expect=flow.EXIT_VERIFY_FAILED,
        )
        assert_pending()
        self.git(integ, "checkout", "--", "app.py")
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; import sys; sys.exit(0 if "42" in Path("app.py").read_text(encoding="utf-8") else 1)'),
        )
        self.assertEqual(self.state()["state"], "COMPLETED")
        self.assertFalse(wt.exists())

    def test_verify_integration_in_place_rejects_cmd_that_dirties_repo(self) -> None:
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        self.flow("integrate", "--slice", "main-fix")
        wt = self.wt("main-fix")
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; p = Path("README.md"); p.write_text(p.read_text(encoding="utf-8") + "x\\n", encoding="utf-8")'),
            expect=flow.EXIT_VERIFY_FAILED,
        )
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
        self.assertTrue(wt.exists())
        self.git(self.repo, "checkout", "--", "README.md")
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; Path("build.log").write_text("", encoding="utf-8")'),
            expect=flow.EXIT_VERIFY_FAILED,
        )
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
        self.assertTrue(wt.exists())
        (self.repo / "build.log").unlink()
        self.flow(
            "verify-integration",
            "--cmd",
            self.py_cmd('from pathlib import Path; import sys; sys.exit(0 if "42" in Path("app.py").read_text(encoding="utf-8") else 1)'),
        )
        self.assertEqual(self.state()["state"], "COMPLETED")
        self.assertFalse(wt.exists())

    def test_mark_rebased_tracks_latest_target_head(self) -> None:
        self.gear2_ready(slices="a,b,c")
        verify = self.py_cmd(
            'from pathlib import Path; import sys; '
            'sys.exit(0 if Path("b.txt").is_file() and Path("c.txt").is_file() '
            'and "42" in Path("app.py").read_text(encoding="utf-8") else 1)'
        )
        self.flow("align", "--verify-cmd", verify)
        self.implement("a", "feat/a", content="def answer():\n    return 42\n")
        self.implement("b", "feat/b", content="def answer():\n    return 43\n")
        self.implement("c", "feat/c", rel="c.txt", content="independent\n")
        for sid in ("a", "b", "c"):
            self.pass_gear2(sid)
        self.flow("integrate", "--slice", "a")
        head_a = self.git(self.repo, "rev-parse", "HEAD")
        self.flow("integrate", "--slice", "b", expect=flow.EXIT_CONFLICT)
        self.assertEqual(self.slice("b")["required_rebase_target"], head_a)
        self.flow("integrate", "--slice", "c")
        head_c = self.git(self.repo, "rev-parse", "HEAD")
        self.assertNotEqual(head_a, head_c)
        self.assertEqual(self.state()["expected_main_head_sha"], head_c)
        wtb = self.wt("b")
        self.git(wtb, "reset", "-q", "--hard", head_c)
        self.commit(wtb, "b.txt", "b rebased\n", "rebased b")
        self.reject("mark-rebased", "--slice", "b", "--new-slice-base", head_a, contains="rebase target")
        self.flow("mark-rebased", "--slice", "b", "--new-slice-base", head_c)
        self.pass_gear2("b")
        self.flow("integrate", "--slice", "b")
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")
        self.flow(
            "verify-integration",
            "--cmd",
            verify,
        )
        self.assertEqual(self.state()["state"], "COMPLETED")

    def test_user_override_ledger_cannot_bypass_physical_gates(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "2")
        self.flow("isolate", "--slice", "a", "--branch", "feat/a", "--user-override", "user said run directly")
        self.flow("assign-worker", "--slice", "a", "--model", WORKER)
        self.commit(self.wt("a"), "app.py", "def answer():\n    return 42\n")

        def blocked(*args, contains=None):
            before = self.ledger_snapshot()
            sl = self.slice("a")
            self.reject(*args, contains=contains)
            after = self.slice("a")
            self.assertEqual(self.ledger_snapshot(), before)
            self.assertEqual((after["state"], after["approved_head_sha"]), (sl["state"], sl["approved_head_sha"]))

        for parser_reject in (("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A",
                               "--user-override", "please"),
                              ("integrate", "--slice", "a", "--user-override", "please")):
            blocked(*parser_reject)
        blocked("enter-review", "--slice", "a", "--reviewer-model", "claude/sonnet", "--lens", "A", contains="HARD GATE #2")
        blocked("enter-review", "--slice", "a", "--reviewer-model", "antigravity/claude-opus-5-5-high", "--lens", "B",
                contains="HARD GATE #2")
        blocked("integrate", "--slice", "a", contains="HARD GATE #5")
        self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "A")
        self.flow("record-review", "--slice", "a", "--verdict", "PASS", "--blockers", "0", "--lens", "A")
        blocked("integrate", "--slice", "a", contains="HARD GATE #5")
        self.assertIsNone(self.slice("a")["approved_head_sha"])

        self.run_dir = self.tmp / "run-spike"
        self.flow("init", "--repo", str(self.repo))
        self.flow("triage", "--symptom", "s", "--root", "r", "--gear", "3")
        self.flow("record-explore", "--author-models", WORKER, "--summary", "recon")
        self.flow("align", "--slices", "a", "--spike-hypothesis", "h", "--spike-samples", "s", "--go-criteria", "g",
                  "--user-override", "skip premortem per user")
        self.flow("isolate", "--slice", "a", "--branch", "spike/a", "--kind", "spike")
        self.flow("assign-worker", "--slice", "a", "--model", WORKER)
        self.commit(self.wt("a"), "bench.txt", "numbers\n")
        blocked("enter-review", "--slice", "a", "--reviewer-model", "claude/sonnet", "--lens", "audit",
                contains="HARD GATE #2")
        self.flow("enter-review", "--slice", "a", "--reviewer-model", REVIEWER, "--lens", "audit")
        self.flow("record-review", "--slice", "a", "--verdict", "PASS", "--blockers", "0", "--lens", "audit")
        blocked("integrate", "--slice", "a", contains="never be merged")
        blocked("integrate", "--slice", "a", "--user-override", "merge it anyway")
        self.assertEqual(self.slice("a")["state"], "SPIKE_AUDITED")
        self.assertNotEqual(self.git(self.repo, "branch", "--list", "spike/a"), "")


class GitEdgeCaseTest(FlowTestBase):
    def test_wt_is_clean_ignores_show_untracked_files_config(self) -> None:
        self.git(self.repo, "config", "status.showUntrackedFiles", "no")
        (self.repo / "stray.txt").write_text("x")
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        self.assertFalse(flow.wt_is_clean(self.repo))
        (self.repo / "stray.txt").unlink()
        self.assertTrue(flow.wt_is_clean(self.repo))
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        (self.wt("main-fix") / "untracked.txt").write_text("hidden by config\n")
        self.reject("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER, contains="uncommitted")
        (self.wt("main-fix") / "untracked.txt").unlink()
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)

    def test_snapshot_covers_staged_index_content(self) -> None:
        (self.repo / "README.md").write_text("v2\n")
        self.git(self.repo, "add", "README.md")
        (self.repo / "README.md").write_text("v3\n")
        status1 = self.git(self.repo, "status", "--porcelain")
        self.assertEqual(status1, "MM README.md")
        s1 = flow.compute_repo_snapshot(self.repo)
        self.flow("init", "--repo", str(self.repo))
        before = self.ledger_snapshot()
        blob = subprocess.run(["git", "-C", str(self.repo), "hash-object", "-w", "--stdin"], input=b"v2-other\n",
                              stdout=subprocess.PIPE, check=True).stdout.decode().strip()
        self.git(self.repo, "update-index", "--cacheinfo", f"100644,{blob},README.md")
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), status1)
        self.assertEqual((self.repo / "README.md").read_text(), "v3\n")
        s2 = flow.compute_repo_snapshot(self.repo)
        self.assertEqual(s1["head_sha"], s2["head_sha"])
        self.assertNotEqual(s1["diff_hash"], s2["diff_hash"])
        self.reject("triage", "--symptom", "s", "--root", "r", "--gear", "1", contains="working tree changed")
        self.assertEqual(self.ledger_snapshot(), before)

    def test_into_worktree_rejects_subdirectories(self) -> None:
        self.commit(self.repo, "sub/inner.txt", "inner\n", "add subdir")
        self.gear1_ready()
        self.implement("main-fix", "fix/answer")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        integ = self.tmp / "integration"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(integ), self.state()["expected_main_head_sha"])
        main_head = self.git(self.repo, "rev-parse", "HEAD")
        for bad in (self.repo / "sub", integ / "sub", self.wt("main-fix") / "sub"):
            with self.subTest(target=str(bad)):
                before = self.ledger_snapshot()
                self.reject("integrate", "--slice", "main-fix", "--into-worktree", str(bad), contains="top-level")
                self.assertEqual(self.ledger_snapshot(), before)
        self.reject("integrate", "--slice", "main-fix", "--into-worktree", str(self.repo), contains="main repository")
        self.reject("integrate", "--slice", "main-fix", "--into-worktree", str(self.wt("main-fix")),
                    contains="slice worktree")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), main_head)
        self.assertEqual(self.slice("main-fix")["state"], "REVIEW_PASSED")
        self.flow("integrate", "--slice", "main-fix", "--into-worktree", str(integ))
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), main_head)
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")

    def test_apply_dirty_patch_handles_index_only_mm_ad_and_untracked_dirs(self) -> None:
        # Case 1: MM index-only state (staged change, working-tree file reverted back to HEAD).
        orig_readme = (self.repo / "README.md").read_text(encoding="utf-8")
        (self.repo / "README.md").write_text("staged-only\n", encoding="utf-8")
        self.git(self.repo, "add", "README.md")
        (self.repo / "README.md").write_text(orig_readme, encoding="utf-8")
        # Case 2: AD index-only state (newly staged file removed from working tree).
        (self.repo / "ephemeral.txt").write_text("temp\n", encoding="utf-8")
        self.git(self.repo, "add", "ephemeral.txt")
        (self.repo / "ephemeral.txt").unlink()
        # Case 3: Empty untracked directory + nested git sub-repository directory (no replicable file delta).
        (self.repo / "empty_untracked_dir").mkdir()
        nested = self.repo / "nested_git_dir"
        nested.mkdir()
        self.git(nested, "init", "-q")
        (nested / "sub.txt").write_text("nested\n", encoding="utf-8")
        for key, val in (("user.name", "Sub"), ("user.email", "sub@example.com"), ("commit.gpgsign", "false")):
            self.git(nested, "config", key, val)
        self.git(nested, "add", "-A")
        self.git(nested, "commit", "-q", "-m", "nested init")

        self.assertFalse(flow.compute_repo_snapshot(self.repo)["is_clean"])
        self.gear1_ready()
        self.flow("isolate", "--slice", "main-fix", "--branch", "fix/index-only", "--apply-dirty-patch")
        sl = self.slice("main-fix")
        self.assertFalse(sl["has_dirty_patch"])
        self.assertIsNone(sl["dirty_patch_sha"])
        self.assertEqual(sl["slice_base"], sl["base_sha"])

        wt = self.wt("main-fix")
        self.flow("assign-worker", "--slice", "main-fix", "--model", WORKER)
        self.commit(wt, "app.py", "def answer():\n    return 42\n", "fix")
        self.flow("enter-review", "--slice", "main-fix", "--reviewer-model", REVIEWER)
        self.flow("record-review", "--slice", "main-fix", "--verdict", "PASS", "--blockers", "0")
        self.reject("integrate", "--slice", "main-fix", contains="--into-worktree")
        integ = self.tmp / "integ-index-only"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(integ), self.state()["expected_main_head_sha"])
        self.flow("integrate", "--slice", "main-fix", "--into-worktree", str(integ))
        self.assertEqual(self.state()["state"], "MERGED_PENDING_VERIFY")


class CrossPlatformAndSecurityHardeningTest(FlowTestBase):
    def test_symlink_rejected_on_run_dir_state_json_status_md_and_lock(self) -> None:
        self.flow("init", "--repo", str(self.repo))
        sym_run = self.tmp / "sym-run"
        self.symlink_or_skip(self.run_dir, sym_run, target_is_directory=True)
        self.reject("status", glob=["--run-dir", str(sym_run)], contains="symlink")

        # Symlinked ~/.paseo home root (dotfiles symlink) IS allowed, while symlinked runs and task run_dir are rejected.
        real_home = self.tmp / "real-home"
        (real_home / "runs" / "t1").mkdir(parents=True)
        sym_home = self.tmp / "sym-home"
        self.symlink_or_skip(real_home, sym_home, target_is_directory=True)
        resolved_t1 = flow.resolve_run_dir(types.SimpleNamespace(run_dir=None, task_id="t1", paseo_home=str(sym_home)))
        self.assertEqual(resolved_t1, (real_home / "runs" / "t1").resolve())
        code, _, err = self.flow(
            "init", "--repo", str(self.repo),
            glob=["--run-dir", "", "--task-id", "t2", "--paseo-home", str(sym_home)],
        )
        self.assertEqual(code, 0, err)
        self.assertTrue((real_home / "runs" / "t2" / "state.json").is_file())

        home_sym_runs = self.tmp / "home-sym-runs"
        home_sym_runs.mkdir()
        self.symlink_or_skip(real_home / "runs", home_sym_runs / "runs", target_is_directory=True)
        with self.assertRaises(flow.FlowError):
            flow.resolve_run_dir(types.SimpleNamespace(run_dir=None, task_id="t1", paseo_home=str(home_sym_runs)))
        sym_to_sym_runs = self.tmp / "sym-to-sym-runs"
        self.symlink_or_skip(home_sym_runs, sym_to_sym_runs, target_is_directory=True)
        with self.assertRaises(flow.FlowError):
            flow.resolve_run_dir(types.SimpleNamespace(run_dir=None, task_id="t1", paseo_home=str(sym_to_sym_runs)))

        home_sym_task = self.tmp / "home-sym-task"
        (home_sym_task / "runs").mkdir(parents=True)
        self.symlink_or_skip(self.run_dir, home_sym_task / "runs" / "t1", target_is_directory=True)
        with self.assertRaises(flow.FlowError):
            flow.resolve_run_dir(types.SimpleNamespace(run_dir=None, task_id="t1", paseo_home=str(home_sym_task)))
        sym_to_sym_task = self.tmp / "sym-to-sym-task"
        self.symlink_or_skip(home_sym_task, sym_to_sym_task, target_is_directory=True)
        with self.assertRaises(flow.FlowError):
            flow.resolve_run_dir(types.SimpleNamespace(run_dir=None, task_id="t1", paseo_home=str(sym_to_sym_task)))

        # Symlinked .lock is rejected before opening/modifying the target.
        victim = self.tmp / "victim.txt"
        victim.write_text("untouched\n", encoding="utf-8")
        lock_path = self.run_dir / ".lock"
        if lock_path.exists():
            lock_path.unlink()
        self.symlink_or_skip(victim, lock_path)
        self.reject("status", contains="symlink")
        self.assertEqual(victim.read_text(encoding="utf-8"), "untouched\n")
        lock_path.unlink()

        # Symlinked status.md is rejected by write_private without overwriting the target.
        status_path = self.run_dir / "status.md"
        saved_status = status_path.read_bytes()
        status_path.unlink()
        self.symlink_or_skip(victim, status_path)
        self.reject("triage", "--symptom", "s", "--root", "r", "--gear", "1", contains="symlink")
        self.assertEqual(victim.read_text(encoding="utf-8"), "untouched\n")
        status_path.unlink()
        status_path.write_bytes(saved_status)

        # Symlinked state.json is rejected on load_state (status) and cmd_init.
        state_path = self.run_dir / "state.json"
        saved_state = state_path.read_bytes()
        state_path.unlink()
        self.symlink_or_skip(victim, state_path)
        self.reject("status", contains="symlink")
        self.reject("init", "--repo", str(self.repo), contains="symlink")
        self.assertEqual(victim.read_text(encoding="utf-8"), "untouched\n")
        state_path.unlink()
        state_path.write_bytes(saved_state)
        self.flow("status")

    def test_dirty_patch_symlink_oserror_and_escape_containment(self) -> None:
        # Simulate Windows symlink privilege failure during dirty-patch replication: clean FlowError + rollback.
        (self.repo / "untracked.txt").write_text("payload\n", encoding="utf-8")
        self.gear1_ready()
        real_is_symlink = Path.is_symlink

        def fake_is_symlink(p: Path) -> bool:
            if p == self.repo / "untracked.txt":
                return True
            return real_is_symlink(p)

        with mock.patch.object(Path, "is_symlink", fake_is_symlink), \
                mock.patch("os.readlink", return_value="target.txt"), \
                mock.patch("os.symlink", side_effect=OSError("privilege not held")):
            self.reject(
                "isolate", "--slice", "main-fix", "--branch", "fix/sym-err", "--apply-dirty-patch",
                contains="failed to replicate untracked symlink",
            )
        self.assertEqual(self.git(self.repo, "branch", "--list", "fix/sym-err"), "")
        self.assertNotIn("main-fix", self.state()["slices"])

        # Escape containment: if a parent component inside wt is a symlink to an external dir, abort cleanly.
        outside = self.tmp / "outside"
        outside.mkdir()
        wt_escape = self.tmp / "wt-escape"
        wt_escape.mkdir()
        self.symlink_or_skip(outside, wt_escape / "sub", target_is_directory=True)
        with mock.patch.object(flow, "git_bytes", side_effect=[b"", b"sub/evil.txt\0"]):
            with self.assertRaises(flow.FlowError):
                flow._apply_dirty_patch(self.repo, wt_escape)
        self.assertFalse((outside / "evil.txt").exists())

    def test_msvcrt_ledger_lock(self) -> None:
        events = []
        calls = {"locks": 0}

        def fake_locking(fd, mode, nbytes):
            if mode == 1:
                calls["locks"] += 1
                if calls["locks"] == 1:
                    raise OSError("transient lock contention")
            events.append((mode, nbytes))

        fake_msvcrt = types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0, locking=fake_locking)
        lock_dir = self.tmp / "win-lock"
        with mock.patch.object(flow, "fcntl", None), mock.patch.object(flow, "msvcrt", fake_msvcrt):
            with flow.ledger_lock(lock_dir):
                self.assertEqual(events, [(1, 1)])
        self.assertEqual(events, [(1, 1), (0, 1)])
        self.assertTrue((lock_dir / ".lock").is_file())

    def test_find_paseo_bin_discovery(self) -> None:
        fake_home = self.tmp / "fake-user-home"
        local_bin = fake_home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        if os.name == "nt":
            cand = local_bin / "paseo.cmd"
            cand.write_bytes(b"@echo off\r\n")
        else:
            cand = local_bin / "paseo"
            cand.write_text("#!/bin/sh\n", encoding="utf-8")
            cand.chmod(0o755)
        with mock.patch.dict(os.environ, {"PASEO_BIN": "", "PATH": str(self.mock_bin_dir)}):
            found_path = flow.find_paseo_bin()
            self.assertIsNotNone(found_path)
            self.assertEqual(Path(found_path).parent.resolve(), self.mock_bin_dir.resolve())
        with mock.patch.dict(os.environ, {"PASEO_BIN": "", "PATH": str(self.tmp / "empty-path")}), \
                mock.patch.object(Path, "home", return_value=fake_home):
            found_local = flow.find_paseo_bin()
            self.assertIsNotNone(found_local)
            self.assertEqual(Path(found_local).resolve(), cand.resolve())

    def test_write_private_atomic_cleanup_leaves_no_tmp_residue(self) -> None:
        target = self.tmp / "atomic" / "state.json"
        flow.write_private(target, '{"v": 1}\n')
        self.assertEqual(target.read_text(encoding="utf-8"), '{"v": 1}\n')
        with mock.patch("os.replace", side_effect=OSError("simulated replace failure")):
            with self.assertRaises(OSError):
                flow.write_private(target, '{"v": 2}\n')
        self.assertEqual(target.read_text(encoding="utf-8"), '{"v": 1}\n')
        self.assertEqual([p.name for p in target.parent.iterdir()], ["state.json"])

    def test_cjk_non_ascii_summary_and_paths_roundtrip_status_and_cp1252_cli(self) -> None:
        cjk_repo = self.tmp / "仓库-中文"
        cjk_repo.mkdir()
        self.git(cjk_repo, "init", "-q")
        self.git(cjk_repo, "symbolic-ref", "HEAD", "refs/heads/main")
        for key, val in (("user.name", "Flow Test"), ("user.email", "flow@example.com"),
                         ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
            self.git(cjk_repo, "config", key, val)
        (cjk_repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        self.git(cjk_repo, "add", "-A")
        self.git(cjk_repo, "commit", "-q", "-m", "初始提交")

        self.run_dir = self.tmp / "运行账本-中文"
        cjk_wt = self.tmp / "隔离树-切片"
        summary = "根因修复：消除 Windows cp1252 控制台编码崩溃"
        self.flow("init", "--repo", str(cjk_repo))
        self.flow("triage", "--symptom", "中文摘要输出失败", "--root", "标准输出未配置 UTF-8",
                  "--gear", "1", "--slices", "cjk-fix", "--summary", summary)
        self.flow("isolate", "--slice", "cjk-fix", "--branch", "fix/中文分支",
                  "--backend", "git", "--worktree-dir", str(cjk_wt))
        self.assertEqual(self.state()["triage"]["summary"], summary)
        _, md_out, _ = self.flow("status")
        self.assertIn("仓库-中文", md_out)
        self.assertIn("隔离树-切片", md_out)
        self.assertIn("fix/中文分支", md_out)
        _, json_out, _ = self.flow("status", "--json")
        payload = json.loads(json_out)
        self.assertIn("仓库-中文", payload["repo_root"])
        self.assertEqual(payload["slices"]["cjk-fix"]["branch"], "fix/中文分支")

        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="cp1252")
        for extra_args, check_json in (((), False), (("--json",), True)):
            res = subprocess.run(
                [sys.executable, "-B", str(FLOW_PATH), "--run-dir", str(self.run_dir), "status"] + list(extra_args),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", errors="replace"))
            decoded = res.stdout.decode("utf-8")
            self.assertIn("仓库-中文", decoded)
            self.assertIn("隔离树-切片", decoded)
            self.assertIn("fix/中文分支", decoded)
            if check_json:
                cli_payload = json.loads(decoded)
                self.assertEqual(cli_payload["slices"]["cjk-fix"]["branch"], "fix/中文分支")


class CliSmokeTest(unittest.TestCase):
    def test_flow_script_is_executable_and_runnable(self) -> None:
        for path in (FLOW_PATH, FLOW_PATH.with_name("agent_archive.py")):
            self.assertTrue(path.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3\n"))
            # Source-tree permissions depend on the cloner's umask (0775/0755/0700...): assert the
            # executable bit on POSIX and the committed git index mode across all platforms.
            if os.name != "nt":
                self.assertTrue(os.access(str(path), os.X_OK), f"{path} is not executable")
            in_git = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--is-inside-work-tree"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if in_git.returncode == 0:
                rel = path.relative_to(REPO_ROOT).as_posix()
                entry = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "-s", "--", rel],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode("utf-8", errors="replace").strip()
                self.assertTrue(entry.startswith("100755 "), f"git index mode for {rel}: {entry!r}")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        res = subprocess.run([sys.executable, "-B", str(FLOW_PATH), "--help"], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env)
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", errors="replace"))
        self.assertIn(b"verify-integration", res.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run([sys.executable, "-B", str(FLOW_PATH), "--run-dir", tmp, "status"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            self.assertEqual(res.returncode, 2)
            self.assertIn(b"init", res.stderr)


if __name__ == "__main__":
    unittest.main()
