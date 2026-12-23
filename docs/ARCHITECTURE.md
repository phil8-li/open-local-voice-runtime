# Architecture

## Source of truth

Start in `local_voice.py` and `src/index.ts`.

The offline Python decoder (`transcribe`, `decode`, `DecodeSession`, `probe_capabilities`, `parse_voice_stream_event`, `VoiceStreamTranscriptReducer`, `replay_voice_stream_events`) and the TypeScript event parser/session runtime (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`, `createRecordingRouter`, `probeVoiceProviderCapabilities`, `replayVoiceStreamEvents`, `createHeadlessTranscriptConsumer`) are independent, carry zero runtime coupling, and implement an identical JSON wire event contract (`ready`, `transcript`, `end`, `error`):

- **Python (`local_voice.py`)**: validates mono 16 kHz 16-bit WAV files and raw PCM streams, carries split 16-bit samples across chunk boundaries, normalizes WAV errors to `InvalidAudioError(ValueError)`, provides `DecodeSession` for bounded streaming with optional revisioned `on_event` callbacks (`stop()` commits once, `abort()`/`cancel()`/`revoke()` commit zero), exposes static optional capability probing (`probe_capabilities`, `apply_hotwords`) with strict PocketSphinx non-Chinese guardrails, and mirrors the TypeScript wire parser/reducer/replay semantics.
- **TypeScript (`src/index.ts`)**: validates UTF-8 wire events including optional `timestamps` (`parseVoiceStreamEvent`), merges ordered revisions with permanent final locks and optional `recordingId` filtering (`createVoiceStreamTranscriptReducer`), manages recording-isolated, backpressure-aware sessions (`createVoiceSession`, `createRecordingRouter`) with single device-release and terminal notifications, probes provider capabilities (`probeVoiceProviderCapabilities`), and provides stateless-editor-free replay & headless consumption (`replayVoiceStreamEvents`, `createHeadlessTranscriptConsumer`).
- **Standalone examples (`examples/`)**: terminal-only CLI transcription (`cli_transcribe.py`), headless stream consumers (`headless_stream.{py,mjs}`), unified cross-runtime PCM-to-event parity verification (`replay_parity.{py,mjs}`), and runnable fault/recovery scenarios (`fault_scenarios.{py,mjs}`).
- **Evaluation & stress harness (`bench_wer_cer.py`, `bench_stream.mjs`)**: zero-dependency English WER, Mandarin CER, code-switched `zh-en` MER, proper-noun recall, false-insertion / silence-hallucination metrics, 150-clip deterministic synthetic holdout pipeline evaluation, cold-vs-warm interleaved latency, 1,000-cycle lifecycle stress, 30-minute segmented replay, and privacy-preserving `--manifest` evaluation for external licensed corpora.

## Consumer boundary

The host requests permission, provides devices, controls transport, and approves transcript insertion. This runtime introduces no second editor state, performs no network calls, and writes no audio or transcript logs.

## Composition

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.

Treat the exported contract as the integration point. Keep optional adapters separate from the core. A breaking change needs a migration example and a way to read existing data.
