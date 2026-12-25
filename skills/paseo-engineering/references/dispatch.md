# Optional AGY advice and bounded Paseo wait

On Windows the helper looks for `.exe` and `.cmd` launchers in absolute PATH directories.

## One-shot AGY plan

Use `plan` only for a verified Antigravity (AGY) deployment whose `agy usage --json` reports `command.data.groups` with `Gemini Models` and `Claude and GPT models`, each with `weekly` and `5h` buckets. The groups and thresholds below apply only to this adapter. Never infer transport or model family from them.

The plan offers advice for one round of launches and follow-ups. It cannot hold a slot or authorize dispatch. Skip it when using [shared reservations](watchdog.md) to avoid duplicate usage queries. Check role, exact model, effort, workspace and family eligibility first. From the skill root, pass one verified class per candidate in priority order, including repeats.

```sh
python3 -B scripts/dispatch.py plan agy/gemini agy/claude agy/gpt codex
python3 -B scripts/dispatch.py plan agy/3p deepseek claude
```

AGY Gemini uses `gemini`. AGY Claude (`agy/claude`), AGY GPT (`agy/gpt`), and generic `agy/3p` share the `3p` pool. Apply the [dispatch policy](../SKILL.md#dispatch-policy) first. A plan or reservation cannot substitute for verified session independence. Native routes (`claude`, `deepseek`, `gemini`, `codex`, `non-agy`) return `native` even on AGY failure. Skip plan for native-only rounds. Hold unknown routes. Use actual provider/model identities for Gatekeeper commands.

Read `routes` in argument order. One `agy usage --json` call (20 s bound) covers both groups. Each active window shows remaining fraction and UTC reset. Use the smaller active fraction. Explicitly disabled windows contribute nothing. With weekly active, `week_elapsed` measures progress through the seven days ending at reset. If consumption leads this by over 10 percentage points (`ahead`), cap normal and steady at serial.

| Remaining | Route | Coordinator action |
| --- | --- | --- |
| ≥60% | normal | Allow ordinary parallelism within host limits. |
| 30–<60% | steady | Admit planned work, defer optional probes. |
| 15–<30% | serial | Admit only the first candidate if the group is free. |
| 5–<15% | reserve | Only the first essential, blocking task if the group is free. |
| >0–<5% | queue | Defer until reset or use an eligible alternative. |
| 0 | cooldown | Block the entire group through the latest exhausted reset (`until`). |

- For serial and reserve, the helper queues later same-group candidates. The plan sees only its argument list. If group availability is uncertain, queue the group. Only explicitly essential tasks may use the reserve tier.
- Before registration, prefer an eligible equal-strength candidate in a different available pool or a native route. Recheck every session-independence and role constraint. Otherwise queue until completion or reset, or report blocked if no safe route exists. Never substitute under an existing reviewer registration. Resume the recorded reviewer or stop at that checkpoint.
- Missing, stale, ambiguous or invalid data, no active bucket, command failure and timeouts give no admission for affected AGY groups. Treat missing helper output as unknown. Never retry within the group on unknown or exhaustion, including by changing models. On runtime exhaustion stop the group, record available reset evidence and reconcile the original session. Without reliable reset evidence require clarification or corrected usage data.
- Record compact group, route, observation and reset evidence in the current task evidence or next applicable `--summary`. Respect recorded cooldowns across resumes, even after a shorter window recovers. Never poll AGY or reuse an expired snapshot. No private payloads or preference writes.

## Wait on the original agent

The optional `wait` command works independently of AGY and Watchdog. Use it once only if notifications are unavailable. Supply the full original agent ID on the correct server. These examples use a synthetic ID and show alternative durations.

```sh
python3 -B scripts/dispatch.py wait 00000000-0000-4000-8000-000000000001
python3 -B scripts/dispatch.py wait 00000000-0000-4000-8000-000000000001 7200
```

The helper invokes `paseo wait` with `--timeout` and `--json` once (default 3600 seconds, optional integer 1–86400, plus five seconds of subprocess grace). Read the projected status even on exit zero. Paseo can return zero on timeout.

- `permission` requires separate authorization handling for that session. `running` remains pending. `idle` alone proves no outcome. Check the actual result, required tests, worktree and SHA.
- On timeout, heartbeat loss, unknown or error, inspect the original session and worktree directly. No repeated waits or blind redispatch. Before any replacement confirm both session termination and cessation of all writes, account for partial results and check the legal checkpoint. If uncertain, remain blocked.

Both commands emit compact JSON. Exit 2 means invalid arguments. Exit 1 flags an unknown candidate or wait timeout, error or unknown. Exit 0 alone grants neither admission nor success.
