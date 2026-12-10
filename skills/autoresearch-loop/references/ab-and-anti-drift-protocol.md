# Interleaved A/B Verification & Anti-Doc-Drift Rules

## 1. When to Run Interleaved `A1 / B1 / A2 / B2`

Sequential `Baseline -> Candidate` runs on laptops and dense workstations suffer
from turbo-boost decay, thermal throttling, and library autotune jitter (`1.5%–6%`
drift). Whenever a candidate win sits within `2×` of `recommendedNoiseFloorPct`,
compile both baseline (`bin-a`) and candidate (`bin-b`) binaries and run:

```bash
python3 <skill-dir>/scripts/autoresearch_tool.py ab \
  --repo . \
  --cmd-a "./build/bench_baseline" --bin-a ./build/bench_baseline \
  --cmd-b "./build/bench_candidate" --bin-b ./build/bench_candidate \
  --metric c4_ops_per_sec \
  --determinism-key output_sha256 \
  --noise-floor-pct 2.0 \
  --pairs 2
```

Only retain changes whose receipt records `"decision": "LAND"` and
`"determinismMatch": true`.

## 2. Four Anti-Doc-Drift Rules (`docs/knowledge/`)

1. **Every number names the code symbol that produces it**: When documenting
   capacities, thresholds, or shard counts, cite the exact constant/function in
   source. If prose and code disagree, the prose is wrong.
2. **Distinguish measured from derived**: Arithmetic over constants is a budget
   estimate, never a measured benchmark receipt.
3. **Distinguish `probe` from `full`**: Never present a single-layer or mocked
   `probe` speed as end-to-end system throughput.
4. **Unreproducible receipts are not evidence**: Every cited metric in commits or
   summaries must name its `results/cycle-<stamp>.json` file and matching Git
   commit SHA.
