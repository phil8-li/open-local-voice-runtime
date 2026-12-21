# Architecture

## Source of truth

Start in `local_voice.py` and `src/index.ts`.

The offline Python decoder (`transcribe`, `decode`, `DecodeSession`) and the TypeScript event parser/session runtime (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`) are independent and share no runtime coupling:

- **Python (`local_voice.py`)**: validates mono 16 kHz 16-bit WAV files and raw PCM streams, carries split 16-bit samples across chunk boundaries, normalizes WAV errors to `InvalidAudioError(ValueError)`, and provides `DecodeSession` for bounded streaming with backpressure, single `end_utt()`, single device release, and single terminal outcome notification.
- **TypeScript (`src/index.ts`)**: validates UTF-8 wire events (`parseVoiceStreamEvent`), merges ordered revisions with permanent final locks and optional `recordingId` filtering (`createVoiceStreamTranscriptReducer`), and manages recording-isolated, backpressure-aware sessions (`createVoiceSession`) with single device-release and terminal notifications. Cross-recording isolation on a shared transport requires configuring a unique `recordingId` per recording (unconfigured reducers/sessions preserve legacy single-stream behavior).
- **Evaluation harness (`bench_wer_cer.py`)**: zero-dependency English WER / Chinese CER edit-distance metrics and synthetic runtime throughput/RSS benchmark.

## Consumer boundary

The host requests permission, provides devices, controls transport, and approves transcript insertion. No implicit network fallback or transcript logging.

## Composition

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.

Treat the exported contract as the integration point. Keep optional adapters separate from the core. A breaking change needs a migration example and a way to read existing data.
