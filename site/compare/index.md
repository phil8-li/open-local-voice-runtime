# Compare Open Local Voice Runtime with Local and Cloud Speech Runtimes

Open Local Voice Runtime focuses on strict offline PCM/WAV validation, deterministic recording isolation, bounded memory, and zero-dependency TypeScript stream handling rather than shipping large multi-gigabyte neural models.

## Feature comparison matrix

| Capability | Open Local Voice Runtime | whisper.cpp / faster-whisper | Browser Web Speech API | Cloud STT SDKs |
| --- | --- | --- | --- | --- |
| Execution model | 100% local CPU (Python) + pure ESM state machine (TS/Browser) | Local CPU/GPU neural inference | Browser-managed (often cloud-backed) | Remote cloud API |
| Recording-ID cross-talk isolation | Built-in (createRecordingRouter + createVoiceSession) | Host must build | Not built-in | Host must build |
| Exact-once device release -> terminal | Enforced in DecodeSession and createVoiceSession | Host must build | Best-effort browser events | Host must build |
| Bounded FIFO backpressure & text-free stats() | Built-in (64 chunks Py / 256 events TS) | Host must build | No queue bounds | Varies by SDK |
| Default English model footprint | ~30-40 MiB PocketSphinx US English (pluggable Recognizer) | 75 MiB to 3+ GiB weights | None locally | Remote hosted |
| Mandarin / multilingual neural accuracy | Requires plugging external offline Recognizer | Strong built-in multilingual | Depends on browser vendor | Strong cloud multilingual |
| English WER & Chinese CER harness | Built-in zero-dep bench_wer_cer.py | Separate tooling | None | Separate tooling |
| License | MIT (PocketSphinx separate dep) | MIT | Proprietary browser API | Commercial / SaaS |

## When Open Local Voice Runtime fits best

- You need deterministic recording isolation so a cancelled dictation's late final can never overwrite or append to the next draft.
- You want strict 16 kHz mono 16-bit WAV/PCM validation, split-sample carry, bounded memory, and single-terminal teardown guarantees.
- You want a zero-dependency TypeScript ESM session/router layer in Node 24+ or the browser paired with any offline or custom transport.
- You need a lightweight CPU-only US English baseline or a clean Recognizer protocol to plug in your own offline English or Mandarin engine.

## When another tool fits better

- You need out-of-the-box high-accuracy multilingual or noisy-far-field neural transcription without wiring an external model (use whisper.cpp or faster-whisper behind the Recognizer protocol).
- You need real-time speaker diarization, punctuation restoration, or hosted streaming billing out of the box (use a dedicated ASR server or cloud SDK).
- You need browser microphone capture UI and OS permission prompts included (Open Local Voice Runtime keeps device ownership and UI strictly in the host).

## Frequently asked questions

### Does Open Local Voice Runtime make any network calls or log user transcripts?

No. Neither the Python decoder nor the TypeScript runtime performs network calls or writes audio or transcript logs. The stats() method deliberately omits recording IDs, transcript text, and error reasons so hosts can collect telemetry without storing speech content.

### How does it prevent a late final from a cancelled recording from contaminating the next draft?

Assign a fresh, never-recycled recordingId to each dictation via createRecordingRouter().register(id) or createVoiceSession({ recordingId }) and tag wire events with that ID. When recording A is cancelled or revoked, the router removes its registration immediately before firing onReleaseDevice and onTerminal, so any late event tagged for recording A returns { status: "ignored", reason: "recording-mismatch" }.

### Can I use the TypeScript package without installing Python or PocketSphinx?

Yes. The Python decoder (local_voice.py) and the TypeScript package (@phil8-li/open-local-voice-runtime) are completely independent with zero runtime coupling. The TypeScript build has zero runtime npm dependencies and runs in Node 24+ ESM and modern browsers.

### Is Mandarin (Chinese) speech recognition bundled by default?

No. The default Python dependency (pocketsphinx>=5.0.4,<6) bundles a US English model only. To transcribe or evaluate Mandarin Chinese CER, plug in a separate offline Mandarin engine through the Recognizer protocol or pass --recognizer module:factory to bench_wer_cer.py --manifest with licensed local audio fixtures.

### What audio format does the Python decoder accept?

transcribe() validates uncompressed mono, 16 kHz, signed 16-bit little-endian PCM WAV files (PCM tag 1 or WAVE_FORMAT_EXTENSIBLE PCM subtype) from 1 frame up to 5 minutes (4,800,000 frames / 9,600,000 bytes) with at most 1,024 RIFF chunks. Invalid inputs raise InvalidAudioError before starting the recognizer.

### How are backpressure and teardown handled during bursts or permission revocation?

In TypeScript, createVoiceSession caps queued events (default 256) and returns { status: "backpressure" } without losing control events (end and error always pass through). Call drain() or drainEvents() to clear pressure. On cancel() or revoke(), unconsumed queued text is discarded and onReleaseDevice runs exactly once before onTerminal.
