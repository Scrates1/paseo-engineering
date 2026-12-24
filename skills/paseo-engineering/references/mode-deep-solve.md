# Gear 2 · Deep Engineering Solve (1 → N: Complex Problems in Existing Systems)

Use for subtle root causes, multi-path architectural trade-offs, cross-module or upstream dependency changes, recurring regressions, or strict performance/precision targets. Apply the active domain lenses.

## Part 1: Discovery, Independent Falsification & Alignment

### Step 1 · Ground the Problem

The Coordinator follows [§3](../SKILL.md) with `--gear 2`. On escalation resume the ledger with `status` from `TRIAGED`. Trace real data flows and state transitions. Identify the violated invariant and pin baselines and denominators.

### Step 2 · Compare Three Designs

The Coordinator compares all three perspectives using verified findings, including any [Explorer] evidence. For authorized work, record the actual design authors with `record-explore --author-models <csv> --author-agent-ids <csv> --summary <text>` (`TRIAGED` → `EXPLORED`).

- **Paradigm A · Incremental / Local**: Smallest blast radius using existing hooks; lowest risk, bounded ceiling.
- **Paradigm B · Structural / Model**: Reshape data structures, indexes, state machines, or abstractions to eliminate an entire failure class.
- **Paradigm C · Boundary-Shift / Elimination**: Step outside the local module—eliminate invalid states or wasted work upstream in producers, internal dependency libraries (decompiling or cloning upstream source as needed), build pipelines, or protocols.

### Step 3 · Independent Red-Team Falsification (Paseo `[Red-Team]` Read-Only Session)

