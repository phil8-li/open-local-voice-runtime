# Changelog

Upgrade notes and the way back: [migration](docs/MIGRATION.md).

## 0.4.0

### Added

- **Uninterrupted view-independent recording sessions (Python & TypeScript):** `RecordingSession` / `SessionController` (`local_voice_runtime.session`, lazily exported from `local_voice_runtime`) and `createRecordingSession` (`@phil8-li/open-local-voice-runtime/session`, `dist/session.{js,d.ts}`) keep recording when views attach, detach, or disappear. Features monotonic snapshot-then-live sequences (`attach`/`detach`), an immutable destination `target`, 20 Hz headless `status()` / `on_status` with audio level (`0.0–1.0`), bounded persistent undelivered queues (`undelivered`, `retry_undelivered`, `take_undelivered`), explicit host-owned `suspend()` / `resume()`, automatic post-utterance review defaulting to `1,500 ms` with immediate commit delivery (`deliver_when="committed"`, optional `revise` callback or `deliver_when="reviewed"`), and shared Python/TypeScript parity fixtures (`fixtures/session-parity.json`).
- **Offline personal terms & display hints (Python & TypeScript):** `TermProfile` / `FileProfileStore` (`local_voice_runtime.profile`) and `createTermProfile` / `openTermProfile` (`@phil8-li/open-local-voice-runtime/profile`, `dist/profile.{js,d.ts}`) learn sound-similar corrections across Latin and 3,755 GB2312 Chinese characters after 2 distinct recordings, protect ordinary words via `seen()` and `"always"` vs `"evidence"` modes, weaken and suppress undone edits, rank up to 64 phrases / 1,024 code points for engine hints, isolate per-profile JSON state with `0600` atomic writes, `erase_all()`, and `track_context=False` opt-out (never storing audio or sentences), and learn display-only `DisplayHints` (`number_style`, `punctuation_style`, `pause_paragraphs`) without changing recognized text. Verified with `fixtures/profile-parity.json`, 250-step random cross-runtime parity, and `bench_profile.py`.
- **Evidence-based post-utterance reviewer & person-wins review locks:** `evidence_reviewer` and `compose_reviewers` (`local_voice_runtime.evidence`) require at least two corroborating signals across N-best `alternatives`, personal `terms`, and `context` (with context veto and all 15 `validate_review` guardrails). `ReviewController.lock()` / `createReviewController().lock()` (bounded at 4,096 FIFO entries, shared parity in `fixtures/review-lock-parity.json`) prevents late review results from overwriting text a person already edited, sent, left, or cancelled. `FasterWhisperEngine` adds opt-in N-best `alternatives > 0` (`LiveOptions.alternatives = 0` by default). Includes 9-way ablation and empirical ceiling harness (`bench_evidence.py`).
- **Incremental streaming engines & compact `sherpa-onnx` adapter:** `IncrementalEngine` / `StreamingDecoder` protocol in `contracts.py`, incremental delta/LRU decoder management in `EngineHost` (thread and process isolation), `LiveSession.flush()`, `LiveSession.level` / `on_level`, opt-in `LOW_LATENCY` preset, and `FinalTiming` / `PartialTiming` delay splits (`detector_wait_ms`, `queue_wait_ms`, `engine_time_ms`, `endpoint_wait_ms`). Added `SherpaOnnxEngine` (`local_voice_runtime.sherpa_onnx`, optional extra `pip install '.[sherpa]'`) supporting compact INT8 SenseVoice-Small, Streaming Zipformer bilingual zh-en (incremental + safe `tokens.txt`-filtered hotwords), and Streaming Paraformer bilingual zh-en (incremental).
- **Offline model readiness & atomic swap (`local_voice_runtime.models`):** `model_readiness`, `create_manifest`, `parse_manifest`, `serialize_manifest`, `manifest_digest`, `activate_model`, and `remove_unused` inspect local model directories without loading weights or touching the network, defend against path traversal, symlinks, FIFOs, and unlisted files, and swap model versions atomically with `fsync` + `os.replace` while keeping the previous active version intact on crash, full disk (`ENOSPC`), or corrupt manifests. Verified inside a Linux blocked-network namespace (`unshare -rn`).
- **Honest speech benchmarking extensions (`bench_live.py`, `bench_review.py`):** Separated single-language vs mixed-language (`by_language_type`), embedded English-in-Mandarin word accuracy (`embedded_words`), per-category (`clean`/`fast`/`hesitant`/`noise`) and entity recall (`numbers`/`amounts`/`dates`/`negation`/`proper_nouns`/`homophones`), delay breakdown, manifest SHA-256 checksums, and word-level review metrics with exact Clopper-Pearson one-sided 95% upper bounds (`damage_rate_per_2000_upper_95`).
- **Model-free full-flow examples & guides:** `examples/full_flow.py` and `examples/full_flow.mjs` (both runnable with `--demo` under zero network and no model weights), plus [docs/SESSIONS.md](docs/SESSIONS.md), [docs/PROFILES.md](docs/PROFILES.md), and [docs/MODELS.md](docs/MODELS.md).

