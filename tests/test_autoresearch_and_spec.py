from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from policy_fixtures import actor_args, synthetic_actors

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_skill_module(mod_name: str, rel_script: str):
    path = REPO_ROOT / rel_script
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


flow = load_skill_module("flow_gate6_mod", "skills/paseo-engineering/scripts/flow.py")
ar_tool = load_skill_module("autoresearch_tool_mod", "skills/autoresearch-loop/scripts/autoresearch_tool.py")
sg_tool = load_skill_module("spec_guard_mod", "skills/formal-spec-guard/scripts/spec_guard.py")


def init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "ci@example.com"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "CI Bot"], check=True)


def commit_all(root: Path, message: str) -> str:
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", message], check=True, capture_output=True)
    res = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return res.stdout.strip()


class SpecGuardEngineTest(unittest.TestCase):
    def _make_fake_everystate(self, bin_dir: Path) -> Path:
        script = bin_dir / "everystate"
        code = (
            "#!" + sys.executable + "\n"
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "if '--version' in args:\n"
            "    print('everystate 0.4.6-mock')\n"
            "    sys.exit(0)\n"
            "workers_auto = ('-workers' in args)\n"
            "if args and args[0] == 'conform':\n"
            "    cfg = args[args.index('-config') + 1]\n"
            "    if 'IgnoreStep' in cfg:\n"
            "        print(json.dumps({'status': 'conforms', 'ignored': 1, 'candidates': 1}))\n"
            "        sys.exit(0)\n"
            "    print(json.dumps({'status': 'conforms', 'ignored': 0, 'candidates': 1}))\n"
            "    sys.exit(0)\n"
            "cfg = args[args.index('-config') + 1]\n"
            "if 'Liveness' in cfg and workers_auto:\n"
            "    print(json.dumps({'status': 'error', 'msg': 'liveness requires single worker'}))\n"
            "    sys.exit(2)\n"
            "if 'Vacuous' in cfg:\n"
            "    print(json.dumps({'status': 'ok', 'distinct': 0, 'depth': 0}))\n"
            "    sys.exit(0)\n"
            "if 'WrongProp' in cfg:\n"
            "    print(json.dumps({'status': 'invariant', 'name': 'TypeOK', 'depth': 1}))\n"
            "    sys.exit(12)\n"
            "if 'BrokenEvict' in cfg:\n"
            "    print(json.dumps({'status': 'invariant', 'name': 'NeverEvictPinned', 'depth': 3}))\n"
            "    sys.exit(12)\n"
            "print(json.dumps({'status': 'ok', 'distinct': 2036, 'depth': 14}))\n"
            "sys.exit(0)\n"
        )
        script.write_text(code, encoding="utf-8")
        script.chmod(0o755)
        return script

    def test_exact_property_mutation_liveness_worker_rule_and_trace_coverage(self) -> None:
        if os.name == "nt":
            self.skipTest("POSIX mock shebang helper")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            bin_dir = Path(tmp) / "bin"
            (root / "specs").mkdir(parents=True)
            bin_dir.mkdir(parents=True)
            fake_bin = str(self._make_fake_everystate(bin_dir))

            for fname in (
                "Pool.tla",
                "Pool.cfg",
                "PoolLiveness.cfg",
                "PoolVacuous.cfg",
                "PoolBrokenEvict.cfg",
                "PoolWrongProp.cfg",
                "PoolIgnoreStep.cfg",
            ):
                (root / "specs" / fname).write_text("SPECIFICATION Spec\n", encoding="utf-8")

            # 1. Valid safety + liveness (single-worker) + exact broken mutation + PID-isolated producer trace
            producer = (
                f"{sys.executable} -c \"import os, pathlib; "
                "p = pathlib.Path(os.environ['SPEC_GUARD_TRACE_PATH']); "
                "p.write_text("
                "'{\\\"state\\\":{\\\"free\\\":[1,2]}}\\n' + "
                "'{\\\"action\\\":\\\"Alloc\\\",\\\"state\\\":{\\\"free\\\":[2]}}\\n' + "
                "'{\\\"action\\\":\\\"Release\\\",\\\"state\\\":{\\\"free\\\":[2,1]}}\\n'"
                ")\""
            )
            manifest = {
                "specs": [
                    {"label": "safety", "spec": "specs/Pool.tla", "config": "specs/Pool.cfg", "mode": "safety", "minDistinctStates": 100},
                    {"label": "liveness", "spec": "specs/Pool.tla", "config": "specs/PoolLiveness.cfg", "mode": "liveness", "minDistinctStates": 10},
                ],
                "brokenMutations": [
                    {
                        "label": "evict-pinned",
                        "spec": "specs/Pool.tla",
                        "config": "specs/PoolBrokenEvict.cfg",
                        "expectedExitCode": 12,
                        "expectedStatus": "invariant",
                        "expectedProperty": "NeverEvictPinned",
                    }
                ],
                "traces": [
                    {
                        "label": "pool-trace",
                        "spec": "specs/Pool.tla",
                        "config": "specs/Pool.cfg",
                        "producerCmd": producer,
                        "requiredActions": ["Alloc", "Release"],
                    }
                ],
            }
            (root / "specs" / "spec-guard.json").write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(
                sg_tool.main(["--everystate", fake_bin, "verify", "--repo", str(root), "--out", "results/spec.json"]),
                0,
            )
            self.assertTrue((root / "results" / "spec.json").is_file())

            # 2. Wrong violated property (TypeOK instead of NeverEvictPinned) MUST be rejected
            bad_mut = dict(manifest)
            bad_mut["brokenMutations"] = [
                {
                    "label": "wrong-prop",
                    "spec": "specs/Pool.tla",
                    "config": "specs/PoolWrongProp.cfg",
                    "expectedExitCode": 12,
                    "expectedStatus": "invariant",
                    "expectedProperty": "NeverEvictPinned",
                }
            ]
            (root / "specs" / "spec-guard.json").write_text(json.dumps(bad_mut), encoding="utf-8")
            self.assertEqual(sg_tool.main(["--everystate", fake_bin, "verify", "--repo", str(root)]), sg_tool.EXIT_GATE)

            # 3. Vacuous 0-state clean spec MUST be rejected
            vac = dict(manifest)
            vac["specs"] = [{"label": "vac", "spec": "specs/Pool.tla", "config": "specs/PoolVacuous.cfg", "minDistinctStates": 5}]
            (root / "specs" / "spec-guard.json").write_text(json.dumps(vac), encoding="utf-8")
            self.assertEqual(sg_tool.main(["--everystate", fake_bin, "verify", "--repo", str(root)]), sg_tool.EXIT_GATE)

            # 4. Trace missing required action OR ignored > 0 MUST be rejected
            trace_file = root / "specs" / "sample.jsonl"
            trace_file.write_text('{"state":{"x":1}}\n{"action":"Alloc","state":{"x":2}}\n', encoding="utf-8")
            self.assertEqual(
                sg_tool.main([
                    "--everystate", fake_bin, "verify-trace", "--repo", str(root),
                    "--spec", "specs/Pool.tla", "--config", "specs/Pool.cfg",
                    "--trace", "specs/sample.jsonl", "--required-actions", "Alloc,Release",
                ]),
                sg_tool.EXIT_GATE,
            )
            self.assertEqual(
                sg_tool.main([
                    "--everystate", fake_bin, "verify-trace", "--repo", str(root),
                    "--spec", "specs/Pool.tla", "--config", "specs/PoolIgnoreStep.cfg",
                    "--trace", "specs/sample.jsonl", "--required-actions", "Alloc",
                ]),
                sg_tool.EXIT_GATE,
            )


