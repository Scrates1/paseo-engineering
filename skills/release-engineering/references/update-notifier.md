# Universal Runtime Version Sync & Non-Intrusive Update Notification Blueprint

Load this reference **only** when a project passes the Hard Product Eligibility Gate below (or when the user explicitly requests runtime version awareness / update notifications). Adapt every code component to the project's native language and UI surface without hardcoding unrelated framework assumptions.

---

## 1. Hard Product Eligibility Gate & Opt-Out Contract

| Classification | Artifact Types | Mandatory Rule |
| :--- | :--- | :--- |
| **NEVER ADD**<br>*(Hard Blocked)* | • **Libraries, SDKs & Embedded Packages** (`npm`, `PyPI`, `crates.io`, `Maven`, `Go` libraries)<br>• **Stdio Protocol Servers** (LSP, MCP, JSON-RPC servers where unexpected bytes corrupt framing)<br>• **CI Actions, Compiler Plugins, Git Hooks, Static Skill/Asset Packs** | **Never add background network probes or update banners.** Downstream consumers manage library upgrades via Dependabot / Renovate. |
| **DELEGATE TO HOST** | • Apps/extensions where a native updater (Tauri/Electron updater, Sparkle, OS `apt`/`dnf`, VS Code / JetBrains Marketplace) already owns update UI | Do not stack a duplicate custom banner. Wire single-source version sync + stable-only feed (`!IS_PRERELEASE`) into the native updater. |
| **ELIGIBLE**<br>*(Offer / Enable)* | • **Interactive Developer CLIs & TUIs**<br>• **Standalone Desktop GUIs** without native prompt UI<br>• **Interactive Host Plugins / Extensions** installed via Git/archives with custom workspace/settings UI<br>• **Self-Hosted Web Admin UIs** *(visible to authenticated admins only, never public visitors)* | Implement §§2–5 below. |

### Universal Opt-Out & Hermetic Test Suppression
Every update checker **must** short-circuit *before* any disk write or network probe when any of the following holds:
1. `<APP_UPPER>_NO_UPDATE_NOTIFIER=1` or `<APP_UPPER>_DISABLE_UPDATE_CHECK=1` (document in `--help` / Settings / `README`).
2. `NO_UPDATE_NOTIFIER=1`, `CI=true` (`CI=1`, `GITHUB_ACTIONS=true`), `TERM=dumb`, or active unit-test runners (`NODE_TEST_CONTEXT`, `NODE_ENV=test`, `PYTEST_CURRENT_TEST`, `GO_TEST`, `CARGO_CFG_TEST`) unless a mock probe is explicitly injected in a dedicated unit test.
3. User config opt-out (`updateCheck: false`) for air-gapped/intranet hosts.

---

## 2. Single-Source Compile-Time Version & SemVer §11 Precedence

1. **Bundle-Safe Version Constant**:
   - Bundled apps/plugins (esbuild/webpack/Rollup, PyInstaller, Go/Rust binaries) often forbid importing `../package.json` outside source boundaries at runtime.
   - Maintain a dedicated compile-time constant module (e.g., `src/version.ts`, `src/_version.py`, `internal/version/version.go`) registered in `release.config.json` **plus a unit test** asserting `CURRENT_VERSION` equals `VERSION` / `package.json` / `pyproject.toml` / `Cargo.toml`.
2. **Fail-Open Startup & SemVer §11 Precedence (`compareSemverToStable`)**:
   - **Never throw on startup** if `CURRENT_VERSION` carries a pre-release or custom dev suffix (`0.1.2-rc.1`, `0.2.0-dev+local`). If unparseable, degrade gracefully (`updateAvailable = false`).
   - Compare numeric `(major, minor, patch)` as integers (never string comparison, where `"0.9.0" > "0.10.0"`!).
   - Normalize PEP 440 `X.Y.ZrcN` to `X.Y.Z-rc.N` and enforce **SemVer §11 pre-release precedence** against stable `X.Y.Z` targets:
     `0.1.2 > 0.1.2-rc.1 > 0.1.1`
     *(Users testing `0.1.2-rc.1` are never downgrade-nagged about `0.1.1`, **and** ARE notified as soon as final stable `0.1.2` ships!)*

