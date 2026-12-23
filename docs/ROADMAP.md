# Roadmap

## Done in 0.2.0

Live sessions with partial text, neural speech detection, local Mandarin, English and mixed-speech engines, a crash-safe journal, named gaps, and exact resampling in Python and TypeScript.

## Next, when someone needs it

- Results of the [device protocol](DEVICE_PROTOCOL.md) from real microphones.
- A native streaming engine for a faster first partial. The `Engine` protocol would need an incremental form.
- Word times for engines without them, and speaker labels, as separate steps after a commit.

Each needs a second real user or a measured gain first. The sections below are the record of 0.1.0.

## P0 · Before integrating a change (Complete)

Test silence, odd sample counts, wrong sample rates, truncated headers, duplicate finals, out-of-order revisions, and stale `recordingId` isolation. Verify whole WAV and PCM chunks separately.

- **Verified:** Python (`local_voice.py`, `test_voice.py`) and TypeScript (`src/index.ts`, `test.mjs`) enforce strict single-pass RIFF/PCM validation, split-sample odd-byte carryover, UTF-8 wire/text byte caps (`65,536` / `32,768`), optional `timestamps` bounds, monotonic revision locks, and cross-recording isolation.

## P1 · Streaming sessions, parity, capability probing & standalone consumers (Complete)

Add bounded streaming sessions with backpressure, single device release, single terminal notification, interim-to-final stop/abort parity, explicit optional capability probing, and terminal-reproducible examples without editor dependencies.

- **Verified:**
  - `DecodeSession` supports optional `recording_id`, `on_event`, `emit_interim`, `hotwords`, `stop()`, and `abort()`, matching TypeScript `createVoiceSession`, `createHeadlessTranscriptConsumer`, and `replayVoiceStreamEvents` byte-for-byte on the same odd-chunk 16 kHz PCM track (`examples/replay_parity.{py,mjs}`).
  - Optional provider capability probing (`probe_capabilities`, `probeVoiceProviderCapabilities`, `local-voice --capabilities`) explicitly marks unavailable capabilities with reasons and enforces that default PocketSphinx US English never claims Chinese (`zh`/`zh-CN`/`zh-en`) support.
  - Standalone terminal examples cover CLI transcription (`examples/cli_transcribe.py`), headless stream consumption (`examples/headless_stream.{py,mjs}`), and three runnable fault/recovery paths (`disconnect`, `no-device`, `permission-denied` in `examples/fault_scenarios.{py,mjs}`).
  - Stress suites verify interleaved cold vs warm pipeline latency, 1,000 start/stop cycles (0 leaks, 0 duplicate final commits), and 30-minute (57.6 MB) segmented continuous replay obeying `MAX_CLIP_BYTES = 9,600,000`.

## P2 · Follow-up work (Real acoustic corpora & live device verification)

Compare real English WER, Mandarin CER, and code-switched `zh-en` MER on licensed external fixtures by physical device and noise level, and measure live acoustic end-to-end latency.

- **Implemented harness (`bench_wer_cer.py`):** Fixed normalization/tokenization for `en` (WER), `zh` (CER), and `zh-en` (MER), proper-noun recall, false insertions / silence hallucinations, 150-clip synthetic holdout pipeline evaluation (`--holdout`), privacy-preserving `--manifest` evaluation for external licensed corpora (`sample_origin: "real" | "synthetic"`), and full offline quality report ([QUALITY_REPORT.md](QUALITY_REPORT.md)).
- **Remaining unverified items (explicit):**
  - Real acoustic WER/CER/MER across English, Mandarin, and code-switched speech requires licensed external corpora and local offline acoustic models (default PocketSphinx ships US English only).
  - Live acoustic warm-state latency (first voiced sample → first text, stop → final, RTF) and hardware energy/mic capture require physical audio hardware, OS permission APIs, and an installed offline recognizer.
