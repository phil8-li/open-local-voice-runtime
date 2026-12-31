# Open Local Voice Runtime

> MIT-licensed open-source offline voice runtime v0.4.0 by Phil Li (Haoyang Li, phil8-li) shipping a live runtime (local_voice_runtime) with clip and incremental streaming engines (qwen-mlx, sherpa-onnx, faster-whisper, pocketsphinx), uninterrupted view-independent RecordingSession, offline personal TermProfile, evidence-based guarded review with person-wins locks, local model manifest verification and atomic swap, crash-safe journal/spool, an independent Python 3.10+ WAV/PCM decoder (local_voice.py), a zero-dependency Node 24+ TypeScript/ESM package (@phil8-li/open-local-voice-runtime with ./pcm, ./display, ./review, ./session, and ./profile subpaths), and honest WER/CER/MER evaluation harnesses.

- **Author:** [Phil Li (Haoyang Li)](https://www.haoyangli.com) (`phil8-li`)
- **License:** MIT
- **Version:** v0.4.0 (active 0.x release)
- **Live Site:** https://phil8-li.github.io/open-local-voice-runtime/
- **Repository:** https://github.com/phil8-li/open-local-voice-runtime
- **npm Package:** `@phil8-li/open-local-voice-runtime` (Node 24+ ESM, 0 runtime dependencies)
- **Python Package / CLI:** `open-local-voice-runtime` / `local-voice`, `local-voice-live` (Python 3.10+)

## Core user outcome

A speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Verified bounds and counts

| Metric | Verified value |
| --- | --- |
| Automated tests | 908 total (692 Python `unittest` + 216 Node 24 TypeScript) |
| Runtime npm dependencies | 0 (compiled ESM in `dist/index.js`) |
| Audio contract | Mono 16000 Hz signed 16-bit LE PCM (32,000 bytes/s) |
| Maximum whole WAV clip | 300 seconds (4,800,000 frames / 9,600,000 bytes) |
| Maximum WAV metadata chunks | 1,024 chunks scanned before recognizer startup |
| Wire JSON & text bounds (TS) | 65,536 UTF-8 wire bytes / 32,768 UTF-8 text bytes |
| Default queue bounds | 256 buffered events (TS circular FIFO) / 64 chunks (Python `DecodeSession`) |
| Default segment cap (TS) | 4,096 segments per session/reducer |

## Capabilities

- Uninterrupted view-independent recording sessions (RecordingSession / createRecordingSession) with monotonic snapshot-then-live attach/detach, fixed destination target, 20 Hz headless status/level, undelivered queue recovery, and explicit host-owned suspend/resume
- Offline personal terms and display hints (TermProfile / createTermProfile) learning sound-similar corrections across Latin and 3,755 GB2312 characters after 2 recordings, with undo suppression, 64-phrase ranking, 0600 atomic storage, and zero stored audio or sentences
- Evidence-based post-utterance review (evidence_reviewer, compose_reviewers) requiring 2 corroborating signals across N-best alternatives, personal terms, and context, paired with 15 guardrails, one-step undo, and person-wins lock() across Python and TypeScript
- Offline local model readiness and atomic version swap (local_voice_runtime.models) verifying SHA-256 manifests without loading weights or network access, verified inside Linux unshare -rn blocked-network namespaces
- Live sessions on clip and incremental streaming engines (qwen-mlx, sherpa-onnx SenseVoice/Zipformer/Paraformer, faster-whisper, pocketsphinx): windowed partials, flush(), level meters, opt-in LOW_LATENCY preset, delay splits, retries, cancellation, and named gaps
- Unified disconnect-safe TypeScript transcript receiver (createTranscriptReceiver) supporting both segmentIndex and segmentId streams, omitted recordingId, preserved finals across reconnects, and explicit segment-overflow errors
- Optional display formatting (@phil8-li/open-local-voice-runtime/display and local_voice_runtime.display) including joinPunctuation / join_punctuation and PCM area resampling mode (mix before clamp) with Python/TypeScript parity
- Crash-safe journal that stores each commit before the host sees it, and an optional audio spool; both off by default
- Exact resampling from 8 to 192 kHz with the same integer filter in Python and TypeScript (@phil8-li/open-local-voice-runtime/pcm)
- Offline Python WAV and raw PCM decoder (transcribe, decode, DecodeSession, local-voice CLI) validating mono 16 kHz signed 16-bit LE PCM up to 5 minutes (9,600,000 bytes)
- Cross-chunk odd-byte sample carry in decode() and DecodeSession so 16-bit samples split across arbitrary chunk boundaries decode without corruption
- Pluggable Recognizer protocol (start_utt, process_raw, optional synchronous process_view, end_utt, hyp) supporting PocketSphinx 5.0.4+ US English or external offline engines
- Zero-dependency TypeScript ESM wire-event parser (parseVoiceStreamEvent) enforcing 65,536-byte wire JSON limits, 32,768-byte text bounds, and own-data-property snapshots
- Monotonic transcript revision reducer (createVoiceStreamTranscriptReducer) that replaces provisional previews, permanently locks finals, and drops stale or duplicate revisions
- Recording-isolated session manager (createVoiceSession) and concurrent router (createRecordingRouter) that keep late finals of cancelled recording A out of recording B
- Bounded circular FIFO queues with explicit backpressure recovery (drain / drainEvents), unblocked end/error control events, and privacy-safe text-free stats()
- One teardown for each session: onReleaseDevice() runs once, before onTerminal(), after completion, cancel, revoke and error, and never hides the first exception
- Honest speech and review evaluation harnesses (bench_live.py, bench_review.py, bench_evidence.py, bench_profile.py, bench_wer_cer.py) with single-vs-mixed splits, embedded-word recall, delay breakdowns, and exact 95% upper-bound damage checks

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
npm install https://codeload.github.com/phil8-li/open-local-voice-runtime/tar.gz/79e140fd08d04205c54b81bc35ac733355174ddf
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
