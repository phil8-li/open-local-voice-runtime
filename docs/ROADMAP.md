# Roadmap

## P0 · Before integrating a change

Test silence, odd sample counts, wrong sample rates, truncated headers and duplicate finals. Verify an entire WAV and PCM chunks separately.

- **Implementation**:
  - Python ([local_voice.py](../local_voice.py)): `InvalidAudioError(ValueError)`, odd-byte carryover and `max_bytes` enforcement in `decode()`, bounded single-pass RIFF/PCM validation (raw valid bits, alignment, rate, chunk padding and count) in `transcribe()`, non-masking `_end_utt_safely()`, and clean exit-code-2 CLI error handling (`ImportError`, `RuntimeError`, invalid WAV) in `main()`.
  - TypeScript ([src/index.ts](../src/index.ts)): own-data event snapshots with terminal recheck, shared runtime revision validation, UTF-8 byte limits via `TextEncoder.encodeInto` (`65,536` wire / `32,768` text), optional `recordingId` across stream events and standalone reducer (`createVoiceStreamTranscriptReducer({ recordingId })`), consistent `detectedLanguage: ""` handling across parser and reducer, exported `VoiceStreamTranscriptReducer`, configurable `maxSegments` (default `4096`) with non-crashing `"drop"` overflow handling, and strict array/primitive/unknown-field sanitization.
- **Tests**:
  - Python ([test_voice.py](../test_voice.py)): separate whole-WAV (`transcribe`) and PCM-chunk (`decode`) tests for silence (`test_silence_whole_wav`, `test_silence_pcm_chunks`), odd sample counts (`test_odd_wav_data_chunk_rejected`, `test_decode_carries_split_16bit_samples_across_chunks`, `test_decode_odd_trailing_byte_at_eof_raises_invalid_audio_error`), wrong sample rates/channels/bit depths (`test_wrong_sample_rates_channels_and_bit_depth`), truncated headers, corrupt RIFF subchunks & truncated data (`test_truncated_wav_headers_normalized_to_invalid_audio_error`, `test_corrupt_riff_subchunk_oversize_normalized_to_invalid_audio_error`, `test_truncated_wav_data_normalized_to_invalid_audio_error`), engine failures in `process_raw`/`end_utt`, and CLI subprocess JSON/exit-2 checks.
  - TypeScript ([test.mjs](../test.mjs)): duplicate finals, stale revisions, UTF-8 byte-limit boundaries, invalid shapes/unknown fields, `detectedLanguage: ""` consistency, segment overflow, and standalone reducer recording isolation (delivering cancelled recording A's late final directly to recording B's configured reducer while preserving unconfigured legacy behavior).
- **Remaining limitations**:
  - Cross-recording isolation on a shared transport requires callers to configure unique `recordingId` values on each reducer/session and tag wire events with them; unconfigured reducers preserve legacy single-stream behavior.
  - Raw PCM passed to `decode()` has no container header, so sample rate / channel count validation remains the host's responsibility.
  - Real `pocketsphinx` acoustic inference on audio fixtures requires installing `pocketsphinx` and downloading external audio samples (not run in offline Linux test environments without `pocketsphinx`).

## P1 · Before enabling by default

Add bounded streaming sessions with backpressure and exactly one terminal notification. Release the device after cancel, revocation and engine failure.

- **Implementation**:
  - Python ([local_voice.py](../local_voice.py)): `DecodeSession`, `SessionOutcome`, `BackpressureError` — context manager enforcing `max_bytes`, `max_buffered_chunks` and optional `max_buffered_bytes`, watermark callbacks, optional frame coalescing and borrowed views, text-free stats, deferred reentrant cancellation, `feed`/`drain`/`finish`/`cancel`/`revoke`/`close`, single `on_release()` + single `end_utt()` + single `on_terminal(outcome)`, late-chunk suppression, and primary-error preservation.
  - TypeScript ([src/index.ts](../src/index.ts)): `createRecordingRouter` and `createVoiceSession` — O(1) routing, circular FIFO, structured `drainEvents`, text-free stats, `recordingId` isolation, bounded `maxBufferedEvents` backpressure without blocking `end`/`error`, `push`/`drain`/`cancel`/`revoke`/`state`, single `onReleaseDevice` before single `onTerminal` across `end`/`error`/`cancelled`/`revoked`, and late-event suppression.
- **Tests**:
  - Python ([test_voice.py](../test_voice.py) `DecodeSessionTests`): happy path, split samples, backpressure return-`False` and raising modes, `max_bytes`, odd EOF on `finish`, `cancel`, `revoke`, `process_raw`/`start_utt`/`end_utt` failures with primary-error preservation, context-exit cleanup, and re-entrant callback safety.
  - TypeScript ([test.mjs](../test.mjs)): full acceptance scenario (late final from cancelled recording A ignored by both A and B while B succeeds), backpressure + `drain()` recovery + unblocked control events, callback ordering and re-entrancy across all 4 terminal statuses, object validation, and defensive `state()` snapshots.
- **Remaining limitations**:
  - Actual OS/hardware microphone acquisition and live permission revocation are host-owned and require physical audio hardware/OS permission APIs; this repository verifies the deterministic callback and state-machine contract only.

## P2 · Follow-up work

Compare English WER and Chinese CER on licensed fixtures by device and noise level. Publish resource and model requirements.

- **Implementation**:
  - [bench_wer_cer.py](../bench_wer_cer.py): zero-dependency English WER (`word_error_rate`, `corpus_wer`), Chinese character-level CER (`character_error_rate`, `corpus_cer`), exact adaptive alignment, lazy synthetic throughput/RSS benchmark and local `--manifest` support for grouped offline evaluation. [Benchmark instructions](TESTING.md#stress-and-comparative-measurements) cover both runtimes.
  - Resource and model requirements documented in [README.md](../README.md#resource-and-model-requirements).
- **Tests**:
  - [test_bench_wer_cer.py](../test_bench_wer_cer.py): English word normalization, Chinese character normalization, exact/substitution/deletion/insertion edit counts, empty-reference edge cases, micro-averaged corpus WER/CER, and synthetic benchmark CLI JSON verification.
- **Remaining limitations**:
  - Real English WER and Chinese CER tables broken down by physical capture device and noise level are **unverified** here — they require external licensed English and Chinese audio corpora, physical microphones/devices, and a separate offline Mandarin acoustic model (PocketSphinx's default package bundles US English only).

Next: run the dependency-installed CLI on a licensed, known-answer speech fixture and publish aggregate device/noise/model measurements with reproducibility and licensing notes. Keep synthetic checks distinct from real acoustic accuracy.
