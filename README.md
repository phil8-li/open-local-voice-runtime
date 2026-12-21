# Open Local Voice Runtime

Transcribe WAV files offline with Python and PocketSphinx. Run on a CPU, stream PCM audio, or plug in your own speech recognizer.

[![Tests](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml/badge.svg)](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml) · [MIT License](LICENSE)

The default model recognizes US English. After installation the CLI runs locally and prints a JSON object with a `text` field.

## Quickstart

With Python 3.10+ in a virtual environment, run `pip install .`. Convert your recording with `ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav`, then run `local-voice clip.wav`. Use clips up to five minutes.

For a reproducible example use the public PocketSphinx sample (downloaded separately).

```sh
curl -fLO https://raw.githubusercontent.com/cmusphinx/pocketsphinx/master/test/data/goforward.raw
ffmpeg -f s16le -ar 16000 -i goforward.raw example.wav
local-voice example.wav
```

The sample should produce `{"text": "go forward ten meters"}` with PocketSphinx 5.0.4.

## Python API

### Whole WAV and raw PCM chunks

```python
from local_voice import decode, transcribe

print(transcribe("example.wav"))
```

- **Inputs**:
  - `transcribe(path, recognizer=None)` accepts a mono, 16 kHz, signed 16-bit little-endian PCM WAV file containing between 1 frame and 5 minutes (`4,800,000` frames / `9,600,000` bytes).
  - `decode(chunks, recognizer, *, max_bytes=None)` accepts an iterable of bytes-like little-endian 16-bit mono PCM chunks at 16 kHz and an optional byte cap (`max_bytes`). A trailing odd byte is carried across chunk boundaries so valid 16-bit samples split across chunks decode cleanly. Because raw PCM has no header, the caller must verify sample rate, channel count, and bit depth before calling `decode`.
  - Supply a fresh `Recognizer` instance (`start_utt`, `process_raw`, `end_utt`, `hyp`) to substitute another offline engine.
- **Outputs**: Decoded transcript string (`""` when the recognizer returns no hypothesis, such as silence).

### Bounded streaming sessions (`DecodeSession`)

```python
from local_voice import DecodeSession

with DecodeSession(
    recognizer,
    max_bytes=9_600_000,
    max_buffered_chunks=64,
    on_release=release_microphone,
    on_terminal=handle_outcome,
) as session:
    if not session.feed(chunk):
        session.drain()  # Apply backpressure, then retry
        session.feed(chunk)
    text = session.finish()
```

- Enforces bounded queue depth (`max_buffered_chunks`) and total byte cap (`max_bytes`).
- Guarantees `on_release()` and `recognizer.end_utt()` execute at most once on completion, `cancel(reason)`, `revoke()`, `close()`, or engine/input error, never masking a primary exception.
- Guarantees `on_terminal(outcome)` fires **exactly once** (`completed`, `cancelled`, `revoked`, or `error`); late chunks and repeated lifecycle calls after a terminal state are ignored cleanly.

## TypeScript API

Install `@phil8-li/open-local-voice-runtime` (Node 24+ ESM) to validate live transcript events and manage recording-isolated sessions independently of Python.

```ts
import {
  parseVoiceStreamEvent,
  createVoiceStreamTranscriptReducer,
  createVoiceSession,
} from "@phil8-li/open-local-voice-runtime"

const session = createVoiceSession({
  recordingId: "rec-2",
  maxSegments: 4096,
  maxBufferedEvents: 256,
  onReleaseDevice: () => releaseMic(),
  onTerminal: (outcome) => handleTerminal(outcome),
})

const result = session.push(rawWireText)
const transcripts = session.drain()
```

- **Inputs**:
  - `parseVoiceStreamEvent(raw)` validates UTF-8 wire JSON up to `65,536` UTF-8 bytes (`ready`, `end`, `error`, or `transcript` with `segmentId` <= 128 bytes, non-negative safe integer `revision`, `text` <= `32,768` UTF-8 bytes, boolean `isFinal`, optional `detectedLanguage` <= 64 bytes, optional `recordingId` <= 128 bytes). Unknown fields are stripped.
  - `createVoiceStreamTranscriptReducer({ recordingId, maxSegments = 4096, onOverflow = "drop" })` merges provisional revisions in strictly increasing order and locks a segment once `isFinal: true`. Configure a unique `recordingId` per recording (and tag wire events with it) to reject late finals from previous recordings on a shared transport; omitting `recordingId` preserves legacy single-stream behavior.
  - `createVoiceSession({ recordingId, maxSegments, maxBufferedEvents, onTerminal, onReleaseDevice })` accepts raw wire JSON or event objects via `push(rawOrEvent)`, exposes `drain(maxEvents?)`, `cancel(reason?)`, `revoke(reason?)`, and defensive snapshots via `state()`. Configure a unique `recordingId` per recording to enforce cross-recording isolation on a shared transport.
