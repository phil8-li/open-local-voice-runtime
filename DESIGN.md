---
name: Open Local Voice Runtime Landing Page
version: "0.2.1"
tokens:
  colors:
    light: "#ff3b3b"
    light-2: "#ff3b3b"
    light-at: "50% 60%"
    light-2-at: "50% 60%"
    paper: "#ffffff"
    paper-raised: "#f5f5f5"
    ink: "#0e1a20"
    ink-2: "rgba(14, 26, 32, 0.72)"
    ink-3: "rgba(14, 26, 32, 0.62)"
    rule: "rgba(12, 16, 20, 0.08)"
    rule-strong: "rgba(14, 26, 32, 0.14)"
    stage: "#050505"
    stage-section: "#080808"
    stage-raised: "#121212"
    on-stage: "#fafafa"
    on-stage-2: "rgba(255, 255, 255, 0.82)"
    on-stage-3: "rgba(255, 255, 255, 0.6)"
    stage-rule: "rgba(255, 255, 255, 0.1)"
    stage-rule-strong: "rgba(255, 255, 255, 0.2)"
    focus: "#1d4ed8"
    focus-on-stage: "#fafafa"
  typography:
    font-sans: "\"Instrument Sans\", ui-sans-serif, system-ui, sans-serif"
    font-mono: "\"Fragment Mono\", ui-monospace, monospace"
    text-poster: "clamp(2.75rem, 5.5vw, 4.5rem)"
    text-section: "clamp(2rem, 4.5vw, 3.75rem)"
    text-value: "clamp(1.0625rem, 1.5vw, 1.375rem)"
    text-lead: "1.125rem"
    text-body: "1rem"
    text-meta: "0.875rem"
  spacing:
    wrap: "1184px"
    gutter: "clamp(20px, 5vw, 64px)"
    section: "clamp(72px, 10vw, 152px)"
    nav-h: "56px"
  rounded:
    radius-control: "10px"
    radius-code: "12px"
    radius-frame: "clamp(16px, 3vw, 32px)"
    radius-frame-super: "clamp(40px, 9vw, 128px)"
  motion:
    ease-out: "cubic-bezier(0.16, 1, 0.3, 1)"
    ease-in-out: "cubic-bezier(0.65, 0, 0.35, 1)"
  texture:
    grain-paper: "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='200' height='200'%3E%3Cfilter id='n' x='0' y='0' width='100%25' height='100%25'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.7' numOctaves='2' seed='7' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 .12 0 0 0 -.0495'/%3E%3C/filter%3E%3Crect width='200' height='200' filter='url%28%23n%29'/%3E%3C/svg%3E\")"
    grain-stage: "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='200' height='200'%3E%3Cfilter id='n' x='0' y='0' width='100%25' height='100%25'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.7' numOctaves='2' seed='7' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 1 0 0 0 0 1 0 0 0 0 1 .17 0 0 0 -.0765'/%3E%3C/filter%3E%3Crect width='200' height='200' filter='url%28%23n%29'/%3E%3C/svg%3E\")"
---

# Open Local Voice Runtime

The opening frame places a draft inside a ring of sound on obsidian. Red marks the cancelled take on the left; white marks the live one. The break between them faces the reader. A late event travels to that break, but cannot rewrite the sentence. On phones the ring opens into a shallow arc below the sentence. The last frame unrolls the same sound into a single white track. The red fragment ends outside the reading margin.

## Source and behavior

- The two waveforms share 96 RMS measurements from a fixed 16 kHz synthetic reading of “Go forward ten meters.” Only the envelope ships. The recipe and samples live in `site/aeo-gen.mjs`, which writes both shapes into static HTML.
- Sample events go through `createRecordingRouter` from the published `./dist/index.js`. The word error example repeats the English substitution fixture from `test_bench_wer_cer.py`. No microphone, audio playback, model or transcript upload is involved.
- `site/family-motion.js` handles the cover, tilt, index, copy buttons and keyboard focus. Reduced motion leaves the scene still. With scripts off or the runtime missing, the draft, sample result, examples and links are already on the page.

## Layout

- The middle is white paper with an ink accent. A single dark frame holds all four examples so the event, draft and decision stay in the same places. Instructions, limits and project facts sit on paper, separated by hairlines. The comparison page uses the same text layout.
- Use Instrument Sans for titles and prose, Fragment Mono for data and code. Self-host both fonts. Keep colors inside the first `:root` block in `site/styles.css`; `site/check.mjs` checks that every token matches the frontmatter above.
- Size scenes against both container axes. Keep the sentence facing the reader. Do not move a caret or play a looping animation.
- Use relative links and assets. `site/stage.mjs` publishes the allowlisted site files and the compiled runtime under `/open-local-voice-runtime/` without changing the package.
