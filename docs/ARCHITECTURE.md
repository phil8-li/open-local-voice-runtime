# Architecture

Three parts with one timeline. Each works without the others.

| Part | Files | Depends on |
| --- | --- | --- |
| Live runtime | `local_voice_runtime/` | `local_voice.py` for shared types. Engines on demand |
| Clip and event tools | `local_voice.py` | Nothing. PocketSphinx on demand |
| Event receiver, PCM converter | `src/index.ts`, `src/pcm.ts` | Nothing |

## Live runtime

### Life of a sample

```text
 host thread          pump thread                              engine worker
 -----------          -----------                              -------------
 capture
   -> PcmNormalizer   exact 16 kHz, absolute position
   -> feed()          copy into the ring, optional spool
                 ---> detector      speech probability of one frame
                      LiveCore      which range to decode, and when
                                                          ---> Engine.run(clip)
                      stable text   agreement of two partials <---
                      Commit        range closed, text final
                      Journal       written and synced
                      on_event      the host sees it
                      release       the ring and the spool drop the audio
```

### Who owns what

| Thread | Owns | Never does |
| --- | --- | --- |
| The host's | Capture, `feed`, `skip`, `finish` | Wait for the engine in `feed` |
| Pump, one for each session | The state machine, detector, journal and every callback | Run the engine |
| Engine worker, one for each `EngineHost` | The model: load, run, close | Touch a session |

An engine is made and used on one thread, because some runtimes bind their streams to it. A host can share one `EngineHost` between sessions. Finals go before partials.

`core.py` has no clock, thread, lock or I/O. Each input returns a list of actions, and time enters as samples only. So a test can replay every order of speech, results, endpoints, failures and cancellation.

### States of an utterance

```text
        2 loud frames              160 ms of silence            500 ms of silence
 idle ----------------> speaking ----------------> trailing ----------------> closing ---> committed
                          ^   |                       |                          |
                          |   | length limit:         | speech again:            | result is there,
                          |   | cut at the            | drop the early final     | stored in index order
                          |   | quietest frame        |                          |
                          +---+                       +-----> speaking           +---> 2 failures: Problem
```

The final decode starts at `trailing`, not at the endpoint. When the endpoint is confirmed the text is often ready. Several utterances can be `closing`; they commit in timeline order.

### Invariants

A change that breaks one of these is a bug, whatever else it improves.

1. Commits tile the timeline from sample 0, in index order, without a hole or an overlap.
2. A commit reaches the host only after the store has it. After a crash between the two, the journal replays it.
3. Each index is committed once. A late result for a job that is not current changes nothing except a counter.
4. Every accepted sample is committed, a named gap, or still buffered. `completed` means that nothing is left.
5. Stable text only grows inside an utterance. A final that differs sets `revised`.
6. `revision` grows with each event of an utterance, and the commit has the highest.
7. `End` comes once and last. No event follows after `cancel()` returned.
8. Audio leaves memory and the spool only after its commit is stored.
9. The ring, queues, jobs and retries have fixed limits. Only the text grows with the recording.
10. No text, audio, file name or path in `stats()`, `Problem`, exceptions or logs. No network call. The spool is off by default.

### Decisions

| Choice | Instead of | Because |
| --- | --- | --- |
| Decode the whole utterance for each partial and final | Continue from the stable text | Errors rose from about 8% to 13% in Mandarin and mixed speech on 20 clips each |
| Start the final after 160 ms, confirm at 500 ms | Start at 500 ms | It saves the decode time after the endpoint |
| Cut a long utterance at its quietest frame, with no overlap | Overlap and compare text | A repeated phrase is always real speech, and is never removed |
| Stable text is what two partials agree on, minus two units | A longer hold | Fewer stable words change, and little text waits |
| A journal of JSON lines with a checksum | A database | One append for each commit, readable by any tool and by TypeScript |
| Integer filter with shared test vectors | Floating point | The same samples in Python and JavaScript on every machine |
| `LiveSession` in a new package | A larger `local_voice.py` | People copy that file alone |

### Journal