---

## 3. Zero-Rate-Limit Dual-Transport Probes & Atomic Cache

> **Anti-Pattern Warning**: Avoid unauthenticated `https://api.github.com/repos/<owner>/<repo>/releases/latest` in client tools—GitHub enforces a **60 requests/hour per-IP** limit that fails with `403` behind corporate NATs, shared VPNs, and university proxies.

Choose the transport matching the runtime environment:

### Transport A · Hardened Non-Interactive `git ls-remote` *(Best for Developer CLIs, Self-Hosted Hubs & Git-Equipped Hosts)*
- Zero API rate limits, zero extra infrastructure, works natively with GitHub/GitLab/Gitee/self-hosted Git mirrors.
- Invoke `git` via `execFile` / `subprocess` (`shell=False`, `8s` timeout, `2 MiB` stdout cap, `windowsHide: true`):
  ```text
  git -c protocol.ext.allow=never -c credential.interactive=never \
      -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=8 \
      ls-remote --tags --refs -- https://github.com/<owner>/<repo>.git
  ```
- **Mandatory Non-Interactive Env**: `GIT_TERMINAL_PROMPT=0`, `GIT_OPTIONAL_LOCKS=0`, `GCM_INTERACTIVE=never`, `GIT_ASKPASS=""`, `SSH_ASKPASS=""`, `SSH_ASKPASS_REQUIRE=never`, `LC_MESSAGES=C` (use `LC_MESSAGES=C`, not `LC_ALL=C`, to preserve UTF-8 non-ASCII `$HOME` paths), and on POSIX `GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8"` (prevents GUI passphrase hangs if user has global `url.git@github.com:.insteadOf`).
- **Strict Stable Tag Filter**: Match only `^refs/tags/<tagPrefix>v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$` (automatically ignoring `-rc.N`, `-beta.*`, `^{}`, and non-version tags) and select the highest numeric `(major, minor, patch)`.

### Transport B · Static HTTPS `version.json` *(Best for Git-Less Desktop, Mobile, Browser & Container Clients)*
- Emit `version.json` onto GitHub Pages / static CDN during stable releases via `release_tool.py emit-manifest --tag "${RELEASE_TAG}" --output version.json` (which fails closed on `-rc.N` so pre-releases never overwrite the stable feed).
- Fetch over `https://` only (`5s` timeout, `64 KiB` body cap against captive portals) sending `If-None-Match: <cachedEtag>`. Handle `304 Not Modified` in 0 bytes; on `200 OK`, verify `channel === "stable"` and strict `X.Y.Z` format on `latestStable`.

### Coalescing, TTL Backoff & Atomic `0600` State Persistence
- **Request Coalescing**: Deduplicate concurrent checks into a single in-flight probe; track a monotonic client store epoch so stale responses never overwrite an optimistic user dismissal.
- **Caching**: **12–24h positive TTL** (persisted) + **15–60m negative cooldown** on network/offline failure (in-memory, **100% silent** on background checks) + credential-redacting error sanitizer (strip URL `//user:pass@` userinfo and `ghp_` / `github_pat_` / `glpat-` tokens).
- **Atomic Anti-Symlink State File** (`0700` dir, `0600` file in user state/cache dir):
  - Persist `{ "version": 1, "dismissedVersion": "X.Y.Z" | null, "cachedLatestStableVersion": "X.Y.Z" | null, "cachedCheckedAt": "<ISO>" | null, "cachedEtag": "<etag>" | null }`.
  - Verify neither parent dir nor state file is a symlink (`lstat`), write to exclusive temp file (`"wx"` / `O_CREAT|O_EXCL`, `0600`), `fsync`, and atomic `os.replace` / `renameSync`. Self-heal corrupt JSON without crashing, and auto-clear `dismissedVersion` once `compareSemverToStable(current, dismissed) >= 0`.

---

## 4. Install-Channel Detection & Accurate Upgrade Commands

Never suggest an upgrade command from the wrong package manager (causes dual-PATH shadowing or CLI errors). Detect how the binary/plugin was installed:

