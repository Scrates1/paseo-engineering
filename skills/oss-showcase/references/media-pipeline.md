# Reproducible 1080p Launch Film & Asset Packaging Pipeline

Use this pipeline when generating product demo videos (`.webm`), animated previews (`.webp`), and hero posters (`.png`) for Tier 2 Flagship repositories.

---

## 1. Visual Authenticity & Narrative Structure (14–18 Seconds)

1. **1:1 Real UI Fidelity**:
   - Inspect the real application's color tokens, typography, window chrome, sidebar rail, badges, and status microcopy before building the HTML scene.
   - Never render fake percentage progress bars or neon marketing chrome if the real product uses calm native status cards.
2. **5-Chapter Story Arc (~16s at 60 fps)**:
   - **Act 1 (0.0s – 3.2s)**: Plain-language problem → 1-to-N topology / architecture visual;
   - **Act 2 (3.2s – 6.8s)**: Primary configuration / core workflow in 1:1 UI (live interaction + automatic adaptation);
   - **Act 3 (6.8s – 10.6s)**: Differentiating editor / studio view (e.g., split live preview, visual diff, or multi-target preview);
   - **Act 4 (10.6s – 14.0s)**: Atomic save / execution / multi-node push completing cleanly;
   - **Act 5 (14.0s – 16.5s)**: Copyable 1-line install command + repository URL callout.
3. **Synthetic Demo Personas Only**:
   - Use strictly generic identifiers (`hub-workstation`, `dev-win11`, `intranet-ubuntu`, `archive-node`, `git@github.com:your-org/my-config.git`, `203.0.113.10`).
   - Never capture real developer usernames, `$HOME` paths, machine hostnames, or internal server IDs.

---

## 2. Deterministic Frame-Accurate Renderer (`frames.mjpeg` Pattern)

Expose `window.__setTime(seconds)` in the scene HTML so animations depend purely on virtual time `t` rather than wall-clock `requestAnimationFrame` jitter.

> [!WARNING]
> Do **not** stream frames via `ffmpeg -i pipe:0` when using Playwright's bundled `ffmpeg-linux` / `ffmpeg-mac` binary—stripped FFmpeg builds frequently lack `pipe:` protocol support or hang on backpressure. Instead, append JPEG frames sequentially to a temporary `frames.mjpeg` file on disk and encode from that file path.

### Minimal Headless Capture & Encode Blueprint (`render.mjs`)

```javascript
// 1. Step virtual clock at exact 60 fps (1920x1080) and append JPEG buffers to frames.mjpeg
const fps = 60;
const durationSec = 16.5;
const totalFrames = Math.round(fps * durationSec);
const mjpegFd = fs.openSync(mjpegPath, "w");

for (let i = 0; i < totalFrames; i++) {
  const t = i / fps;
  await sendCdp("Runtime.evaluate", { expression: `window.__setTime(${t.toFixed(5)})` });
  const shot = await sendCdp("Page.captureScreenshot", { format: "jpeg", quality: 92 });
  const buf = Buffer.from(shot.data, "base64");
  fs.writeSync(mjpegFd, buf);

  // Capture crisp PNG poster at a representative hero frame (e.g., Act 2 midpoint)
  if (i === Math.round(4.8 * fps)) {
    const heroPng = await sendCdp("Page.captureScreenshot", { format: "png" });
    fs.writeFileSync(heroPngPath, Buffer.from(heroPng.data, "base64"));
  }
}
fs.closeSync(mjpegFd);

// 2. Encode 1080p 60fps VP9 .webm (keep < 5 MB for fast web & README playback)
execFileSync(ffmpegBin, [
  "-y", "-f", "mjpeg", "-framerate", String(fps), "-i", mjpegPath,
  "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30", "-pix_fmt", "yuv420p",
  "-row-mt", "1", "-an", webmOutPath,
], { stdio: "inherit" });

// 3. Encode 960px 20fps animated .webp fallback for READMEs and static viewers
execFileSync(ffmpegBin, [
  "-y", "-f", "mjpeg", "-framerate", String(fps), "-i", mjpegPath,
  "-vf", "fps=20,scale=960:-1:flags=lanczos",
  "-vcodec", "libwebp", "-lossless", "0", "-compression_level", "4",
  "-q:v", "72", "-loop", "0", "-an", webpOutPath,
], { stdio: "inherit" });
```

### Cleanup Rule
Always `await new Promise(r => setTimeout(r, 300))` after `chromeProc.kill("SIGTERM")` before calling `fs.rmSync(userDataDir, { recursive: true, force: true })` so Chromium finishes releasing `Default/` lockfiles cleanly without `ENOTEMPTY`.

---

## 3. Repository & Release Archive Hygiene (`.gitattributes`)

Keep showcase media accessible to GitHub's web UI and GitHub Pages while excluding multi-megabyte binaries and generator scripts from `git archive` release tarballs/ZIPs:

```gitattributes
docs/assets export-ignore
scripts/demo-video export-ignore
```

Verify archive purity before tagging a release:
```bash
git archive --format=zip --prefix=pkg-test/ HEAD | python3 -c '
import io, sys, zipfile
zf = zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read()))
bad = [n for n in zf.namelist() if "/docs/assets/" in n]
assert not bad, f"Media leaked into release archive: {bad}"
print(f"Archive clean ({len(zf.namelist())} files)")
'
```