The host chooses the folder (mode 0700). Files have mode 0600. Their name is the first 32 hex digits of the SHA-256 of the recording ID, so an ID never becomes a path. Line 1 is the header with `version: 1`; each next line is one commit in the [wire format](API.md#wire-format); an `end` is last. `crc32` is the last key of every line and covers the bytes before it.

When it opens a journal, the runtime checks every line. A bad last line is a torn write: it is cut and reported in `dropped_bytes`. A bad line with a good one after it is `journal-corrupt`, and the file is not changed. A lock keeps a second writer out, and a killed process frees it.

## Clip tools and TypeScript

Start in `local_voice.py` and `src/index.ts`.

The offline Python decoder (`transcribe`, `decode`, `DecodeSession`, `probe_capabilities`, `parse_voice_stream_event`, `VoiceStreamTranscriptReducer`, `replay_voice_stream_events`) and the TypeScript event parser/session runtime (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`, `createRecordingRouter`, `probeVoiceProviderCapabilities`, `replayVoiceStreamEvents`, `createHeadlessTranscriptConsumer`) are independent, carry zero runtime coupling, and share one JSON wire event contract (`ready`, `transcript`, `end`, `error`). [Limitations](LIMITATIONS.md#differences-between-python-and-typescript) lists where they differ:

- **Python (`local_voice.py`)**: validates mono 16 kHz 16-bit WAV files and raw PCM streams, carries split 16-bit samples across chunk boundaries, normalizes WAV errors to `InvalidAudioError(ValueError)`, provides `DecodeSession` for bounded streaming with optional revisioned `on_event` callbacks (`stop()` commits once, `abort()`/`cancel()`/`revoke()` commit zero) and opt-in `partial()` queries, exposes static optional capability probing (`probe_capabilities`, `apply_hotwords`) with strict PocketSphinx non-Chinese guardrails, mirrors the TypeScript wire parser/reducer/replay semantics, and adds opt-in progressive WAV reading (`iter_wav_pcm`), `AudioSegmenter`, `LongAudioSession`, `transcribe_long_audio`, `PocketSphinxRecognizer`, and cache-only `FasterWhisperRecognizer`.
- **TypeScript (`src/index.ts`)**: validates UTF-8 wire events including optional `timestamps` (`parseVoiceStreamEvent`), merges ordered revisions with permanent final locks and optional `recordingId` filtering (`createVoiceStreamTranscriptReducer`), manages recording-isolated, backpressure-aware sessions (`createVoiceSession`, `createRecordingRouter`) with single device-release and terminal notifications, probes provider capabilities (`probeVoiceProviderCapabilities`), provides stateless-editor-free replay & headless consumption (`replayVoiceStreamEvents`, `createHeadlessTranscriptConsumer`), and exports bounded indexed long-audio sessions (`createLongAudioSession`).
- **PCM converter (`src/pcm.ts`)**: turns captured audio of any rate into the 16 kHz samples of the Python `PcmNormalizer`, with the same integer filter and the same test vectors (`fixtures/resample-vectors.json`). It uses no browser types.
- **Standalone examples (`examples/`)**: terminal-only CLI transcription (`cli_transcribe.py`), headless stream consumers (`headless_stream.{py,mjs}`), live text from a file or a stream (`live.py`), a terminal view of the event stream (`live_view.mjs`), microphone capture in a page (`browser-capture/`), minimal indexed long-audio ESM consumer (`long.mjs`), unified cross-runtime PCM-to-event parity verification (`replay_parity.{py,mjs}`), and runnable fault/recovery scenarios (`fault_scenarios.{py,mjs}`).
- **Evaluation & stress harness (`bench_wer_cer.py`, `bench_stream.mjs`, `bench_web.mjs`, `bench_long_audio.py`, `bench_realtime.py`, `bench_corpus.py`)**: zero-dependency English WER, Mandarin CER, code-switched `zh-en` / `mixed` MER, proper-noun recall, false-insertion / silence-hallucination metrics, 150-clip deterministic synthetic holdout pipeline evaluation, cold-vs-warm interleaved latency, 1,000-cycle lifecycle stress, 30-minute segmented replay, privacy-preserving `--manifest` (and `--long`) evaluation for external licensed corpora, plus separate opt-in acoustic benchmarks (`bench_long_audio.py`, `bench_realtime.py`).

## Long audio: agreement without a shared transport

The two runtimes use half-open ranges on a 16 kHz timeline. Python `LongAudioSession` holds a bounded PCM window. At a pause or the hard limit it sends context plus fresh audio to a local segment recognizer. Context contributes no new samples. Words are ordered by timestamp and assigned by right edge; stable IDs suppress repeated occurrence events across adjacent windows. Each synchronous `SegmentResult` commits only the fresh interval. After recognition the cursor is staged before calling the sink, so pausing inside the callback cannot redeliver the same event. A callback exception rolls back the reported prefix and fails the session; the host must reconcile any external side effects before replay. An interrupted producer retains and replays bytes the session could not consume.

A host bridge sends a TypeScript `input` end offset followed by indexed `transcript` events containing the corresponding sample ranges. An empty final advances silence. `createLongAudioSession` keeps a bounded reorder window and a confirmed prefix watermark. A final ahead of the cursor waits for earlier segments; missing samples cannot complete, unless a `gap` event names them. Report disconnects as errors, discard provisional revisions and resume from that watermark. Never reuse a recording ID. Text retention is optional in both APIs; the host owns storage, retry policy, approval, and lifecycle of external devices. See the [contract and examples](API.md#indexed-long-sessions).

## Consumer boundary

The host requests permission, provides devices, controls transport, and approves transcript insertion. This runtime introduces no second editor state, performs no network calls, and writes no audio or transcript logs. A journal and a spool exist only when the host passes them.

## Composition

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.

Treat the exported contract as the integration point. Keep optional adapters separate from the core. A breaking change needs a migration example and a way to read existing data.
