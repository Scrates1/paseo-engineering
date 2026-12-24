---
name: paseo-engineering
description: >-
  Read first for fixes, performance, stateful concurrency, architecture, core features and research. Choose by risk before Gear. Implement L1 directly, L2 as verified primary with independent review, and L3 via full isolated Paseo gates. Delegated agents execute only their assigned role.
---

# Paseo Root-Cause Triage & Isolated Engineering Workflow

Always communicate and report in the user's language.

## 1. Scope & Delegated Subagent Guard

If `PASEO_PARENT_AGENT_ID` is set or the prompt assigns a child role in §2, execute only that mandate and its assigned inner skills. Never restart coordination or spawn children.

Answer pure Q&A and status directly without children or worktrees. Keep diagnosis and research read-only.

Prefer injected Paseo MCP tools and consult the `paseo` skill for runtime schemas when available. Fall back to `paseo --help` and `paseo run --help`. Never invent a parent ID or launch a replacement for tracking.

The current primary session leads diagnosis, research and discussion. Preserve its identity and context. Use the ordered coordinator candidates for a new primary session. Respect user choices, report the actual model and explain any limits on switching in place.

The Coordinator may work alone or delegate independent read-only checks to [Explorer] as needed, without separate approval. Examples include checking primary sources or comparing source revisions. Follow §4.4 for local children even on research-only tasks. The primary session verifies and integrates evidence, handles follow-ups and makes the final judgment.

For advice alone, report findings and stop. Begin the implementation workflow only after a concrete decision and implementation authorization. A request to research and then implement covers that later work. Apply the gear's gates in order. Never count self-critique as independent review or skip required `align`. If evidence overturns the decision, halt implementation and reassess in the original primary session.

### Risk before Gear

After authorization check for an existing task first. Resume its gates and history, including legacy runs. Never reset prior rejections, approvals, author history or review limits by changing task IDs, renaming slices or choosing a lighter level. Classify by impact, scope and reversibility. File counts, keywords, silence, elapsed time, quota and urgency cannot lower risk.

For product work specify one user-visible outcome and one negative case before coding. Review those first. Report code, synthetic checks, deployment and actual client acceptance separately. A retrieval hit alone cannot establish receipt or action. Reuse evidence only where project rules allow and commit, inputs, toolchain and environment match. Keep all mandatory checks.

- **L1 routine** requires confirmed low risk, local scope and easy reversal. Include ordinary docs, UI styling, features, small fixes and tests with no sensitive state or important contract change. The primary edits and verifies in the current workspace. No required ledger, dispatch card, isolation, delegation, selector or usage query. Run affected tests, counterexamples and repository checks. Report results and gaps. Stop here.
- **L2 important** covers bounded cross-module logic, core algorithms and business workflows with ordinary risk established. Use §3 Gear 1 with the verified primary as author in an isolated tree and one independent read-only Reviewer.
- **L3 high or unresolved** includes even one-line permission or disclosure changes, migrations, global configuration, destructive operations, major architecture, concurrency, stateful protocols, review or validation controls and multi-cycle optimization. Use Gear 2 production with independent falsification, alignment, dual pre-review, isolated Worker, dual final review, conflict-free serial integration and full revalidation. Explore unproven directions with Gear 3 first. Apply §3 specialist skills.

### Escalation

Before L1 writes capture the real starting HEAD, status including untracked files, staged and unstaged diffs and enough original content to distinguish user edits. Stop before the next write on increased or unclear risk. Keep original evidence and user work intact. L1 and task continuity are session duties without global ledger enforcement.

For example, if the user already edited README.md and an L1 change to app.py uncovers an authorization boundary, preserve the user's README.md and transfer the complete app.py delta including later commits and new files to the L3 Worker in isolation from the original HEAD. Never hide task edits in `--apply-dirty-patch` or use a commit containing them as the review base. Use a separate clean delivery checkout. Check both the submitted diff and delivered result against every task change. If edits overlap inseparably or full review cannot be proved, stop, preserve the scene and explain. Never reset the user's checkout.

From L2 preserve the full diff and records, then use `triage --re-triage --level L3 --gear 2 --risk high --risk-reason <basis>` with the sites. Use unknown for unresolved risk. Rebuild the full change through the L3 Worker and review from the original baseline. The primary may contribute design evidence with the same identity. After any single-reviewed integration, even partial or pending verification, escalation seals the ledger as `DELIVERY_BLOCKED`. Preserve it and all checkouts. Recovery requires a linked L3 reconstruction in a separate clean checkout at `initial_base_sha`, carrying the original scope, authors, rejection history, remaining limits and evidence into both review stages. Reconcile the complete original diff and repeat all tests before delivery. Never count the new ledger as fresh review credit. Stop if continuity cannot be verified. No automatic reset or unblock.

