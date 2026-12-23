# Local Paseo child ledger

## Role selection

1. For a batch of assignments on one host, use Paseo MCP `list_profiles` once. Match the intended responsibilities to unique active profile IDs and notes. Read the effective model, effort, mode and other settings, including host overrides. Do not infer the model family from an ID suffix. A missing or ambiguous entry needs verification before use. Keep user preferences and the required number of independent sessions.
2. Use `list_providers` once, then `list_models` once per relevant enabled, available provider. Independent catalog reads can run together. Check exact model, mode and thinking option IDs. If necessary use `inspect_provider` for features. With CLI only, read `paseo daemon config get daemon.agentProfiles --json`, `paseo provider ls --json` and `paseo provider models <provider> --json`. Display names cannot prove IDs. Never guess a setting or silently raise permissions.
3. Check role fit before comparing quota. Never infer capability from a model name. Match `usageReportIds` to the returned usage by ID, or use one `paseo usage --json` when working through the CLI. Reuse a shared pool across roles. Keep AGY Gemini and third-party pools separate. Pending, missing, stale, failed or conflicting reports give no fallback authority, even if they include previously successful windows. Respect retry and reset times. Do not poll or send inference requests. Availability, supported settings and remaining quota are separate checks.
4. Select a suitable profile for each responsibility. If a default is unavailable, consider another verified, permitted configuration meeting the same requirements. Leave saved profiles intact. Pass resolved settings to creation and follow [registration](#registration). Recheck the live session in the [dispatch policy](../SKILL.md#dispatch-policy). On a changed candidate or retry, discard the previous batch. When fallback is needed, refresh the actual pools and disclose before dispatch. The Gatekeeper verifies independently at each decision.

### When pools differ

Keep evidence for all reported pools without account details. A known exhausted pool always blocks dispatch to that pool. When a whole family is exhausted, use the existing [dispatch policy](../SKILL.md#dispatch-policy). Ordinary cross-family checks need no extra profile read.

For same-family decisions or Worker assignments where another pool masks exhaustion, the gate reads local `daemon.agentProfiles` at most once per command with a two-second timeout. It checks four unique profiles against the catalog, including any configured thinking options.

| Responsibility | Active profile IDs |
| --- | --- |
| Implementation | `paseo_eng_worker_codex`, `paseo_eng_worker_gemini` |
| Review | `paseo_eng_reviewer_codex`, `paseo_eng_reviewer_gemini` |

Resolve each family from the exact provider/model pair. Require both responsibilities in each family. Every pool serving these roles in one family must show verified exhaustion on refresh. The other family needs verified capacity and matching role assignments. A balance or unknown usage outside these roles cannot block that decision. Missing or ambiguous profiles, unsupported settings and unknown usage in a required pool cannot justify it. Record the qualifying roles alongside the raw evidence and disclose before dispatch.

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

Legacy ledgers and standalone runs initialized outside Paseo retain their original workspace cleanup behavior and do no child discovery. A new Coordinator run protects Paseo workspaces even if the first registration failed. With no child registrations, Git-only slices still support offline cleanup and automatic fallback.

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
