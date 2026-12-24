# Paseo Engineering

<div align="center">
  <p><strong>Root-cause triage, isolated worktrees and independent review for Paseo, Antigravity, Codex and `.agents`.</strong></p>
  <p>
    <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
  </p>
  <p>
    <img src="https://img.shields.io/badge/architecture-Soft%20Skill%20%2B%20Hard%20Gatekeeper-2563EB?style=flat-square" alt="Soft Skill + Hard Gatekeeper">
    <img src="https://img.shields.io/badge/isolation-Paseo%20Managed%20Worktree%20%2B%20Cross--Model-7C3AED?style=flat-square" alt="Paseo Managed Worktree + Cross-Model">
    <img src="https://img.shields.io/badge/runtimes-Paseo%20%7C%20Antigravity%20%7C%20Codex-0F766E?style=flat-square" alt="Supported Runtimes">
    <img src="https://img.shields.io/badge/license-MIT-16A34A?style=flat-square" alt="MIT License">
  </p>
</div>

---

## Why This Exists

Single-agent coding workflows—and naive homogeneous multi-agent swarms—fail on real engineering problems for three structural reasons:

1. **Judge-and-Writer Conflict ("Small Task" Band-Aids)**: When a write-capable agent decides for itself whether a bug is "small," it has a built-in incentive to slap `if (x == null) return;` onto the crash site instead of tracing where the invariant actually broke upstream.
2. **Same-Model Blind Spots & Self-Review**: When the same model proposes, implements, and reviews its own code, confirmation bias rationalizes away hidden invalidation paths, lock-order inversions, and low Amdahl ceilings.
3. **Mismatched scope**. Routine fixes need a short feedback cycle. Unproven designs benefit from a disposable experiment before production work.

A fourth failure follows: **rules written only in prompts get skipped under pressure**—a worker "reviews" itself, appends a commit after approval, or merges with a blocker still open.

The **Coordinator** keeps research and discussion in the current primary session. It can work alone or delegate independent read-only checks to [Explorer] as needed, without separate approval. The primary session verifies and combines the evidence, answers follow-ups and makes the final judgment. Reuse findings and avoid unnecessary switches. Respect model preferences, preserve context and identify the actual model and explain any limits on switching in place.

For advice alone, report the recommendation and stop. Follow the implementation gates only after a decision and authorization. If new evidence overturns the decision, the primary session reassesses it.

## Choose risk before Gear

Answer questions directly and keep research read-only. Once authorized, resume any existing gates, authors and rejection history. Classify by impact and reversibility. Even a one-line permission change requires L3. For product work choose a user-visible outcome and a negative case first. Report code, synthetic checks, deployment and actual client acceptance separately.

| Level | Scope | Implementation and verification |
| --- | --- | --- |
| L1 routine | Local, reversible low-risk code, docs, UI or tests | The primary captures starting HEAD and user edits, edits in place and runs required checks. No mandatory ledger, dispatch, isolation, selector or usage read |
| L2 important | Bounded cross-module logic, core algorithms or business flows with established ordinary risk | Lock regression with `triage --level L2 --gear 1 --risk ordinary --risk-reason <basis> --verify-cmd "<full suite>"`. The primary implements in isolation. One independent Reviewer checks each revision. Repeat full checks after integration |
| L3 high or unresolved | Migration, access, disclosure across boundaries, global configuration, concurrency, stateful protocols, destructive changes, major architecture or changes to validation controls | Use `--level L3` and Gear 2 for independent falsification, alignment, dual pre-review, isolated Worker, dual post-review, serial conflict-free integration and acceptance. Use Gear 3 first for exploration |

