# Small-Model TLA+ Patterns for Sub-Second Verification

Keep state spaces between `500` and `25,000` distinct states so `everystate`
exhausts every thread interleaving in `< 1s`.

## 1. Choosing Finite Bounds

| System Shape | Recommended Small Bounds | Why It Suffices |
| :--- | :--- | :--- |
| Reference-counted cache / block pool | `NumBlocks = 3`, `NumSeqs = 2`, `NumHashes = 3` | Exposes `0 -> 1` revival, `1 -> 2` shared hit, LRU eviction with old-key cleanup, and full-pool rejection |
| Async double-buffer / DMA staging | `NumBanks = 2`, `NumSteps = 3`, `NumWorkers = 2` | Exposes producer overwriting an unconsumed bank (`bankOverwrites`) and wrap-around parity bugs |
| Request scheduler / graceful reload | `MaxInflight = 2`, `NumLanes = 2` | Exposes starvation, head-of-line blocking, and `SIGHUP` drain deadlock |
| Streaming frame / tag parser | `MaxTokens = 4`, alphabet of `{Text, TagOpen, TagClose, Eof}` | Exposes split-tag boundary chunks and premature `EOF` truncation |

## 2. Four Canonical Safety Invariant Archetypes

1. **Conservation**: `Len(freeList) + Cardinality(PinnedBlocks) = NumBlocks` (no leaked or duplicated resources).
2. **Bijection / Inverse Index**: `\A h \in Hashes : hashIndex[h] /= 0 => blockHash[hashIndex[h]] = h` AND `\A b \in Blocks : blockHash[b] /= 0 => hashIndex[blockHash[b]] = b` (catches stale index entries after eviction).
3. **Pin / Lease Protection**: `\A b \in Blocks : refCount[b] > 0 => b \notin Range(freeList)` (active items cannot be recycled).
4. **Explicit Error Collector**: Track a boolean `violationOccurred` or counter `bankOverwrites` for transient races, and assert `~violationOccurred`.

## 3. Temporal Liveness (`LiveSpec`) Pattern

To prove absence of livelock and starvation (e.g., draining always finishes):

```tla
LiveSpec ==
  /\ Init
  /\ [][Next]_vars
  /\ WF_vars(CompleteStep)
  /\ WF_vars(FinishDrain)

DrainAlwaysCompletes == (mode = "Draining") ~> (mode = "Ready")
```

In `FooLiveness.cfg`, specify `SPECIFICATION LiveSpec` and `PROPERTIES DrainAlwaysCompletes`,
and set `"mode": "liveness"` in `specs/spec-guard.json` so `spec_guard.py` runs
`everystate` in single-worker mode.