### Verified

- Kept `dist/index.js` (`11,478 B`), `dist/pcm.js` (`2,105 B`), and `dist/display.js` (`9,049 B`) unchanged, `dist/review.js` (`8,407 B`) within its existing `8,516 B` gzip-9 budget, and `local_voice.py`, journal format v1, and all existing `LiveOptions` / `ReviewController` defaults backwards-compatible.
- Compared 5 compact local ASR candidates (`<= 228.5 MiB` on disk) on frozen public speech (LibriSpeech, FLEURS, ASCEND), measured incremental vs clip streaming speedups and trade-offs, measured real Zipformer hotword profile lift (`0/25 -> 5/25` missed rare words, `0` control regression), and verified `0` network calls under `unshare -rn`. Full met/missed tables are in [docs/PERFORMANCE.md](docs/PERFORMANCE.md).

## 0.3.0

### Added

- Optional post-utterance review layer in Python (`local_voice_runtime.review`, lazily exported from `local_voice_runtime`) and TypeScript (`@phil8-li/open-local-voice-runtime/review`, compiled to `dist/review.js` and `dist/review.d.ts`): deterministic 15-rule validator (`validate_review` / `validateReview`), offline `glossary_reviewer` / `glossaryReviewer`, `load_review_terms`, async `ReviewController` / `createReviewController` with timeout/supersede/cancel/undo/redo and text-free `stats()`, cross-runtime UTF-16/code-point helpers, CLI `--review-terms FILE` on `local-voice-live transcribe` and `stream`, model-free examples (`examples/review_live.py`, `examples/review_live.mjs`), and evaluation harness (`bench_review.py` + `fixtures/review-eval-corpus.json` + frozen `fixtures/review-glossary-default.json`). Recognized text is never modified.
- Windowed partial decoding (`LiveOptions.partial_full_s = 4`, configurable 0–30; `30` restores full-utterance partials) cutting repeated audio sent to the engine by **10.84x** on 20 s continuous speech while keeping partial count and full-utterance final accuracy unchanged, plus `partial_samples` / `final_samples` counters in `stats()` and explicit `partial_coverage` (`without_partial`, `first_word_never_matched`), `decode_audio`, and `partial_prefix_error` reporting in `bench_live.py`.
- Unified disconnect-safe TypeScript receiver (`createTranscriptReceiver`) built over a shared internal segment ledger for both `segmentIndex` and `segmentId` streams, supporting omitted `recordingId`, preserving confirmed finals across disconnects, listing open partials in `unconfirmed`, and reporting explicit `segment-overflow` errors while keeping all legacy exports unchanged (verified across 10,000 seeded disconnect/reconnect replays with 0 duplicates and 0 silent drops).
- PCM `area` resampling mode (`PcmNormalizer(..., mode="area")` and `createPcmNormalizer({ ..., mode: "area" })`) mixing channels before clamping via box average with Python/TypeScript bit-for-bit parity.
- Punctuation-spacing-only joiner (`join_punctuation` in Python, `joinPunctuation` in TypeScript) for pieces of one continuous utterance (`增长１０％` + `-5%` -> `增长１０％ -5%`, `12:` + `05` -> `12:05`, `3．` + `14` -> `3．14`) without altering characters.
- Optional audio-independent transcript display layer in TypeScript (`@phil8-li/open-local-voice-runtime/display`) and Python (`local_voice_runtime.display`, lazily exported from `local_voice_runtime`): `formatTranscriptDisplay` / `format_transcript_display`, bidirectional offset mapping (`mapRawToDisplay` / `mapDisplayToRaw`, `toCodePointOffset` / `toUtf16Offset` and Python equivalents), explicit ambiguity flags with candidate lists, locale modes (`preserve`, `zh`, `en`), honest `locatable: false` when timestamps are absent, and streaming committed-vs-partial projection (`createTranscriptDisplaySession` / `TranscriptDisplaySession`) with recording isolation and bounded `segmentIndex` + `collectText: false` memory.
- Synthetic display evaluation corpus (`fixtures/display-eval-corpus.json`, 345 handwritten annotated cases), baseline counterexample suites (`test_display_baseline.mjs`, `test_display_baseline.py`), unit/adversarial suites (`test_display.mjs`, `test_display.py`), and quantitative/parity/4-hour memory benchmark (`bench_display.py`, `test_bench_display.py`). Default `joinTranscript`, `join_transcript`, and committed event schemas are unchanged.
- Model-free 30-second Quick Start Step 1 in `README.md` with an OS compatibility matrix and automated clean-directory verification in `test_docs.py` and CI.

### Verified

- Partial text never becomes a committed result when a stream drops: checked with 10,000 seeded TypeScript streams and 4,000 Python `LiveCore` / `DecodeSession` / replay runs. Closed neighboring disconnect losses in `createTranscriptReceiver`.
- `bench_live.py` never counted a final as a first partial. Fixed hidden missing-partial reporting by adding `partial_coverage` (`without_partial`, `first_word_never_matched`) and `first_any_partial`.

