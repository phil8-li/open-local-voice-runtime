# Open Local Voice Runtime handoff

The offline Python decoder (`local_voice.py`) and the TypeScript event parser/session runtime (`src/index.ts`) are independent. Call `parseVoiceStreamEvent` on wire text, `createVoiceStreamTranscriptReducer({ recordingId })` for single-recording revision merging, or `createVoiceSession({ recordingId })` for recording-isolated sessions with backpressure, single device release, and single terminal notification. Cross-recording isolation on a shared transport requires configuring unique `recordingId` values per recording (and tagging wire events with that `recordingId`); omitting `recordingId` preserves legacy single-stream behavior.

## Start here

Read [requirements](REQUIREMENTS.md), [architecture](ARCHITECTURE.md), and [roadmap](ROADMAP.md).

User outcome: a speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Long recordings

The five-minute guard still applies to `transcribe()` and the default `DecodeSession`. At baseline `0964fd6`, 119/120/121 and 299/300 s passed with a deterministic engine; 301 s failed with “Expected complete PCM samples up to five minutes” / “Audio stream exceeded max_bytes limit (9600000)”. There was no two-minute cutoff. At 300 s the legacy reader delivered one 9,600,000-byte buffer. The old event session ignored segment 4,097 with `segment-limit` after 4,096 distinct opaque IDs. Use the new opt-in [session contracts](../README.md#longer-recordings-opt-in), not a higher lifetime identifier cap.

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

### Prior verification record

Implementation `09bd037` compared to `f3bc3ce` on Linux x86_64, Node 24.23.0, npm 11.21.3, TypeScript 5.9.3, Python 3.13.18. No new runtime dependencies.

- `npm run build && npm run typecheck && npm test` — 17/17 Node tests (previously 11); fresh `git diff --exit-code dist/` clean. A forced-GC check found release/notification callbacks and the router collectible with terminated session handles still live.
- `python3 -m unittest -v` — 68/68 Python tests (previously 51), including legacy non-callable view flags and dynamic mocks. Only explicitly declared callable view hooks are selected; hosts must implement these synchronously. Extended run passed 100,000 seeded lifecycles and 1,677,722 pairs of 319/321-byte chunks (over 1 GiB), identical stream digest, 64 KiB queue budget and under 2 MiB incremental traced peak.
- `npm pack --dry-run`, tarball install in an empty directory, strict TypeScript consumer (`--exactOptionalPropertyTypes --noUncheckedIndexedAccess`), and ESM invocation of all four public factories/parser passed. Standalone Python import, CLI help and TOML script mapping passed. CI YAML and shell syntax checked locally.

### Synthetic measurements, not acoustic performance

[Reproduction instructions](TESTING.md#stress-and-comparative-measurements). Both baseline and candidate used the same machine, five timed trials per implementation and workload, separate memory profiling, and identical inputs. These are observed medians under shared CPU load, not guaranteed ratios. We used an explicit trusted baseline checkout and also verified the pinned Git comparison commands.

| Workload | Baseline | Candidate | Interpretation |
| --- | ---: | ---: | --- |
| Queue 65,536 64-byte revisions | 155.489 ms | 29.552 ms | Admission only |
| Drain that queue one event at a time | 7,085.120 ms | 5.829 ms | 1,215.45×; 9,250 → 11,242,655 events/s |
| 4,096-token exact alignment, eight substitutions | 6,015.518 ms | 11.523 ms | 522.07×; identical S/D/I |
| 300 s PCM in 32-byte chunks; drain every 40 | 300,000 calls | 15,000 calls | 20× fewer engine calls with 640-byte frames |
| Same PCM, digest-counting stub | 266.265 ms | 294.708 ms | **0.90×**, slower; batching does not guarantee lower wall time |

The FIFO stores full event metadata: forced-GC queued heap delta grew from 4,289,728 to 5,780,520 bytes excluding input strings. With 4,096 segments and 256 events buffered, 1/2/4/8 million replays took 477/1,078/2,018/4,119 ms with 280 bytes net observed post-GC growth after warmup. Python process high-water RSS was 27,828 KiB including stress; separate traced peaks on 60 seconds were 1,880.3 KiB whole WAV, 10.2 KiB chunked decode, 212.3 KiB buffered session.

## Integration cautions and outstanding checks

- Callers choose fresh, unique recording IDs; terminal registrations are removed, not tombstoned. Keep the session if you need to drain already queued revisions after `end` or `error`. Never treat routing as authentication. `stats()` deliberately omits transcript content.
- Python sessions are single-owner. Callbacks are detached at teardown; original failures may retain tracebacks in the outcome by design. Retain `stats()` instead, or call `discard_error()` after handling an error. Batching is opt-in and changes recognizer call boundaries.
- Clean wheel installation with PocketSphinx and a 301 s synthetic silence CLI test passed in the long-audio work. Physical capture, OS permission handling and device-stratified accuracy on human speech remain unverified. The acoustic observations above apply only to the generated test bank.

## Related library

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.
