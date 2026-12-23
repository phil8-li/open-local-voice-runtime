# Open Local Voice Runtime handoff

## State of 0.2.0

New: the live runtime in `local_voice_runtime/`, the command `local-voice-live`, `gap` and `end` events, the `./pcm` entry, hashed installs in CI. Everything of 0.1.0 still works: [migration](MIGRATION.md).

Read in this order: [architecture](ARCHITECTURE.md) for the invariants, [API](API.md), [tests](TESTING.md), then the module you change.

| To change | Edit | Then run |
| --- | --- | --- |
| When a partial, final or cut happens | `local_voice_runtime/core.py` | `python -m unittest test_live_core` |
| Threads, buffer, callbacks | `live.py`, `host.py` | `test_live_session`, `test_engine_host` |
| Files on disk | `journal.py` | `test_journal`. A new format needs a new version number |
| The filter | `audio.py` **and** `src/pcm.ts` | `test_audio`, `test_pcm.mjs`. Both must match `fixtures/resample-vectors.json` |
| Join rule | `join_transcript`, its copy in `local_voice.py`, and `joinTranscript` | `test.mjs`, `test_long_audio` |
| Event fields | `to_wire` in `contracts.py` **and** `src/index.ts` | `npm run test:compatibility` |
| An engine | `engines.py`, `mlx_qwen.py` | `test_engines`, then `bench_live.py` with real speech |

**Release.** Merge, then run in this order:

1. `npm run test:regression`, on every supported Python and Node.
2. `node site/aeo-gen.mjs --set pythonTests=N --set typescriptTests=N`, with the counts that the tests printed.
3. Commit. Then `node site/aeo-gen.mjs --set pinnedSha=<full SHA of that commit>`, and commit the new pin.

**Traps.**

- `mlx-audio` is pinned to one version, because the engine uses some of its private methods. It checks them at load.
- V8 14.6 (Node 26) does not match characters above U+FFFF before `$` in a regular expression. `joinTranscript` tests the last character by itself.
- PocketSphinx has ready builds for Python 3.11 and 3.13 only. CI refuses source builds, since their build tools would arrive without hashes.
- The comparison with 0.1.0 reads that build from Git history. A shallow clone skips it; CI fetches everything.

**Open.** Real devices, 4 and 8 hours at real speed, energy: [limitations](LIMITATIONS.md) and the [device protocol](DEVICE_PROTOCOL.md).

## Record of 0.1.0

The rest of this page describes the clip tools and the TypeScript sessions, with their measurements on another machine.

The offline Python decoder (`local_voice.py`) and the TypeScript event parser/session runtime (`src/index.ts`) are independent and share an exact JSON wire event schema (`ready`, `transcript`, `end`, `error`) with optional `recordingId`, `detectedLanguage`, and `timestamps`. Call `parseVoiceStreamEvent` / `parse_voice_stream_event` on wire text, `createVoiceStreamTranscriptReducer({ recordingId })` / `VoiceStreamTranscriptReducer(recording_id=...)` for single-recording revision merging, `createVoiceSession({ recordingId })` / `createHeadlessTranscriptConsumer({ recordingId })` or `DecodeSession(..., recording_id=..., on_event=...)` for bounded streaming with single device release and single terminal notification, and `probe_capabilities` / `probeVoiceProviderCapabilities` for explicit provider capability probing.

## Start here

Read [requirements](REQUIREMENTS.md), [architecture](ARCHITECTURE.md), [quality report](QUALITY_REPORT.md), [testing guide](TESTING.md), and [roadmap](ROADMAP.md).

User outcome: in a Chinese-English code-switched utterance, the speaker sees live interim updates, corrects a proper noun, and stops — downstream receives the confirmed final text **once**. Aborting or cancelling discards buffered text and commits **zero** text. A late final from a previous recording never contaminates the next draft. External developers can reproduce this directly in a terminal with zero editor dependencies.

## Long recordings