## 0.2.1

### Fixed

- One Ctrl+C in a terminal also reaches the process of the engine. In the first moments of `stream`, while Python started there, it ended that process, and the text of all speech so far was lost with `process-died`: in 35 of 54 runs. Now the engine never hears it, on macOS and Linux. The class `EngineHost` with `isolation="process"` has the same protection.
- The second Ctrl+C of `stream` and each one of `transcribe` could come in the middle of a lock of the session. The command then waited forever, or ended with `RuntimeError: release unlocked lock`, in 2 of 460 runs on a busy computer. Now the key only leaves a mark, and the command stops at the next safe place.
- A request that the engine does not answer held the end for 5 seconds after the second Ctrl+C. It ends at once.
- Ctrl+C while the command closed the engine gave a Python error and left the journal open. If the end itself waits for something, another Ctrl+C after one second ends the process.

## 0.2.0

### Added

- `local_voice_runtime`: live sessions with partial text and fast finals on any engine that transcribes clips. Named gaps, retries, cancellation, a shared engine host with timeouts, and an optional process for the engine.
- A crash-safe journal and an optional audio spool. Both are off by default.
- Engines for Mandarin, English and mixed speech: Qwen3-ASR on Apple silicon, faster-whisper on any processor. Neural speech detection, with a fallback that needs no package.
- `PcmNormalizer` and `open_audio`: any rate from 8 to 192 kHz, 16-bit, 24-bit, 32-bit and float samples, RF64 and BW64, and repair of unfinished files.
- The command `local-voice-live` with `doctor`, `transcribe` and `stream`. The first Ctrl+C completes the text, and the second one stops at once. `--memory-mb` sets the largest model. `--on-engine-error gap` names an utterance that cannot be decoded and goes on. `stream --spool` keeps the audio without final text for the next run, and `--start-sample` names the audio that no run received. A second run with the same journal names the position where it goes on. Languages work in each spelling: `en-US`, `en_US`, `EN`, `English` or `Mandarin`.
- `WireEncoder`, which makes the lines for a receiver from the events of a session.
- `LongAudioSession.feed(start_sample=)` and `finish(end_sample=)`, for sources that count samples, and `LongAudioProgress.trailing_bytes`.
- TypeScript: `gap`, `resume` and `end` events, `gapSamples`, `stableText`, `joinTranscript`, and optional segment fields in `createLongAudioSession`.
- TypeScript: an `end` event with `segments` waits in `createLongAudioSession` for finals that it overtook. `startIndex` and `startSample` continue a session behind the commits that a host stored.
- TypeScript: `@phil8-li/open-local-voice-runtime/pcm`, which gives the same samples as the Python converter.
- `onOverflow` and `join` for `createHeadlessTranscriptConsumer`, `replayVoiceStreamEvents` and `replay_voice_stream_events`. Their results have `droppedSegments` when finals were refused: the text is then incomplete.
- `bench_live.py`, `bench_runtime.py` and `bench_web.mjs`, and the commands `npm run test:smoke`, `test:regression`, `test:integration`, `test:compatibility`, `test:performance`, `test:stress` and `test:soak`.
- Examples: `live.py`, `live_view.mjs` and `browser-capture/`.

### Fixed

- Finals in Chinese and Japanese join without a space, in `LongAudioProgress.text` and in `finalText`.
- `LongAudioSession` repeats fewer words at a forced cut. In a model with 650,987 words whose times move by up to 150 ms between two passes, it wrote 194 twice, where 0.1.0 wrote 5,904. [What can still happen](docs/LIMITATIONS.md#the-older-clip-tools).
- `LongAudioSession` no longer says `completed` when refused audio never came back, or when no audio arrived.
- A recording with lost audio can finish. Its gap stays visible.
- A release callback that raises no longer costs the finished text of a `DecodeSession`.
- `iter_wav_pcm(resample=True)` refuses rates below 4,000 Hz, which multiplied the audio by up to 16,000.
- `local-voice --language en-US` works. Error lines name a fix, and file names without their folders.
- A lone half of a surrogate pair becomes U+FFFD in every transcript, except in what `parseVoiceStreamEvent` and `createVoiceSession` return.
- `probeVoiceProviderCapabilities` treats `pocketsphinx_en_us` as the default engine and never reports hotwords or timestamps for it, as Python does.
- Event numbers of `-0` become `0`, as in Python. In `createLongAudioSession` this includes `levelDbfs` and word times.
- `bench_wer_cer.py` counts words with accents as whole words, loads a model once for each manifest, and names its `tokenizer_version`, now 2.

### Changed

- `dist/index.js` grew from 8,810 to 11,452 bytes with gzip.
- CI installs only packages whose hashes are in `requirements/ci.txt`, and never builds one from source. Its own wheel is installed by its hash too.

## 0.1.0

Offline WAV and PCM decoding with PocketSphinx, bounded streaming sessions, segmented long recordings, TypeScript event sessions and router, replay parity, error-rate evaluation.