For advice alone, stop with the recommendation. Once the Coordinator has decided and the user has authorized implementation, follow [Registration](child-ledger.md#registration) for the Red-Team. Give an independent read-only Red-Team selected under the [dispatch policy](../SKILL.md#dispatch-policy) the designs and live sources. Record its evidence with `record-redteam --model <provider/model> --agent-id <uuid> --summary <text>` (`EXPLORED` → `FALSIFIED`).

1. **Premise & Duplication Audit**: Do assumed invariants hold in current code? Does `main`/`develop` already implement part of this or conflict with it?
2. **Bypass & Counterexample Hunt**: Search repo-wide for unguarded entry points, lock-order inversions, cache invalidation gaps, exception/degradation swallowing, or missing-dependency (`Phantom` / unresolved symbol) traps.
3. **Value-vs-Complexity Challenge**: Does the true end-to-end gain justify the complexity? Prune both low-ceiling band-aids and over-engineered abstractions.
4. **Implementation probe**. Only within authorized implementation scope, a Worker may test a runtime assumption in a ten-minute disposable worktree (`isolate --kind probe` in `EXPLORED` or `FALSIFIED`). Return refuting evidence to the original Coordinator for re-triage.

### Step 4 · Trade-off Synthesis & Human Alignment (Single Default Stop)

- Prune falsified options (logging one-line rejection reasons) and present a concise table: **Root Location (incl. cross-repo) | Mechanism | Expected Ceiling | Red-Team Verified Risks & Trade-offs**.
- **Pause once for user alignment** (proceed autonomously if pre-authorized, recording `align --auto-authorized`; drop back to Gear 1 via `triage --re-triage` if falsification proves a trivial omission). Record the agreed slices with `align --slices <csv> --summary <card> --verify-cmd '<full suite>' [--verify-entry <path> ...]` (`FALSIFIED` → `ALIGNED`).

---

## Part 2: Isolated Worktree Implementation & Independent Dual-Review Loop

Part 2 is driven by the Gatekeeper (`scripts/flow.py`; see Section 4 of `SKILL.md`). `<skill-dir>` is the installed skill directory; every command below accepts `--task-id <task-id>` (or `--run-dir <dir>`) and rejects out-of-order calls.

### Verification plan

Before implementation and each repair, the coordinator and worker check the original requirements, remaining code capacity, time and review budget, mandatory cases, commands, inputs, dependencies and entry points against the dispatch card. Run the baseline where possible and keep logs. Bind one full command (chain mandatory checks with `&&`) and repeat `--verify-entry` for each critical repository script or manifest. New runs pin the command and SHA-256 of declared files at the initial BASE_SHA. Use `align --verify-cmd '…' [--verify-entry …]` alone after Spike Go or to repair an UNBOUND run in ALIGNED or EXECUTION_READY. This preserves approvals. Integration requires binding. Re-alignment cannot replace the plan.

`verify-integration --cmd '…'` records the actual command and entry hashes. Any command change (including `-k`) or entry drift requires the independent report flags below for the **integration HEAD**, plus `--equivalent '<why all original checks still run>'`. Correct arguments or environment as needed. A reduced suite is diagnostic only. Reviewers must compare the original checklist, scripts and raw logs. Direct script detection is best effort. Declare indirect entries explicitly. The coordinator and reviewers check external tools, environment, undeclared dependencies and actual coverage.

### Stage 1 · Dual-Lens Pre-Review (2 Paseo `[Reviewer]` Read-Only Sessions)

Draft a falsifiable implementation spec (scope, acceptance tests, non-goals, allowed degradation, invariants and counterexamples) and spawn two read-only Paseo pre-review sessions. Register distinct task-level Reviewer sessions after alignment. Apply the dispatch policy to all planned and actual Workers. Disclose any fallback before assigning work and include `--disclosure "<notice>"` at its checkpoint.

- **`[Reviewer-Pre-A]` (Semantics & Invariants)**: Behavioral equivalence, state lifecycle, concurrency safety, exception/degradation conservation, compatibility.
- **`[Reviewer-Pre-B]` (Verifiability & Isolation)**: Counterexample test effectiveness, worktree/package-cache zero-pollution plan, fairness of empirical comparisons.
- **Entry Gate**: Fold all evidence-backed `BLOCKING` items into the revised spec, then record it with `record-prereview --reviewer-a-model <m1> --reviewer-a-agent-id <id1> --reviewer-b-model <m2> --reviewer-b-agent-id <id2> --planned-worker-models <csv> --blockers <n>`. Add `--planned-worker-profile-id ID` if the plan specifies a Worker profile. The Gatekeeper moves `ALIGNED` → `EXECUTION_READY` only when `blockers == 0` and **both** reviewers independently qualify against every planned `[Worker]`.

### Stage 2 · Isolated Worktree Implementation (Paseo `[Worker]` Sessions)

Follow [§4.3 steps 1–3](../SKILL.md#43-the-five-steps) for each aligned production slice. Run at most two concurrent writers by default. Bind each Worker to the managed workspace and checkout. Assignment rechecks both pre-reviewers against the actual Worker.

Include automated counterexamples for every trap from Step 3 and Stage 1 alongside standard regressions.

### Stage 3 · Independent Dual Post-Review, Data Audit & Conflict-Free Serial Integration

- **Mandatory Independent Post-Review (Dual Lens on One Commit)**. Follow [§4.3 step 4](../SKILL.md#43-the-five-steps) with two distinct read-only sessions eligible under the dispatch policy. Bind both to the workspace and checkout. Register each before opening its lens with `enter-review --slice <id> --reviewer-model <provider/model> --reviewer-agent-id <uuid>`. Use `--lens A` and `--lens B` on the same `wt_head_sha`.
  - **`[Reviewer-Post-A]` (`--lens A`)**: Line-by-line diff audit for semantic equivalence, lock ordering, and edge-case degradation;
  - **`[Reviewer-Post-B]` (`--lens B`)**: Audit of counterexample test coverage, archive entry-level purity, and zero main-checkout/cache pollution.
  - Apply Section 4’s grading and evidence rules to both lenses. Open both lenses and collect both reports before recording a rejection. Include all findings and evidence links for A and B in required `--summary`. Mark a confirmed repeat of a prior failure with `--recurrence` and re-diagnose immediately. Record verdicts with `record-review --slice <slice> --verdict PASS|BLOCKING --blockers <n> --lens A|B [--counterexample <text>]`. Both lenses must pass on the same HEAD for `REVIEW_PASSED`. The first recorded rejection closes both lenses and counts once for that HEAD.
  - In `CHANGES_REQUESTED`, repeat Section 4’s repair and review steps for both lenses. Re-triage early on scope growth. A second rejection on the slice, even for a different issue, triggers `ROUND_CAP_REACHED`. Stop and use `resolve-dispute` under [review limits](#review-limits).
- **Controlled Empirical Comparison & Independent Data Audit**: Execute before/after verification per active `lens-*.md`; for benchmarks or large datasets, spawn an independent read-only `[Reviewer-Audit]` to verify raw logs and calculations.
- **Integration and cleanup**. Apply the bound [verification plan](#verification-plan) and [§4.3 step 5](../SKILL.md#43-the-five-steps) for serial integration, conflict recovery, final verification or discard. Observe [release checkpoints](child-ledger.md#release-checkpoints).

### Review limits

New runs freeze a shared budget of four distinct rejected production HEADs per initial Gear 2 production slice, including upgrades. Each open production review reserves one slot until PASS or rejection. Reassignment, discard, rebase, renaming, splitting and re-triage cannot replenish it. Verification failures and inner experiments spend no review slots. Never resubmit a rejected HEAD.

At the second rejection, stop on the clean rejected HEAD. The coordinator may authorize rounds three and four once if an independent eligible reviewer (either original reviewer is eligible) documents successful replay of all historical counterexamples, unchanged scope and acceptance, no major regression, declining residual risk, remaining resources and a specific next fix. Otherwise re-triage or discard. Use the following arguments with `flow.py`:

```sh
resolve-dispute --slice "$id" --action extend --reason "$decision" \
  --head "$sha" --reviewer-model "$model" --reviewer-agent-id "$agent" \
  --report "$file" --acceptance-intact \
  --replay "$results" --no-recurrence --scope-unchanged --no-major-regression \
  --risk-reduced --budget-ok --next-step "$fix"
```

The independent report flags are lines two and three. Supply a readable local report containing the full commit SHA. The ledger records its absolute path and SHA-256. Keep the file outside the worktree. Register a slice Reviewer for extensions and a task Reviewer for command equivalence. The gate checks eligibility against the implementation history, the commit SHA and required fields. Include the disclosure for each fallback. The coordinator verifies identity, report provenance and substantive evidence.

Extension returns to CHANGES_REQUESTED with blockers intact. Commit a fix and obtain both PASS verdicts. A third rejection permits another fix within budget. At four, on recurrence or when exhausted, only re-triage or discard. Exhaustion bars further production review in this run.