## 2. Six Specialized Roles & Review Eligibility

The Coordinator owns briefs, dispatch, snapshots, ledger, gates, serial integration, verification and reporting. Write implementation code only under §1 L1 or as the bound L2 author in isolation. Stay read-only for L3 implementation. Never resolve merge conflicts by hand as Coordinator.

| Role | Mandate |
| --- | --- |
| `[Triage]` | Coordinator traces causes and verifies the snapshot in §3. |
| `[Explorer]` | Check sources, compare designs or gather external and internal evidence for the Coordinator. |
| `[Red-Team]` | Falsify designs against live source or bytecode for duplication, bypasses and Amdahl limits, or run a pre-mortem. Return counterexamples and pruning decisions. |
| `[Worker]` | Use a strong coding or reasoning model. Test, implement and deliver clean commits and raw logs in one assigned branch, isolated worktree and private cache. |
| `[Reviewer]` | Pre-review designs, grade diffs and audit raw benchmark or PoC data per §4.3. Verify unchanged worktree HEAD afterward. |

Only Workers may write among children. For managed tasks keep artifact-producing builds outside main. Prefer native read-only sandboxes. Otherwise enforce read-only prompts and compare main and target HEADs before and after.

### Dispatch policy

Use [review-policy.json](review-policy.json) beside this skill for quota policy. Manage the six ordered lists in [role-routes.json](role-routes.json) from Fleet’s Roles page. These reference profiles resolved on the target device. Display order is independent. The installer and `scripts/flow.py` share `scripts/review_evidence.py` for validation. Missing, contradictory or unsupported settings, historical ledgers, `--single-family-host` and `--user-override` never authorize same-family dispatch. Never change the policy to approve the current task.

