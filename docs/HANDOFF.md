# Open Local Voice Runtime handoff

The offline Python decoder (`local_voice.py`) and the TypeScript event parser/session runtime (`src/index.ts`) are independent and share an exact JSON wire event schema (`ready`, `transcript`, `end`, `error`) with optional `recordingId`, `detectedLanguage`, and `timestamps`. Call `parseVoiceStreamEvent` / `parse_voice_stream_event` on wire text, `createVoiceStreamTranscriptReducer({ recordingId })` / `VoiceStreamTranscriptReducer(recording_id=...)` for single-recording revision merging, `createVoiceSession({ recordingId })` / `createHeadlessTranscriptConsumer({ recordingId })` or `DecodeSession(..., recording_id=..., on_event=...)` for bounded streaming with single device release and single terminal notification, and `probe_capabilities` / `probeVoiceProviderCapabilities` for explicit provider capability probing.

## Start here

Read [requirements](REQUIREMENTS.md), [architecture](ARCHITECTURE.md), [quality report](QUALITY_REPORT.md), [testing guide](TESTING.md), and [roadmap](ROADMAP.md).

User outcome: in a Chinese-English code-switched utterance, the speaker sees live interim updates, corrects a proper noun, and stops — downstream receives the confirmed final text **once**. Aborting or cancelling discards buffered text and commits **zero** text. A late final from a previous recording never contaminates the next draft. External developers can reproduce this directly in a terminal with zero editor dependencies.

## Latest verification record

Compared against baseline `0f4ded03b5a046739e482e99fe9a247597bc002e` on Linux `x86_64`, Node `v24.23.0`, npm `11.21.3`, TypeScript `5.9.3`, Python `3.13.18` (Python 3.10 AST syntax checked). Zero new runtime dependencies.

- `npm run typecheck && npm test` — **22/22** Node tests (up from 17), including code-switched interim-to-final stop/abort, optional timestamps validation & defensive clones, explicit capability probing with default PocketSphinx Chinese guardrails, `replayVoiceStreamEvents`, and `createHeadlessTranscriptConsumer`; `git status --porcelain -- dist` clean.
- `python3 -m unittest -v` — **108/108** Python tests (up from 68): 85 in `test_voice.py` (streaming `on_event`, `stop()`/`abort()`, capability probing, `apply_hotwords`, Python wire parser/reducer/replay, `--capabilities` CLI), 24 in `test_bench_wer_cer.py` (`zh-en` MER, proper-noun recall, false insertions, 150-clip holdout, RAPL wraparound safety, manifest privacy scrubbing, latency & stress unit checks), and 10 in `test_examples.py` (cross-runtime parity, CLI consumer, headless consumers, disconnect / no-device / permission-denied fault demos, hygiene checks). Note: `test_voice.py` has 74 tests, `test_bench_wer_cer.py` has 24 tests, `test_examples.py` has 10 tests = **108 total**.
- `python3 -O examples/replay_parity.py --json` — **PASS** (`parity_ok: true`): feeds the exact same 38,400-byte 16 kHz mono s16le PCM track split into 120 odd-byte (319/321) chunks into Python `DecodeSession` and asserts exact JSON equality between Python `replay_voice_stream_events` and TypeScript `replayVoiceStreamEvents` for `stop()`, `abort()`, and `abort_after_event_index`, including stale `recordingId`, open-segment out-of-order lower revision, duplicate final, and post-`end` rejection.
- Clean-directory distribution check — packed `@phil8-li/open-local-voice-runtime` tarball (`15,789` B; `dist/` `44,880` B) installed in an isolated `/tmp` project, compiled strict TypeScript consumer (`--strict --exactOptionalPropertyTypes --noUncheckedIndexedAccess`), ran both legacy and new consumers plus all copied `examples/*.mjs` and `examples/*.py` (with standalone `local_voice.py`) and verified CLI exit-2 error paths.
- Extended offline benchmarks (see [QUALITY_REPORT.md](QUALITY_REPORT.md) for full tables):
  - Node 65,536 single drains: **6.87 ms → 3.59 ms** (**18.25M events/s**, 1.91× faster); queued heap delta **5.78 MB → 4.73 MB**.
  - Interleaved cold vs warm pipeline latency (`N=20`, `warmup=3`, in-process event boundaries): Python warm P95 first-text **0.029 ms**, stop-to-final **0.089 ms**, RTF **0.00018**; Node warm P95 first-text **0.024 ms**, stop-to-final **0.030 ms**.
  - 1,000 start/stop cycles: Python and Node both **0 leaks**, **0 duplicate final commits**, **0 surviving GC weakrefs** / `activeRecordings: 0`.
  - 30-minute (57.6 MB) segmented replay (6 × 300 s respecting `MAX_CLIP_BYTES = 9,600,000`): Python SHA-256 verified, peak queued **65,280 B ≤ 65,536 B**, tracemalloc 273.5 KiB → 2.0 KiB post-GC, CPU 3,248 ms, RAPL `unavailable`; Node 18,900 events / 900 finals, peak buffered **256 events / 34,552 B**, `activeRecordingsAfter: 0`.
  - 150-clip synthetic holdout (`seed=20260401`, 50 EN / 50 ZH / 50 ZH-EN, `sample_origin: "synthetic"`): real 16-bit PCM RMS VAD + `apply_hotwords()` lexicon biasing reduced worst-group `zh-en` MER 21.78% → 1.49% (-93.2% rel.), raised overall proper-noun recall 24.4% → 93.0%, and reduced silence hallucinations 26.2% → 0.0%.

## Integration cautions, migration, rollback, and unverified checks

- **Migration (100% additive):** All new exports, `DecodeSession` kwargs (`recording_id`, `on_event`, `emit_interim`, `hotwords`), `timestamps` wire field, and capability probes are strictly optional. Existing `0f4ded0` consumers work unchanged with zero extra `hyp()` calls when `on_event` is omitted.
- **Rollback:** Pin `0f4ded03b5a046739e482e99fe9a247597bc002e` (or `git revert` the merge commits); no on-disk state or wire-protocol breaking changes exist.
- **Default PocketSphinx guardrail:** `probe_capabilities(None)` and `probeVoiceProviderCapabilities(null)` explicitly mark `zh`, `zh-CN`, and `zh-en` as `unavailable` (and reject/override any default PocketSphinx descriptor claiming Chinese).
- **Unverified locally (explicitly marked):** Neither `pip` nor `pocketsphinx` nor Mandarin/bilingual acoustic models nor physical microphones nor readable RAPL counters exist on this host. CI installs the built Python wheel with `pocketsphinx` on synthetic silence, runs Python 3.10 & 3.12 with Node 24, and executes clean-directory cross-runtime parity checks. Real multi-language acoustic WER/CER/MER and live acoustic latency require local licensed corpora and plugged-in offline models via `bench_wer_cer.py --manifest ... --recognizer module:factory`.

## Related library

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.
