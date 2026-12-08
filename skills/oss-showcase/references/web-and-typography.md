# Interactive Bilingual Website & CJK Optical Typography Reference

Use these battle-tested patterns when authoring `docs/index.html` for Tier 2 Flagship repositories.

---

## 1. Sandbox-Safe Bilingual Controller (`I18N` + `?lang=` + `try/catch` Storage)

File previewers in desktop IDEs, agent apps, and strict-privacy browsers frequently render local `.html` files inside `<iframe sandbox="allow-scripts">` (opaque `null` origin) or `<iframe sandbox="">` (scripts disabled). Accessing `window.localStorage` directly throws `SecurityError` and aborts the entire `<script>` before event listeners attach.

Always use this resilient bootstrap pattern:

```javascript
function safeGetStorage(key) {
  try { return window.localStorage ? window.localStorage.getItem(key) : null; } catch { return null; }
}

function safeSetStorage(key, val) {
  try { if (window.localStorage) window.localStorage.setItem(key, val); } catch {}
}

function readUrlLang() {
  try {
    const q = new URLSearchParams(window.location.search).get("lang");
    if (!q) return null;
    return q.toLowerCase().startsWith("zh") ? "zh" : q === "en" ? "en" : null;
  } catch { return null; }
}

const navLang = (typeof navigator !== "undefined" && (navigator.language || (navigator.languages && navigator.languages[0]))) || "en";
let lang = readUrlLang() || safeGetStorage("site_lang") || (String(navLang).toLowerCase().startsWith("zh") ? "zh" : "en");
if (!I18N[lang]) lang = "en";

function applyLang() {
  document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  document.getElementById("langEn")?.classList.toggle("active", lang === "en");
  document.getElementById("langZh")?.classList.toggle("active", lang === "zh");
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (I18N[lang] && I18N[lang][key] !== undefined) el.innerHTML = I18N[lang][key];
  });
  renderPlayground();
}

document.getElementById("langEn")?.addEventListener("click", () => { lang = "en"; safeSetStorage("site_lang", "en"); applyLang(); });
document.getElementById("langZh")?.addEventListener("click", () => { lang = "zh"; safeSetStorage("site_lang", "zh"); applyLang(); });
```

### Static Pre-Render & `<noscript>` Fallback

1. **Pre-populate `#simCanvas` (or equivalent playground root)** in static HTML with the initial default view so script-disabled previews never display an empty black box.
2. **Add a `<noscript>` banner** at the top of `<main>` pointing to the live GitHub Pages URL (`?lang=zh`) so users viewing inside `<iframe sandbox="">` can open the interactive page in one click.
3. **Maintain 100% Key Parity**: Every key in `I18N.en` must exist in `I18N.zh` (and vice versa), and every `data-i18n="<key>"` attribute in the DOM must exist in both dictionaries—including metric card headings (`m1_val..m4_val`) so Chinese mode never leaks cryptic English shorthand like `0 Target Git` or `extends + CoW`.

---

## 2. Optical Chinese (`zh-CN`) & Mixed-Script Typography

Standard Western landing-page CSS (`font-weight: 850`, `letter-spacing: -0.035em`, `line-height: 1.07`) ruins Simplified Chinese typography:
- `font-weight: 850` snaps system `Noto Sans CJK SC` to `900 Black` (turning complex ideographs into clogged ink blocks) or triggers smeared synthetic bold (`font-synthesis`) when `600 SemiBold` is missing;
- Negative `letter-spacing` crushes square CJK glyphs into each other;
- Putting `"Inter"` ahead of the CJK font in `zh-CN` causes `"Inter"` to intercept `U+2014` (`—`), splitting Chinese em-dashes (`——`) into two disconnected dashes and creating stroke-thickness mismatch between Latin words (`Hub`, `Git`) and adjacent Chinese words.

### Recommended Head Links & CSS Variables

