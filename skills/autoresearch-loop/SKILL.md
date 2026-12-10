---
name: autoresearch-loop
description: >-
  Evidence-driven single-agent inner-loop protocol for quantitative optimization
  experiments (throughput, latency/p99, memory/RSS, accuracy frontier) using
  calibrated Mock/Probe/Full benchmarks, frozen-harness SHA verification, host
  benchmark mutexes, atomic fallback receipts, safe scoped rollbacks, interleaved
  A/B drift verification, and negative-finding memory via
  scripts/autoresearch_tool.py. Load inside an isolated [Worker] worktree when
  dispatched by paseo-engineering after lock-harness, or invoke directly when the
  user explicitly requests a standalone Autoresearch optimization loop.
---

# Autoresearch Loop (`autoresearch_tool.py`)

Execute bounded, single-hypothesis quantitative optimization loops where every
claim is backed by an on-disk JSON receipt, every frozen benchmark/spec file is
SHA-256 verified, and failed experiments are safely archived and rolled back
without polluting subsequent runs.

## 1. Declarative Harness Contract (`autoresearch.json`)

Before Run #0, establish and freeze `autoresearch.json` at the project root:

```json
{
  "cycleTimeoutSec": 60,
  "buildCmd": "g++ -std=c++17 -O3 -Wall -Wextra -Werror -pthread bench/bench_pool.cpp -o build/bench_pool",
  "specCmd": "python3 ~/.paseo/skills/formal-spec-guard/scripts/spec_guard.py verify --repo .",
  "testCmd": "./build/test_and_trace",
  "probeBenchCmd": "./build/bench_pool --mode probe",
  "fullBenchCmd": "./build/bench_pool --mode full",
  "frozenPaths": ["autoresearch.json", "bench", "specs"],
  "editablePaths": ["src"],
  "coEqualMetrics": ["c1_ops_per_sec", "c4_ops_per_sec", "c4_p99_ns"],
  "guardMetrics": {
    "c1_hit_rate": { "min": 0.575 },
    "c4_hit_rate": { "min": 0.572 }
  },
  "historyFile": "docs/autoresearch-history.md"
}
```

### Three-Tier Harness Discipline (`mock | probe | full`)

- **`mock`**: Pure in-memory/CPU plumbing check (`0` TPS claim authority).
- **`probe`**: Fast `< 15s` stripped micro-harness (e.g., single layer, recorded
  in-memory slice, `< 2 GiB` VRAM) for rapid inner-loop screening. Receipts carry
  `"full_claim_eligible": false` — **never extrapolate or report `probe` numbers
  as end-to-end throughput**.
- **`full`**: Full end-to-end workload. Mandatory at baseline (`Run #0`) and
  final clean-tree verification before landing.

Run `python3 <skill-dir>/scripts/autoresearch_tool.py calibrate --repo . --metric <key>`
before Run #0 to measure host noise floor (`recommendedNoiseFloorPct`), confirm
each trial runs `>= 250 ms` (avoiding millisecond timer noise), and detect CPU/GPU
thermal throttling drift.

## 2. Single-Hypothesis Inner Loop

When running inside a `paseo-engineering` slice after `flow.py lock-harness`, do
**not** spawn scout or reviewer subagents between inner cycles. Execute directly:

1. **Read Negative Memory First**: Read `docs/autoresearch-history.md` before
   touching code so disproven ideas and crash-inducing patterns are never retried
   blindly.
2. **State & Apply One Isolated Hypothesis**: Edit only files inside
   `editablePaths`. Never touch `frozenPaths`.
3. **Run the Bounded Cycle**:
   ```bash
   python3 <skill-dir>/scripts/autoresearch_tool.py run --repo . --tier probe --label "run-4-sharded-locks"
   ```
   - Shares **one monotonic wall-clock deadline** across `build -> spec -> test -> bench`,
     cleans up escaped child/grandchild process groups on timeout, acquires the
     host-wide benchmark mutex (`~/.paseo/locks/heavy-bench.lock`), and **always
     overwrites `results/latest.md`** with a fallback failure receipt on crash or
     timeout (even if the binary printed JSON before crashing on teardown).
4. **Decide & Roll Back Safely (Never Run Raw `git checkout -- .`)**:
   ```bash
   python3 <skill-dir>/scripts/autoresearch_tool.py decide \
     --repo . \
     --receipt results/cycle-<stamp>.json \
     --verdict KEEP|DISCARD|CAUGHT \
     --hypothesis "Replace global mutex with std::shared_mutex" \
     --lesson "0->1 free-list revival mutates state; atomic reader count regressed C=4 by -63%"
   ```
   - Automatically verifies `guardMetrics` (downgrading illegal `KEEP`s to `CAUGHT`
     if hit rate, checksum, or accuracy slipped).
   - On `DISCARD` / `CAUGHT`: archives `results/discarded-<stamp>.patch`, appends
     the negative finding to `docs/autoresearch-history.md`, and then reverts
     tracked + untracked files **only inside `editablePaths`**.
   - On `KEEP`: commit the clean win (and when coordinated by `paseo-engineering`,
     log the cycle via `flow.py record-cycle`).
   - For borderline gains near the noise floor (`< 3%`), run interleaved
     `A1 -> B1 -> A2 -> B2` verification via `autoresearch_tool.py ab` (see
     [references/ab-and-anti-drift-protocol.md](references/ab-and-anti-drift-protocol.md)).

## 3. Final Clean-Tree Full Verification

Before claiming victory or calling `flow.py enter-review`:

1. Ensure `git status` is completely clean (`git_dirty: false`).
2. Run a clean `--tier full` confirmation cycle:
   ```bash
   python3 <skill-dir>/scripts/autoresearch_tool.py run --repo . --tier full --require-clean --label "final-clean"
   ```
3. Cite only that clean `full` receipt (`full_claim_eligible: true`) matching
   `HEAD` as the headline result.
