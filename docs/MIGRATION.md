# Migration

## From 0.1 to 0.2

Nothing to convert: 0.1 stored no data. Update the package, run your tests, and check two results that changed because they were wrong:

| Result | 0.1 | 0.2 |
| --- | --- | --- |
| Finals joined by `LongAudioProgress.text` and `finalText` | `我们明天 再讨论` | `我们明天再讨论` |
| A word at a forced cut in `LongAudioSession` | Could appear twice: `hel hello` | Once. The cut moves before the word |

`probeVoiceProviderCapabilities` no longer accepts `hotwords: true` or `timestamps: true` from a descriptor named `pocketsphinx`, `pocketsphinx-en-us` or `pocketsphinx_en_us`. Give your own adapter another name.

`confirmedText` of the headless consumer and of the replay still puts one space between segments.

## Move to the live runtime

Do it when you want partial text, a fast final, a journal, or an engine other than PocketSphinx.

```python
# 0.1: blocks while the engine works, text every 30 s
session = LongAudioSession(FasterWhisperRecognizer(model), on_segment=receive)

# 0.2: returns at once, partial text, final text after each pause
session = LiveSession(select_engine("faster-whisper"), on_event=receive)
```

| 0.1 | 0.2 |
| --- | --- |
| `feed()` returns bytes consumed | `feed()` returns `True` or `False`. `False` took nothing |
| `on_segment(SegmentResult)` on your thread | `on_event(Commit)` on the session's thread |
| `interrupt("disconnected")` | `skip(samples, "disconnected")` when the audio is lost. Nothing when you still have it |
| `progress()` | `stats()` and the events |
| A recognizer with `recognize()` | The same, inside `SegmentEngine(recognizer, EngineInfo("name"))` |
| `iter_wav_pcm(path, resample=True)` | `open_audio(path).read()` |

## TypeScript

- `createLongAudioSession` may now report `completed` for a recording with gaps. Only a producer that sends `gap` events can cause it. Check `state().gaps`.
- `LongAudioEvent` has two more members, `gap` and `end`. An exhaustive `switch` over it needs two more cases.

## Go back to 0.1

1. Stop the process.
2. Install the older commit.

Journals stay on disk. 0.1 does not read them and does not change them. Each line is JSON with a `text` field, so you can read them with any tool. When you install 0.2 again, the recording continues at its last commit.

To turn off one new behavior and stay on 0.2:

| Behavior | Turn it off with |
| --- | --- |
| Partial text | `LiveOptions(partials=False)` |
| Final decode before the endpoint | `LiveOptions(speculate_ms=0)` |
| Engine in its own process | `EngineHost(..., isolation="thread")` |
| Neural speech detector | `select_vad("energy")` |
| Automatic engine choice | `select_engine("pocketsphinx")` or another name |
