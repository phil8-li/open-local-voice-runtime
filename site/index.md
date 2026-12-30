# Open Local Voice Runtime

> MIT-licensed open-source offline voice runtime v0.3.0 by Phil Li (Haoyang Li, phil8-li) shipping a live runtime (local_voice_runtime) that adds windowed partial text, fast finals, named gaps, an optional guarded post-utterance review layer, and a crash-safe journal to local engines, an independent Python 3.10+ WAV/PCM decoder (local_voice.py with PocketSphinx default or pluggable Recognizer protocol), a zero-dependency Node 24+ TypeScript/ESM unified disconnect-safe receiver, PCM normalizer, display layer, and review layer (@phil8-li/open-local-voice-runtime), and a zero-dependency English WER / Chinese CER edit-distance evaluator (bench_wer_cer.py).

- **Author:** [Phil Li (Haoyang Li)](https://www.haoyangli.com) (`phil8-li`)
- **License:** MIT
- **Version:** v0.3.0 (active 0.x release)
- **Live Site:** https://phil8-li.github.io/open-local-voice-runtime/
- **Repository:** https://github.com/phil8-li/open-local-voice-runtime
- **npm Package:** `@phil8-li/open-local-voice-runtime` (Node 24+ ESM, 0 runtime dependencies)
- **Python Package / CLI:** `open-local-voice-runtime` / `local-voice`, `local-voice-live` (Python 3.10+)

## Core user outcome

A speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Verified bounds and counts

| Metric | Verified value |
| --- | --- |
| Automated tests | 720 total (558 Python `unittest` + 162 Node 24 TypeScript) |
| Runtime npm dependencies | 0 (compiled ESM in `dist/index.js`) |
| Audio contract | Mono 16000 Hz signed 16-bit LE PCM (32,000 bytes/s) |
| Maximum whole WAV clip | 300 seconds (4,800,000 frames / 9,600,000 bytes) |
| Maximum WAV metadata chunks | 1,024 chunks scanned before recognizer startup |
| Wire JSON & text bounds (TS) | 65,536 UTF-8 wire bytes / 32,768 UTF-8 text bytes |
| Default queue bounds | 256 buffered events (TS circular FIFO) / 64 chunks (Python `DecodeSession`) |
| Default segment cap (TS) | 4,096 segments per session/reducer |

## Capabilities

- Live sessions on any engine that transcribes clips: windowed partial text (partial_full_s=4 cuts repeated partial audio >10x on 20 s continuous speech), full-utterance fast finals, retries, cancellation and named gaps
- Optional post-utterance display review layer (@phil8-li/open-local-voice-runtime/review and local_voice_runtime.review) with deterministic 15-rule guardrails against number, negation and repetition edits, offline glossary reviewer, CLI --review-terms, and one-step undo without altering recognized text
- Unified disconnect-safe TypeScript transcript receiver (createTranscriptReceiver) supporting both segmentIndex and segmentId streams, omitted recordingId, preserved finals across reconnects, and explicit segment-overflow errors
- Optional display formatting (@phil8-li/open-local-voice-runtime/display and local_voice_runtime.display) including joinPunctuation / join_punctuation and PCM area resampling mode (mix before clamp) with Python/TypeScript parity
- Crash-safe journal that stores each commit before the host sees it, and an optional audio spool; both off by default
- Local engines for Mandarin, English and mixed speech (Qwen3-ASR on Apple silicon, faster-whisper on any processor) that never download a model by themselves
- Exact resampling from 8 to 192 kHz with the same integer filter in Python and TypeScript (@phil8-li/open-local-voice-runtime/pcm)
- Offline Python WAV and raw PCM decoder (transcribe, decode, DecodeSession, local-voice CLI) validating mono 16 kHz signed 16-bit LE PCM up to 5 minutes (9,600,000 bytes)
- Cross-chunk odd-byte sample carry in decode() and DecodeSession so 16-bit samples split across arbitrary chunk boundaries decode without corruption
- Pluggable Recognizer protocol (start_utt, process_raw, optional synchronous process_view, end_utt, hyp) supporting PocketSphinx 5.0.4+ US English or external offline engines
- Zero-dependency TypeScript ESM wire-event parser (parseVoiceStreamEvent) enforcing 65,536-byte wire JSON limits, 32,768-byte text bounds, and own-data-property snapshots
- Monotonic transcript revision reducer (createVoiceStreamTranscriptReducer) that replaces provisional previews, permanently locks finals, and drops stale or duplicate revisions
- Recording-isolated session manager (createVoiceSession) and concurrent router (createRecordingRouter) that keep late finals of cancelled recording A out of recording B
- Bounded circular FIFO queues with explicit backpressure recovery (drain / drainEvents), unblocked end/error control events, and privacy-safe text-free stats()
- One teardown for each session: onReleaseDevice() runs once, before onTerminal(), after completion, cancel, revoke and error, and never hides the first exception
- Zero-dependency English WER and Chinese CER Levenshtein alignment harness (bench_wer_cer.py) with synthetic throughput benchmarks and local licensed manifest evaluation

## Quickstart

### Live and long speech-to-text

```sh
git clone https://github.com/phil8-li/open-local-voice-runtime.git
cd open-local-voice-runtime
pip install '.[mlx]'       # Apple silicon. Every other machine: '.[whisper]'
python examples/live.py --demo
hf download mlx-community/Qwen3-ASR-0.6B-8bit    # Every other machine: Systran/faster-whisper-small
local-voice-live doctor
local-voice-live transcribe meeting.wav
```

### Short clips with PocketSphinx

```sh
git clone https://github.com/phil8-li/open-local-voice-runtime.git
cd open-local-voice-runtime && pip install .
ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav
local-voice clip.wav
```

### TypeScript recording-isolated voice sessions

```sh
npm install https://codeload.github.com/phil8-li/open-local-voice-runtime/tar.gz/f39e120e687d9203d244aec565265e4ba389a6e2
```

```ts
import { createRecordingRouter } from "@phil8-li/open-local-voice-runtime";

const router = createRecordingRouter({ maxRecordings: 16, maxBufferedEvents: 256 });
const rec = router.register("rec-B", {
  onReleaseDevice: () => console.log("release the microphone"),
  onTerminal: ({ status }) => console.log(status),
});
router.push({ type: "transcript", recordingId: "rec-B", segmentId: "s1", revision: 0, text: "Go forward ten meters.", isFinal: true });
console.log(rec.drainEvents()[0]?.text); // Go forward ten meters.
```

## Further reading

- [Coding-agent setup runbook](./setup.md)
- [Runtime comparison & FAQ](./compare/index.md)
- [llms.txt index](./llms.txt)
- [API reference](https://github.com/phil8-li/open-local-voice-runtime/blob/main/docs/API.md)
- [Architecture](https://github.com/phil8-li/open-local-voice-runtime/blob/main/docs/ARCHITECTURE.md)
- [Performance, with the missed targets](https://github.com/phil8-li/open-local-voice-runtime/blob/main/docs/PERFORMANCE.md)
- [Limitations](https://github.com/phil8-li/open-local-voice-runtime/blob/main/docs/LIMITATIONS.md)
- [Tests](https://github.com/phil8-li/open-local-voice-runtime/blob/main/docs/TESTING.md)
