# Architecture

## Source of truth

Start in `local_voice.py` and `src/index.ts`.

The offline Python decoder (`transcribe`, `decode`, `DecodeSession`, `probe_capabilities`, `parse_voice_stream_event`, `VoiceStreamTranscriptReducer`, `replay_voice_stream_events`) and the TypeScript event parser/session runtime (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`, `createRecordingRouter`, `probeVoiceProviderCapabilities`, `replayVoiceStreamEvents`, `createHeadlessTranscriptConsumer`) are independent, carry zero runtime coupling, and implement an identical JSON wire event contract (`ready`, `transcript`, `end`, `error`):

- **Python (`local_voice.py`)**: validates mono 16 kHz 16-bit WAV files and raw PCM streams, carries split 16-bit samples across chunk boundaries, normalizes WAV errors to `InvalidAudioError(ValueError)`, provides `DecodeSession` for bounded streaming with optional revisioned `on_event` callbacks (`stop()` commits once, `abort()`/`cancel()`/`revoke()` commit zero) and opt-in `partial()` queries, exposes static optional capability probing (`probe_capabilities`, `apply_hotwords`) with strict PocketSphinx non-Chinese guardrails, mirrors the TypeScript wire parser/reducer/replay semantics, and adds opt-in progressive WAV reading (`iter_wav_pcm`), `AudioSegmenter`, `LongAudioSession`, `transcribe_long_audio`, `PocketSphinxRecognizer`, and cache-only `FasterWhisperRecognizer`.
- **TypeScript (`src/index.ts`)**: validates UTF-8 wire events including optional `timestamps` (`parseVoiceStreamEvent`), merges ordered revisions with permanent final locks and optional `recordingId` filtering (`createVoiceStreamTranscriptReducer`), manages recording-isolated, backpressure-aware sessions (`createVoiceSession`, `createRecordingRouter`) with single device-release and terminal notifications, probes provider capabilities (`probeVoiceProviderCapabilities`), provides stateless-editor-free replay & headless consumption (`replayVoiceStreamEvents`, `createHeadlessTranscriptConsumer`), and exports bounded indexed long-audio sessions (`createLongAudioSession`).
- **Standalone examples (`examples/`)**: terminal-only CLI transcription (`cli_transcribe.py`), headless stream consumers (`headless_stream.{py,mjs}`), minimal indexed long-audio ESM consumer (`long.mjs`), unified cross-runtime PCM-to-event parity verification (`replay_parity.{py,mjs}`), and runnable fault/recovery scenarios (`fault_scenarios.{py,mjs}`).
- **Evaluation & stress harness (`bench_wer_cer.py`, `bench_stream.mjs`, `bench_long_audio.py`, `bench_realtime.py`, `bench_corpus.py`)**: zero-dependency English WER, Mandarin CER, code-switched `zh-en` / `mixed` MER, proper-noun recall, false-insertion / silence-hallucination metrics, 150-clip deterministic synthetic holdout pipeline evaluation, cold-vs-warm interleaved latency, 1,000-cycle lifecycle stress, 30-minute segmented replay, privacy-preserving `--manifest` (and `--long`) evaluation for external licensed corpora, plus separate opt-in acoustic benchmarks (`bench_long_audio.py`, `bench_realtime.py`).

## Long audio: agreement without a shared transport

The two runtimes use half-open ranges on a 16 kHz timeline. Python `LongAudioSession` holds a bounded PCM window. At a pause or the hard limit it sends context plus fresh audio to a local segment recognizer. Context contributes no new samples. Words are ordered by timestamp and assigned by right edge; stable IDs suppress repeated occurrence events across adjacent windows. Each synchronous `SegmentResult` commits only the fresh interval. After recognition the cursor is staged before calling the sink, so pausing inside the callback cannot redeliver the same event. A callback exception rolls back the reported prefix and fails the session; the host must reconcile any external side effects before replay. An interrupted producer retains and replays bytes the session could not consume.

A host bridge sends a TypeScript `input` end offset followed by indexed `transcript` events containing the corresponding sample ranges. An empty final advances silence. `createLongAudioSession` keeps a bounded reorder window and a confirmed prefix watermark. A final ahead of the cursor waits for earlier segments; a sample gap cannot complete. Report disconnects as errors, discard provisional revisions and resume from that watermark. Never reuse a recording ID. Text retention is optional in both APIs; the host owns storage, retry policy, approval, and lifecycle of external devices. See the [contract and examples](../README.md#longer-recordings-opt-in).

## Consumer boundary

The host requests permission, provides devices, controls transport, and approves transcript insertion. This runtime introduces no second editor state, performs no network calls, and writes no audio or transcript logs.

## Composition

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.

Treat the exported contract as the integration point. Keep optional adapters separate from the core. A breaking change needs a migration example and a way to read existing data.
