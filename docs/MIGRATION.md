# Migration

## From 0.2 to 0.3

All 0.1 and 0.2 exports, wire formats, and journal format 1 remain compatible.

- **Windowed partials after 4 s (`partial_full_s=4`):** Finals still decode the complete utterance, so final text and accuracy do not change. If your application prefers full-utterance live previews over reduced partial decode audio, pass `LiveOptions(partial_full_s=30)`.
- **Unified TypeScript receiver (`createTranscriptReceiver`):** Replaces custom host glue across both `segmentIndex` and `segmentId` streams while keeping `createLongAudioSession`, `createVoiceSession`, `createHeadlessTranscriptConsumer`, and `replayVoiceStreamEvents` unchanged. Hosts adopting `createTranscriptReceiver` can delete:
  - Their set of seen segment IDs
  - Per-segment revision comparison logic
  - The list of confirmed finals kept across a reconnect
  - Custom text joining between commits
  - Checks for missing `recordingId` fields
  - Custom overflow counters
- **Optional post-utterance review (`./review` and `local_voice_runtime.review`):** Opt-in display layer; callers who do not opt in see byte-for-byte identical output. Hosts adopting it can delete custom post-ASR safety validators, number/negation guards, timeout/supersede race guards, and separate display undo/redo state.
- **PCM `area` mode and `join_punctuation` / `joinPunctuation`:** Opt-in helpers allowing hosts to delete custom pre-clamp channel downmixers and single-utterance punctuation-spacing regexes.

## From 0.1 to 0.2

Nothing to convert: 0.1 stored no data. All its exports, flags and events still work.

1. Update the pin and install.
2. Run your tests.
3. Check the results below. They changed because they were wrong.

| Result | 0.1 | 0.2 |
| --- | --- | --- |
| Finals joined by `LongAudioProgress.text` and `finalText` | `我们明天 再讨论` | `我们明天再讨论` |
| A word at a forced cut in `LongAudioSession` | Could appear twice, or in pieces: `hel hello` | The cut moves before the word, and a second reading is left out. [Rare cases stay](LIMITATIONS.md#the-older-clip-tools) |
| `LongAudioSession`: audio that was refused during a pause and never sent again | `completed` | `recoverable`, reason `missing-input`, with the gap |
| `LongAudioSession.finish()` without any audio | `completed` | `recoverable`, as in TypeScript. `finish(end_sample=0)` completes it |
| `LongAudioSession`: an engine result outside its audio | Reason `ValueError` | Reason `invalid-engine-result` |
| `DecodeSession` with a release callback that raises | No text | The text stays in `outcome.text` |
| `iter_wav_pcm(resample=True)` below 4,000 Hz | Up to 16,000 times the input | `InvalidAudioError` |
| `probeVoiceProviderCapabilities` with `hotwords: true` or `timestamps: true` for `pocketsphinx`, `pocketsphinx-en-us` or `pocketsphinx_en_us` | Accepted | `unavailable`. Give your own adapter another name |
| Error rates of accented words in `bench_wer_cer.py` | Accents dropped or split | Whole words. `tokenizer_version` is 2 |

In TypeScript, `LongAudioEvent` has three more members, `gap`, `resume` and `end`: an exhaustive `switch` needs three more cases. A recording can now be `completed` with gaps, but only when the producer sends `gap` events. Check `state().gaps`.

`confirmedText` still puts one space between segments. Pass `join: "script"` for Chinese and Japanese.

## Optional display layer (`./display`)

No change is required. `joinTranscript`, `finalText` and `confirmedText` keep their existing separators. For a separate view, pass the original commits or confirmed segments, not the joined string:

```js
import { joinTranscript } from "@phil8-li/open-local-voice-runtime"
import { formatTranscriptDisplay } from "@phil8-li/open-local-voice-runtime/display"

const parts = ["3", ".", "14"]
joinTranscript(parts) // "3 . 14" as before
const segments = parts.map(text => ({ text, continuity: "continuous" }))
const view = formatTranscriptDisplay(segments)
view.displayText // "3.14"
```

Only mark a border continuous when the producer knows it is. Plain strings supply no timing evidence. Review `view.ambiguities` before approving text. Keep storing the original events: the view changes only spaces at borders, not those events. Python exposes the same contract lazily via `from local_voice_runtime import format_transcript_display, TranscriptDisplaySession`. To roll back, remove the display import and show the original joined text again. No journal conversion is needed.

## Move to the live runtime

Do it when you want partial text, a fast final, a journal, or an engine other than PocketSphinx.

```python
from local_voice import FasterWhisperRecognizer, LongAudioSession
from local_voice_runtime import LiveSession, select_engine

# 0.1: blocks while the engine works, text every 30 s
old = LongAudioSession(FasterWhisperRecognizer("small"), on_segment=print)
old.finish()

# 0.2: returns at once, partial text, final text after each pause
new = LiveSession(select_engine("faster-whisper"), on_event=print)
new.finish()
```

| 0.1 | 0.2 |
| --- | --- |
| `feed()` returns bytes consumed | `feed()` returns `True` or `False`. `False` took nothing |
| `on_segment(SegmentResult)` on your thread | `on_event(Commit)` on the session's thread |
| `interrupt("disconnected")` | `skip(samples, "disconnected")` when the audio is lost. Nothing when you still have it |
| `progress()` | `stats()` and the events |
| A recognizer with `recognize()` | The same, inside `SegmentEngine(recognizer, EngineInfo("name"))` |
| `iter_wav_pcm(path, resample=True)` | `open_audio(path).read()` |

## Go back to 0.1

1. Stop the process.
2. Install the older commit.

Journals stay on disk. 0.1 does not open them and does not change them. Each line is JSON with a `text` field, so you can read them with any tool, and [the TypeScript session](API.md#gaps-end-and-optional-fields) of 0.1 reads the lines too. When you install 0.2 again, an open recording continues after its last commit. This order was rehearsed with one journal: 0.1, 0.2 (killed), 0.1, 0.2, 0.1.

Audio in a spool also stays. 0.1 does not know it, so delete the folders `*.audio` if you do not come back.

## Turn off one part and stay on 0.2

| Behavior | Turn it off with |
| --- | --- |
| Partial text | `LiveOptions(partials=False)` |
| Final decode before the endpoint | `LiveOptions(speculate_ms=0)` |
| Engine in its own process | `EngineHost(..., isolation="thread")` |
| Neural speech detector | `select_vad("energy")` |
| Automatic engine choice | `select_engine("pocketsphinx")` or another name |
| Journal and spool | Do not pass them. They are off by default |
