# Architecture

## Source of truth

Start in `local_voice.py` and `src/index.ts`.

The offline Python decoder (`transcribe`, `decode`, `DecodeSession`) and the TypeScript event parser/session runtime (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`) are independent and share no runtime coupling:

- **Python (`local_voice.py`)**: validates mono 16 kHz 16-bit WAV files and raw PCM streams, carries split 16-bit samples across chunk boundaries, normalizes WAV errors to `InvalidAudioError(ValueError)`, and provides `DecodeSession` for bounded streaming with backpressure, single `end_utt()`, single device release, and single terminal outcome notification.
- **TypeScript (`src/index.ts`)**: validates UTF-8 wire events (`parseVoiceStreamEvent`), merges ordered revisions with permanent final locks and optional `recordingId` filtering (`createVoiceStreamTranscriptReducer`), and manages recording-isolated, backpressure-aware sessions (`createVoiceSession`) with single device-release and terminal notifications. Cross-recording isolation on a shared transport requires configuring a unique `recordingId` per recording (unconfigured reducers/sessions preserve legacy single-stream behavior).
- **Evaluation harness (`bench_wer_cer.py`)**: zero-dependency English WER / Chinese CER / mixed MER edit-distance metrics and synthetic runtime throughput/RSS benchmark. `bench_long_audio.py` and `bench_realtime.py` perform separate, opt-in acoustic tests.

## Long audio: agreement without a shared transport

The two runtimes use half-open ranges on a 16 kHz timeline. Python `LongAudioSession` holds a bounded PCM window. At a pause or the hard limit it sends context plus fresh audio to a local segment recognizer. Context contributes no new samples. Words are ordered by timestamp and assigned by right edge; stable IDs suppress repeated occurrence events across adjacent windows. Each synchronous `SegmentResult` commits only the fresh interval. After recognition the cursor is staged before calling the sink, so pausing inside the callback cannot redeliver the same event. A callback exception rolls back the reported prefix and fails the session; the host must reconcile any external side effects before replay. An interrupted producer retains and replays bytes the session could not consume.

A host bridge sends a TypeScript `input` end offset followed by indexed `transcript` events containing the corresponding sample ranges. An empty final advances silence. `createLongAudioSession` keeps a bounded reorder window and a confirmed prefix watermark. A final ahead of the cursor waits for earlier segments; a sample gap cannot complete. Report disconnects as errors, discard provisional revisions and resume from that watermark. Never reuse a recording ID. Text retention is optional in both APIs; the host owns storage, retry policy, approval, and lifecycle of external devices. See the [contract and examples](../README.md#longer-recordings-opt-in).

## Consumer boundary

The host requests permission, provides devices, controls transport, and approves transcript insertion. No implicit network fallback or transcript logging.

## Composition

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.

Treat the exported contract as the integration point. Keep optional adapters separate from the core. A breaking change needs a migration example and a way to read existing data.