Load unicode-range sliced open-source `IBM Plex Sans SC` (`400 / 500 / 600 / 700`, SIL OFL 1.1, ~40 KB of active slices via `font-display: swap`) alongside `Inter` and `JetBrains Mono`:

```html
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link rel="preconnect" href="https://fontsapi.zeoseven.com" crossorigin />
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap" />
<link rel="stylesheet" href="https://fontsapi.zeoseven.com/389/main/result.css" />
<link rel="stylesheet" href="https://fontsapi.zeoseven.com/389/medium/result.css" />
<link rel="stylesheet" href="https://fontsapi.zeoseven.com/389/semi-bold/result.css" />
<link rel="stylesheet" href="https://fontsapi.zeoseven.com/389/bold/result.css" />
```

```css
:root {
  --sans: "Inter", "IBM Plex Sans SC", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Hiragino Sans GB", "Microsoft YaHei UI", system-ui, -apple-system, sans-serif;
  --mono: "JetBrains Mono", "IBM Plex Sans SC", "PingFang SC", "HarmonyOS Sans SC", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

/* Put IBM Plex Sans SC first in zh-CN so Latin + CJK + U+2014 em-dashes share matched metrics */
html[lang="zh-CN"] {
  --sans: "IBM Plex Sans SC", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Hiragino Sans GB", "Microsoft YaHei UI", system-ui, -apple-system, sans-serif;
}

body {
  font-family: var(--sans);
  font-synthesis: none;
  text-rendering: optimizeLegibility;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}

/* Chinese Display & Reading Rhythm */
html[lang="zh-CN"] .hero h1 {
  font-size: clamp(36px, 4.8vw, 56px);
  font-weight: 700;
  letter-spacing: 0.015em;
  line-height: 1.28;
}
html[lang="zh-CN"] .hero-sub {
  font-size: clamp(15.5px, 1.72vw, 18px);
  line-height: 1.82;
  letter-spacing: 0.012em;
  text-wrap: pretty;
}
html[lang="zh-CN"] .sec-title {
  font-size: clamp(26px, 3.3vw, 37px);
  font-weight: 700;
  letter-spacing: 0.012em;
  line-height: 1.32;
}
html[lang="zh-CN"] .sec-sub,
html[lang="zh-CN"] .bento-desc,
html[lang="zh-CN"] .step-desc,
html[lang="zh-CN"] td {
  line-height: 1.74;
  letter-spacing: 0.008em;
}
html[lang="zh-CN"] .btn {
  font-weight: 500;
  letter-spacing: 0.01em;
}
html[lang="zh-CN"] .btn.primary { font-weight: 600; }
```

### Code Snippet Hygiene
Always hide bright OS horizontal scrollbars inside dark code cards while keeping copyable overflow clean:
```css
.code-snippet { overflow-x: auto; scrollbar-width: none; }
.code-snippet::-webkit-scrollbar { display: none; }
.code-snippet > span:first-child { word-break: break-all; line-height: 1.45; }
```

---

## 3. Hardened GitHub Pages Workflow (`.github/workflows/pages.yml`)

Pin every GitHub Action to its verified live 40-char commit SHA via `git ls-remote --tags` (never guess SHAs) and enforce least-privilege permissions:

```yaml
name: Deploy Docs Site

on:
  push:
    branches: ["main"]
    paths:
      - "docs/**"
      - ".github/workflows/pages.yml"
  workflow_dispatch:

permissions:
  contents: read

concurrency:
  group: "pages"
  cancel-in-progress: false

jobs:
  deploy:
    name: Deploy GitHub Pages
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      pages: write
      id-token: write
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    steps:
      - name: Checkout
        uses: actions/checkout@<40-char-sha>
        with:
          persist-credentials: false
      - name: Setup Pages
        uses: actions/configure-pages@<40-char-sha>
      - name: Upload artifact
        uses: actions/upload-pages-artifact@<40-char-sha>
        with:
          path: "docs"
      - name: Deploy to GitHub Pages
        id: deployment
        uses: actions/deploy-pages@<40-char-sha>
```
