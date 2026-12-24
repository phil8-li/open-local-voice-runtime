# Changelog

## 0.2.0

### Added

- `local_voice_runtime`: live sessions with partial text and fast finals on any engine that transcribes clips. Named gaps, retries, cancellation, a shared engine host with timeouts, and an optional process for the engine.
- A crash-safe journal and an optional audio spool. Both are off by default.
- Engines for Mandarin, English and mixed speech: Qwen3-ASR on Apple silicon, faster-whisper on any CPU. Neural speech detection, with a fallback that needs no package.
- `PcmNormalizer` and `open_audio`: any rate from 8 to 192 kHz, 16-bit, 24-bit, 32-bit and float samples, RF64 and BW64, and repair of unfinished files.
- The command `local-voice-live` with `doctor`, `transcribe` and `stream`.
- TypeScript: `gap` and `end` events, `gapSamples`, `stableText`, `joinTranscript`, and optional segment fields in `createLongAudioSession`.
- TypeScript: `@phil8-li/open-local-voice-runtime/pcm`, which gives the same samples as the Python converter.
- Examples: `live.py`, `live_view.mjs` and `browser-capture/`.

### Fixed

- Finals in Chinese and Japanese join without a space, in `LongAudioProgress.text` and in `finalText`.
- `LongAudioSession` no longer writes a word twice at a forced cut.
- A recording with lost audio can finish. Its gap stays visible.
- `probeVoiceProviderCapabilities` treats `pocketsphinx_en_us` as the default engine and never reports hotwords or timestamps for it, as Python does.
- Event numbers of `-0` become `0`, as in Python. In `createLongAudioSession` this includes `levelDbfs` and word times.

### Changed

- CI installs only packages whose hashes are in `requirements/ci.txt`, and never builds one from source.

Upgrade notes: [docs/MIGRATION.md](docs/MIGRATION.md).

## 0.1.0

Offline WAV and PCM decoding with PocketSphinx, bounded streaming sessions, segmented long recordings, TypeScript event sessions and router, replay parity, error-rate evaluation.
