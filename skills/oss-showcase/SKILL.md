---
name: oss-showcase
description: >-
  Commercial-grade open-source documentation, plain-language product positioning,
  bilingual README authoring, 1:1 interactive GitHub Pages studio, 1080p launch
  video workflow, and mandatory release-page / release-notes showcase acceptance.
  Use when creating or upgrading a repository's README, bilingual docs,
  interactive landing page (docs/index.html), product demo video/GIF, or
  verifying final rendered release notes before publishing so first-time visitors
  grasp the product and release changes in 3 seconds with zero hallucinated
  features, zero mixed-language wrappers, and zero broken links.
---

# Open-Source Documentation, Interactive Showcase & Launch Media Workflow

Apply this skill whenever presenting a repository to external developers or team newcomers—whether writing a crisp bilingual `README.md`, building an interactive `docs/index.html` playground for GitHub Pages, or rendering a 1080p product demo film. Every word, UI token, and CLI flag must be anchored in live repository facts, written in plain human language rather than internal engineering buzzwords. Always communicate with the user in their language.

## 1. Stage 0 · Ground-Truth Fact Inventory & Tier Selection (Read-Only First)

Before writing any prose, HTML, or scene scripts, inspect the repository read-only and compile a **Fact Inventory**:

1. **Commands, Flags & Manifests**:
   - Read package/version manifests (`package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `VERSION`, `LICENSE`, `.github/workflows/*.yml`).
   - Extract exact install commands, CLI subcommands/flags, supported OSes/runtimes, configuration keys, and test commands directly from source parsers and tests—**never invent flags, endpoints, or capabilities that do not exist in code**.
2. **Real UI & Brand Tokens (When Applicable)**:
   - If the project includes a desktop plugin, web app, TUI, or CLI output, inspect the real theme/style files (`--bg`, `--surface`, `--accent`, border radii, navigation labels, status tags, and microcopy).
   - **1:1 Visual Fidelity Rule**: Interactive playgrounds and launch videos must mirror the real product's actual palette and layout—never substitute a generic neon-gradient SaaS template that clashes with the real UI.
3. **Select the Right Showcase Tier (Avoid Over-Engineering Small Tools)**:
   - **Tier 1 · Standard Showcase** *(libraries, CLI utilities, SDKs, scripts, skill packs)*:
     - Bilingual `README.md` + `README_zh.md` (or `README.zh-CN.md`, matching existing repository convention) with 3-second value hook, badges, capability/comparison table, validated Mermaid architecture diagram, newcomer Quick Start, and `<details>`-folded reference schemas.
   - **Tier 2 · Flagship Launch Suite** *(flagship apps, plugins, visual studios, developer platforms, or whenever the user requests a website / demo video)*:
     - Everything in Tier 1 **plus** a self-contained bilingual `docs/index.html` interactive playground ([references/web-and-typography.md](references/web-and-typography.md)), reproducible 1080p `.webm` / `.webp` / `.png` launch media ([references/media-pipeline.md](references/media-pipeline.md)), `.gitattributes` `export-ignore` packaging hygiene, and GitHub Pages deployment.

## 2. Stage 1 · Plain-Language Positioning (The 3-Second Stranger Test)

Every hero section—both in `README` and in `docs/index.html`—must pass the **3-Second Stranger Test**: a developer who has never heard of the project must know **what it is**, **what pain it removes**, and **where to start** within 3 seconds.

| Element | Anti-Pattern (Engineering Jargon Soup) | Required Standard (Plain Product Value) |
| :--- | :--- | :--- |
| **Category Kicker** | Internal architecture slogans (`PURE HUB-FIRST · CAS LOCKING`) | Concrete category + license (`PASEO MULTI-DEVICE SYNC PLUGIN · APACHE-2.0`) |
| **Hero Headline** | Abstract mechanism without an object (`One Hub, Instant Sync`) | Concrete object + concrete outcome (`Edit AI Roles & Skills Once. Auto-Sync Every Machine.`) |
| **Hero Subtitle** | 90-word run-on sentence listing internal protocols (`E2EE`, `CoW`, `ConPTY`, `CAS`) | 1–2 crisp sentences naming who installs what, where it runs, and what friction disappears |
| **Quick Start Step 1** | Dumping 60 lines of raw JSON/YAML config *before* the install command | Copy-pasteable 1-line install command first; tuck raw schema references inside `<details>` |
| **Customization Model** | Explaining Copy-on-Write / overlay trees in abstract compiler terms | A 4–5 row task table: *"What you want to do → How to click/run it → Where it lives & what happens on upgrade"* |

> [!IMPORTANT]
> Keep deep technical substance (`CAS`, optimistic locking, framing protocols, SHA-256 verification), but place it inside the **Architecture / How It Works** section *after* the plain-language Hero and Quick Start have established clear mental models.

## 3. Stage 2 · Bilingual `README` Craft (`README.md` & `README_zh.md` / `README.zh-CN.md`)

Structure both language editions with full structural parity (adapting idioms naturally rather than machine-translating word-for-word):

1. **Header Block**: Title, 1-sentence plain-language value hook, shields/badges (Release, CI, License, Live Playground link if Tier 2), and mutual language switcher at the very top.
2. **Visual Proof**: Embedded demo video / `.webp` animation or annotated screenshot (Tier 2), or a concise before/after terminal transcript (Tier 1).
3. **Why This Exists / Comparison Table**: Contrast the workflow honestly against manual steps or legacy alternatives across 4–5 concrete user pain dimensions.
4. **Zero-to-One Quick Start**:
   - Step 1: Install command;
   - Step 2: Default out-of-the-box bootstrap (or zero-setup read-only trial if supported);
   - Step 3: Everyday usage / customization coexistence table;
   - Collapsible `<details><summary>Reference: Full Configuration Schema</summary>...</details>` for power users.
5. **Architecture Diagram**: Use strictly supported GitHub Mermaid syntax (`flowchart TD` / `flowchart LR` / `sequenceDiagram` / `stateDiagram-v2`), quote any node label containing parentheses or brackets (`id["Label (Detail)"]`), and never embed HTML tags inside Mermaid labels.
6. **Verification & Contributing**: Exact local test/build commands and license link.

## 4. Stage 3 · Interactive Bilingual Website & CJK Typography (Tier 2)

Follow [references/web-and-typography.md](references/web-and-typography.md) when building `docs/index.html`:

- **Single-File Zero-Build Delivery**: Ship `docs/index.html` as a clean, dependency-free static document deployable directly from `docs/` via `.github/workflows/pages.yml` (with 40-char SHA-pinned GitHub Actions).
- **1:1 Interactive Product Playground**: Build an interactive browser simulator of the real product UI (live state switching, split preview, realistic publish/run feedback) so visitors can test-drive the workflow before installing.
- **Sandbox & Privacy-Browser Resilience**:
  - **Never** call bare `localStorage.getItem` or `localStorage.setItem` at top level—sandboxed HTML file previews (`<iframe sandbox="allow-scripts">`) and strict storage policies throw `SecurityError` and abort the entire `<script>` before click handlers attach. Always use `try / catch` storage wrappers plus `?lang=zh|en` URL parameter support.
  - Pre-render default static UI inside the playground container and include a `<noscript>` banner linking to the live URL for script-disabled viewers (`<iframe sandbox="">`).
- **Optical Chinese (`zh-CN`) Typography**:
  - Pair `Inter` + `JetBrains Mono` with a unicode-range sliced multi-weight Chinese sans-serif (`IBM Plex Sans SC` `400 / 500 / 600 / 700` with `font-display: swap`), placing `"IBM Plex Sans SC"` *first* under `html[lang="zh-CN"]` so mixed Latin/CJK strokes and continuous `——` (`U+2014`) em-dashes align optically.
  - Set `font-synthesis: none;`—never use `font-weight: 850/900` or negative Latin `letter-spacing` (`-0.035em`) on CJK headings (`html[lang="zh-CN"] .hero h1` uses `font-weight: 700; letter-spacing: 0.015em; line-height: 1.28;`).
- **Release Version Sync**: When `release.config.json` exists, register `docs/index.html`'s version badge in `versionFiles` so future releases bump the website badge automatically.

## 5. Stage 4 · Reproducible 1080p Launch Film & Archive Hygiene (Tier 2)

Follow [references/media-pipeline.md](references/media-pipeline.md) when generating visual assets:

- **Deterministic Frame Capture**: Drive a 1920x1080 headless Chromium scene frame-by-frame (`60 fps`, 14–18 seconds across 4–5 chapters), write concatenated JPEG frames (`frames.mjpeg`) to a temporary directory, and encode `.webm` (VP9 `< 5 MB`), animated `.webp`, and hero `.png` via FFmpeg (avoiding `pipe:0` stdin incompatibilities in stripped FFmpeg builds).
- **Synthetic Demo Data Only**: Use strictly neutral demo identifiers (`hub-workstation`, `dev-win11`, `intranet-ubuntu`, `your-org/my-config.git`, RFC 5737 documentation IPs `203.0.113.10`)—never capture real local usernames, hostnames, or `$HOME` paths.
- **Keep Release Tarballs Lean**: Mark `docs/assets export-ignore` (and media generator scripts `export-ignore`) in `.gitattributes` so `git archive` release packages exclude multi-megabyte media binaries.

## 6. Stage 5 · Deterministic Verification, Visual Audit & Stranger Red-Team Gate

Never declare showcase work complete until all three gates pass:

1. **Automated Showcase & Privacy Linter**:
   ```bash
   python3 <skill-dir>/scripts/verify_showcase.py --repo .
   # Standalone release-notes-only gate (invoked on the exact final notes file):
   python3 <skill-dir>/scripts/verify_showcase.py --release-notes <path-to-release-notes.md>
   ```
   *(Pass `--require-docs-site` on Tier 2 repositories; also run `repo-hardening`'s `check_privacy.py` if present.)*
2. **Headless Browser Runtime & Visual Inspection (Tier 2)**:
   - Load `docs/index.html` in headless Chromium both directly and inside `<iframe sandbox="allow-scripts">`; assert **0** `Runtime.exceptionThrown` and **0** `console.error`, verify `EN` ↔ `中文` switching updates both static `[data-i18n]` nodes and interactive playground state, and inspect 2x Retina screenshots of Hero, Playground, and Quick Start to eliminate orphaned single-word lines, unwanted scrollbars, or clipped headers.
3. **Stranger Red-Team Review**:
   - Spawn an independent read-only subagent instructed to read *only* `README.md` / `README_zh.md` / `docs/index.html` as a newcomer with zero codebase context and answer: *(a) What does this project do? (b) How do I start in 60 seconds? (c) Which phrases felt vague, bloated, or confusing?* Fix every flagged friction point before committing.

## 7. Release Page & Release Notes Acceptance Branch (Invoked by `release-engineering` Mode B / C)

This branch is the **single authoritative showcase standard for release pages**. It is **mandatory and proactively loaded** whenever `release-engineering` cuts a new or rerun pre-release, stable release, or hotfix (`Mode B` / `Mode C`)—even if the user only says "cut a release" without naming `oss-showcase`. **Publishing is forbidden until every applicable gate below passes on the actual final release-notes artifact.**

1. **Locale & Partition Contract (Single Semantic Owner in `release_tool.py`, Visible-Page Boundary Gate in `verify_showcase.py`)**:
   - Support exactly three clean shapes derived from `CHANGELOG.md`:
     - **Monolingual English** *(legacy default)*: pure English headings, pre-release warning, highlights, and verification copy.
     - **Pure Chinese**: 100% Chinese headings, pre-release warning, highlights, and checksum/history copy—**never** wrap Chinese prose inside an English `What's Changed` / `Verification` / English pre-release shell.
     - **Structured Partitioned Bilingual**: dedicated `### 中文` and `### English` partitions where each partition carries same-language titles, pre-release warnings, bullets, and verification/history copy.
   - `release_tool.py` owns `CHANGELOG.md` source locale/mixed-paragraph validation and notes generation; `verify_showcase.py --release-notes` independently gates the final visible page's block boundaries, headings/wrappers, links, hygiene, and anti-tamper integrity (`--expect-sha256` / `--match-file`).
2. **Automated Final-Notes Gate (New & Existing/Rerun Releases, Isolated Temp Dir)**:
   ```bash
   NOTES_DIR="$(mktemp -d)"
   python3 <release-tool-path> verify --repo . --tag vX.Y.Z --write-notes "${NOTES_DIR}/release-notes.md"
   python3 <verify-showcase-path> --release-notes "${NOTES_DIR}/release-notes.md" --json
   ```
   - **Locating scripts**: Prefer repo-vendored `scripts/release_tool.py` and `scripts/verify_showcase.py`; when not vendored (or CLI not installed on `PATH`), invoke the installed skill's bundled copies directly (e.g. `~/.paseo/skills/{release-engineering,oss-showcase}/scripts/` or `~/.{gemini/config,codex,agents}/skills/...`).
   - Record the JSON output's `sha256` digest so downstream publish and read-back steps can lock the reviewed artifact via `--expect-sha256 <sha256>` or `--match-file "${NOTES_DIR}/release-notes.md"`.
3. **Rendered Final-Page & Per-Item Semantic Parity Audit (Never Pass on Item Count Alone)**:
   - Inspect the **final rendered Markdown / release-page preview** (not only raw `CHANGELOG.md`) across three explicit quality lenses:
     - **First-Screen Product Value & Visual Hierarchy**: Visitors grasp what changed, why it matters, and what action to take in 3 seconds, with clean heading hierarchy and zero noisy jargon or mixed-language shells.
     - **Install / Upgrade Entrypoint & Applicable Channel Truth**: Exact copy-pasteable install/upgrade commands, exact target version/tag, pre-release boundaries/limitations, and absolute `https://` history/docs links (no relative repo links). Verify `.sha256`/archive instructions **only when the release ships archives** (`archivePrefix` set); for non-archive channels (registries, Go modules, containers), verify the applicable channel install/digest/history details instead of artificially blocking on a nonexistent `.zip.sha256`.
     - **Bilingual Editorial & Semantic Parity**: When bilingual (`### 中文` / `### English`), audit item by item that both editions convey identical install commands, flags, versions, caveats, and links—bullet count equality is necessary but **never sufficient**.
4. **Real Install & Applicable Verification in an Isolated Temp Environment**:
   - Execute the release page's documented install/upgrade command and applicable verification check (`.sha256` + archive purity for archive/binary shapes, or clean registry/dry-run/image check for non-archive shapes) inside a fresh temporary directory (`mktemp -d`) to prove newcomers can follow the page verbatim.
5. **Independent Review, Preview Evidence (No Extra User Stop) & Post-Publish Read-Back**:
   - Obtain independent review under the `paseo-engineering` dispatch policy (`[Reviewer]` on every release; add read-only `[Red-Team]` stranger falsification on feature/minor/major releases—see `paseo-engineering` for exact role allocation with zero new profiles and zero nested subagent dispatch).
   - Capture final preview evidence directly in the verification summary/artifact (rendered preview, reviewed `sha256`, and isolated verification log path)—this provides auditable evidence **without adding an extra human confirmation stop** beyond existing release authorization.
   - **Post-Publish Read-Back**: Immediately after publishing (new or rerun), fetch the live release body (`gh release view <tag> --json body --jq '.body' > "${NOTES_DIR}/published-release-notes.md"`) and run `verify_showcase.py --release-notes "${NOTES_DIR}/published-release-notes.md" --match-file "${NOTES_DIR}/release-notes.md"` (or `--expect-sha256 <reviewed-sha256>`).
