# Local Paseo child ledger

## Role selection

Manage six duty lists on Fleet’s Roles page. Add or duplicate a profile to configure another model. Add the profile to a duty, reorder the candidates, publish and sync. The order in `role-routes.json` controls selection independently of the display order. Each list holds 1–50 unique profile IDs. The same profile may serve different duties in separate sessions. Keep the eight existing profiles and resolve their effective settings on each device, including local overrides. Never infer family or ability from a profile name, suffix or model tier.

| Duty | CLI role | Default candidates in order |
| --- | --- | --- |
| Coordinator | `coordinator` | `paseo_eng_coordinator`, `paseo_eng_reviewer_codex` |
| Triage | `triage` | `paseo_eng_triage`, `paseo_eng_reviewer_codex` |
| Explorer | `explorer` | `paseo_eng_explorer`, `paseo_eng_reviewer_codex` |
| Red-Team | `redteam` | `paseo_eng_redteam_codex`, `paseo_eng_reviewer_gemini` |
| Worker | `worker` | `paseo_eng_worker_codex`, `paseo_eng_worker_gemini` |
| Reviewer | `reviewer` | `paseo_eng_reviewer_gemini`, `paseo_eng_reviewer_codex` |

L1 skips selection and usage reads. For L2 skip Worker creation and registration. Use the verified primary author as the Reviewer counterpart and record the primary through [assignment](../SKILL.md#43-the-five-steps). For child roles run the selector on the target host before assigning substantive work. The commands below are relative to the installed skill directory. Substitute the exact verified provider/model of the counterpart. For an existing primary session, preserve its identity. Do not create a replacement to change its model.

```sh
python3 -B scripts/select_roles.py --role worker --json
python3 -B scripts/select_roles.py --role reviewer --counterpart "$WORKER_ROUTE" --json
python3 -B scripts/select_roles.py --role redteam --counterpart "$AUTHOR_ROUTE" --json
```

1. For a new Worker, read `selected` and the proposed `reviewer` together. The selector first looks for a viable cross-family pair, then follows Worker order and Reviewer order. If a Reviewer is already fixed, pass that Reviewer’s route with `--counterpart` to the Worker command. For an actual Reviewer or Red-Team assignment always supply the counterpart. Check against **all** authors and roles in the ledger, even if the selector checked one.
2. Exit 0 with `status=selected` means use the returned candidate automatically, subject to the [dispatch policy](../SKILL.md#dispatch-policy). On exit 2 with `requires_refresh=true`, automatically repeat the same command once with `--refresh` without asking for confirmation. Otherwise `status=wait` means stop. Inspect `reason` and `skipped`. Never improvise a substitute after any error. Retry only with a new decision. A role-only result without a peer does not establish an eligible review pair.
3. The CLI reads live profiles and catalogs and shares device quota observations across candidates. Ordinary checks reuse valid observations and refresh due reports by ID. Depletion alone never requests a refresh. Reuse the completed reads. Only supplement missing data via MCP `list_profiles`, `list_providers`, `list_models` or `inspect_provider` as needed. When looking up MCP usage, match `usageReportIds` to reports by ID. Do not poll, launch probes or rewrite profiles.
4. Use the selected `id` for the profile, `provider`, `model` and `thinkingOptionId` for creation and the full `route` for the ledger. Apply `modeId` only if verified. If `modeVerified` is false, verify `requestedModeId` or the provider default against exact MCP mode IDs first. Respect task permissions, never elevate access and wait on uncertainty. Preserve the duty’s instructions even when using a profile named for another duty. Create readiness-only sessions, then [register](#registration) them and verify actual identities before sending work.

### Quota and independence

Run `python3 -I -B scripts/quota_status.py --json` for an anonymous, offline view of this device’s private `PASEO_HOME/quota-v1` cache. Add `--refresh` for a manual refresh. Only hashed account and login metadata and normalized pool observations are retained. Login file changes invalidate reusable observations. The cache retains unexpired zero windows separately for each account, source and pool. Returning accounts must recheck every outstanding limit. Even a provisional observation can exclude an exhausted window. A disabled or elapsed sibling pool cannot block a valid pool. A partial recovery cannot authorize fallback. A changed account needs a second fresh observation before it can authorize fallback. Use manual refresh for login changes outside the monitored credential files. Zero windows bind until their latest reset or confirmed recovery. Other windows expire at the earlier of their reset and the policy age limit. Failed ordinary checks back off for 30 seconds. Never use the device view as authorization.

On POSIX devices, an optional owner-only, single-link regular file `~/.config/deepseek/api-key` with mode `0600` enables a separate DeepSeek balance row. Symlinks are rejected throughout the path. Only a manual `quota_status.py --json --refresh` reads that file and sends a direct HTTPS GET to `https://api.deepseek.com/user/balance`. Only the boolean `is_available` determines the state. The view expires at the policy age limit. Exhaustion continues to block automatic retries until manual recovery or credential replacement. Failures show unknown and back off for 30 seconds.

The internal `worker_assessment.assess_workers` reports planning prerequisites in Worker order and always returns unauthorized results. It checks the exact `deepseek/deepseek-flash` route with high reasoning, fresh capacity and two independent registered Reviewers from OpenAI and Google. DeepSeek remains outside selection, dispatch, review and fallback evidence. A future policy would also have to bind and recheck the actual Worker session in flow.

A verified cross-family pair can proceed with missing usage. Never dispatch to a known depleted pool. Models sharing a pool share its state. AGY Gemini and third-party pools are separate. When `fallback` or `requires_disclosure` is true, check `refreshed` and `quota` and use `--refresh` if a fresh decision is needed. Only verified exhaustion across the other family’s eligible pools and verified capacity in the remaining family can qualify. For implementation and review check both duties. For Red-Team check the challenge candidates. A missing role, an offline provider, unknown usage or a failed refresh cannot prove exhaustion.

Disclose each fallback before dispatch. Keep the original usage evidence and role matches without account details. The selector never creates a session or approves a dispatch. `flow.py` independently rechecks eligibility, risk and session separation at each gate. Recovery restores cross-family preference on subsequent assignments. Never switch identities in a running session.

## Registration

Gemini CLI can persist `metadata.provider` as `acp`. This identifies the transport only. Require `gemini` on the agent, runtime and persistence records, matching explicit models in the configuration, runtime and metadata, and a single valid UUID shared by both `sessionId` fields and `nativeHandle`. Reject conflicts. Never dispatch to `acp` or count the same native session twice. Identity and quota are separate checks.

The Coordinator records each direct **local** child immediately after creation, including failed dispatches, same-workspace scouts and reviewers working outside the slice. Use the original `PASEO_AGENT_ID`, task directory and local Paseo home throughout. Run `init` inside that Coordinator. A new run gets a random task token. Each isolation gets a new dispatch ID even when the slice name is reused.

1. Read `flow.py ... status --json` before dispatch. Set these string labels at creation (MCP `create_agent.labels`). For CLI creation repeat `--label <key=value>` per row. Use the exact case shown. Leave the Paseo parent labels to the daemon.

   | Label | Value |
   | --- | --- |
   | `flow-task` | `task_token` |
   | `flow-epoch` | current `alignment_epoch` as decimal text |
   | `flow-role` | `Triage`, `Explorer`, `Red-Team`, `Worker` or `Reviewer` |
   | `flow-slice` | `slices[<id>].dispatch_id` for slice assignments. Omit for task-level roles. |

2. Immediately run `register-agent` for each child. Use the full UUID and server ID from the creation receipt. For every slice assignment, including external slice reviewers, pass the **slice key** as `--slice <id>`. Only the `flow-slice` label takes the dispatch UUID from `slices[<id>].dispatch_id`. For task-level roles omit both `--slice` and `flow-slice`.

   Workers require a slice and its exact checkout and workspace. Keep task-level reviewers outside disposable workspaces. Never infer ownership from titles, project membership, directories or old assignment IDs. Never relabel a reused session. Use a fresh child across tasks or dispatch generations. A failed registration needs investigation before continuing. Preserve and report unverifiable, remote or unsupported sessions.

   ```bash
   python3 <skill-dir>/scripts/flow.py --task-id <task> register-agent --role Red-Team --agent-id <uuid> --server-id <local-server>
   python3 <skill-dir>/scripts/flow.py --task-id <task> register-agent --role Worker --slice <id> --agent-id <uuid> --server-id <local-server>
   python3 <skill-dir>/scripts/flow.py --task-id <task> register-agent --role Reviewer --slice <id> --agent-id <uuid> --server-id <local-server>
   ```

Create a new session with a readiness-only prompt. Register immediately, even if the provider has not attached its native session yet. Wait for verifiable metadata before assigning work. The daemon ID must agree with the service, task, epoch, role, slice, workspace, checkout, provider/model and underlying runtime session. Never substitute a manually supplied ID, a label change or the same session behind another model. Keep private provider records local.

Pass the actual design author IDs in model order to `record-explore --author-agent-ids` (the default single author is the Coordinator). Supply the registered Red-Team ID to `record-redteam --agent-id`. After alignment register two different task Reviewers for `record-prereview --reviewer-a-agent-id <a> --reviewer-b-agent-id <b>`. Register Workers and post-reviewers against each slice and pass the IDs to `assign-worker --agent-id` and `enter-review --reviewer-agent-id`. Follow the [dispatch policy](../SKILL.md#dispatch-policy) before every substantive turn, including retries and the notice before any quota fallback. Never disclose account identifiers, credentials or raw reports.

## Release checkpoints

1. Only after an Explorer or Red-Team result or failure is recorded and no follow-up is needed, run `finish-agent --agent-id <uuid> --evidence "<artifact path or brief finding>" --no-reuse`. Keep message bodies out of evidence. This never satisfies a review or discovery gate.

   Every release requires both evidence and no-reuse confirmation for all affected Explorers and Red-Team agents. Slice termination checks its dispatch. Final verification and spike kill check the entire task. If evidence is missing, complete `finish-agent` for each reported ID and repeat the rejected command.

2. Keep Workers and Reviewers through rework, re-review, waiting, rebase and integration. Passing `verify-integration` automatically reconciles all registrations. Explicit `discard-slice`, dispute discard and closing a spike release the terminated slice dispatch. Spike kill terminates the task. Re-triage, review caps and failed verification confer no release. Never send new work after release.

## Archive safeguards

Legacy ledgers and standalone runs initialized outside Paseo retain their original workspace cleanup behavior and do no child discovery. A new Coordinator run protects Paseo workspaces even if the first registration failed. Git-only slices with no child registrations retain offline cleanup outside the primary-author route. L2 pins the live primary session at triage and verifies it on every state change, including after escalation and on cleanup retries. The listing, inspection and persisted identity must agree on a parentless session. Keep the primary outside disposable workspaces. Guarded checkout and bystander checks apply even before the first Reviewer registers.

The adapter checks the live service, metadata fields, receipts and queue schema. Before each child archive, the Gatekeeper verifies the local daemon and service (`server-id` and `status --json`), direct parent, dispatch labels, workspace, stable `updatedAt`, inactive status, background count, pending permissions and a read-only SQLite recipient count. Only when both CLI and daemon report 0.20.2 may a `closed` session omit the entire `backgroundWork` key, with both inspections confirming `closed`. Explicit null or malformed summaries always block release.

Both global listings must exclude unarchived descendants because Paseo 0.20.2 can cascade to other workspaces. The only child operation is `paseo --home <home> archive <full-uuid> --json` without force, followed by an identity and `archivedAt` readback. Workspace archival can terminate members too. Live bystanders or unresolved members block cleanup, including rollback. **These checks are not atomic.** New work or descendants arriving between the last observation and server execution can still be interrupted. Keep dispatch paused during cleanup.

## Recovery

**Resume on the same ledger.** Read `status --json` for `agents`, per-ID `hold` and `pending_cleanup`. Status only reads the ledger. Resolve the cause, wait for work to drain and run `retry-cleanup`. If the initial evidence checkpoint could not establish identity, repeat `finish-agent` instead.

A changed timestamp requires checking the exact child again for reuse and recording any later outcome before `retry-cleanup --confirm-update <uuid> <exact-current-updatedAt>`. This confirms one revision only. All identity, activity and lifecycle gates still apply.

After a crash, confirmed archives are skipped and an interrupted archive is checked against the daemon before any retry. Pending terminal cleanup blocks new workflow transitions. For an older pending request missing scout confirmation, `finish-agent` only records the missing evidence and confirmation. Then run `retry-cleanup`. Report remaining IDs and reasons. Never force archive, clear a queue, remove a retained worktree manually or bypass a hold via workspace archival.

### Checkout drift

For protected cleanup, the ledger pins the integrated slice's `approved_head_sha` or the current branch tip at explicit termination **before waiting for children**. The checkout must still be on that branch and commit with no staged, unstaged or untracked changes. Git removal runs without force. Inspect `git ls-files -v` if the index check fails. Only ordinary cached entries (`H`) qualify. Preserve any hidden edits and resolve `assume-unchanged` or `skip-worktree` flags before retrying. The gate never clears these flags. Failed workspace creation authorizes no ignored output for rollback. Both Git and Paseo retain the checkout if ignored entries appear.

For each ignored entry reported by Git, the ledger stores a digest of its path and `lstat` metadata (device, inode, mode, size, modification and change times). It stores no cleartext ignored paths and reads no ignored file contents. Unchanged existing build outputs remain disposable. A same-path change with identical observable metadata can escape detection, as can writes after the last check. Keep writers paused.

If drift blocks cleanup, preserve new commits on a separate branch, move new or changed files outside the checkout and restore the authorized branch and commit (`slices[<id>].cleanup_head` in `status --json`) with a clean index and worktree. Removed ignored entries need no replacement. Run `retry-cleanup` for a pending request, or repeat the original command if it was rejected before authorization. Never replace the pinned commit or ignored-entry digests during recovery.

### Pre-upgrade recovery

Original upstream ledgers have no `pending_cleanup` and keep their usual behavior. For a pending request from the earlier unpublished child-ledger implementation, first complete any missing scout confirmation. With no ignored-entry baseline, move **all** ignored entries outside the checkout. A pending integration can recover its missing pin only from the recorded `approved_head_sha`. Preserve later work separately and restore the approved checkout before retrying.

An older verified Paseo integration may have saved its original pin and lost the workspace archive receipt. When the checkout is gone, `retry-cleanup` can record that receipt without sending another archive request. The original pin must match the approved commit. The original service must confirm all child archives, including a child bound to this dispatch, workspace ID and checkout path. Neither the workspace ID nor any workspace at that path may remain. Branch and worktree checks still apply. If the original checkout remains after a failed archive, normal cleanup checks apply. If identity, approval or absence cannot be established, preserve the ledger and any remaining refs or work, report the hold and investigate the original service before retrying. Never edit a pin or remove a replacement workspace.

For an explicitly terminated slice missing its pin, preserve uncommitted work separately and create an independent local branch at the commit you intend to retain, e.g. `git -C <checkout> branch <backup-branch> HEAD`. Run `retry-cleanup --legacy-backup <slice> <backup-branch>`. The backup must point at the exact checkout commit and remain outside managed slices. The recovery option cannot override an existing pin. Once pinned, keep the backup unchanged and use plain `retry-cleanup` for further attempts.

## Ledger verification

From the upstream repository root with Python 3.8+ and `everystate` on PATH, run `python3 -B -m unittest discover -s tests -v` and `python3 -B skills/formal-spec-guard/scripts/spec_guard.py verify --repo . --manifest tests/specs/spec-guard.json`. The model and manifest live under `tests/specs/`. The bounded model checks evidence before early and terminal release, quiescence, cascade and workspace guards, a checkout change and recovery, and eventual cleanup under fair retries once interference ends. The trace uses real checkpoints and a disposable fake daemon.
