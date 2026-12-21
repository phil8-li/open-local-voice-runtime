# Open Local Voice Runtime handoff

The offline Python decoder (`local_voice.py`) and the TypeScript event parser/session runtime (`src/index.ts`) are independent. Call `parseVoiceStreamEvent` on wire text, `createVoiceStreamTranscriptReducer({ recordingId })` for single-recording revision merging, or `createVoiceSession({ recordingId })` for recording-isolated sessions with backpressure, single device release, and single terminal notification. Cross-recording isolation on a shared transport requires configuring unique `recordingId` values per recording (and tagging wire events with that `recordingId`); omitting `recordingId` preserves legacy single-stream behavior.

## Start here

Read [requirements](REQUIREMENTS.md), [architecture](ARCHITECTURE.md), and [roadmap](ROADMAP.md).

User outcome: a speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Latest verification record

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
- Neither `pip` nor PocketSphinx was available locally. Clean wheel installation with dependencies and a synthetic silence CLI smoke test are configured in CI, not verified here. A licensed known-answer speech recording, physical capture and OS permission handling remain unverified.
- The manifest CLI is tested with synthetic WAVs and a host-supplied deterministic factory. Real English WER / Mandarin CER grouped by device, noise and model require licensed corpora and appropriate local models. No acoustic accuracy, inference speed or device claims follow from these tests.

## Related library

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.
