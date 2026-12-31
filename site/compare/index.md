# Compare Open Local Voice Runtime with Local and Cloud Speech Runtimes

Open Local Voice Runtime focuses on strict offline PCM/WAV validation, deterministic recording isolation, bounded memory, and zero-dependency TypeScript stream handling rather than shipping large multi-gigabyte neural models.

## Feature comparison matrix

| Capability | Open Local Voice Runtime | whisper.cpp / faster-whisper | Browser Web Speech API | Cloud STT SDKs |
| --- | --- | --- | --- | --- |
| Execution model | Local engines behind one session (Python) + pure ESM receiver (TS/Browser) | Local CPU/GPU neural inference | Browser-managed (often cloud-backed) | Remote cloud API |
| Recording-ID cross-talk isolation | Built-in (createRecordingRouter + createVoiceSession) | Host must build | Not built-in | Host must build |
| One device release, then one terminal event | Enforced in DecodeSession and createVoiceSession | Host must build | Best-effort browser events | Host must build |
| Bounded FIFO backpressure & text-free stats() | Built-in (64 chunks Py / 256 events TS) | Host must build | No queue bounds | Varies by SDK |
| Default English model footprint | ~30-40 MiB PocketSphinx US English (pluggable Recognizer) | 75 MiB to 3+ GiB weights | None locally | Remote hosted |
| Mandarin / multilingual neural accuracy | Optional local engines: Qwen3-ASR, faster-whisper | Strong built-in multilingual | Depends on browser vendor | Strong cloud multilingual |
| English WER & Chinese CER harness | Built-in zero-dep bench_wer_cer.py | Separate tooling | None | Separate tooling |
| License | MIT (PocketSphinx separate dep) | MIT | Proprietary browser API | Commercial / SaaS |

## When Open Local Voice Runtime fits best

- You need deterministic recording isolation so a cancelled dictation's late final can never overwrite or append to the next draft.
- You want strict 16 kHz mono 16-bit WAV/PCM validation, split-sample carry, bounded memory, and one teardown for each session.
- You want a zero-dependency TypeScript ESM session/router layer in Node 24+ or the browser paired with any offline or custom transport.
- You need live text, long recordings or recovery after a crash from an engine that only transcribes finished clips.

## When another tool fits better

- You need one self-contained binary or a mobile library for a single model (use whisper.cpp).
- You need real-time speaker diarization, punctuation restoration, or hosted streaming billing out of the box (use a dedicated ASR server or cloud SDK).
- You need browser microphone capture UI and OS permission prompts included (the host owns the device and the UI; an example page shows the capture).

## Frequently asked questions

### Does Open Local Voice Runtime make any network calls or log user transcripts?

No. No part of the runtime performs network calls or writes audio or transcript logs. A host can turn on a journal, which stores transcript text, and a spool, which stores speech audio. The stats() method deliberately omits recording IDs, transcript text, and error reasons so hosts can collect telemetry without storing speech content.

### How does it prevent a late final from a cancelled recording from contaminating the next draft?

Assign a fresh, never-recycled recordingId to each dictation via createRecordingRouter().register(id) or createVoiceSession({ recordingId }) and tag wire events with that ID. When recording A is cancelled or revoked, the router removes its registration immediately before firing onReleaseDevice and onTerminal, so any late event tagged for recording A returns { status: "ignored", reason: "recording-mismatch" }.

### Can I use the TypeScript package without installing Python or PocketSphinx?

Yes. The Python decoder (local_voice.py) and the TypeScript package (@phil8-li/open-local-voice-runtime) are completely independent with zero runtime coupling. The TypeScript build has zero runtime npm dependencies and runs in Node 24+ ESM and modern browsers.

### Is Mandarin (Chinese) speech recognition bundled by default?

Not by default. The default dependency (pocketsphinx>=5.0.4,<6) has a US English model only. Install the mlx or whisper extra and download a multilingual model, then local-voice-live transcribes Mandarin, English and mixed speech. The runtime never downloads a model by itself.

### What audio format does the Python decoder accept?

The live runtime reads PCM WAV, RF64 and BW64 files of any length, from 8 to 192 kHz. The older transcribe() validates uncompressed mono, 16 kHz, signed 16-bit little-endian PCM WAV files (PCM tag 1 or WAVE_FORMAT_EXTENSIBLE PCM subtype) from 1 frame up to 5 minutes (4,800,000 frames / 9,600,000 bytes) with at most 1,024 RIFF chunks. Invalid inputs raise InvalidAudioError before starting the recognizer.

### How are backpressure and teardown handled during bursts or permission revocation?

In TypeScript, createVoiceSession caps queued events (default 256) and returns { status: "backpressure" } without losing control events (end and error always pass through). Call drain() or drainEvents() to clear pressure. On cancel() or revoke(), unconsumed queued text is discarded and onReleaseDevice runs once, before onTerminal.

### How do I install Open Local Voice Runtime v0.4.0?

Open Local Voice Runtime is not published on npm or PyPI. Try the 30-second model-free demos first by cloning the repo and running python3 examples/review_live.py --demo or python3 examples/full_flow.py --demo. Install the TypeScript package from its pinned GitHub tarball URL (https://codeload.github.com/phil8-li/open-local-voice-runtime/tar.gz/79e140fd08d04205c54b81bc35ac733355174ddf), or in Python 3.10+ run pip install '.[mlx]' on Apple silicon, pip install '.[sherpa]' for compact ONNX INT8 models, pip install '.[whisper]' for faster-whisper, or pip install . for PocketSphinx.

### Which runtimes, operating systems, and engines are verified?

Python 3.10–3.14, Node.js 24 and 26, TypeScript 5.9 strict mode, macOS 15+ (Apple silicon), Ubuntu Linux (including unshare -rn blocked-network proofs), headless Chromium, and Windows (audio, journal, and state machine) are tested. qwen-mlx runs on Apple silicon, while sherpa-onnx, faster-whisper, and pocketsphinx run on any CPU. Intel Macs, Safari, Firefox, mobile browsers, Electron, and physical microphones are not yet verified.

### How does crash recovery work with the optional journal and audio spool?

Both storage options are off by default. When enabled, the journal writes each commit before delivering it to the host, and the spool stores uncommitted audio. After a crash such as kill -9, the next process replays committed text, decodes spooled audio, and emits named gaps for audio lost while nothing ran. Neither file is encrypted.

### What accuracy and latency limits were measured on real speech?

Utterances are segmented at 20 to 30 seconds and the default audio buffer holds 60 seconds (10 minutes maximum). On clear speech, Qwen3-ASR 0.6B measured 2.7% English WER, 3.2% Mandarin CER, and 10.8% mixed CER, missing 7 of 268 spoken numbers, so a person should verify names, numbers, and amounts. Under heavy Mac load, p95 final latency reached 10.7 seconds.
