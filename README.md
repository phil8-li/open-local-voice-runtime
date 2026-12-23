# Open Local Voice Runtime

Transcribe WAV files offline with Python and PocketSphinx, or validate live transcript streams and enforce recording isolation in TypeScript with zero runtime dependencies.

[![Tests](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml/badge.svg)](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml) · [Live Site & Interactive Lab](https://phil8-li.github.io/open-local-voice-runtime/) · [Setup Runbook](https://phil8-li.github.io/open-local-voice-runtime/setup.md) · [Compare](https://phil8-li.github.io/open-local-voice-runtime/compare/) · [llms.txt](https://phil8-li.github.io/open-local-voice-runtime/llms.txt) · [MIT License](LICENSE)

**Who is it for?** Teams and builders who want deterministic offline speech-to-text decoding on CPU (`local_voice.py`) or a zero-dependency TypeScript ESM session and routing layer (`@phil8-li/open-local-voice-runtime`) where a late final from a cancelled recording never contaminates the next draft. Both runtimes are independent, perform no network calls, and write no audio or transcript logs.

The default Python model recognizes US English. After installation the CLI runs locally and prints a JSON object with a `text` field.

## Quickstart

With Python 3.10+ in a virtual environment, run `pip install .`. Convert your recording with `ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav`, then run `local-voice clip.wav`. Use clips up to five minutes.

For a reproducible example use the public PocketSphinx sample (downloaded separately).

```sh
curl -fLO https://raw.githubusercontent.com/cmusphinx/pocketsphinx/master/test/data/goforward.raw
ffmpeg -f s16le -ar 16000 -i goforward.raw example.wav
local-voice example.wav
```

The sample should produce `{"text": "go forward ten meters"}` with PocketSphinx 5.0.4.

## Longer recordings (opt in)

From a checkout containing this change, use `--long` for a seekable PCM16 WAV. The ordinary CLI and `transcribe()` still enforce the five-minute clip limit. The previously pinned archive below does **not** include the new APIs.

```sh
local-voice interview.wav --long --json
local-voice stereo.wav --long --resample --segment-seconds 15 --overlap-seconds 1 --json
# Optional: install faster-whisper separately and provision a complete local model first.
local-voice meeting.wav --long --recognizer faster-whisper --model /path/to/model --language zh --json
```

Long mode prints plain text on success, or a structured result with `--json`. Failure exits nonzero; only use `text` as a complete transcript if `state == "completed"` and there are no gaps. A failure can include a useful confirmed prefix, **not** consent to insert it. The CLI never acquires a device. Omit `--language` for Whisper language detection; the bundled PocketSphinx model is US English only. No automatic model downloads, uploads, transcript logging or audio spool. The optional benchmark generator is separate and sends synthetic prompts only under an explicit flag.

```python
from local_voice import transcribe_long_audio

# Illustrative sink: count only. A host can consume segment.text after approval.
counts = {"samples": 0}
def receive(segment):
    assert segment.start_sample == counts["samples"]
    counts["samples"] = segment.end_sample

result = transcribe_long_audio("interview.wav", on_segment=receive, collect_text=False)
assert result.state == "completed" and not result.gaps
assert counts["samples"] == result.input_range.end_sample
```

- `iter_wav_pcm(path, chunk_frames=1600)` validates the entire RIFF structure, including trailing chunks, then progressively reads payload blocks. With `resample=True` it averages channels and linearly interpolates to 16 kHz with integer phase across blocks. This is not an anti-aliasing filter; use a high-quality external converter for demanding downsampling. Ordinary RIFF size limits still apply, not RF64 or compressed input.
- `LongAudioSession(recognizer, segment_seconds=30, overlap_seconds=1)` accepts mono 16 kHz PCM16 via `feed()`. Windows include their preceding context and cannot exceed 300 s. An energy gate favors pauses near the end; continuous speech forces rotation. Digital silence advances the ledger without invoking recognition. A quiet signal below the threshold may be missed. The session is synchronous, single-owner and blocks on recognition. **Do not call it on an audio-device callback thread.** The existing `DecodeSession` with an incremental engine is a different path for low-latency hypotheses.
- `progress()` and `finish()` report half-open `input_range`, `confirmed_range`, `pending_tail_range`, next `segment_index`, `gaps` and `retry_from_sample` in normalized samples (divide by 16 for milliseconds). `finish()` drains the last short segment. `collect_text=True` retains the transcript by design; for bounded memory set it false and consume `on_segment` commits. Hosts own any storage and should make sinks idempotent by recording ID and segment index.
- `feed(pcm)` returns **bytes consumed**, not a Boolean. Check state even after a full write. On a short return stop sending and keep the unconsumed suffix. A `TimeoutError` or `ConnectionError` pauses; use `resume()` to retry the buffered window, then resend only that suffix. A host can `interrupt("disconnected")` and hold capture upstream. Never discard samples during an outage. For a permanent failure, or a closed file helper, replay the source in a new session from `retry_from_sample`; retain the earlier prefix separately and rebase new offsets. `cancel()` discards active work and `close()` drops retained text; use a fresh session and engine after an account change. Callers own their recognizer and any copies returned to them.
- A `SegmentRecognizer` implements `recognize(pcm, *, initial_prompt)` returning `TimedWord(start_sample, end_sample, text, event_id=None)` relative to its window. Include spaces in word text as appropriate. An occurrence ID must be stable across overlapping requests and unique per occurrence. Words ending in committed context are ignored; repeat words with different times are preserved. `FasterWhisperRecognizer(use_prompt=True)` opts in to text feedback; it is off by default because a mistaken prompt may repeat across windows. Timestamp errors at a seam can still change recognized words. A gap-free ledger proves transport, **not** lexical accuracy.

### Measured boundaries, not a duration guarantee

Tested on a shared Linux x86-64 AMD EPYC 7B13 host (64 logical CPUs, 32 cores, about 118 GiB RAM). A no-model sink covered up to **120 minutes** (115,200,000 samples), including the last sample, with incremental Python peak allocations of 2.98 MB at five minutes and 3.01 MB at two hours. The indexed Node session committed 7,200 one-second finals. Those are **transport** checks.

The **longest real ASR files tested were also 120 minutes**, with 30 s windows and 1 s overlap. First-pass PocketSphinx (`fast=True`, English) took 794 s, real-time factor 0.110, 77.8% word error. Whisper `base` (CPU INT8, four threads, trilingual playlist) took 625 s, real-time factor 0.087, 32.2% English word error, 64.1% Mandarin character error and 64.5% mixed error. Both committed every sample exactly once, but **neither got the final phrase exactly right**. These are file measurements, not continuous microphone results. On a separate five-minute 1× WAV replay default PocketSphinx took 20–36 s to finalize; first-pass search took 14–20 ms but had higher word error.

On 300 isolated synthetic utterances, 100 per language class, faster-whisper 1.2.1 multilingual `base` CPU INT8 produced 4.46% English WER, 36.69% Mandarin CER and 47.09% mixed MER. PocketSphinx 5.1.1 produced 58.24% English WER. These are raw recognizer outputs on synthetic voices, not human dictation or microphone results. Names, numbers and final phrases still require review. See the [long recording measurements and limitations](docs/HANDOFF.md#long-recordings) and [reproduction commands](docs/TESTING.md#long-audio).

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
    max_buffered_bytes=65_536,
    frame_bytes=640,  # opt in to batching ~20 ms of tiny chunks
    on_release=release_microphone,
    on_terminal=handle_outcome,
) as session:
    for chunk in chunks:  # each chunk fits the byte budget
        if not session.feed(chunk):
            session.drain()
            if not session.feed(chunk):
                raise RuntimeError("Capture stopped or chunk too large")
    text = session.finish()
```

- `session.partial()` after `drain()` queries an incremental recognizer supporting mid-utterance `hyp()`. The text is provisional, not a commit, and is not retained by the session. This is opt-in: calling `partial()` on an incompatible engine can terminate the session with an error. For example, `DecodeSession(PocketSphinxRecognizer(fast=True).decoder)` uses the narrower English search profile (lower latency can cost accuracy).
- `max_bytes` bounds the whole recording (default 9,600,000; `None` removes this guard but does not bound recognizer state or rotate segments). `max_buffered_chunks` (64) and optional `max_buffered_bytes` independently bound the queue. `buffered_bytes` excludes the current frame and up to one carried sample byte. Drain and retry on pressure; split chunks larger than the byte budget.
- To pause/resume capture, set `high_water_bytes` (defaults to the byte budget) and `low_water_bytes` (defaults to half the high mark). `on_high_water(n)` and `on_low_water(n)` receive queued bytes once per crossing, at or above high / at or below low. Use these callbacks to signal the producer, not to call `feed()` or `drain()` recursively. A callback failure terminates the session.
- Use a single owner thread. Recursive `feed`, `drain` and `finish` during processing do no work. `cancel`/`revoke` latch immediately and defer teardown until the active call returns; the final `outcome` accounts for its successful bytes. Engines and callbacks are detached at teardown. Keep `stats()` for text-free accounting, not `outcome` (which includes text and the original exception); `discard_error()` detaches a stored exception/traceback from the session without changing previously delivered outcomes.
- `frame_bytes=0` preserves legacy calls. An even positive target batches small whole chunks within each drain; `drain` and `finish` flush short frames without discarding split samples. Immutable `bytes` are retained directly; mutable inputs are copied only after admission. A recognizer can explicitly define a `process_view(view)` method or callable instance attribute before streaming (detected once after `start_utt`, not via `__getattr__` or properties): consume the read-only `memoryview` synchronously, never retain it. Whole WAV always uses `process_raw(..., False, True)`.
- WAV validation checks RIFF length, padding, PCM format, rate, alignment, raw bits, and a single data chunk before recognizer startup. A maximum of 1,024 chunks bounds metadata scans.
- Guarantees `on_release()` and `recognizer.end_utt()` execute at most once on completion, `cancel(reason)`, `revoke()`, `close()`, or engine/input error, never masking a primary exception.
- Guarantees `on_terminal(outcome)` fires **exactly once** (`completed`, `cancelled`, `revoked`, or `error`); late chunks and repeated lifecycle calls after a terminal state are ignored cleanly.
- **Streaming events, `stop()` vs `abort()`, and capability probing (optional)**:
  - Pass `recording_id`, `segment_id`, `detected_language`, `on_event`, `emit_interim`, or `hotwords` to `DecodeSession` to emit wire-compatible JSON events (`ready`, interim/final `transcript` with optional `timestamps`, `end`, `error`). When `on_event` is omitted, no extra `hyp()` calls run.
  - `session.stop()` flushes and returns `SessionOutcome`, emitting the confirmed final transcript once; `session.abort(reason="aborted")` discards buffered audio and emits zero confirmed text.
  - `probe_capabilities(recognizer=None)` and `local-voice --capabilities` probe languages (`en`, `en-US`, `zh`, `zh-CN`, `zh-en`), `hotwords`, and `timestamps`, explicitly returning `status="unavailable"` with a reason when unsupported. Default PocketSphinx US English never claims Chinese (`zh`, `zh-CN`, `zh-en`) support.
  - `parse_voice_stream_event`, `VoiceStreamTranscriptReducer`, `replay_voice_stream_events`, and `apply_hotwords` mirror the TypeScript wire contract for cross-runtime parity.

## TypeScript API

Install `@phil8-li/open-local-voice-runtime` (Node 24+ ESM, zero runtime dependencies) to validate live transcript events and manage recording-isolated sessions independently of Python:

```sh
npm install https://codeload.github.com/phil8-li/open-local-voice-runtime/tar.gz/0f4ded03b5a046739e482e99fe9a247597bc002e
```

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

### Indexed long sessions

For long recordings use `createLongAudioSession({ recordingId, maxSegments: 4096, collectText: false })`. See the [runnable ESM consumer](examples/long.mjs) (`npm run build && node examples/long.mjs`). Its index is a zero-based, contiguous, per-recording sequence, **not** an opaque ID. The older factories still enforce a lifetime cap because arbitrary IDs cannot be compacted without forgetting duplicates.

Send `{type:"input", recordingId, endSample}` before transcripts. Each `LongAudioSegment` has `type:"transcript"`, `recordingId`, `segmentIndex`, `revision`, `isFinal`, `startSample`, `endSample` and `text`. Send empty finals for silence and exclude recognition overlap. `push()` accepts objects or JSON and returns ordered `.commits` on acceptance. A bounded reorder window applies backpressure too far ahead of a missing head; retry later. A watermark rejects replays of already compacted finals. `state()` includes `partialText`, `finalText` (empty when not collecting), `inputRange`, `confirmedRange`, `pendingTail`, `elapsedMs`, `gaps` and `retryFromSample`.

For `{type:"error", recordingId, reason, recoverable, retryHint}`, retain source audio on the host if policy allows replay. After `resume()` resend from the confirmed cursor. A permanent error preserves confirmed text; `finish()` cannot complete with missing samples. `cancel()` rejects late events. Use fresh recording IDs and host approval for insertion; this is not an authentication or device layer.

### Route concurrent recordings

```ts
import { createRecordingRouter } from "@phil8-li/open-local-voice-runtime"

const router = createRecordingRouter({ maxRecordings: 16, maxBufferedEvents: 256 })
const recording = router.register("unique-42", { onReleaseDevice: releaseMic })
router.push({ type: "transcript", recordingId: "unique-42", segmentId: "s",
  revision: 1, text: "hello", isFinal: true })
router.push({ type: "end", recordingId: "unique-42" })
const revisions = recording.drainEvents() // includes type, segmentId and revision
```

`register(id, sessionOptions?)` returns a session. The active map (default capacity 256) rejects duplicate registrations and unregisters before release callbacks, including direct cancel/revoke. **Use a new, never-recycled recording ID.** Missing, unknown and closed tags are ignored; the router does not keep historical IDs. A tag is not authentication.

`drain()` and `drainEvents(maxEvents?)` consume the **same** circular FIFO. The latter returns full `VoiceTranscriptEvent` objects. Both support partial drains and remain available after `end`/`error`; revoke/cancel discard queued text. `state()` still makes a defensive copy. `stats()` on sessions and routers returns independent constant-time counts without IDs, text or reasons. Session `releaseStatus` distinguishes absent hooks, success and failure. Object events must use own data properties for recognized fields, not getters. JSON parsing stays string-only.

### Capability probing, timestamps, replay & headless consumer

```ts
import {
  probeVoiceProviderCapabilities,
  createHeadlessTranscriptConsumer,
  replayVoiceStreamEvents,
} from "@phil8-li/open-local-voice-runtime"

const caps = probeVoiceProviderCapabilities(null)
// caps.languages["en"].status === "available"
// caps.languages["zh"].status === "unavailable"
// caps.languages["zh-en"].status === "unavailable"

const consumer = createHeadlessTranscriptConsumer({ recordingId: "rec-3" })
consumer.push({ type: "ready", recordingId: "rec-3" })
consumer.push({
  type: "transcript",
  recordingId: "rec-3",
  segmentId: "seg-0",
  revision: 1,
  text: "打开 open local...",
  isFinal: false,
  detectedLanguage: "zh-en",
})
consumer.push({
  type: "transcript",
  recordingId: "rec-3",
  segmentId: "seg-0",
  revision: 2,
  text: "打开 Open Local Voice Runtime",
  isFinal: true,
  detectedLanguage: "zh-en",
  timestamps: { startMs: 0, endMs: 900 },
})
consumer.stop() // commits confirmed final once; consumer.abort() commits ""
const confirmed = consumer.confirmedText()
```

- `timestamps` (`{ startMs, endMs, words?: [{ word, startMs, endMs }] }`, up to `2048` words) is strictly optional on transcript events, validated as non-negative safe integers (`endMs >= startMs`) with own data properties, and deep-copied in snapshots.
- `probeVoiceProviderCapabilities(provider?, requiredLanguages?)` always returns `{ status: "unavailable", reason }` for any undeclared or unsupported capability and guards default `pocketsphinx-en-us` against claiming Chinese support.
- `replayVoiceStreamEvents(events, options?)` and `createHeadlessTranscriptConsumer(options?)` enforce single-commit-on-`end` and zero-commit-on-`abort` semantics without introducing a second editor state.

## Standalone terminal examples & cross-runtime parity

Reproduce streaming dictation, cross-runtime parity, and fault handling directly in a terminal with zero editor dependencies (see [examples/](examples/)):

```sh
# 1. Exact Python vs TypeScript parity on the same odd-chunk 16 kHz PCM track (stop + abort + races)
python3 -O examples/replay_parity.py --json
node examples/replay_parity.mjs --demo

# 2. CLI transcription consumer (interim -> proper-noun correction -> stop commits once; abort commits nothing)
python3 examples/cli_transcribe.py --demo
python3 examples/cli_transcribe.py --demo --abort
python3 examples/cli_transcribe.py --capabilities

# 3. Headless / UI-less stream consumer (Python & Node 24)
python3 examples/headless_stream.py --demo --json
node examples/headless_stream.mjs --demo --json

# 4. Runnable fault & recovery scenarios (stream disconnect, no audio device, permission denied)
python3 examples/fault_scenarios.py --scenario all --json
node examples/fault_scenarios.mjs --scenario all --json
```

## Errors and recovery

- **Python library**:
  - `InvalidAudioError` (subclass of `ValueError`): raised for corrupt/truncated WAV headers, truncated WAV payloads, odd WAV `data` chunk lengths, wrong format/sample rate/channels/bit depth, empty or >5-minute WAVs, trailing odd PCM bytes at EOF, non-bytes chunks, or exceeding `max_bytes`. Recovery: reject or re-encode the input (e.g. mono 16 kHz `pcm_s16le`), or start a new recording with a fresh recognizer.
  - `BackpressureError` (subclass of `RuntimeError`): raised by `DecodeSession.feed()` only when `raise_on_backpressure=True` and either queue budget would be exceeded (by default `feed()` returns `False`). The session stays open; recovery: call `session.drain()` before feeding again, or call `session.cancel()` if capture lags too far behind.
  - `OSError`: unreadable or missing WAV file path in `transcribe()`.
  - Recognizer exceptions (`RuntimeError`, `ImportError`, etc.): `decode()`, `transcribe()`, and `DecodeSession` still invoke `end_utt()` (and `on_release()` / `on_terminal()` in `DecodeSession`) once without masking the primary exception. Recovery: discard the failed recognizer and construct a fresh one for the next utterance.
- **Python CLI (`local-voice`)**:
  - Prints `{"text": "..."}` to stdout and exits `0` on success.
  - Exits `2` with a clear stderr message (no Python traceback) on invalid/missing WAV files, unavailable `pocketsphinx` dependency (`ImportError`), or recognizer `RuntimeError`.
- **TypeScript library**:
  - `parseVoiceStreamEvent` returns `null` on malformed JSON, non-object/array payloads, invalid fields, or UTF-8 byte-limit violations; callers should drop invalid frames and log counts only (never raw transcripts).
  - `createVoiceStreamTranscriptReducer` returns `null` on stale revisions, duplicate finals, or unseen segments past `maxSegments` (default `"drop"` mode never crashes callers; pass `{ onOverflow: "throw" }` only if you explicitly want an exception).
  - `createVoiceSession`: on `{ status: "backpressure" }`, call `drain()` to consume buffered transcripts and retry `push()` (control events `end` and `error` are never blocked by backpressure). On cancel, permission revocation, or error, `onReleaseDevice` fires once before `onTerminal`, and late events tagged with a different recording ID are ignored cleanly.

## Resource and model requirements

- **Audio bandwidth & bounds**: 16 kHz mono 16-bit PCM is `32,000` bytes/s (~`1.83 MiB/min`); the built-in 5-minute WAV cap is `9,600,000` bytes (~`9.16 MiB`).
- **Offline CPU model**: The default Python dependency (`pocketsphinx>=5.0.4,<6`) runs locally on CPU with a bundled US English acoustic/language model (~30–40 MiB installed, ~50–150 MiB RAM depending on beam/decoder settings). PocketSphinx and its models are separate dependencies with their own licenses.
- **Chinese (Mandarin) CER**: Not bundled by default. Evaluating Chinese CER requires plugging in a separate offline Mandarin acoustic/language model via the `Recognizer` protocol and external licensed Chinese audio fixtures.
- **Synthetic performance**: run `npm run build && node --expose-gc bench_stream.mjs` and `python3 bench_wer_cer.py --stress --json` in a full Git checkout. See [measurements and caveats](docs/HANDOFF.md) and [reproduction steps](docs/TESTING.md). These measure FIFO drains, metric computation and PCM framing, not acoustic inference.

### Evaluate licensed local recordings

```json
[
  {"wav":"example.wav", "reference":"go forward ten meters", "language":"en",
   "device":"handset", "noise":"quiet", "model":"pocketsphinx-en-us"}
]
```

Run `python3 bench_wer_cer.py --manifest fixtures.json --json`. WAV paths resolve relative to the manifest. The default engine only handles `en` with `pocketsphinx-en-us`. For `zh` (Mandarin), `zh-en` / `mixed` (code-switched), or other models, pass `--recognizer your_module:factory` to explicitly load **trusted** local Python code. `factory(language, model)` must return a fresh offline recognizer for that pair. For long fixtures (>5 min) add `--long` and have any custom factory return a `SegmentRecognizer`. Manifest rows also support optional `sample_origin` (`"real"` or `"synthetic"`), `proper_nouns`, and `category` fields. The aggregate report includes micro-WER (`en`), micro-CER (`zh`), or micro-MER (`zh-en` / `mixed`), proper-noun recall, false insertions / silence hallucinations, real-time factor, and process high-water RSS while scrubbing raw paths, references, hypotheses, and proper nouns from stdout and error messages.

For offline synthetic pipeline benchmarks, the 150-clip deterministic holdout (`--holdout`), cold/warm latency, 1,000-cycle lifecycle stress, and 30-minute segmented replay (`--stress-suite`), see [docs/QUALITY_REPORT.md](docs/QUALITY_REPORT.md).

## Migration & rollback

- **Migration from `0f4ded0`:** Fully additive and backward-compatible. Existing Python (`transcribe`, `decode`, `DecodeSession`, `local-voice <wav>`) and TypeScript (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`, `createRecordingRouter`) callers require zero changes.
- **Rollback:** Pin commit `0f4ded03b5a046739e482e99fe9a247597bc002e` (or `git revert` the feature merge commits). No persistent state formats or breaking wire fields were introduced.

## Consumer boundary

The host requests microphone permission, owns audio capture devices, controls transport, and approves transcript insertion into user drafts. This library performs no network calls and writes no audio or transcript logs.

## Tests & maintainer handoff

Run `python3 -m unittest -v` for model-independent Python tests and `npm run typecheck && npm test` (Node 24) for TypeScript tests.

Read the [quality report](docs/QUALITY_REPORT.md), [handoff](docs/HANDOFF.md), [architecture](docs/ARCHITECTURE.md), [requirements](docs/REQUIREMENTS.md), [roadmap](docs/ROADMAP.md), and [test guide](docs/TESTING.md).

## License

Released under the [MIT License](LICENSE).
