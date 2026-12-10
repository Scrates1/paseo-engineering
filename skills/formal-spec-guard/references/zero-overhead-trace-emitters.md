# Zero-Overhead Runtime Trace Emitters (`everystate conform`)

Keep production binaries at `0 ns` overhead by emitting JSONL state snapshots
**only inside unit/conformance test binaries**, writing to the PID-isolated path
supplied in `SPEC_GUARD_TRACE_PATH`.

## JSONL Trace Contract

Line 1 records the initial state (matching `Init`); each subsequent line records
the TLA+ `action` name and post-transition `state` object:

```json
{"state":{"freeList":[1,2,3],"refCount":[0,0,0],"hashIndex":[0,0,0]}}
{"action":"AllocBlock","state":{"freeList":[2,3],"refCount":[1,0,0],"hashIndex":[1,0,0]}}
{"action":"MatchPrefixHit","state":{"freeList":[2,3],"refCount":[2,0,0],"hashIndex":[1,0,0]}}
{"action":"ReleaseBlock","state":{"freeList":[2,3],"refCount":[1,0,0],"hashIndex":[1,0,0]}}
```

## Language Integration Rules

1. **Read `SPEC_GUARD_TRACE_PATH`**:
   - **C++ / Rust / Go / Python / TS**: read `getenv("SPEC_GUARD_TRACE_PATH")` in
     the conformance test; fall back to a PID-suffixed temp file
     (`/tmp/<module>-conform-<pid>.jsonl`) when invoked directly under `cargo test`
     or `ctest -j` so parallel tests never clobber one another.
2. **1-Based TLA+ Sequence Mapping**:
   - TLA+ sequences (`Seq(Blocks)`) and `1..NumBlocks` domains are 1-based; add
     `+ 1` when serializing 0-based array indices from C++/Rust/Go, and map test
     64-bit hashes to small deterministic IDs `1..NumHashes` (`0` = unhashed).
3. **Cover Every Transition Branch**:
   - Exercise cold allocation, `0 -> 1` free-list revival, `1 -> 2` shared hit,
     full-pool pinned rejection, and LRU eviction with old-key cleanup in the
     trace test, and list all action names in `requiredActions` inside
     `specs/spec-guard.json`.
