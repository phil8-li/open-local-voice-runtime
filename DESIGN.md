---
name: Open Local Voice Runtime Landing Page
version: "0.4.0"
tokens:
  colors:
    light: "#f0f3f7"
    cut-beam: "rgba(240, 243, 247, 0.14)"
    cut-beam-core: "rgba(240, 243, 247, 0.22)"
    cut-beam-soft: "rgba(240, 243, 247, 0.05)"
    cut-edge: "rgba(240, 243, 247, 0.34)"
    cut-ink: "rgba(240, 243, 247, 0.62)"
    cut-shade: "rgba(8, 8, 8, 0.86)"
    cut-glow: "rgba(240, 243, 247, 0.18)"
    status-stop: "#7f2f24"
    status-keep: "#1b4d3e"
    paper: "#ffffff"
    paper-soft: "#f5f5f5"
    ink: "#0e1a20"
    ink-2: "rgba(14, 26, 32, 0.72)"
    ink-3: "rgba(14, 26, 32, 0.66)"
    rule: "rgba(14, 26, 32, 0.08)"
    rule-strong: "rgba(14, 26, 32, 0.14)"
    stage: "#080808"
    stage-raised: "#161616"
    on-stage: "#fafafa"
    on-stage-2: "rgba(255, 255, 255, 0.76)"
    on-stage-3: "rgba(255, 255, 255, 0.6)"
    stage-rule: "rgba(255, 255, 255, 0.1)"
    stage-rule-strong: "rgba(255, 255, 255, 0.24)"
    focus: "#1d4ed8"
    focus-on-stage: "#fafafa"
  typography:
    font-sans: "\"Instrument Sans\", ui-sans-serif, system-ui, sans-serif"
    font-mono: "\"Fragment Mono\", ui-monospace, monospace"
    text-hero: "clamp(2.5rem, 5.6vw, 5.25rem)"
    text-close: "clamp(2.75rem, 8vw, 8rem)"
    text-section: "clamp(2rem, 4.5vw, 3.75rem)"
    text-value: "clamp(1.75rem, 3.2vw, 2.75rem)"
    text-lead: "1.125rem"
    text-body: "1rem"
    text-meta: "0.875rem"
  spacing:
    w-thought: "800px"
    w-rows: "980px"
    w-proof: "1040px"
    w-wide: "1200px"
    gutter: "clamp(20px, 5vw, 64px)"
    chapter: "clamp(80px, 10vw, 144px)"
    thought-gap: "clamp(32px, 4vw, 56px)"
    nav-h: "max(56px, 3.5rem)"
  rounded:
    radius-control: "10px"
    radius-code: "12px"
    radius-stage: "clamp(14px, 1.8vw, 24px)"
  motion:
    ease-out: "cubic-bezier(0.16, 1, 0.3, 1)"
    ease-in-out: "cubic-bezier(0.65, 0, 0.35, 1)"
  texture:
    grain-paper: "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='200' height='200'%3E%3Cfilter id='n' x='0' y='0' width='100%25' height='100%25'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.7' numOctaves='2' seed='7' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 .12 0 0 0 -.0495'/%3E%3C/filter%3E%3Crect width='200' height='200' filter='url%28%23n%29'/%3E%3C/svg%3E\")"
    grain-stage: "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='200' height='200'%3E%3Cfilter id='n' x='0' y='0' width='100%25' height='100%25'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.7' numOctaves='2' seed='7' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 1 0 0 0 0 1 0 0 0 0 1 .17 0 0 0 -.0765'/%3E%3C/filter%3E%3Crect width='200' height='200' filter='url%28%23n%29'/%3E%3C/svg%3E\")"
---

# Open Local Voice Runtime

The page follows a six-beat sequence: obsidian bookends around four centered chapters that alternate between white paper and soft gray paper. Every chapter opens with one centered thought (at most two short sentences) over one wider proof.

## Hero and last frame

- **Hero (the cut between takes).** On deep obsidian (`#080808`), a single full-bleed narrow strip of cool studio light (`#f0f3f7`) crosses the frame behind two left-aligned transcript lines. “Go backward” (take A, cancelled) stops abruptly at a straight vertical cut whose right side falls into shadow. “Go forward ten meters.” (take B, open) crosses past the cut and stays readable to its end. There is no microphone, audio playback, waveform or card frame. Clicking **Send the late result** runs the real `createRecordingRouter` from `./dist/index.js` on a labeled sample event from take A; a one-shot light sweep stops at the cut, draft B stays unchanged, and the router’s `recording-mismatch` reason appears beside the cut.
- **Last frame (wall-sized margin cut).** As the paper sections lift off the sticky obsidian footer, all ambient light falls away except the second line (“Go forward ten meters.”) at wall scale and the straight vertical cut standing at its left margin. Only `.footer-light` moves (40 px on scroll). The lower band stays quiet so the closing line and **Copy session example** action read clearly.

## Middle chapters and `/compare/`

- **Story (`#story`, white).** The single pinned chapter steps through three static states of the same two-track transcript: take A cancelled, take B open, and late result ignored. Take A and the vertical cut stay at the same coordinates across all three states, and draft B shares one baseline. Under reduced motion, short viewports, print or without JavaScript, all three states stack in order.
- **Demo (`#demo`, soft paper).** Four centered controls (`late`, `repeat`, `correct`, `rate`) drive one white `.paper-frame` readout powered by the real router, showing the incoming sample event, draft B and the router’s decision, plus the exact JSON event to copy. The word error rate case computes word edit distance on the lowercase English substitution fixture from `test_bench_wer_cer.py`.
- **Start (`#start`, white).** Twin aligned columns cover the independent Python (speech-to-text, pinned commit checkout ending with `python examples/live.py --demo`) and TypeScript (transcript sessions, pinned tarball plus `session.mts`) paths, noting that real recording requires a separate speech model.
- **Facts (`#compatibility`, soft paper).** Four value-first facts separated by hairlines (`3.10+`, `3`, `0`, `None`), with test totals in `.facts-source`, one plain adoption-limit line, links to compatibility and `/compare/`, and `#contribute`.
- **Comparison (`/compare/`).** Generated by `site/aeo-gen.mjs` using the shared centered `.doc` title and lead, left-aligned reading column, horizontally scrollable `.table` with sticky row headers on phones, and compact obsidian `.end` footer.

## Rules and verification

- Use Instrument Sans for display and prose and Fragment Mono (with ligatures disabled on code and status text) for technical labels and snippets. Both fonts are self-hosted under `site/fonts/` (SIL OFL 1.1).
- Keep every raw color inside the single `:root` block between `TOKENS:START` and `TOKENS:END` in `site/styles.css`. `site/check.mjs` enforces 1:1 parity with the YAML frontmatter above. Update tokens with `tokens-to-design.mjs --shape nested`.
- `site/family-motion.js` is the unmodified shared v4 runtime (sticky hero cover, single pinned story, scroll reveals, copy helper, tab group events, footer fold dismissal and focus visibility). All interactive buttons start `disabled` in HTML and are enabled once their script is ready.
- Use relative links and assets so `site/stage.mjs` publishes the allowlisted static files and compiled `dist/` under `/open-local-voice-runtime/` without altering the published npm or Python packages.