class AutoresearchToolEngineTest(unittest.TestCase):
    def test_tier_isolation_crash_override_guard_downgrade_safe_rollback_and_ab(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            paseo_home = Path(tmp) / "paseo"
            (repo / "src").mkdir(parents=True)
            (repo / "bench").mkdir(parents=True)
            (repo / "docs").mkdir(parents=True)
            init_git_repo(repo)

            (repo / "src" / "engine.py").write_text("SPEED = 100\nHIT = 0.60\nCRASH = False\n", encoding="utf-8")
            bench_py = (
                "import json, sys\n"
                "sys.path.insert(0, 'src')\n"
                "import engine\n"
                "print(json.dumps({'ops': engine.SPEED, 'hit_rate': engine.HIT, 'sig': 'v1'}))\n"
                "if engine.CRASH:\n"
                "    sys.exit(139)\n"
            )
            (repo / "bench" / "run_bench.py").write_text(bench_py, encoding="utf-8")
            cfg = {
                "cycleTimeoutSec": 20,
                "buildCmd": f"{sys.executable} -m py_compile src/engine.py",
                "testCmd": f"{sys.executable} -c \"import sys; sys.path.insert(0,'src'); import engine; assert engine.SPEED > 0\"",
                "probeBenchCmd": f"{sys.executable} bench/run_bench.py",
                "fullBenchCmd": f"{sys.executable} bench/run_bench.py",
                "frozenPaths": ["bench", "autoresearch.json"],
                "editablePaths": ["src"],
                "coEqualMetrics": ["ops"],
                "guardMetrics": {"hit_rate": {"min": 0.58}},
                "historyFile": "docs/autoresearch-history.md",
            }
            (repo / "autoresearch.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            commit_all(repo, "initial harness")

            # 1. Calibrate
            self.assertEqual(
                ar_tool.main(["--paseo-home", str(paseo_home), "calibrate", "--repo", str(repo), "--metric", "ops"]),
                0,
            )
            self.assertTrue((repo / "results" / "calibration.json").is_file())

            # 2. Probe run is NOT eligible for full claims; Full run IS eligible
            self.assertEqual(
                ar_tool.main(["--paseo-home", str(paseo_home), "run", "--repo", str(repo), "--tier", "probe"]),
                0,
            )
            receipts = sorted((repo / "results").glob("cycle-*.json"))
            probe_rec = json.loads(receipts[-1].read_text(encoding="utf-8"))
            self.assertFalse(probe_rec["full_claim_eligible"])
            self.assertIn("end_to_end_full_tier", probe_rec["unvalidated"])

            # 3. Post-JSON teardown crash (exit 139) MUST override stdout JSON and force overall_status == fail
            (repo / "src" / "engine.py").write_text("SPEED = 999999\nHIT = 0.60\nCRASH = True\n", encoding="utf-8")
            time_bump = repo / "src" / "extra_untracked.py"
            time_bump.write_text("UNTRACKED = 1\n", encoding="utf-8")
            rc_crash = ar_tool.main(["--paseo-home", str(paseo_home), "run", "--repo", str(repo), "--tier", "full"])
            self.assertEqual(rc_crash, ar_tool.EXIT_GATE)
            crash_rec_path = sorted((repo / "results").glob("cycle-*.json"))[-1]
            crash_rec = json.loads(crash_rec_path.read_text(encoding="utf-8"))
            self.assertEqual(crash_rec["overall_status"], "fail")
            self.assertEqual(crash_rec["gates"]["benchmark"], "crash")
            self.assertFalse(crash_rec["full_claim_eligible"])
            self.assertIn("FAIL", (repo / "results" / "latest.md").read_text(encoding="utf-8"))

            # 4. Safe decide rollback archives patch, logs lesson, reverts src/ AND deletes untracked file in src/
            self.assertEqual(
                ar_tool.main([
                    "decide", "--repo", str(repo),
                    "--receipt", crash_rec_path.relative_to(repo).as_posix(),
                    "--verdict", "CAUGHT",
                    "--hypothesis", "Unsafe teardown shortcut",
                    "--lesson", "Crashed with exit 139 on teardown",
                ]),
                0,
            )
            self.assertFalse(time_bump.exists(), "Untracked file inside editablePaths must be cleaned")
            self.assertIn("SPEED = 100", (repo / "src" / "engine.py").read_text(encoding="utf-8"))
            self.assertTrue(list((repo / "results").glob("discarded-*.patch")))
            self.assertIn("Unsafe teardown shortcut", (repo / "docs" / "autoresearch-history.md").read_text(encoding="utf-8"))

            # 5. Guard-metric regression auto-downgrades illegal KEEP to CAUGHT and reverts editablePaths
            (repo / "src" / "engine.py").write_text("SPEED = 5000\nHIT = 0.10\nCRASH = False\n", encoding="utf-8")
            os.utime(repo / "src" / "engine.py", None)
            import time as _t
            _t.sleep(1.1)
            self.assertEqual(ar_tool.main(["--paseo-home", str(paseo_home), "run", "--repo", str(repo), "--tier", "probe"]), 0)
            cheat_rec = sorted((repo / "results").glob("cycle-*.json"))[-1].relative_to(repo).as_posix()
            self.assertEqual(
                ar_tool.main([
                    "decide", "--repo", str(repo), "--receipt", cheat_rec,
                    "--verdict", "KEEP", "--hypothesis", "Skip cache lookup", "--lesson", "Attempted keep",
                ]),
                0,
            )
            hist_text = (repo / "docs" / "autoresearch-history.md").read_text(encoding="utf-8")
            self.assertIn("AUTO-DOWNGRADED", hist_text)
            self.assertIn("SPEED = 100", (repo / "src" / "engine.py").read_text(encoding="utf-8"))

            # 6. Interleaved A1/B1/A2/B2 A/B verification
            cmd_a = f"{sys.executable} -c \"import json; print(json.dumps({{'ops': 100.0, 'sig': 'ok'}}))\""
            cmd_b = f"{sys.executable} -c \"import json; print(json.dumps({{'ops': 115.0, 'sig': 'ok'}}))\""
            self.assertEqual(
                ar_tool.main([
                    "--paseo-home", str(paseo_home), "ab", "--repo", str(repo),
                    "--cmd-a", cmd_a, "--cmd-b", cmd_b, "--metric", "ops",
                    "--determinism-key", "sig", "--noise-floor-pct", "2.0", "--pairs", "2",
                ]),
                0,
            )
            ab_rec = json.loads(sorted((repo / "results").glob("ab-*.json"))[-1].read_text(encoding="utf-8"))
            self.assertEqual(ab_rec["interleavedOrder"], ["A1", "B1", "A2", "B2"])
            self.assertEqual(ab_rec["decision"], "LAND")


class FlowGate6AutoresearchIntegrationTest(unittest.TestCase):
    def test_gate6_locks_harness_exempts_2_round_cap_blocks_tamper_and_verifies_clean_full_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            run_dir = Path(tmp) / "run"
            paseo_home = Path(tmp) / "paseo"
            (repo / "src").mkdir(parents=True)
            (repo / "bench").mkdir(parents=True)
            (repo / "specs").mkdir(parents=True)
            init_git_repo(repo)
            (repo / "src" / "pool.cpp").write_text("int pool() { return 1; }\n", encoding="utf-8")
            (repo / "bench" / "bench.sh").write_text("#!/bin/sh\necho '{\"ops\":100}'\n", encoding="utf-8")
            (repo / "specs" / "Pool.tla").write_text("---- MODULE Pool ----\n====\n", encoding="utf-8")
            base_sha = commit_all(repo, "baseline with harness")

            def run_flow(*args: str) -> int:
                with synthetic_actors(flow):
                    return flow.main(["--run-dir", str(run_dir), "--paseo-home", str(paseo_home), *actor_args(args)])

            self.assertEqual(run_flow("init", "--repo", str(repo)), 0)
            self.assertEqual(
                run_flow("triage", "--symptom", "bench/bench.sh", "--root", "src/pool.cpp", "--gear", "1",
                         "--risk", "ordinary", "--risk-reason", "receipt fixture", "--slices", "opt"),
                0,
            )
            self.assertEqual(
                run_flow("isolate", "--slice", "opt", "--branch", "feat/opt", "--backend", "git"),
                0,
            )
            self.assertEqual(run_flow("assign-worker", "--slice", "opt", "--model", "antigravity/gemini-4-neon"), 0)

            st = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
            wt = Path(st["slices"]["opt"]["worktree"])

            # Lock harness with --require-full-verify and --require-formal-spec
            self.assertEqual(
                run_flow(
                    "lock-harness", "--slice", "opt",
                    "--paths", "bench,specs", "--max-cycles", "10",
                    "--require-full-verify", "--require-formal-spec",
                ),
                0,
            )

            def write_receipt(name: str, commit_sha: str, dirty: bool, tier: str, *, status: str = "pass", spec_st: str = "pass") -> str:
                rec_dir = wt / ".tmp_receipts"
                rec_dir.mkdir(exist_ok=True)
                p = rec_dir / name
                p.write_text(
                    json.dumps({
                        "git_commit": commit_sha,
                        "git_dirty": dirty,
                        "tier": tier,
                        "overall_status": status,
                        "full_claim_eligible": (tier == "full" and status == "pass"),
                        "gates": {"build": "pass", "formal_spec": spec_st, "test": "pass", "benchmark": status},
                        "metrics": {"ops": 500},
                    }),
                    encoding="utf-8",
                )
                return str(p)

            # Record BASELINE + 4 failed/discarded cycles (> ROUND_CAP=2!) — MUST NOT trigger MUST_ESCALATE_GEAR2!
            b_rec = write_receipt("base.json", base_sha, False, "full")
            self.assertEqual(run_flow("record-cycle", "--slice", "opt", "--verdict", "BASELINE", "--receipt", b_rec), 0)
            for idx in range(4):
                d_rec = write_receipt(f"disc-{idx}.json", base_sha, True, "probe", status="fail")
                self.assertEqual(run_flow("record-cycle", "--slice", "opt", "--verdict", "DISCARD", "--receipt", d_rec), 0)

            st_mid = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st_mid["slices"]["opt"]["state"], "IMPLEMENTING")
            self.assertEqual(st_mid["slices"]["opt"]["autoresearch_cycles"], 4)

            # Tampering with frozen bench/bench.sh MUST be caught immediately by HARD GATE #6
            orig_bench = (wt / "bench" / "bench.sh").read_text(encoding="utf-8")
            (wt / "bench" / "bench.sh").write_text("#!/bin/sh\necho '{\"ops\":999999}'\n", encoding="utf-8")
            self.assertEqual(run_flow("record-cycle", "--slice", "opt", "--verdict", "DISCARD", "--receipt", b_rec), flow.EXIT_GATE)
            (wt / "bench" / "bench.sh").write_text(orig_bench, encoding="utf-8")

            # Clean production edit on src/pool.cpp
            shutil_rm = wt / ".tmp_receipts"
            import shutil as _shutil
            _shutil.rmtree(shutil_rm)
            (wt / "src" / "pool.cpp").write_text("int pool() { return 42; }\n", encoding="utf-8")
            win_sha = commit_all(wt, "fast sharded pool")

            # Probe-only receipt on win_sha is rejected by enter-review because --require-full-verify is active
            with tempfile.TemporaryDirectory() as rec_ext:
                probe_win = Path(rec_ext) / "probe_win.json"
                probe_win.write_text(
                    json.dumps({
                        "git_commit": win_sha, "git_dirty": False, "tier": "probe", "overall_status": "pass",
                        "full_claim_eligible": False,
                        "gates": {"formal_spec": "pass"}, "metrics": {"ops": 40000},
                    }),
                    encoding="utf-8",
                )
                self.assertEqual(
                    run_flow("record-cycle", "--slice", "opt", "--verdict", "KEEP", "--receipt", str(probe_win)),
                    0,
                )
                self.assertEqual(
                    run_flow("enter-review", "--slice", "opt", "--reviewer-model", "openai/gpt-5.4"),
                    flow.EXIT_GATE,
                )

                # Recording clean FULL receipt bound to win_sha with formal_spec=='pass' unlocks enter-review & integrate
                full_win = Path(rec_ext) / "full_win.json"
                full_win.write_text(
                    json.dumps({
                        "git_commit": win_sha, "git_dirty": False, "tier": "full", "overall_status": "pass",
                        "full_claim_eligible": True,
                        "gates": {"formal_spec": "pass"}, "metrics": {"ops": 40000},
                    }),
                    encoding="utf-8",
                )
                self.assertEqual(
                    run_flow("record-cycle", "--slice", "opt", "--verdict", "KEEP", "--receipt", str(full_win)),
                    0,
                )

            # A cross-family reviewer may now inspect the exact locked and verified HEAD.
            self.assertEqual(
                run_flow("enter-review", "--slice", "opt", "--reviewer-model", "openai/gpt-5.4"),
                0,
            )
            self.assertEqual(
                run_flow("record-review", "--slice", "opt", "--verdict", "PASS", "--blockers", "0", "--summary", "Verified receipt"),
                0,
            )
            self.assertEqual(run_flow("integrate", "--slice", "opt"), 0)

            # Host bench lock utility command works standalone without --task-id
            self.assertEqual(
                flow.main(["--paseo-home", str(paseo_home), "with-bench-lock", "--timeout", "10", "--", sys.executable, "-c", "pass"]),
                0,
            )


if __name__ == "__main__":
    unittest.main()
