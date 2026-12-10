---
name: formal-spec-guard
description: >-
  Executable TLA+ formal verification, exact-property broken-mutation checks,
  temporal liveness checking, and 100%-action-covered runtime trace conformance
  (everystate conform) via scripts/spec_guard.py. Activate whenever designing,
  fixing, or optimizing concurrency-sensitive or stateful systems (caches,
  reference counting, eviction, lock-free/sharded structures, schedulers,
  streaming protocol state machines), either as the formal safety brake inside a
  paseo-engineering / autoresearch-loop worktree or directly on user request.
---

# Formal Spec Guard (`everystate` / TLA+)

Guard concurrent and stateful code with sub-second exhaustive model checking
(safety + temporal liveness), exact-property broken-mutation tests, and
PID-isolated runtime trace conformance enforced by
[`scripts/spec_guard.py`](scripts/spec_guard.py) (Python 3.8+ stdlib only).

## 1. When to Activate

Activate whenever a module owns mutable state across threads, async tasks, or
multi-frame streams:

- Reference-counted pools, LRU/LFU caches, free lists, sharded hash tables
- Work queues, priority/lane schedulers, resource leases, graceful drain/reload
- Incremental streaming parsers (SSE, HTTP framing, tool-call tag parsers)
- Any `autoresearch-loop` optimization target where aggressive lock/field pruning
  could silently violate safety or liveness invariants

First run `python3 <skill-dir>/scripts/spec_guard.py doctor` to confirm
`everystate` is installed.

## 2. Four-Step Verification Workflow

### Step 1: Model Core State & Safety/Liveness Properties (`specs/<Name>.tla`)

Read [references/tla-small-model-patterns.md](references/tla-small-model-patterns.md)
for finite bound sizing and invariant/liveness templates:

- Keep bounds small (`3 blocks × 2 threads × 3 keys`, ~1,000–15,000 distinct
  states) so exhaustive BFS finishes in `< 1s`.
- Declare explicit `TypeOK`, conservation/bijection invariants, and boolean
  `CONSTANTS` mutation switches (`BrokenEvictPinned`, `BrokenStaleHash`, etc.)
  defaulting to `FALSE` in the clean `.cfg`.
- Where starvation, queue drain, or reload completion matters, add a `LiveSpec`
  using weak fairness (`WF_vars(...)`) and `A ~> B` `PROPERTIES` in a companion
  `*Liveness.cfg` (checked with `"mode": "liveness"`, which automatically runs
  single-worker mode in `everystate`).

### Step 2: Mandatory Exact-Property Broken-Mutation Guards (`specs/<Name>Broken*.cfg`)

Never trust a spec that only passes green. For every critical invariant (and
every real concurrency bug discovered in production), add a `Broken*.cfg` flipping
one mutation constant to `TRUE` and register it in `specs/spec-guard.json`:

```json
{
  "specs": [
    {
      "label": "KvCachePool (safety)",
      "spec": "specs/KvCachePool.tla",
      "config": "specs/KvCachePool.cfg",
      "mode": "safety",
      "minDistinctStates": 100
    }
  ],
  "brokenMutations": [
    {
      "label": "KvCachePoolBrokenEvictPinned",
      "spec": "specs/KvCachePool.tla",
      "config": "specs/KvCachePoolBrokenEvictPinned.cfg",
      "expectedExitCode": 12,
      "expectedStatus": "invariant",
      "expectedProperty": "NeverEvictPinned"
    }
  ],
  "traces": [
    {
      "label": "KvCachePool runtime trace",
      "spec": "specs/KvCachePool.tla",
      "config": "specs/KvCachePool.cfg",
      "producerCmd": "./build/test_and_trace",
      "requiredActions": ["AllocBlock", "MatchPrefixHit", "ReleaseBlock"]
    }
  ]
}
```

`spec_guard.py verify` enforces **triple matching** (`expectedExitCode` +
`expectedStatus` + exact `expectedProperty` name) so a `TypeOK` typo can never
masquerade as a caught domain invariant, and enforces `minDistinctStates` so a
vacuous 0-state `Init` predicate fails immediately.

### Step 3: Bind Real Code via PID-Isolated Trace Conformance (`everystate conform`)

A passing `.tla` proves the *algorithm design*; trace conformance proves the
*real implementation* follows it step-for-step. Read
[references/zero-overhead-trace-emitters.md](references/zero-overhead-trace-emitters.md):

- Drive the real implementation in a deterministic unit test at the same small
  bounds (`capacity = 3`) and write one JSON line per state transition to the
  path in `$SPEC_GUARD_TRACE_PATH` (never hardcode a shared global
  `results/trace.jsonl` that collides under parallel `cargo test` / `pytest -n`
  or multi-worktree runs).
- `spec_guard.py` verifies `status == "conforms"`, **`ignored == 0`** (no
  silently dropped steps), and **100% coverage of `requiredActions`** (preventing
  trivial 1-step traces from passing green).

### Step 4: Use Proven Invariants as Both Hard Brake and Performance Accelerator

- **Hard Brake**: Wire `python3 <skill-dir>/scripts/spec_guard.py verify --repo .`
  into your test gate and `autoresearch.json` `specCmd`. Any shortcut that leaks
  stale keys, evicts pinned items, or deadlocks is rejected in `< 1.5s` before
  benchmarks run.
- **Accelerator**: Once an equivalence invariant is proven and trace-checked
  (e.g., `b \in Range(freeList) <=> refCount[b] = 0`), safely delete redundant
  runtime tracking fields to shrink struct footprints and reduce cross-core
  cache-line traffic.
- **Scale Complement**: Pair small-model checking with a multi-threaded stress
  test (`>= 100k` ops across 4–8 threads) to catch large-scale hazards such as
  hash/shard skew (`balls-into-bins` exhaustion) and raw memory UB.
