# Limitations

## Not verified

- **Real microphones.** No automated test records audio. Device changes, Bluetooth, sleep, background tabs and permission changes need the [device protocol](DEVICE_PROTOCOL.md).
- **4 and 8 hours at real speed.** Accelerated runs prove the bookkeeping, not eight hours of a real device. [Performance](PERFORMANCE.md) says which is which.
- **Energy use.** Not measured.
- **Windows.** CI tests audio, the journal and the state machine there. No one ran an engine on it.

## Audio

- Input is PCM. Convert compressed formats first.
- One utterance is at most 30 s. A longer one is cut at its quietest point, which can still fall inside a word. `forced` marks the cut.
- Overlapping speakers become one text. There are no speaker names, no noise removal and no punctuation repair.
- Without `onnxruntime` the detector works on loudness only. Fans, music and keyboards can fool it.

## Text

- Accuracy belongs to the engine. The runtime never rewrites what an engine returned.
- Engines can write a number as `20` or as `二十`, and can miss a negation. Do not act on amounts, dates or commands without a confirmation.
- A final can change words that a partial showed as stable. `revised` marks it. Insert commits only.
- No engine here reports a confidence value.
- Word times exist only when `EngineInfo.word_times` is true.

## Storage

- A journal survives the end of the process. After a power loss, the last commits can be missing if the drive did not write its own cache.
- Journals and spools are not encrypted, and nothing deletes them by itself.
- Without a spool, a crash loses the audio after the last commit. At most this is the utterance in progress and what waits in the buffer.
- One process writes a recording at a time.

## Engine host

- With `isolation="thread"`, a call that hangs cannot be stopped. New work waits until it returns.
- `isolation="process"` needs a factory that `pickle` accepts and a script with a `__main__` guard.

## TypeScript

- The package receives events and converts audio. It does not recognize speech.
- `finalText` grows with the recording. Use `collectText: false` and store the commits for bounded memory.
- `gaps` lists the first 1,000 gaps. `gapSamples` counts all.
- **`createVoiceSession`, `createHeadlessTranscriptConsumer` and `replayVoiceStreamEvents` take 4,096 segments by default.** Later segments are refused, and the session can still end with status `end`. That is about 2 hours of speech at one sentence every 2 seconds. Read `segment-limit` in the result of `push()`, in `stats().rejections` or in `rejectedCounts`; set `maxSegments` higher; or use `createLongAudioSession`, which has no such limit. `replay_voice_stream_events` in Python has the same limit and `rejectedCounts`.
- `confirmedText` puts one space between segments, also between Chinese segments and around an empty one. Existing hosts rely on it. Use `joinTranscript(confirmedSegments().map((segment) => segment.text))`.

## Differences between Python and TypeScript

- An empty recording: `LongAudioSession.finish()` in Python says `completed`. `createLongAudioSession` says `recoverable`, unless the producer sends `end`.
- A release callback that raises: Python's `DecodeSession` ends as `error` without text. The TypeScript session keeps its status and its text.
- A lone half of a surrogate pair in text is accepted by both. Python then fails when you encode that text as UTF-8.

## The older clip tools

These stay as they were, so that existing results do not change. Use the live runtime to avoid them.

- `iter_wav_pcm(resample=True)` has no anti-aliasing filter.
- `LongAudioSession` skips speech below about -50 dBFS, blocks while the engine works, and ends on an engine error.
- `local-voice` accepts at most five minutes without `--long`.