| Detected Install Channel | Detection Signal | Passive Notification | Rendered Upgrade Action |
| :--- | :--- | :--- | :--- |
| **Local Source / Dev Checkout** | `.git` beside source entrypoint, PEP 610 `direct_url.json` `"editable": true`, Cargo `target/{debug,release}`, or unregistered local plugin path | **Muted by default** (`shouldNotify = false`) | Show `"Local Dev"` badge + reload/build hint (never run registry updater) |
| **Homebrew** | Resolved path under `$HOMEBREW_PREFIX`, `/opt/homebrew/`, `/usr/local/Cellar/`, or `.../linuxbrew/.linuxbrew/` | Enabled | `brew update && brew upgrade <formula>` |
| **Scoop / Winget** *(Windows)* | Path under `\scoop\apps\<app>\` or `\Microsoft\WinGet\Packages\` | Enabled | `scoop update <app>` / `winget upgrade --id <Publisher.App>` |
| **pipx / uv tool** *(Python)* | `sys.prefix` under `/pipx/venvs/<app>` or `/uv/tools/<app>` | Enabled | `pipx upgrade <app>` / `uv tool upgrade <app>` |
| **npm / pnpm / bun** *(Node)* | Global prefix under `$PNPM_HOME`, `/.bun/`, or global `node_modules` | Enabled | `pnpm add -g <pkg>@latest` / `bun add -g <pkg>@latest` / `npm i -g <pkg>@latest` |
| **Cargo** *(Rust)* | Path under `$CARGO_HOME/bin` (not symlinked to Homebrew/Scoop) | Enabled | `cargo install <crate>` |
| **Docker / Container** | `/.dockerenv`, `/run/.containerenv`, or `CONTAINER=1` | Enabled (Admin UI only) | Show image tag bump (`ghcr.io/<owner>/<repo>:vX.Y.Z`) |
| **Host Plugin Manager** | Host plugin `sources.json` / manifest (`git`, `registry`, `npm`) | Enabled | Host CLI exact flag (`--ref v<latest>`, `--version <latest>`, or `--yes`) |
| **Unknown / Standalone Binary** | No confident channel match | Enabled | Direct Release URL (`https://github.com/<owner>/<repo>/releases/tag/v<latest>`) |

---

## 5. Non-Intrusive Surface UX Contract

### A. CLI Surface Rules (Zero Pipe & Machine-Output Pollution)
- Write **strictly to `stderr`**, **only when `isatty(stderr)` is true**, and **suppress completely** when `--json`, `--jsonl`, `--yaml`, `--csv`, `--porcelain`, `--quiet`/`-q`, `--silent`, or `--version` is passed.
- Read only the `<1ms` local state file on the command hot path (trigger refreshes detached/asynchronously); print at most a 1–2 line notice *after* main output completes (respecting `NO_COLOR=1`) and **never** prompt `[y/N]`.

### B. GUI / Desktop / Plugin / Admin UI Rules (Calm, Subordinate, Honest)
1. **Zero Primary-Canvas Noise**: Never pop up startup modals, global chat-sidebar warnings, or floating toasts for routine updates.
2. **Peripheral Warm-Accent Cue**: Show a quiet footer pill (`● Update · vX.Y.Z`) or a `6px` warm accent dot on the Settings tab (**never** danger/error red). Validate external Release Notes URLs against an exact `https://github.com/<owner>/<repo>/releases` (`=== base` or `.startsWith(base + "/tag/v")`) prefix boundary.
3. **Onboarding Priority**: During first-time setup / unconfigured onboarding / read-only trial, sink the update card *below* onboarding cards so setup focus is never stolen.
4. **`0ms` Version-Scoped Dismiss + Persistent Bottom About Row**:
   - Clicking **Skip This Version** hides passive cues in **`0ms`** (`dismissedVersion = "X.Y.Z"`), while automatically notifying again when `vX.Y.(Z+1)` ships.
   - Keep a calm bottom **Version / Check for Updates** row in Settings (retaining the copyable upgrade command even after passive cues are dismissed).
   - **Honest Manual Check (`forceRefresh: true`)**: If the live probe fails (`res.error !== null`), **always** report the offline/unreachable state—never mistake a stale cached `updateAvailable: true` for a live check success, and never falsely claim `"Up to date"` while offline.
