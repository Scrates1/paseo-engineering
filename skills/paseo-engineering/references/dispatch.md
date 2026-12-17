# Dispatch and wait

## Admit a round before registration

A round is one Coordinator decision covering all ready launches and follow-ups, including repairs and re-reviews. Order candidates by task priority. Check provider, exact model, reasoning effort, role, workspace and family eligibility first. Keep user preferences unchanged. Use [watchdog.py reserve](watchdog.md) for actual local AGY admission across projects, one ticket per candidate turn, including follow-ups. Keep native turns outside AGY. Use the following optional one-shot plan only for advice. It reads its own snapshot and cannot hold a slot. Skip it on the ordinary reserve path. From the skill root, pass one class per candidate in order, including repeats.

```sh
python3 -B scripts/dispatch.py plan agy/gemini agy/claude agy/gpt claude codex non-agy
python3 -B scripts/dispatch.py plan agy/claude agy/claude
```

These are alternative examples. AGY (Antigravity) Gemini uses `gemini`. AGY Claude and GPT share `3p`. Native Claude and Codex bypass both pools. Use `non-agy` for any other verified non-AGY provider in a mixed round. All three return `native` even on AGY failure. Skip plan entirely in non-AGY rounds. Native monitoring is optional. Hold only candidates with uncertain transport or unmapped AGY models for clarification. Use actual provider/model identities for Gatekeeper commands.

Read `routes` in argument order. One `agy usage --json` call (20 s bound) covers both groups. Each active window shows remaining fraction and UTC reset. Use the smaller active fraction. Explicitly disabled windows contribute nothing. With weekly active, `week_elapsed` measures progress through the seven days ending at reset. If consumption leads this by over 10 percentage points (`ahead`), cap normal and steady at serial.

| Remaining | Route | Coordinator action |
| --- | --- | --- |
| ≥60% | normal | Allow ordinary parallelism within host limits. |
| 30–<60% | steady | Admit planned work, defer optional probes. |
| 15–<30% | serial | Admit only the first candidate if the group is free. |
| 5–<15% | reserve | Only the first essential, blocking task if the group is free. |
| >0–<5% | queue | Defer until reset or use an eligible alternative. |
| 0 | cooldown | Block the entire group through the latest exhausted reset (`until`). |

- For serial and reserve, the helper queues later same-group candidates. The plan sees only its argument list. A successful reserve takes the shared user lock and records a durable slot. Admit at most one per limited group across projects. If busy, remote or uncertain, queue the group. Only explicitly essential tasks may use the reserve tier.
- Before registration, prefer an eligible equal-strength candidate in a different available pool or a native route. Recheck every family and role constraint. Otherwise queue until completion or reset, or report blocked if no safe route exists. Never substitute under an existing reviewer registration. Resume the recorded reviewer or stop at that checkpoint.
- Missing, stale, ambiguous or invalid data, no active bucket, command failure and timeouts give no admission for affected AGY groups. Treat missing helper output as unknown. Never retry within the group on unknown or exhaustion, including by changing models. On runtime exhaustion stop the group, record available reset evidence and reconcile the original session. Without reliable reset evidence require clarification or corrected usage data.
- Record compact group, route, observation and reset evidence in the current task evidence or next applicable `--summary`. Respect recorded cooldowns across resumes, even after a shorter window recovers. Call reserve for each new turn. It shares both groups for at most 60 seconds, expires at the earliest active reset and retains each exhausted deadline independently. Never poll AGY or reuse an expired snapshot. No private payloads or preference writes.

## Wait on the original agent

Use Paseo completion, error and permission notifications by default. For monitored tasks, register the new subscription promptly, acknowledge consumed final notifications and follow the [recovery instructions](watchdog.md). Only if unavailable, make one bounded fallback call for the outstanding turn. Supply the full original agent ID on the correct server. These examples use a synthetic ID and show alternative durations.

```sh
python3 -B scripts/dispatch.py wait 00000000-0000-4000-8000-000000000001
python3 -B scripts/dispatch.py wait 00000000-0000-4000-8000-000000000001 7200
```

The helper invokes `paseo wait` with `--timeout` and `--json` once (default 3600 seconds, optional integer 1–86400, plus five seconds of subprocess grace). Read the projected status even on exit zero. Paseo can return zero on timeout.

- `permission` requires separate authorization handling for that session. `running` remains pending. `idle` alone proves no outcome. Check the actual result, required tests, worktree and SHA.
- On timeout, heartbeat loss, unknown or error, inspect the original session and worktree directly. No repeated waits or blind redispatch. Before any replacement confirm both session termination and cessation of all writes, account for partial results and check the legal checkpoint. If uncertain, remain blocked.

Both commands emit compact JSON. Exit 2 means invalid arguments. Exit 1 flags an unknown candidate or wait timeout, error or unknown. Exit 0 alone grants neither admission nor success.
