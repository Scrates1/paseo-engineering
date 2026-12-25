# Optional Linux Watchdog

Opt in only on Linux with Python 3.8+, one trusted Unix user, a local filesystem and the default local Paseo home. All projects use the same HOME, server, CLI and AGY account. Run from the skill root. No daemon installation is required for admission. No monitoring or model wakeups start automatically.

Use shared reservations only for the [supported AGY schema and routes](dispatch.md). Skip the standalone plan. Each reservation checks the shared ledger under a user lock. Both groups share one snapshot for up to 60 seconds or the earliest active reset. Exhausted deadlines persist independently. Admit at most one turn per limited group across participating projects. Missing or uncertain evidence blocks that group. Never fall back silently to unreserved dispatch.

## Coordinator protocol

1. In shared mode, reserve **one fresh ticket** per local AGY turn in priority order before Gatekeeper registration (including `enter-review`), launch or follow-up. For a native turn reserve only when monitoring it. From the original top-level Coordinator with real Paseo agent and workspace environment, run one of these examples.

   ```sh
   python3 -B scripts/watchdog.py reserve agy/gemini --essential
   python3 -B scripts/watchdog.py reserve agy/claude --essential
   python3 -B scripts/watchdog.py reserve codex --notify
   ```

   Use the same transport classes as plan (`agy/gemini`, `agy/claude`, `agy/gpt`, `agy/3p`, `claude`, `deepseek`, `gemini`, `codex`, `non-agy`). Use `--essential` only for blocking work. Require exit zero and a fresh `round` UUID. Keep it in the task ledger with the intended child and route. A denial, unreadable response or unknown outcome blocks launch. Inspect `status` before doing anything else. A lost reply may already own a slot. Never switch accounts or bypass a hold. Quota tiers share one on-demand snapshot, never read by the background service. Native reserve never invokes AGY. Cached data can lag external consumption. Stop the group on observed runtime exhaustion, retain the hold and reconcile reset evidence before continuing.
