---
name: Open Local Voice Runtime Landing Page
version: "0.2.1"
tokens:
  colors:
    bg: "#0c0a09"
    surface: "#171412"
    surface-2: "#221e1b"
    text: "#fafaf9"
    text-2: "#a8a29e"
    text-3: "#9c9590"
    accent: "#f43f5e"
    accent-text: "#fb7185"
    accent-fill: "#f43f5e"
    accent-on: "#2a060e"
    accent-glow: "rgb(244 63 94 / 0.22)"
    ok: "#34d399"
    ok-bg: "rgb(16 185 129 / 0.14)"
    warn: "#fbbf24"
    warn-bg: "rgb(245 158 11 / 0.14)"
    danger: "#fda4af"
    danger-bg: "rgb(244 63 94 / 0.14)"
    line: "rgb(250 250 249 / 0.1)"
    line-strong: "rgb(250 250 249 / 0.18)"
    pill: "#2c1117"
    pill-hover: "#3d1620"
    btn-ink: "#0c0a09"
    btn-fill-hover: "#ffffff"
    nav-frost: "rgb(12 10 9 / 0.8)"
    tweak-frost: "rgb(23 20 18 / 0.88)"
    track-bg: "rgb(250 250 249 / 0.1)"
    track-tick: "rgb(250 250 249 / 0.34)"
    handle-bg: "#fafaf9"
    scrim-0: "rgb(12 10 9 / 0)"
    scrim-1: "rgb(12 10 9 / 0.62)"
    scrim-2: "rgb(12 10 9 / 0.88)"
    scrim-3: "rgb(12 10 9 / 0.96)"
    swatch-rose: "#f43f5e"
    swatch-amber: "#f59e0b"
    swatch-emerald: "#10b981"
    swatch-cobalt: "#60a5fa"
  typography:
    font: "\"Inter\", -apple-system, BlinkMacSystemFont, \"Segoe UI\", system-ui, sans-serif"
    display: "\"Instrument Sans\", var(--font)"
    mono: "ui-monospace, \"SF Mono\", SFMono-Regular, Menlo, Consolas, monospace"
  spacing:
    wrap: "1120px"
    wrap-wide: "1240px"
    gutter: "clamp(16px, 4vw, 40px)"
    section: "clamp(72px, 9vw, 128px)"
    head-gap: "clamp(28px, 3.6vw, 44px)"
    tabs-gap: "clamp(18px, 2vw, 26px)"
    frame-inset: "6px"
  rounded:
    radius-control: "10px"
    radius-shot: "14px"
    radius-frame: "20px"
    radius-tab-rail: "12px"
    radius-tab: "9px"
    radius-track: "8px"
    radius-thumb: "4px"
  motion:
    frost: "blur(18px) saturate(1.6)"
    ease-out: "cubic-bezier(0.23, 1, 0.32, 1)"
    ease-in-out: "cubic-bezier(0.77, 0, 0.175, 1)"
    ease-hover: "cubic-bezier(0.4, 0, 0.2, 1)"
---

# Design System — Open Local Voice Runtime Site

Acoustic studio charcoal (`#0c0a09` canvas, `#171412` surfaces, studio rose `#f43f5e` / `#fb7185` accent, paired with a pre-paint warm studio light theme `#faf9f7` / `#be123c`), self-hosted Instrument Sans display headings, and Inter prose frame Open Local Voice Runtime like a calibrated field-recorder console, powered directly by the real compiled `./dist/index.js` ESM module.

## Architecture

- `site/styles.css` is the single token owner for both Dark (`:root`), Light (`:root[data-theme="light"]`), and the four accent swatch overrides (`rose`, `amber`, `emerald`, `cobalt`). `site/check.mjs` verifies 1:1 parity between `:root` and the YAML frontmatter above.
- `site/app.js` imports the real runtime (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`, `createRecordingRouter`) directly from `./dist/index.js` with zero build step and zero runtime npm dependencies.
- `site/family-shader.js` and `site/shader.js` render two original pure-MIT GLSL ES 1.00 acoustic shaders in the hero (`defer: false`) and footer (`defer: true`) bands only, leaving middle interactive bands clean and readable.
- `site/stage.mjs` stages a clean allowlisted directory (`site/` publishable files + `dist/` + `.nojekyll`) without touching `package.json#files` or `pyproject.toml`.

## Do's and Don'ts

- **Single token owner.** Rule: keep all raw hex color literals inside `/* --- TOKENS:START --- */` and `/* --- TOKENS:END --- */` in `site/styles.css`, and mirror `:root` 1:1 in `DESIGN.md`. Why: prevents token drift and guarantees WCAG AA contrast across Dark, Light, and all four accent swatches. Scope: `site/styles.css`, `DESIGN.md`. Escape: `site/favicon.svg` and pre-paint theme-color meta updates.
- **Safe viewport units.** Rule: use `100%` for full width and `100svh` for hero and footer heights; never use `100vw` or bare `vh`. Why: prevents horizontal scrollbar overflow and mobile URL-bar jump. Scope: `site/styles.css`. Escape: `100dvh` for fixed modals if added later.
- **Shaders in Hero and Footer only.** Rule: mount WebGL1 contexts only in `#hero-shader` and `#footer-shader` (`glPeak <= 4`), lint GLSL with `glsl-lint.mjs`, and pair every shader host with a 9-stop smoothstep CSS `mask-image` and a CSS gradient fallback. Why: keeps middle lab panels legible and guarantees no-WebGL / JS-off visual parity. Scope: `site/shader.js`, `site/family-shader.js`, `site/styles.css`. Escape: none.
- **Real runtime, fail-open UI.** Rule: power the hero monitor, `#demo` session/isolation simulator, and footer specimen from `./dist/index.js`; display an inline Retry banner and `<noscript>` fallback if module loading fails. Why: visitors inspect the exact shipped library behavior rather than mocked demos. Scope: `site/app.js`, `site/index.html`. Escape: the WAV header validator and WER/CER diff lab mirror `local_voice.py` and `bench_wer_cer.py` in pure browser JavaScript because Python cannot execute natively in static GitHub Pages.
- **Fail-open reveals and reduced motion.** Rule: scope scroll-reveal hiding inside `@media (prefers-reduced-motion: no-preference)` and `html.js-ready` with a 2500 ms fail-open timeout, and render `0` running animations under `prefers-reduced-motion: reduce`. Why: keeps content readable if scripts stall and respects vestibular preferences. Scope: `site/styles.css`, `site/app.js`. Escape: none.
- **Geometric text rendering for Inter.** Rule: apply `body { text-rendering: geometricPrecision }` and `button, input, select, textarea { text-rendering: inherit }`. Why: prevents Linux Chromium from snapping Inter Variable glyph advances to whole pixels. Scope: `site/styles.css`. Escape: none.
- **Subpath-safe relative paths.** Rule: use `./` and `../` for all local links, scripts, fonts, and `./dist/index.js` imports. Why: GitHub Pages serves this repository at `/open-local-voice-runtime/`. Scope: `site/**/*.html`, `site/**/*.js`, `site/**/*.css`. Escape: canonical, Open Graph, and sitemap absolute `https://phil8-li.github.io/open-local-voice-runtime/...` URLs.