The five-minute guard still applies to `transcribe()` and the default `DecodeSession`. At baseline `0964fd6`, 119/120/121 and 299/300 s passed with a deterministic engine; 301 s failed with “Expected complete PCM samples up to five minutes” / “Audio stream exceeded max_bytes limit (9600000)”. There was no two-minute cutoff. At 300 s the legacy reader delivered one 9,600,000-byte buffer. The old event session ignored segment 4,097 with `segment-limit` after 4,096 distinct opaque IDs. Use the new opt-in [session contracts](API.md#longer-recordings-with-longaudiosession), not a higher lifetime identifier cap.

**Reproduction:** [test guide](TESTING.md#long-audio). Linux x86-64, AMD EPYC 7B13 (32 cores, 64 vCPUs), 117.9 GiB RAM, Python 3.13.18, PocketSphinx 5.1.1, faster-whisper 1.2.1, CTranslate2 4.9.3 CPU INT8, Edge TTS 7.4.2, Node 24.23.0, npm 11.21.3, TypeScript 5.9.3. Tests ran concurrently on a shared host. Timings are observations, not isolated speedups. Offline recordings are synthetic, not microphone capture. No audio, labels or hypotheses are shipped.

**Transport, not ASR:** 119/120/121/299/300/301/600/1,800/3,600/7,200 s ended at the expected sample with a deterministic sink, 30 s windows and 1 s context. `tracemalloc` peaks at 5/10/30/60/120 min were 2,979,175 / 2,981,823 / 2,998,442 / 3,004,818 / 3,005,514 bytes, excluding a model, caller-held audio and collected text. This bound depends on `collect_text=False` and a streaming sink. The model-independent five-second-cap tests separately cover forced rotation during non-stop speech. The TypeScript indexed path accepted all 7,200 ordered one-second finals even with a one-entry reorder window and rejected replays. In a 119 s real acoustic probe both PocketSphinx profiles and Whisper base had zero word midpoints in the 32 s digital silence. That is not a guarantee for background noise.

**Injected failures:** With a five-second cap and real first-pass PocketSphinx on synthetic English, replaying a 1 s or 30 s source backlog from sample 80,000 reached 96,000 or 560,000 respectively. A timeout on the second call resumed to 192,000. A permission error there kept the prefix, reported `[80000,192000)` missing and never completed. Cancel discarded the pending second, rejected new input and cleared text. Stopping one second after the first commit drained through sample 96,000. A host sent three real finals in reverse to the indexed Node session; it emitted `0,1,2` exactly once, ignored the duplicate and reconstructed the same text. Disconnections were simulated by withholding source samples, not real network outages; authentication, recording IDs, physical devices and account revocation are host-owned.

**Acoustic quality:** Raw output, no rewriting. Each class contains 100 distinct synthesized prompts (two voices; 50 clean, 25 white and 25 pink at +15 dB SNR). Exact entity recall preserves the written numeral form. Language is fixed for English and Mandarin in isolation, auto for mixed. Separate tests reuse this bank in longer playlists, with overlaps, nominal seam probes, 32 s silence and one unique final per duration. Word midpoint assignment and label spelling differences can raise error rates. No run establishes real-world accuracy or reliable 98% entity recall.

| Isolated clips | Error | Proper noun recall | Number recall |
| --- | ---: | ---: | ---: |
| PocketSphinx English | 58.24% WER | 29% | 0% |
| PocketSphinx fast English | 65.14% WER | 28% | 0% |
| Whisper base English | 4.46% WER | 81% | 100% |
| Whisper base Mandarin | 36.69% CER | 10% | 96.67% |
| Whisper base mixed | 47.09% MER | 12.5% | 83.33% |

**Five-minute control:** One-shot English WER was 63.59% (RTF 0.219, peak 243,260 KiB) vs 64.83% segmented default (0.572, 150,408 KiB) and 70.69% segmented fast (0.154, 143,392 KiB). Those WERs use the whole recording, not per-utterance timestamp attribution. On a trilingual recording, Whisper base auto with previous-text feedback repeated errors across windows (184.59% CER, 168.38% MER); removing feedback gave 66.23% and 56.36%. A 1.1 repetition penalty made the latter scores worse (75.08% and 69.07%). Default to acoustic overlap only. Whisper small on the same recording improved CER/MER to 40.00%/22.68% but worsened English WER from 34.97% to 72.13% and RTF from 0.117 to 0.347. The base and small comparison used four threads, VAD, beam 1; no language-specific routing by reference labels.

**Language-specific comparison, 300 s each:** Whisper base with four threads gave 4.26% WER on English (`en`), 41.14% CER on Mandarin (`zh`) and 50.13% MER on mixed speech (auto), RTF 0.058/0.099/0.109 respectively. These dedicated playlists differ from the trilingual playlist. All three committed exactly 4,800,000 samples. Specifying a known language is useful; do not assume detection works equally well when the dominant language changes.

### Real file runs through 120 minutes

Both profiles below covered the entire input once in all ten runs: zero missing samples, duplicate commits, overlapping commits or missing tails. PocketSphinx fast (PS) used the English series; multilingual Whisper base used a different trilingual series, auto language, four CPU threads, INT8 and VAD. These are not matched accuracy comparisons. Both used 30 s windows including 1 s acoustic context. RTF = total file wall time / duration; MiB = process peak RSS including scoring client and manifest. Errors are raw, micro-averaged per attributed utterance. Tail Δ is one final phrase's WER (PS) or MER (Whisper) minus its standalone score, in percentage points. A zero delta does **not** mean no errors.

| Seconds | PS fast RTF / MiB | EN WER | Tail Δ pp | Whisper base RTF / MiB | WER / CER / MER | Tail Δ pp |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 119 | 0.108 / 135.2 | 66.1% | +20.0 | 0.111 / 407.8 | 43.1% / 52.9% / 60.9% | -28.6 |
| 120 | 0.153 / 137.5 | 66.1% | 0.0 | 0.130 / 402.4 | 43.1% / 52.9% / 54.8% | -28.6 |
| 121 | 0.173 / 133.8 | 65.6% | 0.0 | 0.102 / 403.2 | 43.1% / 52.9% / 56.7% | 0.0 |
| 299 | 0.161 / 139.3 | 71.0% | 0.0 | 0.103 / 419.9 | 42.1% / 56.7% / 56.7% | +85.7 |
| 300 | 0.154 / 140.0 | 71.0% | 0.0 | 0.117 / 419.7 | 35.0% / 66.2% / 56.4% | +42.9 |
| 301 | 0.197 / 137.2 | 70.9% | 0.0 | 0.103 / 420.9 | 38.3% / 56.7% / 58.3% | +85.7 |
| 600 | 0.176 / 140.9 | 76.9% | 0.0 | 0.120 / 426.9 | 28.6% / 62.5% / 55.0% | -28.6 |
| 1,800 | 0.133 / 141.1 | 78.1% | +40.0 | 0.122 / 448.7 | 30.0% / 60.8% / 67.0% | +42.9 |
| 3,600 | 0.137 / 141.8 | 77.8% | -40.0 | 0.112 / 452.4 | 34.9% / 63.2% / 65.6% | 0.0 |
| 7,200 | 0.110 / 141.0 | 77.8% | 0.0 | 0.087 / 454.5 | 32.2% / 64.1% / 64.5% | -28.6 |

At 7,200 s, the 115,200,000 samples spanned 259 PS / 258 Whisper commits. PS took 794.0 s (0.7 s model construction, 0.3 s read, 788.9 s inference, 4.0 s other); Whisper took 624.6 s (1.1 s construction, 0.3 s read, 619.3 s inference, 3.9 s other). PS WER by third was 78.4/77.6/77.3%, 76.4% within ±5 s of actual seams. Whisper WER by third was 33.4/30.6/32.7%, CER 59.5/68.0/64.7%, MER 68.0/60.5/65.2%; near seams these were 37.2/67.4/76.8%. Exact noun/number recall was 23.5/0% PS and 26.1/65.7% Whisper. Final-phrase errors remained at 20.0% PS and 14.3% Whisper. The 0.25 file RTF target held for these profiles, but not default PS, and the 98% entity and ≤+2 pp tail drift targets did **not** hold across conditions.

### Paced streaming is a different measurement

PocketSphinx `DecodeSession` received a genuine 300 s English WAV at 1× monotonic deadlines, including silence; a decoder probe observed changed partials before finalization. Each stream processed 9,600,000 bytes without dropped chunks. The two frame sizes yielded 11,825 and 2,427 speech-frame lag samples respectively. Lag is the age of the most recent changed partial's lexical end, not a guarantee that the words are correct. It can exceed 32 s on return from silence. A WAV can hold backlog and replay; a live capture device may not.

| Search, frame | First partial | Lag p95 | Scheduled stop to final | Whole WER |
| --- | ---: | ---: | ---: | ---: |
| Default, 20 ms | 367 ms | 711 ms | 19.882 s | 63.41% |
| Default, 100 ms | 442 ms | 718 ms | 19.755 s | 63.59% |
| Fast, 20 ms | 342 ms | 653 ms | 0.014 s | 73.71% |
| Fast, 100 ms | 411 ms | 626 ms | 0.020 s | 72.65% |

Each row has **one** start and stop. An earlier default run under heavier contention took 35.208/35.543 s to finalize; neither default run met the 1 s target. Fast first-pass search traded about 9–10 WER percentage points for latency. In 100 independent warm short sessions per profile, first-partial/stop p95 was 459/985 ms (default) and 342/34 ms (fast). Separately, 100 consecutive unpaced start/cancel cycles per profile left no open WAV tracks, retained decoder objects or buffered audio. The synchronous 30 s `LongAudioSession` comparison had no incremental partials and stopped in 11.278 s default or 1.635 s fast; do not present it as the low-latency path.

### Verification notes

All original offline and paced runs began before the subsequent reentrant sink fix (`8bc4f02`). The acoustic benchmark sinks never interrupted from inside a callback. The fix stages the cursor before callback delivery, so a synchronous pause cannot duplicate the segment. Afterward all seven injected faults and 119 s controls for both first-pass English PocketSphinx and trilingual Whisper were repeated; coverage, detailed scores and tail matched the earlier controls. Python tests cover both full and short final reentrancy. Tests also verify cancellation and rollback on sink failure. The legacy `DecodeSession` pacing path did not use this callback.

After merging upstream `origin/main` (`5927b30`: revisioned streaming `on_event`, capability probing, replay parity, headless consumer, fault scenarios, holdout & stress harnesses), all 27 Node tests, all 131 Python tests (`test_voice.py`, `test_bench_wer_cer.py`, `test_long_audio.py`, `test_examples.py`), all 8 standalone examples (`examples/*`), site/AEO checks, clean-directory npm tarball and Python wheel installs, and post-merge 119 s PocketSphinx-fast + Whisper-base parity checks passed with exact transport, score, and tail agreement.

### Prior verification record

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

- **Migration (100% additive):** All new exports, `DecodeSession` kwargs (`recording_id`, `on_event`, `emit_interim`, `hotwords`, opt-in `partial()`), `timestamps` wire field, capability probes, `LongAudioSession` / `iter_wav_pcm` / `transcribe_long_audio`, and `createLongAudioSession` are strictly optional. Existing `0f4ded0` consumers work unchanged with zero extra `hyp()` calls when `on_event` is omitted.
- **Rollback:** Pin `0f4ded03b5a046739e482e99fe9a247597bc002e` (or `git revert` the merge commits); no on-disk state or wire-protocol breaking changes exist.
- **Default PocketSphinx guardrail:** `probe_capabilities(None)` and `probeVoiceProviderCapabilities(null)` explicitly mark `zh`, `zh-CN`, and `zh-en` as `unavailable` (and reject/override any default PocketSphinx descriptor claiming Chinese).
- **Session cautions:** Callers choose fresh, unique recording IDs; terminal registrations are removed, not tombstoned. Keep the session if you need to drain already queued revisions after `end` or `error`. Never treat routing as authentication. `stats()` deliberately omits transcript content. Python sessions are single-owner; callbacks are detached at teardown, and `discard_error()` detaches a stored traceback.
- **Unverified checks:** Clean wheel installation with PocketSphinx and a 301 s synthetic silence CLI test passed in the long-audio work. Physical capture devices, OS permission handling, readable RAPL counters, and device-stratified accuracy on human speech remain unverified; all acoustic observations above apply only to the generated synthetic test bank. Real multi-language acoustic WER/CER/MER on human speech requires external licensed corpora via `bench_wer_cer.py --manifest ... --recognizer module:factory`.

## Related library

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.