2. Dispatch exactly the authorized turn via the existing Paseo workflow with `notifyOnFinish: true`. Supply the ticket to the child for progress reporting. For new local children, follow the [child ledger](../SKILL.md#44-local-paseo-child-ledger) labeling and immediate registration rules. Watchdog registration is separate and never replaces Gatekeeper registration or archival. Bind the actual full child UUID promptly for each turn, including follow-ups. Set `ROUND` and `CHILD` from the successful operations.

   ```sh
   python3 -B scripts/watchdog.py register "$ROUND" "$CHILD"
   python3 -B scripts/watchdog.py status
   ```

   Registration enables reconciliation for that ticket. It requires the real local parent and server labels, a matching provider/model class and exactly one new local finish subscription for this pair. Reserve takes a sequence boundary for existing children. The parent workspace identifies the project scope. The child workspace is pinned separately. A subscription that predates reserve or was already used is refused. A very short turn may finish before binding. In that case rely on the original notification or bounded wait, inspect the outcome and retain the reservation until confirmed stop. Never resend to obtain a subscription. Plain CLI launches without subscription evidence cannot be monitored.
3. For meaningful milestones only, the bound child may report an increasing integer. Mark a verified long operation with `--long` and clear it at the next milestone without that flag. No progress text, command line or tool output is accepted.

   ```sh
   python3 -B scripts/watchdog.py progress "$ROUND" 1 --long
   python3 -B scripts/watchdog.py progress "$ROUND" 2
   ```

4. The original Coordinator consumes the ordinary completion notification and runs `ack` promptly. For a watchdog event use `consume` with the exact two UUIDs instead. Rejection means ignore the hint. A successful response permits **only read-only investigation**. Never launch, approve, kill or reassign on this basis. Check original evidence, worktree, tests and SHA separately.

   ```sh
   python3 -B scripts/watchdog.py ack "$ROUND"
   python3 -B scripts/watchdog.py consume "$ROUND" "$EVENT"
   ```

   A final receipt suppresses monitoring. If the verified parent acknowledges a terminal result before the timeline is durable, `turn-unverified` still means no accepted receipt. The persisted `pending_ack` suppresses reminders for that same terminal fingerprint. Check the original evidence and repeat `ack` after the timeline catches up. A running child cannot enter this state. Nonterminal event consumption only records that event. No receipt releases quota. Before any follow-up, verify the original turn and all writes have stopped, reconcile outstanding notices and release the ticket. This also applies to canceled reservations after verifying nothing launched. Start the next round with a fresh reserve. Never overlap turns on one child or send an untracked follow-up.

   ```sh
   python3 -B scripts/watchdog.py release "$ROUND" --confirmed-stopped
   ```

## Start, stop and recover

```sh
python3 -B scripts/watchdog.py once
python3 -B scripts/watchdog.py run
```

Choose one. The foreground process holds a singleton lock. Stop with Ctrl-C. Restart with the same command to resume the persisted ledger. Default operation only records locally. With explicit user consent add `--notify` to **both** reserve and run (or once). Restart without the flag to disable all sends. Existing local-only reservations stay local. For optional user systemd operation, substitute the absolute skill path and trusted CLI PATH in `~/.config/systemd/user/paseo-watchdog.service`.

```ini
[Unit]
Description=Local Paseo reconciliation
[Service]
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 -B /absolute/skill/scripts/watchdog.py run
Restart=on-failure
RestartSec=60
UMask=0077
[Install]
WantedBy=default.target
```

Use `systemctl --user daemon-reload` then `systemctl --user enable --now paseo-watchdog.service`. After editing, reload and `systemctl --user restart paseo-watchdog.service`. To remove, `systemctl --user disable --now paseo-watchdog.service`, remove only that unit and reload. No root or lingering required for a logged-in session.

- One local `ls --global --background --json` per 60-second active cycle. Failed infrastructure reads back off 1 and 2 seconds at most. They never count as a personal miss. Slow reads can delay other commands under the user lock. Check `status` for health, last cycle, per-round problem, events, delivery and consumption. No automatic replacement or release on timeout.
- Initialization over 3 minutes alerts. Three consecutive successful lists missing a child record lost. Count only after successful subscription and required confirmation reads. Any list showing the child in that cycle overrides an earlier absence and resets the count. Before a lost reminder or consumption, a second list including archives must also omit the child and the exact live subscription must remain. Otherwise investigate locally. Fifteen minutes without milestones gives a local warning, thirty allows an alert. Background counts or explicit long evidence use a hard two-hour limit from registration. Timestamps alone never prove progress. The deadline applies to background work even in error or closed state. Active long tasks and potential alerts get a permission check each cycle. Ordinary idle/error/closed results get two minutes for receipt.
- Before sending or consuming, read a fresh list and verify the child and original parent again, including workspace membership, pending parent permissions and background activity. Sending requires an idle parent. The CLI lacks atomic conditional enqueue. State can change between inspection and `send --behavior queue --no-wait`. The fixed hint contains the reason and two UUIDs. Recheck current binding, cause and event at consumption. A terminal event pins the status and `updatedAt` fingerprint agreed by list and inspection. A changed fingerprint invalidates the old event, even if the database still shows the old turn. A later turn with no observable change to subscriptions, timeline or fingerprint cannot be distinguished.
- A missing subscription with a running list result is pending verification. On the next stable terminal observation, verify one distinct new child turn since reserve against the local `~/.paseo/paseo.db` timeline. The reader uses SQLite `mode=ro` and only scope and sequence metadata plus turn IDs, retaining hashes and counters. It excludes nested subagent scopes and never queries message bodies. A confirmed different subscription or turn permanently marks the ticket obsolete, even when a receipt is refused. An absent or unsupported timeline, truncated history, older ticket without a boundary or missing new turn evidence cannot authorize a subscription-free terminal. Inspect locally and release only after confirmed stop. This assumes Paseo records a distinct turn for each dispatch. Keep the explicit turn protocol.
- A durable claim precedes the sole send attempt under the receipt lock. `queued` indicates CLI acceptance only. Crash, timeout or ambiguous delivery leaves `unknown` for manual checking and blocks further automatic sends for the round. Never replay. Record the investigation before release removes the round. When the original parent is unavailable, the human user outside an agent may add `--admin` to release **only after independently confirming stop**.
- Keep `~/.local/state/paseo-watchdog` private (0700). Use real directories under HOME and no symlinks for the locks or ledger. It contains IDs, hashes, counters, quota tiers and timing metadata. No prompt or output history. A changed machine, server or invalid ledger blocks use. Restore the same deployment or reconcile manually. Never delete a live ledger. For full cleanup stop all clients, confirm no active rounds, pending deliveries or cooldowns, then remove only this directory. This discards deduplication history. Same-user processes are trusted and can modify the ledger or environment. No cross-machine or nonparticipating scheduler exclusion is provided.

## Offline checks

From the repository root, run `python3 -B -m unittest discover -s tests -v` and `python3 -B skills/formal-spec-guard/scripts/spec_guard.py verify --repo . --manifest tests/watchdog_specs/spec-guard.json` with everystate on PATH. The finite model covers two serial contenders, one independent Gemini slot and one terminal event per turn and supersession before or after a claim. Fair claim progress assumes a continuously eligible reminder. It does not guarantee transport success. The trace projects actual ledger commits and observed calls using temporary fake binaries.