- **Outputs**:
  - `parseVoiceStreamEvent` returns a validated `VoiceStreamEvent` or `null`.
  - `createVoiceStreamTranscriptReducer` returns a `VoiceTranscript` or `null` (when stale, duplicate final, or over `maxSegments` in `"drop"` mode).
  - `createVoiceSession.push` returns `{ status: "accepted", ... }`, `{ status: "ignored", reason }`, or `{ status: "backpressure", bufferedEvents, maxBufferedEvents }`.

## Errors and recovery

- **Python library**:
  - `InvalidAudioError` (subclass of `ValueError`): raised for corrupt/truncated WAV headers, truncated WAV payloads, odd WAV `data` chunk lengths, wrong format/sample rate/channels/bit depth, empty or >5-minute WAVs, trailing odd PCM bytes at EOF, non-bytes chunks, or exceeding `max_bytes`. Recovery: reject or re-encode the input (e.g. mono 16 kHz `pcm_s16le`), or start a new recording with a fresh recognizer.
  - `BackpressureError` (subclass of `RuntimeError`): raised by `DecodeSession.feed()` only when `raise_on_backpressure=True` and the buffer reaches `max_buffered_chunks` (by default `feed()` returns `False`). The session stays open; recovery: call `session.drain()` before feeding again, or call `session.cancel()` if capture lags too far behind.
  - `OSError`: unreadable or missing WAV file path in `transcribe()`.
  - Recognizer exceptions (`RuntimeError`, `ImportError`, etc.): `decode()`, `transcribe()`, and `DecodeSession` still invoke `end_utt()` (and `on_release()` / `on_terminal()` in `DecodeSession`) once without masking the primary exception. Recovery: discard the failed recognizer and construct a fresh one for the next utterance.
- **Python CLI (`local-voice`)**:
  - Prints `{"text": "..."}` to stdout and exits `0` on success.
  - Exits `2` with a clear stderr message (no Python traceback) on invalid/missing WAV files, unavailable `pocketsphinx` dependency (`ImportError`), or recognizer `RuntimeError`.
- **TypeScript library**:
  - `parseVoiceStreamEvent` returns `null` on malformed JSON, non-object/array payloads, invalid fields, or UTF-8 byte-limit violations; callers should drop invalid frames and log counts only (never raw transcripts).
  - `createVoiceStreamTranscriptReducer` returns `null` on stale revisions, duplicate finals, or unseen segments past `maxSegments` (default `"drop"` mode never crashes callers; pass `{ onOverflow: "throw" }` only if you explicitly want an exception).
  - `createVoiceSession`: on `{ status: "backpressure" }`, call `drain()` to consume buffered transcripts and retry `push()` (control events `end` and `error` are never blocked by backpressure). On cancel, permission revocation, or error, `onReleaseDevice` fires once before `onTerminal`, and all late events (including late finals from a cancelled recording sent to a new recording's `recordingId`) are ignored cleanly.

## Resource and model requirements

- **Audio bandwidth & bounds**: 16 kHz mono 16-bit PCM is `32,000` bytes/s (~`1.83 MiB/min`); the built-in 5-minute WAV cap is `9,600,000` bytes (~`9.16 MiB`).
- **Offline CPU model**: The default Python dependency (`pocketsphinx>=5.0.4,<6`) runs locally on CPU with a bundled US English acoustic/language model (~30–40 MiB installed, ~50–150 MiB RAM depending on beam/decoder settings). PocketSphinx and its models are separate dependencies with their own licenses.
- **Chinese (Mandarin) CER**: Not bundled by default. Evaluating Chinese CER requires plugging in a separate offline Mandarin acoustic/language model via the `Recognizer` protocol and external licensed Chinese audio fixtures.
- **Runtime overhead & WER/CER harness**: Run `python3 bench_wer_cer.py` (zero external dependencies) to compute English WER / Chinese CER alignment metrics and benchmark local Python framing throughput and RSS on synthetic clips (on Linux x86_64 Python 3.13: ~`1.2 ms` `transcribe` and >`1,100 MB/s` `decode` framing on a 60 s / 1.92 MB synthetic clip, ~`21 MiB` process high-water RSS without acoustic model weights). Real multi-device and multi-noise-level WER/CER benchmarks require external licensed audio datasets and physical hardware.

## Consumer boundary

The host requests microphone permission, owns audio capture devices, controls transport, and approves transcript insertion into user drafts. This library performs no network calls and writes no audio or transcript logs.

## Tests & maintainer handoff

Run `python3 -m unittest -v` for model-independent Python tests and `npm run typecheck && npm test` (Node 24) for TypeScript tests.

Read the [handoff](docs/HANDOFF.md), [architecture](docs/ARCHITECTURE.md), [requirements](docs/REQUIREMENTS.md), [roadmap](docs/ROADMAP.md), and [test guide](docs/TESTING.md).

## License

Released under the [MIT License](LICENSE).