On escalation stop writing and [preserve user edits and the full diff](skills/paseo-engineering/SKILL.md#escalation) from the true start. `DELIVERY_BLOCKED` stops delivery after single-review integration. Preserve evidence and stop if separation or full re-review is infeasible. L1 and cross-ledger continuity rely on session discipline without global enforcement.


## Six Specialized Agent Roles & Authority Boundaries

Register local Explorers and record their findings or failures before cleanup, even for research alone. Count only actual design authors in `record-explore`. Checking sources alone does not confer authorship. Reserve the other family for Red-Team by default. Apply the [dispatch policy](skills/paseo-engineering/SKILL.md#dispatch-policy) to every role. Among children only Workers write production code.

| Role | Core Function (What It Does) | Workspace & Write Boundary | Input → Deliverable | Model-Family Pairing Rule |
| :--- | :--- | :--- | :--- | :--- |
| **`Coordinator`**<br>*(Primary Session)* | Grounds user intent, snapshots main checkout (`MAIN_DIFF_HASH`), drives the Gatekeeper (`scripts/flow.py`) and its on-disk `state.json` + `status.md` ledger, cuts Paseo-managed isolated worktrees, dispatches Paseo child sessions, performs **conflict-free** serial merges, and runs final integration checks. | Edit in place at L1, in isolation at L2 and coordinate implementation at L3. Never hand-edit merge conflicts. | User request → Dispatch briefs, merged code & final verification report | Primary session model |
| **`[Triage]`**<br>*Essence Diagnostician* | Traces the causal chain backward from **symptom site `X`** to **first broken invariant `Y`**, sweeps the repo for sibling defects, slices compound tasks, and picks the execution gear + domain lenses. | **Read-only bound** (prompt + `MAIN_DIFF_HASH` verified; no file edits or artifact-emitting builds in main checkout). | Raw symptom / stack / logs → *Essence Triage & Dispatch Card* | Primary session |
| **`[Explorer]`**<br>*Orthogonal Explorer* | Check references or compare source revisions. Compare incremental, structural and boundary changes in Gear 2 or external approaches and real samples in Gear 3. | **Read-only bound** | Research question → Evidence or candidate designs | Primary session or delegated Explorer |
| **`[Red-Team]`**<br>*Adversarial Skeptic* | Attempts to **falsify** the proposed direction against live source/bytecode (duplication check, unguarded bypass entry points, true end-to-end ceiling) or runs a **Pre-Mortem** on real hard samples. | **Read-only bound**. | Candidate designs + raw repo paths → Constructible counterexamples & pruning list | **Independent from all design authors** |
| **`[Worker]`**<br>*Isolated Implementer* | `1 Worker = 1 Branch = 1 Isolated Worktree`. Dynamically verifies the root-cause hypothesis first (**right to challenge & re-triage** if refuted), then writes root fixes + counterexample tests (or throwaway PoC spikes) and commits cleanly on the branch. | **Read/write strictly inside its managed worktree (`--workspace <id> --cwd <wt>`) & isolated local package cache**; never touches main checkout, global caches, or `git push`. | Dispatch card + isolated worktree → Clean branch commits, counterexample tests & raw logs | Strong coding / reasoning model matched to domain |
| **`[Reviewer]`**<br>*Independent Auditor* | Runs single review at L2. At L3 runs Dual-Lens Pre-Review (design contract), Dual-Lens Post-Review on committed `git diff <SLICE_BASE>...HEAD` (*Lens A: semantics/concurrency* · *Lens B: counterexamples/artifact purity*), and mandatory raw PoC/benchmark data audits. | **Read-only bound** (prompt + main/worktree snapshot verified; audits raw worktree files, diffs & logs directly—never summaries). | Committed worktree diff + raw test/benchmark logs → `PASS` or evidence-backed `BLOCKING` | **Independent from all implementation participants** |

### Role Participation Across the Three Gears

| Gear | Problem Essence | Active Roles & Paseo Topology | Human Stops |
| :--- | :--- | :--- | :---: |
| **Gear 1** | L2 or ordinary compatibility entry | Isolated primary author (separate Worker on compatibility entry) → one independent Reviewer → conflict-free merge | 0, escalate after two unresolved rounds |
| **Gear 2 · Deep Solve (`1 → N`)** | Subtle bottlenecks, systemic bugs/FN/FP, high-risk cross-module or upstream changes | Coordinator compares three designs → `Independent [Red-Team]` → **[Stop]** → `2 Pre-[Reviewer]s` → `1–2 Isolated [Worker]s` → `2 Independent Post-[Reviewer]s` (+ Data Audit) → Conflict-free serial merge | **`1`** *(at surviving trade-off table)* |
| **Gear 3 · Explore & Spike (`0 → 1`)** | Uncharted capability or unproven R&D direction | Coordinator weighs external and internal evidence → `Independent [Red-Team]` → **[Stop 1]** → `Isolated [Worker-Spike]` + `Independent [Reviewer-Audit]` → **[Stop 2: Go / Pivot / Kill]** *(Go discards draft spike & enters Gear 2 Part 2)* | **`2`** *(Spike Contract & Go/Kill)* |

---

## Soft Protocol + Hard Gatekeeper

Prompts alone cannot stop a tired agent from skipping a gate. Paseo Engineering therefore pairs two layers:

| Layer | Component | Responsibility |
| :--- | :--- | :--- |
| **Soft protocol** | The Skill (`SKILL.md` + `references/`) | Role boundaries, essence triage, gear routing, domain lenses, and *judgment* (which root is real, which counterexample is valid). |
| **Hard gatekeeper** | `scripts/flow.py` — a stdlib-only (Python 3.8+) state machine | Atomically maintains `$PASEO_HOME/runs/<task-id>/state.json` + `status.md` and **rejects illegal transitions with deterministic code**. |
| **Native isolation** | Paseo managed worktree (`paseo workspace create --isolation worktree --mode branch-off --no-background`) | Every write slice gets its own `workspaceId` **and** physical directory; roles launch with `paseo run --workspace <workspaceId> --cwd <wt>`, so metadata and filesystem are both isolated (passing only `--cwd` can leave a session attached to the parent's workspace). `--backend auto` falls back to native `git worktree add` when the Paseo CLI/daemon is unavailable (or use `--backend git` explicitly). |

### Six Deterministic Code Gates

| # | Violation Hard-Blocked | Enforcement |
| :--- | :--- | :--- |
| 1 | **Self-review or unauthorized family pairing** | The gate checks registered runtime identities, author history, independent lenses and eligibility. `--single-family-host` cannot authorize review. |
| 2 | **Uncommitted work, or unreviewed commits added after review** | Requires a clean worktree with commits beyond `SLICE_BASE`; `record-review` / `integrate` re-check `HEAD == wt_head_sha / approved_head_sha`; zero-fix resubmission of a rejected `HEAD` is refused. |
| 3 | **Main-checkout tampering** (including byte edits to untracked files) | Every checkpoint compares `HEAD` and `main_diff_hash` (status + binary diff + SHA-256 of each untracked file) with the snapshot. |
| 4 | **Bypassing the 2-round cap** | Round counters live in `state.json`: Gear 1 auto-escalates to Gear 2; Gear 2/3 land in `ROUND_CAP_REACHED`, leaving only `resolve-dispute` (re-triage / discard / user-escalate). |
| 5 | **Merging a sick or conflicting slice, or a `spike` / `probe` branch** | `integrate` demands `kind == production`, `REVIEW_PASSED`, `0` open blockers and a pinned `approved_head_sha`, dry-runs the merge, and aborts to `NEEDS_REBASE` on conflict. |
| 6 | **Tampering with a frozen benchmark/spec harness, or submitting dirty/stale receipts** | `lock-harness` pins the SHA-256 manifest of `bench/`, `specs/`, and `autoresearch.json` inside the worktree while decoupling inner `record-cycle` trials from the 2-round cap; `enter-review` and `integrate` reject any byte change to locked paths and demand a clean-tree (`git_dirty == false`) passing receipt bound to `HEAD`. |

L2 and L3 prohibit `--user-override`. Only compatibility runs can skip routing order with authorization. All identity, review, test and integration gates still apply.

---

## Gatekeeper-Driven Lifecycle & Native Worktree Isolation

Managed work uses these five steps through `scripts/flow.py`. At L2 skip child Worker creation and registration. Pass the primary’s real UUID and model to `assign-worker` and write only in isolation with existing access.

1. **Snapshot & Isolate**: `init` → `triage` → (Gear 2: `record-explore` → `record-redteam` → `align` → `record-prereview`; Gear 3: `record-explore` → `record-redteam` → `align --spike-hypothesis ... --spike-samples ... --go-criteria ...`, going straight to `EXECUTION_READY` with **no** `record-prereview`) → `isolate` cuts a Paseo-native managed worktree pinned to the explicit `BASE_SHA` (Gear 3 uses `isolate --kind spike`).
2. **Child Worker dispatch**: `paseo run --workspace <workspaceId> --cwd <wt> ...` with creation labels → `register-agent` → `assign-worker --slice <id> --model <provider/model> --agent-id <uuid>` → implementation brief.
3. **Implement & Commit**: verify the root hypothesis → fix at root `Y` → counterexample tests → clean commits (`record-verify-fail` logs failed rounds).
4. **Independent review** via `register-agent` → `enter-review --slice <id> --reviewer-model <provider/model> --reviewer-agent-id <uuid>` (eligibility and clean commit) → `record-review` (Gear 2: lenses `A` and `B` on the same `wt_head_sha`), capped at 2 rounds.
5. **Integrate or Discard**: `integrate` / `mark-rebased` → `verify-integration` (archives workspaces, deletes temp branches) · `decide-spike` · `discard-slice`.

```mermaid
sequenceDiagram
    actor User
    participant Coord as Coordinator (Main Checkout)
    participant Gate as Gatekeeper (scripts/flow.py)
    participant Explorer as [Explorer]
    participant Red as [Red-Team]
    participant Worker as [Worker] (Implementation session<br/>Managed Worktree)
    participant Rev as [Reviewer] (Independent session<br/>Read-only)

    User->>Coord: Describe bug / bottleneck / feature / R&D goal
    opt Independent checks by Explorer
        Coord->>Gate: init if needed
        Coord->>Explorer: Request read-only evidence
        Coord->>Gate: register-agent
        Explorer-->>Coord: Findings or failure
        Coord->>Gate: finish-agent with evidence when done
    end
    Coord->>Coord: Verify evidence and decide
    break Advice only
        Coord-->>User: Recommendation
    end
    Note over Coord: Proceed only with implementation authorization
    break L1 routine
        Coord->>Coord: Check baseline, edit and verify in place
    end
    Coord->>Gate: init if needed + triage (symptom X, root Y, gear, risk and reason)
    opt Gear 2 or Gear 3
        Coord->>Gate: record-explore (actual design authors)
        Coord->>Gate: Register and verify independent Red-Team
        Coord->>Red: Challenge decision
        Red-->>Coord: Evidence
        Coord->>Gate: record-redteam
        Coord->>User: Present surviving options / Spike Contract
        User->>Coord: Approve target slice(s)
        Coord->>Gate: align (+ record-prereview in Gear 2)
    end
    Coord->>Gate: isolate --slice --branch (paseo workspace create, branch-off BASE_SHA)
    Gate-->>Coord: workspaceId + managed worktree cwd
    alt L2
        Coord->>Gate: assign-worker binds primary author
        Coord->>Coord: Implement, test and commit in isolation
    else Delegated Worker
        Coord->>Worker: Labeled session in workspace and worktree, readiness only
        Coord->>Gate: register-agent + assign-worker (verify session and eligibility)
        Coord->>Worker: Dispatch Card + Lens
        Worker->>Worker: 1. Verify root hypothesis (re-triage if refuted)<br/>2. Fix at root Y + counterexample tests + clean git commit
        Worker-->>Coord: Committed slice branch + raw test logs
    end
    Coord->>Gate: Register independent reviewer and enter-review (eligible, clean commit, main snapshot intact)
    Gate-->>Coord: OK, wt_head_sha recorded
    Coord->>Rev: Review raw git diff SLICE_BASE...HEAD + neutral questions
    loop Until 0 BLOCKING (max 2 rounds; Gear 1 auto-escalates to Gear 2)
        Rev-->>Coord: BLOCKING + constructible counterexample
        Coord->>Gate: record-review BLOCKING (round counter++)
        alt L2
            Coord->>Coord: Revise, commit and retest in isolation
        else Delegated Worker
            Coord->>Worker: Commit fix in managed worktree & re-run tests
            Worker-->>Coord: Updated branch commits & raw logs
        end
        Coord->>Gate: enter-review (new HEAD required)
    end
    Rev-->>Coord: PASS (Gear 2: lens A and B on same wt_head_sha)
    Coord->>Gate: record-review PASS (HEAD == wt_head_sha) -> REVIEW_PASSED
    Coord->>Gate: integrate (clean + approved_head_sha, conflict-free or NEEDS_REBASE)
    Coord->>Gate: verify-integration --cmd (archive workspaces, delete temp branches)
    Coord->>User: Report root cause, verification evidence & Paseo session IDs
```

---

## Progressive-Disclosure Skill Modules & Domain Lenses

Only the compact router in `SKILL.md` loads initially; detailed mode runbooks and domain constraint cards load on demand:

| Layer | File | Core Rules Enforced |
| :--- | :--- | :--- |
| **Core Router & Lifecycle** | [`SKILL.md`](skills/paseo-engineering/SKILL.md) | Six-role boundaries, dispatch policy, Stage 00 Essence Triage, Gear 1 loop, Gatekeeper subcommand map, and 5-step managed-worktree lifecycle. |
| **Gatekeeper State Machine** | `scripts/flow.py` *(inside the installed skill directory)* | Atomic `state.json` + `status.md` ledger, 6 deterministic code gates, Paseo-native `isolate` with `git worktree` fallback, bounded `--re-triage` / `--user-override`. |
| [Local child ledger](skills/paseo-engineering/SKILL.md#44-local-paseo-child-ledger) | `register-agent` · `finish-agent` · `retry-cleanup` | Register direct local Paseo children. Git isolation alone cannot establish session identity. Release Workers and Reviewers after final verification or explicit termination. Inspect holds with `status --json`. |
| **Gear 2 Mode (`1 → N`)** | [`mode-deep-solve.md`](skills/paseo-engineering/references/mode-deep-solve.md) | Comparison of three designs, `[Red-Team]` code falsification, dual-lens pre/post reviews, and clean withdrawal on missed gates. |
| **Gear 3 Mode (`0 → 1`)** | [`mode-explore-spike.md`](skills/paseo-engineering/references/mode-explore-spike.md) | Comparison of external and internal evidence, pre-mortem, Spike Contract, mandatory independent PoC data audit, and Go → Gear 2 handoff. |
| **Performance Lens** | [`lens-performance.md`](skills/paseo-engineering/references/lens-performance.md) | True end-to-end denominator & Amdahl `<5%` cutoff, cache invalidation proofs, archive entry-level SHA diff, lock/CPU-isolated timing, zero output/diagnostic multiset drift. |
| **Bug & Precision Lens** | [`lens-bug-precision.md`](skills/paseo-engineering/references/lens-bug-precision.md) | Red-Green deterministic reproduction first, upstream invariant fixes (no symptom short-circuits), sibling sweep, bidirectional FN × FP regression guards. |
| **Refactor & Arch Lens** | [`lens-refactor-arch.md`](skills/paseo-engineering/references/lens-refactor-arch.md) | Reflection/SPI/external contract inventory, single-track convergence (delete obsolete tracks), observable snapshot equivalence. |

### Companion Optimization, Verification, Repository & Release Skills

`install.py` also installs five standalone, stack-adaptive companion skills (maintained in a single canonical English track—models automatically respond in the user's language) covering quantitative inner-loop optimization, sub-second TLA+ formal verification, repository governance, flagship OSS documentation/websites, and supply-chain releases:

| Skill | Entrypoint & Helper Script | What It Automates |
| :--- | :--- | :--- |
| **`autoresearch-loop`** | [`skills/autoresearch-loop/SKILL.md`](skills/autoresearch-loop/SKILL.md) + `scripts/autoresearch_tool.py` | Runs bounded single-hypothesis inner optimization loops (`Mock` / `Probe` / `Full` tier isolation, host benchmark mutex `~/.paseo/locks/heavy-bench.lock`, single monotonic wall-clock deadline with process-tree orphan cleanup, atomic fallback receipts on crash/timeout, `calibrate` noise-floor & thermal-drift detection, safe `editablePaths` rollbacks with archived `.patch` + `Negatives` history, and interleaved `A1/B1/A2/B2` drift-proof A/B verification). |
| **`formal-spec-guard`** | [`skills/formal-spec-guard/SKILL.md`](skills/formal-spec-guard/SKILL.md) + `scripts/spec_guard.py` | Enforces `< 1s` TLA+ model checking via `everystate` (multi-core safety + single-worker temporal liveness `~>`), exact-property triple-matched broken-mutation guards (`exit code + status + violated property name`), minimum distinct-state floors, and PID-isolated runtime JSONL trace conformance (`ignored == 0` + 100% required-action coverage). |
| **`repo-hardening`** | [`skills/repo-hardening/SKILL.md`](skills/repo-hardening/SKILL.md) + `scripts/{check_privacy,check_code_health,sync_branch_rules}.py` | Detects project stacks & Git hosts, sets up `AGENTS.md` / `CONTRIBUTING.md` / `SECURITY.md` / `CODEOWNERS` / Dependabot / `.gitattributes` `export-ignore` / `code-health.json`, enforces unidirectional architectural layer boundaries, file/function complexity & size ratchets, anti-bypass disable locks, and remediation-injecting errors alongside millisecond native linters (`tsc --noEmit`, Biome/`oxlint`, Ruff, Clippy, `golangci-lint`) and privacy/secret scans, pins GitHub Actions to live 40-char Commit SHAs with `persist-credentials: false`, verifies live cloud check-runs, and idempotently applies anti-deadlock two-layer branch protection rulesets (`solo` or `team`). |
| **`oss-showcase`** | [`skills/oss-showcase/SKILL.md`](skills/oss-showcase/SKILL.md) + `scripts/verify_showcase.py` | Extracts a zero-hallucination code/UI fact inventory, enforces the 3-second plain-language test across bilingual `README` files, owns the mandatory Release Page & Release Notes acceptance gate (`verify_showcase.py --release-notes <file>`, rejecting mixed-language shells, broken relative links, and asymmetric bilingual partitions before publish and on live post-publish read-back), and (for flagship repos) builds a 1:1 interactive `docs/index.html` playground (sandbox-safe `localStorage`, `IBM Plex Sans SC` CJK optical typography) + 1080p launch video pipeline verified by headless browser & newcomer Red-Team audits. |
| **`release-engineering`** | [`skills/release-engineering/SKILL.md`](skills/release-engineering/SKILL.md) + `scripts/release_tool.py` | Auto-discovers project stacks, roles & 6 distribution shapes (`inspect`), atomically stages multi-format version files & lockfiles (`raw`/`json`/`toml`/`yaml`/`xml`/`properties`/`regex`/`glob`, Flutter `+build`, `Cargo.lock`/`uv.lock`/`package-lock.json`, Go `/v2+` checks, `tag-only` or SemVer/PEP 440 `manifest` `-alpha.N`/`-beta.N`/`-rc.N` pre-releases, monorepo `tagPrefix`), generates locale-clean English, pure-Chinese, or partitioned bilingual (`### 中文` / `### English`) release notes, hands off Mode B/C releases to `oss-showcase` release-page acceptance (vendoring both standalone scripts in Mode A and gating CI strictly before any publish write with post-publish `body` read-back), and enforces OIDC Trusted Publishing, multi-channel pre-release isolation, SLSA provenance, safe rollback/yank/hotfix SOPs, and optional zero-rate-limit runtime update notifications (`git ls-remote` or static `version.json`, auto-blocked on libraries & MCP/LSP stdio servers). |

> Deep-dive case study (zh-CN): See [Dissecting Shopify CEO's Open-Source Engine: Governing Continuous AI Code Changes Under a 72% Failure Rate](https://scrates1.github.io/ai/01-autoresearch-tla-formal-verification.html) for how `autoresearch-loop` and `formal-spec-guard` were distilled and validated with an 8-round, 408× concurrent C++17 KV-pool speedup on a 4-core laptop.

---

## Quick Start (Two Ways to Adopt)

### Option A (Recommended · Multi-Device Sync + Inherit & Customize): via [Paseo Fleet](https://github.com/Scrates1/paseo-fleet)

Best if you use 2+ machines (Linux / Windows / macOS / intranet hosts) or want a native Paseo UI to add your own private roles/skills alongside upstream updates ([Interactive Studio](https://scrates1.github.io/paseo-fleet/)):

1. **Install once on 1 Hub host** (zero plugins, zero Git, and zero SSH keys needed on other machines):
   ```bash
   paseo plugin install git:https://github.com/Scrates1/paseo-fleet.git:plugin
   ```
2. **1-Click Empty Repo Inherit (or Zero-Repo Read-Only Trial)**: Open **Shared Config** in Paseo's bottom-left sidebar, paste any **empty private Git repo** URL, and click **Initialize Repository** — it automatically inherits [`profiles.json`](profiles.json) (EN) or [`profiles.zh-CN.json`](profiles.zh-CN.json) (ZH-CN) out of the box (or click **Try Paseo Engineering (Read-Only)** first with zero Git setup).
3. **Upstream updates & your custom items coexist cleanly**:
   - **Use as-is (`Inherited`)**: Untouched roles and skills stay zero-copy and auto-upgrade whenever this repo updates;
   - **Add your own (`Private`)**: Click **`+ Add Role`** / **`+ Add Skill`** anytime — saved in your private Git repo and never overwritten by upstream;
   - **Tweak an inherited item (`Private Override`)**: Edit and save any upstream role or skill — only that 1 item is saved to your repo via Copy-on-Write (click **Reset to Upstream** anytime), while everything else keeps auto-updating;
   - **Sync everywhere**: Pair your other machines via `paseo pair --relay` for automatic E2EE sync.

Use `paseo_eng_redteam_codex` and `paseo_eng_worker_gemini` for the Red-Team and Gemini Worker. Migrate private overrides from the retired `*_claude` IDs before syncing. Check the effective provider/model after overrides and on retries, follow-ups or fallback. Only Gemini and Codex/OpenAI may participate. Claude/Anthropic is excluded for multi-agent dispatch across native, AGY and forwarded routes. Manual standalone use is unaffected.

---

### Option B (Single Machine · Standalone Local Installer)

If you only use a single machine and don't need multi-device sync, run the built-in non-destructive installer directly (Python 3.8+, zero external dependencies; Linux / macOS / Windows):

```bash
git clone https://github.com/Scrates1/paseo-engineering.git
cd paseo-engineering

# Install globally with English Paseo prompt & profiles (Paseo + Antigravity + Codex + ~/.agents)
python3 scripts/install.py --lang en

# Or install globally with Simplified Chinese Paseo prompt & profiles (all skills share the single canonical track)
python3 scripts/install.py --lang zh-CN
```

What `install.py` configures safely (non-destructively):
- Installs canonical skill files (including executable helper scripts `scripts/flow.py`, `scripts/agent_archive.py`, `scripts/autoresearch_tool.py`, `scripts/spec_guard.py`, `scripts/check_privacy.py`, `scripts/check_code_health.py`, `scripts/sync_branch_rules.py`, `scripts/verify_showcase.py`, and `scripts/release_tool.py` on POSIX) to `~/.paseo/skills/{paseo-engineering,autoresearch-loop,formal-spec-guard,repo-hardening,oss-showcase,release-engineering}/` (use `--skills` to install a subset);
- Links (or copies with `--copy` / on Windows) each selected skill into `~/.gemini/config/skills/`, `~/.codex/skills/`, and `~/.agents/skills/`;
- Atomically backs up `~/.paseo/config.json` (preserving `0600` permissions), **non-destructively upserts** the `<!-- paseo-engineering:start/end -->` prompt block and `paseo_eng_*` role profiles while keeping any existing shared blocks or custom profiles intact, and runs `paseo reload` live. *(Check `paseo provider models <provider>` to adjust default model IDs in `profiles/` if your host exposes different model tiers.)*

Preview planned actions without writing files (or install a subset of skills):

```bash
python3 scripts/install.py --dry-run
python3 scripts/install.py --lang en --skills repo-hardening,oss-showcase,release-engineering --no-paseo-config
```

---

## Configure independent review

Set the quota policy in [`skills/paseo-engineering/review-policy.json`](skills/paseo-engineering/review-policy.json). The installer, role templates and Gatekeeper refer to this file. The v2 setting `quota_fallback` governs both ordinary and high-risk tasks and `max_age_seconds` limits quota evidence age. Use [the registration instructions](skills/paseo-engineering/references/child-ledger.md#registration) to bind real sessions.

### Choose candidates by duty

On Fleet’s Roles page, add or duplicate a profile for a new model, add it to the relevant duty, set its priority, publish and sync. The six duties share the eight existing profiles. Each list in [role-routes.json](skills/paseo-engineering/role-routes.json) references profile IDs in priority order. Display order is independent. Each device resolves the effective provider/model, mode and reasoning effort using its local overrides. Standalone users can edit the source lists before installation. Both `--check` and `--prompt-only` validate all four entries and preserve Fleet’s installed candidate order.

Only before child dispatch, run the [selector](skills/paseo-engineering/references/child-ledger.md#role-selection) from the installed skill directory. For L2 select the reviewer directly with the actual primary author route. For delegated implementation start with `python3 -B scripts/select_roles.py --role worker --json`. For `reviewer` and `redteam` add `--counterpart provider/model` using the actual Worker or design author. The selector tries viable cross-family pairs first, then Worker priority and Reviewer priority. If the first Worker has no cross-family Reviewer but a second Worker does, it chooses the second Worker.

Use `selected` automatically for the next session. Verify any unresolved mode via MCP before creation, never increase access and register the session before work. On `requires_refresh=true`, automatically repeat the same command once with `--refresh` without asking for confirmation. On other `wait` results, check `reason` and `skipped`. Reuse the CLI batch and use `list_profiles` or other MCP tools only for missing details. Never run inference probes. A selection cannot authorize dispatch or change an existing session’s identity.

Check all eligible pools for the duties involved. For example, if every configured Gemini pool is exhausted and Codex has capacity for both roles, separate Codex sessions can proceed even if a Gemini CLI model outside these roles has credit. The rule works in reverse. Unknown usage in a required pool cannot justify fallback. [Gemini CLI registration](skills/paseo-engineering/references/child-ledger.md#registration) checks the native session independently of its ACP transport.

### Verify each assignment

Either Gemini or Codex/OpenAI can implement. The other family reviews by default. An unavailable quota report alone does not block verified cross-family work. Classify risk separately from gear with `triage --risk ordinary --risk-reason "<evidence>"` or `--risk high`. Major architecture, security and concurrency changes use the same quota rule. When enabled, verified exhaustion of all applicable Gemini pools and available Codex capacity permit independent Codex sessions, and the reverse permits independent Gemini sessions. Identical models are allowed in separate sessions. A/B remain distinct. Neither design authors nor previous implementers may check their own work. Unknown risk, unverified identity, missing data, one offline provider or timeouts never enable fallback. Wait when both families are exhausted or no eligible pair exists.

Before every fallback, disclose the reason, risk, pool, source, observation time, expiry or reset, and session/model assignments. Pass the notice as `--disclosure "<notice>"` at the applicable [checkpoint](skills/paseo-engineering/SKILL.md#dispatch-policy) and include it in the ledger and final report. Recheck on retries or changes. Return to cross-family review on recovery.

For standalone installations preview with `python3 -B scripts/install.py --lang en --dry-run`, apply without `--dry-run`, then run `python3 -B scripts/install.py --lang en --check`. Use your actual language and home flags throughout. For Fleet, preview and apply the reviewed bundle through the Hub first. The installer preserves Fleet-managed skills and profiles. On hosts also using the engineering block, run `python3 -B scripts/install.py --lang en --prompt-only` and then `--check`. Verify the shared block and private overrides separately in Fleet. Keep both sources at compatible revisions. Run `paseo reload` if deferred. Verify a new session. For a resumable Codex thread, wait until it is idle and run `paseo agent reload <id>` to refresh its instructions. Verify the next turn uses the new policy. A v1 dispatch ledger can continue after fresh checks. Unmarked ledgers do not gain fallback access. For rollback, apply the saved previous revision through the same channels, restore only unchanged affected settings from backup, reload and recheck. Never edit a versioned release directory. Installation and self-check reject malformed, overlapping or stale shared instructions. Repair the managed source and preserve user content.

---

## Day-to-Day Steering Shortcuts

New Paseo sessions route tasks automatically—you can also steer explicitly in plain language:

| Goal | Phrase to append |
| :--- | :--- |
| Research only | *"Compare alternatives and tell me what would disprove your recommendation. Stop there."* |
| Unattended overnight run | *"Pick the strongest root-cause option that survives Red-Team falsification and run end-to-end."* |
| Force full Gear 2 rigor on a deceptive bug | *"Use Gear 2 to trace the root cause and obtain independent review."* |
| Resume after daemon restart or quota failover | *"Run `flow.py status` / read the run ledger (`status.md`) and continue the current task."* |
| Quantitative performance loop under frozen harness | *"Freeze a Probe/Full benchmark harness with `lock-harness` and run 15 cycles of `autoresearch-loop`."* |
| Sub-second TLA+ formal concurrency guard | *"Use `formal-spec-guard` to verify safety/liveness specs, broken mutations, and runtime trace conformance."* |
| Bootstrap or harden a repository's architecture, CI & governance | *"Use `repo-hardening` to standardize governance files, architectural & complexity ratchets, privacy checks, and SHA-pinned CI."* |
| Craft plain-language bilingual READMEs, interactive `docs/index.html` & demo film | *"Use `oss-showcase` to build bilingual READMEs, a 1:1 interactive website, and a 1080p launch video."* |
| Set up release automation or cut an RC / stable release | *"Use `release-engineering` to prepare `release/vX.Y.Z`, verify `CHANGELOG.md`, and set up SLSA releases."* |
| Standalone CLI (`agy` / `codex`) outside Paseo UI | Mention `paseo-engineering`, `repo-hardening`, `oss-showcase`, or `release-engineering` (or `$<skill>` in Codex). |

---

## Validation

```bash
python3 -B -m unittest discover -s tests -p "test_*.py" -v
```

---

## License

Released under the [MIT License](LICENSE).