- Only when a child is needed, before dispatching work, [run the installed selector](references/child-ledger.md#role-selection) with `python3 -B scripts/select_roles.py --role <role> --json` from the skill directory. For Reviewer and Red-Team pass the actual implementer (primary for L2) or design author as `--counterpart provider/model`. Choose a viable cross-family pair first, then Worker and Reviewer preference order. Never infer capability from names or spend a balance on a model outside the list.
- On `selected`, automatically use the returned provider, model, thinking option and verified mode for creation. If `modeVerified` is false, verify the requested mode or default by ID via MCP. Never raise permissions or change an existing session’s identity. On `requires_refresh=true`, automatically repeat the identical selector command once with `--refresh` without asking for confirmation. For other `wait` results or failed verification, stop and report the reason. Register and gate every new assignment. Selection alone grants no permission.
- Reuse the CLI batch. Supplement only missing details via MCP `list_profiles`, `list_providers`, `list_models` or `inspect_provider`. Do not repeat completed reads, run inference probes or rewrite profiles. Start a new decision for changes, follow-ups and retries.
- Use only Gemini and Codex/OpenAI for multi-agent work. Exclude Claude/Anthropic everywhere, including native, AGY, forwarded and aliased routes, automatic fallback, follow-ups and retries. Preserve historical name parsing and standalone manual use. Check the actual provider/model via Paseo MCP or `paseo provider ls` and `paseo provider models <provider>` before each turn. A profile name, model string or quota group alone proves nothing.
- Default to cross-family review in either direction. Verify [native session identity](references/child-ledger.md#registration) independently of quota, including Gemini CLI over ACP. Reserve a different family from every design author for Red-Team and from every planned or actual Worker for Reviewers. A missing quota report alone does not prevent a verified cross-family pair. Stop all attempts on known depleted pools, including model switches. When both families are exhausted or no eligible pair can be verified, queue and report.
- Classify risk separately from gear. Apply the same quota rule to ordinary and high-risk tasks, including major architecture, security and concurrency changes. Unknown risk does not qualify. For either justified classification with `quota_fallback` enabled, a fresh verified report exhausting the relevant pools of one family and confirming capacity in the other permits independent sessions of the remaining family. Gemini exhausted allows Codex/Codex. Codex exhausted allows Gemini/Gemini. The exact model may match. Missing providers, one offline route, timeouts, network faults, rate limits, old screenshots, a failed model or unknown usage cannot justify fallback.
- For same-family implementation and review, verify every eligible Worker and Reviewer pool in the opposite family is exhausted. For Red-Team use the configured Red-Team candidates. Require verified capacity on the selected routes and match assignments to the approved profiles. Keep original pool readings and role evidence without account details.
- Require distinct underlying sessions, even across aliases, models, reassignment and slices. Record every actual design author in `record-explore` with aligned model and agent lists. Evidence checks alone confer no authorship. No author may challenge their own design. No implementation participant, including a previous Worker, may review their task. A/B use two independent sessions at each dual review. The same eligible reviewer may revisit their own lens. Keep all role counts, isolation, testing, review limits, approval and integration gates.
- `flow.py` shares the device quota cache with the selector and Fleet. Ordinary checks keep each exhausted window until reset or confirmed recovery. Each fallback decision independently forces new evidence. One command shares its result across both lenses. Cached reports and old approvals cannot authorize fallback. Respect provider backoff and reset times. Never loop on failed or pending reports.
- Before **each** fallback dispatch, including renewals, require fresh `paseo usage --refresh --json` evidence from the selector (use `--refresh` when needed) and disclose to the user the reason, source, pool, observation and reset or expiry, risk, and relevant agent IDs and models. Redact private details. Include the notice in the applicable command with `--disclosure "<notice>"`, retain it in the ledger and repeat the facts in the final report. Apply this to `record-redteam`, `record-prereview`, `assign-worker`, `enter-review`, extension and equivalence reports. Record the exact sessions before sending substantive work. Recheck before every retry, handoff and decision. Resume cross-family pairing on recovery. Stop on changed identity or stale evidence. If risk rises, re-triage, invalidate prior approvals and obtain fresh evidence and disclosure for the new classification. Use `reopen-review --slice <id> --reason <text>` to invalidate stale review approval before fresh review and `triage ... --re-triage` to change risk.
- Read [AGY advice](references/dispatch.md) or [Linux Watchdog](references/watchdog.md) only on explicit opt-in. Only Linux shared mode requires a fresh ticket before registration or dispatch for each AGY turn, including follow-ups. Never bypass a failed reservation. All approvals and family rules still apply.
- Search first and expand as needed. Keep histories and long logs local. Share the card, pinned SHAs, change summary, commands, results and paths to lenses and raw evidence.

## 3. Stage 00 · Mandatory Read-Only Essence Triage & Three-Gear Routing

For complex problems, recurring failures or new directions, first verify the active branch and running version. Revisit research reports, design decisions and failed experiments. Search external primary sources for critical gaps. Challenge the problem framing, distinguish symptoms from causes and compare at least one alternative outside the current approach. Briefly cite decisive evidence and what would refute the choice.

Initialize once under the actual Coordinator for tracked work. **Before creating any local child**, follow [Registration](references/child-ledger.md#registration). Use the installed directory for `<skill-dir>`.

```bash
python3 <skill-dir>/scripts/flow.py --task-id <task-id> init --repo <repo-root>
python3 <skill-dir>/scripts/flow.py --task-id <task-id> triage --symptom <X> --root <Y> --gear <1|2|3> --risk <ordinary|high|unknown> --risk-reason <basis> [--lenses <csv>] [--slices <csv>] [--summary <text>]
```

Register the **Essence Triage & Dispatch Card** before production edits. Trace symptom X to broken invariant Y. Both fields must be nonempty. Equal sites require `--same-site-justified <reason>`. Fix Y without null shortcuts, swallowed errors or symptom patches. Sweep for siblings and split independent causes by gear and dependencies. Attach applicable [bug and precision](references/lens-bug-precision.md), [performance](references/lens-performance.md) and [architecture](references/lens-refactor-arch.md) lenses.

An existing v1 dispatch ledger with verified participants may continue under the installed v2 policy. Recheck live identities and quota, and disclose again before each new fallback. Never edit ledger markers.

Apply §1 first. Pass `--level L3` for protected work. High or unknown risk requires at least Gear 2 for production. Risk defaults to `unknown`. Give a nonempty reason for `ordinary` or `high` on every classification.

- **Gear 1** for L2 requires `--level L2 --gear 1 --risk ordinary --risk-reason <basis> --verify-cmd "<full regression>"` at initial triage. Repeat `--verify-entry <path>` for critical files per the [verification plan](references/mode-deep-solve.md#verification-plan). Triage binds the parentless primary session. Use the same live session through escalation and protected cleanup, even without children. Start only with verified existing write access to an isolated worktree. Without explicit L2, the ordinary Gear 1 compatibility interface still requires a separate Worker. Never convert an in-flight task to L2.
- **Gear 2** handles L3 production and escalated work. Read [Deep Solve](references/mode-deep-solve.md) for three paradigms, falsification, one alignment stop, verification binding, dual pre-review, isolated implementation, dual review and data audit.
- **Gear 3** explores unproven directions. Read [Explore & Spike](references/mode-explore-spike.md) for internal and external evidence, pre-mortem, two human stops (Spike Contract and Go/Pivot/Kill), an isolated PoC and mandatory independent raw data audit. Go requires fresh Gear 2 production slices.

On hidden coupling, refuted causes or expanding scope, run `triage ... --re-triage`. This invalidates discovery, falsification, pre-review and alignment. Non-integrated slices become `SUPERSEDED` and can only be discarded.

### Worker briefs

Evaluate both conditions per slice at triage. Discrete stateless work uses the standard gates.

- For concurrent or stateful protocols attach `formal-spec-guard` with subsecond TLA+ safety/liveness, exact-property broken mutations and PID-isolated `everystate conform` traces.
- For multi-cycle quantitative optimization use two Gear 2 slices. Build and calibrate Probe and Full benchmarks in `harness-bootstrap` and pass independent review under §2. In `core-opt` run `lock-harness --require-full-verify` (add `--require-formal-spec` when both apply) to pin the SHA-256 manifest of `bench/`, `specs/` and `autoresearch.json`.
  - One Worker runs `autoresearch-loop` with `record-cycle` (1..max_cycles) outside outer round counts, without inner reviewers. Use `with-bench-lock -- <cmd>` for host exclusion.
  - Review entry and integration require byte-identical locked paths and a passing clean-HEAD full receipt including formal pass when required. Finish with independent review under §2.

**Release & Showcase Three-Skill Handoff** applies to every `release-engineering` Mode B or C run or rerun, even without a showcase request. Proactively load `oss-showcase` §7 and [Perspective Allocation Across Existing Roles](references/release-handoff.md). Use no new profile, no state-machine changes and zero nested subagent dispatching.

## 4. Gatekeeper State Machine & Five-Step Isolated Worktree Lifecycle

### 4.1 Soft Protocol + Hard Gatekeeper

Use this skill for roles, judgment and lenses. Run every checkpoint through `scripts/flow.py` (Python 3.8+ standard library). From `init` it atomically maintains `$PASEO_HOME/runs/<task-id>/state.json` and renders `status.md` from it (default `~/.paseo/runs/<task-id>/`, files `0600`). Override with `--run-dir <dir>` or `--paseo-home <dir>`. Never edit either file manually.

The ledger tracks the dispatch card, Paseo agent IDs and models, `workspaceId` to worktree mapping, round counters and passed gates. Include evidence paths in `--summary`.

Every checkpoint compares main `HEAD` and `main_diff_hash` (`git status -uall`, `git diff --binary HEAD` and SHA-256 of each untracked file’s bytes and mode). Preserve user edits. Only for compatibility runs with explicit user direction to run directly, use `--user-override "<non-empty reason>"` to skip routing or checkpoint order. All physical gates still apply, including family, approval, clean commits, production-only and conflict-free merging.

### 4.2 Subcommand Map

Consult `status.md` or `flow.py status [--json]` for current states and legal commands. After `init` and `triage`, Gears 2 and 3 run `record-explore` → `record-redteam` → `align`. Gear 2 requires `record-prereview` before production isolation.

### 4.3 The Five Steps

Use all steps for production. Gear 3 uses steps 1–3 and step 4's audit lens for raw data in place of production style review.

1. **Isolate** from the recorded 40-hex `BASE_SHA`, never literal HEAD. Run `isolate --slice <id> --branch <new-branch> [--kind production|spike|probe] [--backend auto|paseo|git] [--apply-dirty-patch]` per write slice.
   - Auto uses `paseo project create` and `paseo workspace create --isolation worktree --mode branch-off --new-branch <branch> --base <BASE_SHA> --no-background` (`--background` on request). It rejects existing branches, verifies branch and HEAD and records `workspaceId`, `cwd` and `slice_base`. Only unavailable CLI or daemon triggers fallback to `git worktree add -b <branch> <dir> <BASE_SHA>`. Explicit backends force the choice.
   - Production requires Gear 1 or aligned Gear 2 execution readiness. Spikes require aligned Gear 3 execution readiness. Authorized implementation probes require Gear 2 `EXPLORED` or `FALSIFIED`.
   - Only for explicit dependencies on dirty main edits use `--apply-dirty-patch`. It pins the patch by SHA-256 in a separate baseline commit and advances `SLICE_BASE`. Deliver only via `integrate --into-worktree <clean-wt>`. Isolate all package writes including upstream builds.
2. **Dispatch**
   - For L2 use the primary's verified provider/model as `--counterpart` for Reviewer selection. Confirm eligibility before writing. Use `assign-worker --slice <id> --model <provider/model> --agent-id <coordinator-uuid>` to record the actual `PrimaryAuthor`. No child Worker, registration for the primary or permission change. Use the recorded checkout for each write and test. Only dispatch the Reviewer. Recheck eligibility on retries. Stop on missing access, unverifiable identity, no pair or a ban on required usage reads. The following Worker creation instructions apply to delegated implementation only.
   - Before work, confirm inputs and test entry points. Give Workers and Reviewers the same card covering role, root cause, anti-band-aid rule, behavior, files, code size limit, original mandatory tests, commands, inputs, dependencies, non-goals and allowed degradation. Bind the [Gear 2 verification plan](references/mode-deep-solve.md#verification-plan) at alignment.
   - Bind each slice role to both workspace and directory via Paseo MCP or a label-capable CLI (`--workspace <workspaceId> --cwd <abs-worktree-path>`). On Windows run `Set-Location -LiteralPath '<worktree>'` per shell call. Across hosts verify reachable workspaces and models and track `{serverId, agentId, workspaceId, cwd}`.
   - With `paseo run`, use a readiness-only prompt for a new session and repeat `--label <key=value>` for every applicable [creation label](references/child-ledger.md#registration).
   - Register first, then run `assign-worker --slice <id> --model <provider/model> --agent-id <id>` to bind `worker_family` and enter `IMPLEMENTING`. Send the implementation brief only after assignment.
3. **Test the hypothesis and commit**
   - The implementer first verifies the causal chain with a minimal test or probe. If evidence refutes it or changing `Y` breaks caller contracts, stop immediately and return evidence for re-triage.
   - Commit the root fix, in-scope sibling fixes and automated counterexample/regression tests locally on the slice branch. Leave no untracked build residue. Log failed build/test rounds with `record-verify-fail --slice <id> --summary <text>` (Gear 1 escalates after two).
4. **Independent review under §2**
   - After registration and before requesting review, run `enter-review --slice <id> --reviewer-model <provider/model> --reviewer-agent-id <id> [--lens default|A|B|audit]`. Require empty `git -C <wt> status --porcelain`, `git -C <wt> rev-list --count <SLICE_BASE>..HEAD > 0` and a fresh HEAD. Never resubmit rejected production HEADs. Pin `wt_head_sha` across all lenses.
   - Ask neutral questions. Reuse the original session per slice and lens for re-review. Check prior blockers and the delta first. Always inspect original files, the full `git diff <SLICE_BASE>...HEAD` and raw test logs directly.
   - Each `BLOCKING` requires a constructible counterexample, the contract breach, introduced regression or mandatory safety/correctness violation, and impact regardless of rarity. Record unrelated work as `OUT_OF_SCOPE` and discretionary improvements as `OPTIONAL`.
   - The Coordinator adjudicates against raw evidence. Only for a technical blocker dispute consult one independent third reviewer once on that question. Document refutations in `--summary` or a run artifact. Never force a pass or merge unresolved blockers.
   - `record-review --slice <id> --verdict PASS|BLOCKING --blockers <n> [--lens ...] [--counterexample <text>] [--summary <evidence>]` rechecks main, cleanliness and pinned HEAD. Record rejections promptly with evidence and ≥1 blocker. Gear 2 production requires both reports and `--summary` before rejection. In `CHANGES_REQUESTED` batch confirmed counterexamples for one repair, fresh commit and renewed review on all lenses.
   - Count verification failures separately from rejected reviews. Stop at two of either. Gear 1 escalates to Gear 2 `TRIAGED` (`MUST_ESCALATE_GEAR2`).
   - At `ROUND_CAP_REACHED` follow [Gear 2 review limits](references/mode-deep-solve.md#review-limits) for new production slices. Count each rejected HEAD once. Allow only one evidence-backed extension at rejection two. At four, recurrence or exhausted budget re-triage or discard. Never evade limits with new tasks or slices.
   - For verification failures, spike/probe caps and legacy ledgers without `review_policy` use `resolve-dispute --slice <id> --action re-triage|discard|user-escalate --reason <text>`. Only a real user ruling in `AWAITING_USER_RULING` permits `reset-rounds --slice <id> --reason <text>`. On new Gear 2 production slices this grants only another verification attempt.
5. **Integrate or discard**
   - Serialize `integrate --slice <id> [--into-worktree <clean-wt>]` for production only. Require passing tests and lenses, `REVIEW_PASSED`, zero blockers and both worktree and branch at `approved_head_sha`. For dirty main use a clean delivery worktree or consult the user.
   - Prefer `--ff-only`, otherwise dry-run `merge --no-commit --no-ff`. Abort conflicts to `NEEDS_REBASE`. The original implementer rebases onto the new target tip and retests. If manual resolution is needed in L2, stop and escalate to an isolated L3 Worker. Run `mark-rebased --slice <id> --new-slice-base <sha>` to clear approval, return to `IMPLEMENTING` and repeat full independent review under §2.
   - Integration refreshes the main snapshot. Once all aligned slices are `INTEGRATED` (`MERGED_PENDING_VERIFY`), run `verify-integration --cmd "<full command>"` on the merged tree. Only exit 0 and integrity checks permit child reconciliation, `paseo workspace archive <workspaceId>` or `git worktree remove`, directory absence checks, temporary branch deletion and `COMPLETED`.
   - For missed targets, abandonment or spike closure save evidence and reviews first. Use `discard-slice --slice <id> --reason <text>` or `decide-spike` to retire the workspace and branch.

### 4.4 Local Paseo child ledger

Read [Registration](references/child-ledger.md#registration) before creation. Label every direct local child and immediately `register-agent` with full UUID, server, role and applicable slice, even on failed dispatch. Stop and investigate failed registration.

Follow [release checkpoints](references/child-ledger.md#release-checkpoints) before retiring agents or closing slices. Use `finish-agent` only for Explorers and Red-Team with recorded results or failures and no further use. Keep Workers and Reviewers through final verification or explicit termination. Pause dispatch and writers during cleanup. Preserve and report holds. For failed cleanup read [Recovery](references/child-ledger.md#recovery) before `retry-cleanup` on the same ledger. Never force archive or bypass holds.

## 5. Resilience, Load Mutual Exclusion & Safety Boundaries

- **Heavy-Load Mutual Exclusion**: After dispatch, static reviews and isolated worktree coding may run in parallel. **Full test suites, heavy builds, and benchmarks must check host load and run serially or core-pinned**.
- **Resume and wait.** Read `flow.py status` and original evidence first. Never redispatch pending or finished work. Set `notifyOnFinish: true` on MCP `create_agent` and `send_agent_prompt` for completion, error and permission notifications. Never wake a model by schedule, heartbeat or status polling. If notifications are unavailable, use one bounded wait (e.g. `paseo wait`) on the original agent and server. Verify raw results.
- After two rounds without new evidence, inspect the original task, session, tools and worktree before deciding. Review and verification limits still apply. Reminders permit only read-only investigation. Silence, timeout, lost heartbeat or unknown status never justify stopping active tools or replacing a session. Confirm termination and cessation of writes before replacement.
- **Gatekeeper Is Authoritative**. For infrastructure errors, fix the cause and retry the same checkpoint on the same run. Both `init` and `isolate` require `git worktree list --porcelain -z`. Upgrade Git or switch `PATH` if unsupported. Missing Paseo permits `--backend git`. Infrastructure failures never authorize replacing a started Gatekeeper run with a manual ledger. If Python is unavailable from the outset, track the same checkpoints, separate review and verification limits and escalation paths manually and disclose the lack of machine enforcement.
- **External Side-Effect Gate & Pitfall Distillation**: Subagents must never run `git push`, create/edit PRs/MRs/issues, delete external branches, deploy, or message externally (reserved for the Coordinator under explicit current-session authorization). Suggest a one-line `AGENTS.md` pitfall entry only when a counterintuitive repo-wide trap was uncovered, and report root cause, branches/worktrees, participating Paseo role agents/models, executed tests, and unexecuted checks honestly.
