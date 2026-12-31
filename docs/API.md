# API reference

Three parts, usable alone:

| Part | Import | Needs |
| --- | --- | --- |
| [Live runtime](#live-runtime) | `local_voice_runtime`, command `local-voice-live` | Python 3.10+. An engine for real speech |
| [Clip and event tools](#clips-and-events-with-local_voice) | `local_voice`, command `local-voice` | Python 3.10+. PocketSphinx for the default engine |
| [Event receiver, PCM converter and display layer](#typescript-api) | `@phil8-li/open-local-voice-runtime`, `/pcm`, `/display` | Node 24+ or a browser |

Every position is an absolute sample offset on one 16 kHz mono timeline. Ranges are half open: `[start, end)`. Divide by 16 for milliseconds. Audio is signed 16-bit PCM, little endian, unless a line says otherwise.

## Live runtime

### `LiveSession`

```python
import sys
from local_voice_runtime import Commit, LiveSession, Problem, open_audio, select_engine

def on_event(event):
    if isinstance(event, Commit) and event.kind == "speech":
        print(event.text)
    elif isinstance(event, Problem):
        print(f"{event.code}: {event.hint}", file=sys.stderr)

with open_audio("meeting.wav") as audio, LiveSession(select_engine(), on_event=on_event) as session:
    for pcm in audio.read():
        session.feed(pcm, timeout=None)     # A capture callback calls feed(pcm) without timeout.
report = session.finish()                   # The same report again: the block has ended the session.
if report.state != "completed" or report.gaps:
    raise SystemExit(f"Not all of the audio has text: {report.state}, {report.gaps} gaps")
```

`LiveSession(engine, *, vad=None, options=LiveOptions(), recording_id="recording", on_event=None, store=None, spool=None)`. `engine` is a factory from `select_engine`, your own factory, or an `EngineHost` that several sessions share. The constructor does not wait for the model: audio is accepted at once.

| Member | What it does |
| --- | --- |
| `feed(pcm, *, start_sample=None, timeout=0) -> bool` | Copies the audio and returns. `False` means that nothing was taken: keep the chunk and offer it again. A sample may be split between two calls |
| `skip(samples, reason)` | Records audio that the host knows is lost: a device change, sleep, revoked access. `reason` has at most 128 bytes |
| `resume(*, skip_utterance=False)` | Tries again after a recoverable `Problem`. With `skip_utterance` the failed utterance becomes a gap |
| `finish(timeout=None) -> LiveReport` | Decodes the rest and ends |
| `cancel() -> LiveReport` | Ends now, closes the stored recording and deletes its spool. No event follows after it returns |
| `next_sample` | Where the next `feed` starts |
| `stats()` | State, engine, detector and counters. Never text, audio or a path |
| `error` | What `on_event`, the detector or the store raised, when the state is `failed` |

Rules for `feed`:

- **Send `start_sample` when your source counts samples.** A jump ahead becomes a gap named `discontinuity`, and a repeated range is dropped. Without it, the session cannot know that the capture lost audio.
- Feed at most 2 s in one call. A longer chunk may never fit beside the open utterance, and then `feed` returns `False` also with `timeout=None`.
- `timeout=None` waits for room, which suits files. A microphone cannot wait: use the default there.

Rules for the end:

- `finish()` can return `recoverable`, because a problem or the timeout stopped it. Call `resume()` and `finish()` again, or open the store in a new session.
- After `with`, a clean exit has called `finish()`. After an exception inside the block, or a problem that nobody resolved, the recording stays open in the store, so a new session can continue it.
- **The block does not raise when the engine or the store failed.** The `Problem` arrives in `on_event`, and `finish()` after the block returns the report with the state `failed`. Check it.
- `cancel()` is the one call that drops accepted audio.

`LiveReport` has `state` (`completed`, `cancelled`, `failed` or `recoverable`), `end_sample`, `confirmed_sample`, `commits`, `gaps`, `text` and `problem`. **A recording can be `completed` and have gaps.** Check `gaps` before you treat the text as whole.

### Events

Events arrive on the session's own thread, and the first one can arrive before the constructor returns. The callback must be quick. In it, `resume`, `cancel`, `stats` and `next_sample` are allowed; `feed`, `skip` and `finish` raise `RuntimeError`.

**Ctrl+C in your program:** Python raises `KeyboardInterrupt` in the main thread, at any point, also between two steps of a lock. A session can then wait forever. Call `feed`, `finish` and `cancel` from another thread, or set a handler for `SIGINT` that only notes the signal. The command does both.

| Event | Fields | Use |
| --- | --- | --- |
| `Partial` | `stable`, `pending`, `index`, `revision`, range, `language` | Show it. Do not insert it: the final can differ |
| `Commit` | `kind`, `text`, `words`, `index`, `revision`, `language`, `reason`, `forced`, `revised`, `level_dbfs`, range | Insert `text` of kind `speech`. It never changes |
| `Problem` | `code`, `detail`, `hint`, `recoverable`, `retry_from_sample` | Do what [troubleshooting](TROUBLESHOOTING.md#error-codes) says |
| `End` | `state`, `end_sample`, `commits`, `gaps` | Last event, once |

A range is `start_sample` and `end_sample`. `Event` is the union of the four. `CommitKind` is `speech`, `silence` or `gap`; a gap has a `reason`, a silence has the peak level in `level_dbfs`. `forced` marks a cut at the length limit, and `revised` a final that does not start with the last stable text. `EndState` is `completed`, `cancelled` or `failed`. `ErrorCode` lists the codes of `Problem` and `EngineError`.

### `LiveOptions`

| Field | Default | Meaning |
| --- | --- | --- |
| `language` | `None` | A language code such as `en`, `en-US` or `zh`, or an English name such as `Mandarin` or `Chinese`. `select_engine`, the session and the engine read each spelling the same way, and refuse a language that the engine does not have. `None`: the engine detects it |
| `phrases` | `()` | A tuple of names and terms for engines that support them. At most 64, with 1,024 characters together |
| `partials` | `True` | `False` saves engine time when nobody watches |
| `endpoint_ms` | `500` | Silence that ends an utterance. It ends earlier when speech and pause together reach `max_buffered_s` minus 2.5 s |
| `speculate_ms` | `160` | Silence before the final decode starts, below `endpoint_ms`. `0` waits for the endpoint |
| `first_partial_ms`, `partial_interval_ms` | `320`, `240` | Audio needed for the first partial and for each next one |
| `partial_full_s` | `4` | Up to this length (0 to `MAX_UTTERANCE_SECONDS`), a partial decodes from the start of the utterance; longer partials decode a rolling ~1 s tail while finals still decode the full utterance. Set `30` to disable windowing |
| `pre_roll_ms` | `200` | Audio kept before the detected start |
| `max_utterance_s` | `20` | A longer utterance is cut at its quietest point. 1 to 30 (`MAX_UTTERANCE_SECONDS`) |
| `max_buffered_s` | `60` | Audio that can wait for the engine. At least `max_utterance_s` + 5, at most 600 (`MAX_BUFFERED_SECONDS`) |
| `stable_holdback` | `2` | Last words or characters that stay pending |
| `overflow` | `"reject"` | A full buffer refuses audio, or records a gap named `overrun` with `"gap"` |

### Engines

| Name | What it does |
| --- | --- |
| `select_engine(name="auto", *, model=None, language=None, phrases=False, memory_mb=None)` | Returns an `EngineFactory` for `qwen-mlx`, `faster-whisper` or `pocketsphinx`. Never downloads. Raises `EngineError` with a `hint` when nothing fits. `memory_mb` is the largest model to load, by default a quarter of the memory |
| `probe_engines()` | What this machine can use, without loading a model: `name`, `available`, `info`, `model`, `memory_mb`, `reason`, `install` for each engine |
| `EngineHost(factory, *, isolation="thread", timeout_s=30, max_queue=64, warmup=True, max_restarts=3)` | One model for many sessions, finals first. Close it yourself |
| `SegmentEngine(recognizer, info)` | Makes an engine from a `SegmentRecognizer` of `local_voice` |
| `QwenMlxEngine(model, *, max_units_per_second=14, cache_limit_mb=128)` | The engine behind `qwen-mlx`, for a model folder of your own |

Your own engine is any class with `info`, `run` and `close`:

```python
from local_voice_runtime import EngineInfo, LiveSession, Recognition

class MyEngine:
    info = EngineInfo("my-engine", languages=("en", "zh"))

    def run(self, request):                 # One finished clip at a time, on one thread.
        seconds = len(request.pcm) / 32000
        return Recognition(f"{seconds:.1f} seconds of speech")   # Raise on failure. Never return a guess.

    def close(self):
        pass

session = LiveSession(MyEngine)             # The class is the factory.
session.cancel()
```

- `EngineInfo(name, word_times=False, phrases=False, languages=None, max_seconds=30)` says what the engine can do. A session that asks for more fails with `engine-unavailable`.
- `RecognitionRequest` has `pcm`, `start_sample`, `final`, `language`, `phrases` and `cancelled()`. Poll `cancelled()` between tokens and return early: the runtime drops that result.
- `Recognition(text, words=(), language=None)` can have `TimedWord`s with positions inside the clip. More than 32 KiB of text or 2,048 words counts as an engine failure.
- `EngineError(code, detail, hint="")` reports a failure with a code. Any other exception becomes `engine-failed`.
- `Engine` is the protocol of the class, and `EngineFactory` is a callable that makes one.

`EngineHost`:

- `start(done)` loads the model and calls `done` with an `EngineInfo` or an `EngineError`. Call it before you record, so that the first text does not wait for the model.
- `submit(request, *, owner, done)`, `withdraw(job)` and `stats()` are what a session uses. `close(timeout=5)` ends the worker.
- `isolation="process"` can stop a hung engine and survives a native crash. It needs a factory that `pickle` accepts and a script with `if __name__ == "__main__":`.
- `timeout_s` limits one request, not the load. The host restarts a dead engine process at most `max_restarts` times in 10 minutes, then it reports `engine-unavailable`.

### Speech detection

`select_vad(name="auto")` uses `SileroVad`, a neural detector, when `onnxruntime`, `numpy` and its model file are present, else `EnergyVad`, which works on loudness. The extras `mlx` and `whisper` install the neural one. `stats()["vad"]` names the one in use.

`EnergyVad(*, margin_db=9, floor_dbfs=-72)` and `SileroVad(model_path=None)` are `Vad`s: classes with `frame_samples`, `probability(frame)` and `reset()`. Use one instance for each recording. `probability` returns a number from 0 to 1. Other values are clamped, NaN counts as speech, and `stats()["detector_errors"]` counts them.

### Audio

`PcmNormalizer(rate, channels=1, sample_format="s16", *, start_sample=0, mode="filter")` turns PCM into 16 kHz chunks, each with `start_sample` and `pcm`:

```python
from local_voice_runtime import PcmNormalizer

normalizer = PcmNormalizer(48_000, channels=2)
source = bytes(48_000 * 4)                                   # One second of stereo silence.
chunks = normalizer.push(source, frame_index=0) + normalizer.flush()
print(sum(len(chunk.pcm) // 2 for chunk in chunks))          # 16000
```

`frame_index` is the source position of the first frame. A jump ahead starts a chunk at its real position. `next_sample` is the position after the last chunk: after a device change, pass it as `start_sample` of a new normalizer. Formats: `s16`, `s24`, `s32`, `f32`. Rates: 8,000 to 192,000 Hz. Channels: at most 32.

`mode="filter"` (default) applies the anti-aliasing windowed-sinc filter and stays recommended for speech recognition. `mode="area"` mixes channels *before* clamping via a box average and maps non-finite float samples to `0` (`[-2, 2, NaN]` at 16 kHz becomes `[-32768, 32767, 0]`, and stereo `(1.5, -0.5)` becomes `16384`), matching `@phil8-li/open-local-voice-runtime/pcm` bit-for-bit. Tones above 8 kHz fold back in `area` mode. Callers can delete custom channel-downmix-before-clamp code.

`open_audio(path, *, repair=False)` returns an `AudioReader` for a PCM WAV, RF64 or BW64 file of any length. `read(start_sample=0, chunk_samples=1600)` yields 16 kHz chunks from any position. It also has `rate`, `channels`, `sample_format`, `samples`, `repaired` and `close()`. `repair=True` accepts a file whose recorder stopped early, and `repaired` says why. Convert compressed audio first.

`transcribe_file(path, engine, *, vad=None, options=None, store=None, on_event=None, repair=False, on_engine_error="stop")` runs one file and returns a `LiveReport`. Its default options have no partials. With `on_engine_error="gap"` a failed utterance becomes a gap and the file goes on.

### Crash safety

```python
from local_voice_runtime import Journal, LiveSession, Spool, open_audio, select_engine

with Journal.open("recordings", "note-42") as journal, Spool("recordings", "note-42") as spool:
    print([commit.text for commit in journal.commits()])     # What an earlier run stored.
    with open_audio("meeting.wav") as audio, \
         LiveSession(select_engine(), recording_id="note-42", store=journal, spool=spool) as session:
        for pcm in audio.read(start_sample=session.next_sample):
            session.feed(pcm, timeout=None)
    report = session.finish()                                # What the block ended with.
    if report.state != "completed":                          # The recording stays open: run this again.
        raise SystemExit(f"{report.state}: {report.problem.hint if report.problem else session.error}")
```

A commit reaches your callback only after the journal stored it. After a crash, open the same folder and recording ID: the session continues after the last commit. The spool also keeps the audio that had no commit yet. A recording that ended cannot continue: use a new recording ID.

**A live source must say where it goes on.** After a restart `next_sample` is the end of what was kept. A file is read again from there, as above. A recorder went on while nothing listened, so pass its own position, `feed(pcm, start_sample=position)`: the audio in between becomes a gap named `discontinuity`. Without it the new audio follows directly on the old one. Then the loss is not named, and all later times are too early.

| Name | What it does |
| --- | --- |
| `Journal.open(directory, recording_id, *, fsync=True)` | Opens or creates the file and takes its lock. Raises `JournalError` with `code` and `offset` |
| `journal.stored` | A `StoredRecording`: `recording_id`, `confirmed_sample`, `next_index`, `ended`, `dropped_bytes` |
| `journal.commits()`, `path`, `append`, `finish`, `close` | The stored commits, the file, and what a session calls |
| `Spool(directory, recording_id, *, max_seconds=600)` | Audio without a commit, at most `max_seconds`. The disk holds up to 10 s more, because a file goes only when all of it has a commit. Make it at least as long as `max_buffered_s`: one long utterance or silence can fill a shorter one, and then nothing frees it. `directory`, `write`, `pending`, `discard_before`, `close` |
| `local_voice_runtime.journal.purge(directory, *, older_than_s)` | Deletes older recordings that no process has open, and returns their paths. A recording that is in use stays, also when the system refuses to delete it. Nothing else deletes a journal |

**The journal holds transcript text. The spool holds speech.** Both are off unless you pass them. Files are readable by the current user only (mode 0600), and they are not encrypted.

To store commits elsewhere, implement `CommitStore` (`stored`, `append`, `commits`, `finish`, `close`). `append` returns only when the commit survives the end of the process, else it raises `OSError`. `AudioSpool` (`write`, `pending`, `discard_before`, `close`) is the same for audio.

### Text and wire helpers

| Name | What it does |
| --- | --- |
| `join_transcript(parts)` | Joins finals: no space between two Chinese or Japanese characters, one space at every other border |
| `is_cjk(char)` | True for characters of scripts without spaces between words |
| `WireEncoder(recording_id, *, continued=False)` | Makes the [lines](#wire-format) that a receiver needs. `encode(event)` returns a list of dictionaries: the event, and before it an `input` or `resume` line when the receiver needs one. `input(end_sample)` reports audio that has no text yet |
| `to_wire(event, recording_id)` | One event as a dictionary, for a log. **A receiver refuses the transcripts of `to_wire` alone**, because it never heard of their audio: use `WireEncoder` |
| `commit_from_wire(raw)` | The reverse for a commit. Raises `KeyError`, `TypeError` or `ValueError` when it is malformed |
| `SAMPLE_RATE`, `MAX_REASON_BYTES`, `SampleRange`, `TimedWord` | 16,000, 128, and the types that both Python modules share |

Send the events of a session to a TypeScript receiver, or to any program that reads lines:

```python
from local_voice_runtime import Commit, WireEncoder

encoder = WireEncoder("note-42")                                              # One for each recording.
lines = encoder.encode(Commit(0, 16000, 0, "speech", text="hello"))           # In on_event: encoder.encode(event).
print([line["type"] for line in lines])                                       # ['input', 'transcript']
```

Write each dictionary as one line of JSON.

A new process that continues a recording for the same receiver makes `WireEncoder(recording_id, continued=True)` and encodes `journal.commits()` first. The receiver drops what it has.

### Optional transcript display layer

Audio-independent display formatting that preserves raw text verbatim and only chooses `""` or `" "` at segment borders when continuity evidence supports it. It never changes default `join_transcript` or committed events, never rewrites digits or character width, and marks missing timestamps honestly as `locatable=False` without fabricating times or confidence.

All names are lazily exported from `local_voice_runtime` (backed by `local_voice_runtime.display`, standard library only):

| Name | What it does |
| --- | --- |
| `format_transcript_display(segments, *, locale="preserve", max_continuous_gap_ms=160)` | Accepts strings, `DisplaySegment`, `Commit`, or wire mappings and returns a `TranscriptDisplay` with `raw_text`, `display_text`, `spans` (`DisplaySpan`), `ambiguities` (`DisplayAmbiguity`), and `timestamp_status` (`complete`, `partial`, `missing`) |
| `join_punctuation(parts)` | Joins pieces of **one continuous utterance** by punctuation and spacing rules without rewriting characters (`增长１０％` + `-5%` -> `增长１０％ -5%`, `12:` + `05` -> `12:05`, `3．` + `14` -> `3．14`). Callers can delete custom regex boundary glue |
| `map_raw_to_display(display, start, end)` / `map_display_to_raw(display, start, end)` | Bidirectional offset mapping returning `DisplayMapping` (`raw`, `display`, `source_indexes`, `source_segment_ids`). Native Python code-point coordinates |
| `to_code_point_offset(text, utf16_offset)` / `to_utf16_offset(text, code_point_offset)` | Convert between UTF-16 code-unit offsets (browser/TypeScript) and Python code-point offsets |
| `TranscriptDisplaySession(recording_id=None, *, locale="preserve", max_continuous_gap_ms=160, max_segments=4096, collect_text=True, start_index=0)` | Streaming projector separating immutable committed chunks (`SettledDisplay`, `TranscriptDisplayState`) from open partials. `push(raw)` returns `TranscriptDisplayPushResult`; `cancel(discard_committed=False)` and `revoke(discard_committed=False)` end the session |

Data types: `DisplayRange`, `DisplayTimeRange`, `DisplaySegment`, `DisplaySpan`, `DisplayAmbiguity`, `TranscriptDisplay`, `DisplayMapping`, `SettledDisplay`, `TranscriptDisplayState`, `TranscriptDisplayPushResult`. In `LiveSession` output, `forced=True` proves mid-utterance continuity while `forced=False` or a `silence`/`gap` commit marks a boundary.

### Optional post-utterance review layer

Optional display-only review of final commits (`local_voice_runtime.review`, lazily exported from `local_voice_runtime`, standard library only, zero model loading). **Recognized text (`Partial`, `Commit`, journals, raw events) is never altered.** Every proposed edit passes a deterministic 15-rule validator (`validate_review`) that rejects out-of-bounds/overlapping/split-grapheme spans, invisible control characters, any modification to numbers/dates/amounts/codes (including notation changes like `二十` -> `20`), negation changes (`不`, `没`, `not`, `no`, `never`, `n't`), deleting repeated words, more than two words added or three removed by all fixes of one text together (a sentence without punctuation, also in parts), unapproved translations, and batch rewrites above 40% of units (skipped only for sentences under 20 code points). A date can be without a digit (`上个月`, `今年初`, `next few weeks`, `end of June`, `morning`), and `before` and `after` belong to it. Numbers, dates and their words that stand side by side are one number, so no edit may put punctuation into it, take punctuation away between two of them, or take its sign away: `三点五`, `四月十四号`, `two point five`, `April 14`, `- 5 degrees`. This holds for the forms that the rules know; [limitations](LIMITATIONS.md#optional-review-layer) names some that they do not. The word after a number counts as its unit, whatever it is. After a single `一`, which is also a part of other words, only the units in the lists count. A fix that is a pair in `terms`, without regard to A-Z case, may change such a word, the language, and any number of words, but never a listed unit, a currency or a negation. Spoken dictation is strictly data (`ReviewRequest.text`), so prompt-injection attempts cannot bypass the validator.

```python
from local_voice_runtime import ReviewController, ReviewTerm, glossary_reviewer, join_punctuation

terms = (ReviewTerm("cooper netties", "Kubernetes", "homophone"),)
with ReviewController(glossary_reviewer(terms)) as controller:
    controller.commit("u1", "in cooper netties")
    controller.wait()
    print(controller.snapshot("u1").display_text)            # in Kubernetes
    print(controller.undo("u1").display_text)                # in cooper netties
print(join_punctuation(["增长１０％", "-5%"]))               # 增长１０％ -5%
```

| Name | What it does |
| --- | --- |
| `validate_review(text, proposals, *, terms=())` | Pure 15-rule validator returning `ReviewOutcome(text, edits, rejected)` without touching original text |
| `glossary_reviewer(terms)` | Offline non-AI `Reviewer` (longest source first, then leftmost, ASCII case-insensitive, word boundaries, `not_after`/`not_before` guards). A capital at the start of a sentence stays (`Pool request` -> `Pull request`), but not in a name with its own capitals (`gRPC`) or for the kind `casing` |
| `load_review_terms(path)` | Loads `{"version": 1, "pairs": [...]}` into `tuple[ReviewTerm, ...]`; rejects digits, negations, duplicates, and empty sources |
| `ReviewController(reviewer, *, terms=(), timeout_ms=3000, max_pending=16, on_change=None)` | Async per-utterance lifecycle (`listening`, `committed`, `reviewing`, `reviewed`, `unchanged`, `skipped`) with `commit`, `supersede`, `cancel`, `undo`, `redo`, `snapshot`, `wait`, text-free `stats()`, and `close()` |

Types: `ReviewKind` (`"term" | "homophone" | "punctuation" | "spacing" | "casing"`), `ReviewState`, `ReviewErrorCode` (`"review-timeout" | "review-failed" | "review-malformed" | "review-rejected" | "review-busy"`), `ReviewRejection`, `ReviewEdit`, `ReviewRequest`, `ReviewTerm`, `ReviewOutcome`, `ReviewSnapshot`, `Reviewer`.

**Host code you can delete:** custom post-ASR regex/LLM safety filters, number/negation guards, per-utterance generation tracking for late/stale reviewer responses, timeout/backpressure wrappers, and separate undo/redo display state.

### Command `local-voice-live`

```text
local-voice-live doctor [--json]
local-voice-live transcribe FILE [--format text|json|srt|vtt] [--repair] [--review-terms FILE]
local-voice-live stream [--rate 16000] [--channels 1] [--sample-format s16|s24|s32|f32] [--spool] [--start-sample N] [--review-terms FILE]
```

`transcribe` and `stream` also take `--engine`, `--model`, `--language`, `--phrase` (repeat it), `--memory-mb N` (the largest model to load; default a quarter of the memory), `--on-engine-error stop|gap`, `--journal DIR`, `--recording-id ID`, and `--review-terms FILE`. `python -m local_voice_runtime` is the same command.

With `--review-terms FILE`, output without the flag stays byte-for-byte identical. In `transcribe`, `text`/`srt`/`vtt` show reviewed display text while `json` keeps `text` and `segments` raw and adds `review`. In `stream`, each speech commit is followed by an extra `{"type":"review","recordingId","segmentIndex","state","displayText","edits":[...],"rejected":N}` line (code-point offsets) while transcript lines, journals, and `finalText` remain raw. Legacy receivers ignore `review` lines.

With `--on-engine-error gap`, an utterance that the engine cannot decode becomes a named gap and the text goes on. By default `transcribe` stops there, and `stream` stops when its buffer is full, at most a minute later.

`stream` reads PCM from standard input, runs the engine in its own process and writes one [event](#wire-format) for each line. With a journal it first writes the stored commits. Messages go to standard error and never hold transcript text. `transcribe` names each gap there.

To start `stream` again after a crash without a hidden loss:

| Option | What it does |
| --- | --- |
| `--spool` | Keeps the audio without final text in the folder of `--journal`, and decodes it in the next run. **It stores speech** |
| `--start-sample N` | Where the first sample of the input sits in the recording, in 16 kHz samples. A recorder that went on passes its own position, and the audio that nobody got becomes a gap. An earlier position repeats nothing |

Without `--start-sample` the input follows directly on what was kept. The highest `endSample` that the new run writes before it reads is that position. With a journal from an earlier run, a line on standard error names it too. If the recorder waited there, nothing is missing. **If it went on, the loss leaves no gap.**

| Exit code | Meaning |
| --- | --- |
| 0 | Complete. Gaps are possible: read `gaps` in the JSON output or the `end` event |
| 2 | Bad input, a journal that cannot be used, or no engine. The message names the fix |
| 3 | Incomplete. The message names the command that continues it |
| 130 | Stopped by Ctrl+C |

The first Ctrl+C ends the input of `stream`: speech that was already heard still becomes text, and a complete result exits with 0. A second Ctrl+C stops at once, and so does the first one of `transcribe`. If even that waits for something, for example a reader that takes no lines, one more Ctrl+C after a second ends the process. A journal survives it.

### Wire format

One JSON object for each line. `createLongAudioSession` reads all of them.

| Type | Fields after `type` and `recordingId` |
| --- | --- |
| `input` | `endSample`: audio received so far. It comes before the events of that audio |
| `resume` | None. The producer goes on: after an `error`, and as the first line of a run with a journal. A receiver drops its partial text, and takes finals again |
| `transcript` | `segmentIndex`, `revision`, `startSample`, `endSample`, `text`, `isFinal`. Partial: `stableText`. Final: `kind`, `forced`, `revised`, and `levelDbfs` and `words` when known. Both: `language` when known |
| `gap` | `segmentIndex`, `startSample`, `endSample`, `reason` |
| `error` | `reason` (a [code](TROUBLESHOOTING.md#error-codes)), `detail`, `recoverable`, `retryFromSample`, `retryHint` |
| `end` | `state`, `endSample`, `segments` (all finals and gaps of the recording, also those of earlier runs), `gaps` |

## Clips and events with `local_voice`

One file without dependencies: you can copy `local_voice.py` alone. PocketSphinx or another engine is needed only to recognize speech.

### Whole WAV files and raw PCM

```python
from local_voice import transcribe

print(transcribe("example.wav"))   # Mono, 16 kHz, 16-bit, at most 5 minutes.
```

- `transcribe(path, recognizer=None)` takes a mono 16 kHz 16-bit PCM WAV file from 1 frame to 5 minutes (`MAX_CLIP_SECONDS`, `MAX_CLIP_FRAMES`, `MAX_CLIP_BYTES`). It checks the file before the recognizer starts, and reads at most `MAX_WAV_CHUNKS` (1,024) chunks of metadata.
- `decode(chunks, recognizer, *, max_bytes=None)` takes raw mono 16 kHz PCM16 chunks (`SAMPLE_RATE`, `CHANNELS`, `SAMPLE_WIDTH`). A sample may be split between two chunks. Raw PCM has no header, so check the format yourself.
- Both return the text, or `""` when the recognizer has none. A `Recognizer` is a fresh object with `start_utt`, `process_raw`, `end_utt` and `hyp`; `hyp` returns a `Hypothesis` with `hypstr`, or `None`.

### Bounded streaming with `DecodeSession`

```python
from local_voice import DecodeSession

class Counter:                       # Stands in for a recognizer.
    def start_utt(self): self.size = 0
    def process_raw(self, data, no_search, full_utt): self.size += len(data)
    def end_utt(self): pass
    def hyp(self): return type("Hypothesis", (), {"hypstr": f"{self.size} bytes"})

with DecodeSession(Counter(), max_buffered_bytes=65_536) as session:
    for chunk in [bytes(640)] * 100:
        if not session.feed(chunk):
            session.drain()
            if not session.feed(chunk):
                raise RuntimeError("Capture stopped or chunk too large")
    print(session.finish())          # 64000 bytes
```

| Option | Default | Meaning |
| --- | --- | --- |
| `max_bytes` | 9,600,000 | The whole recording. `None` removes the limit |
| `max_buffered_chunks`, `max_buffered_bytes` | 64 (`DEFAULT_MAX_BUFFERED_CHUNKS`), `None` | The queue. `feed` returns `False` when it is full: call `drain()` and offer the chunk again |
| `raise_on_backpressure` | `False` | Raise `BackpressureError` instead. The session stays open |
| `frame_bytes` | `0` | An even number joins small chunks into one engine call |
| `high_water_bytes`, `low_water_bytes`, `on_high_water`, `on_low_water` | From `max_buffered_bytes` | Tell the producer once to pause and once to go on. Do not call `feed` or `drain` in them |
| `on_release`, `on_terminal` | `None` | Each runs once when the session ends: first the device, then a `SessionOutcome` |
| `on_event`, `recording_id`, `segment_id`, `detected_language`, `emit_interim`, `hotwords` | `None`, `segment_id="seg-0"` | Send [events](#events-replay-and-capabilities) while it decodes |

- `finish()` returns the text. `stop()` does the same and returns the `SessionOutcome`: `status`, `text`, `reason`, `error`, `bytes_processed`. A `TerminalStatus` is `completed`, `cancelled`, `revoked` or `error`.
- `cancel(reason)`, `abort(reason)`, `revoke(reason)` and `close()` end it without text. During an engine call they take effect when that call returns.
- `partial()` after `drain()` reads provisional text. Only for engines that allow `hyp()` in the middle of speech.
- `stats()` and the properties `outcome`, `closed`, `bytes_received`, `bytes_processed`, `buffered_bytes`, `buffered_chunks`, `dropped_chunks` and the three `max_*` limits show the state. Log `stats()`, not `outcome`, which has text and the exception. `discard_error()` drops a stored exception.
- Use one thread. `feed`, `drain` and `finish` inside a callback do nothing.
- A recognizer can define `process_view(view)` to read audio without a copy. It must not keep the view.
- If `on_release` raises after the text is final, `finish()` raises that error, and `outcome.text` keeps the text. The status is `error` without `on_event`, and `completed` with it.

### Events, replay and capabilities

These mirror the [TypeScript functions](#recording-isolated-sessions) for the same JSON events: `ready`, `transcript`, `end`, `error`.

| Name | What it does |
| --- | --- |
| `parse_voice_stream_event(raw)` | One JSON string to a dictionary, or `None` when it is invalid or too large |
| `validate_voice_stream_event(raw)` | The same, also for a dictionary |
| `VoiceStreamTranscriptReducer(recording_id=None, max_segments=4096, on_overflow="drop")` | Call it with each event. Newer revisions replace older ones, and a final locks its segment |
| `replay_voice_stream_events(events, *, recording_id, max_segments, abort_after_event_index, on_overflow, join)` | Runs a finite list of events. Only an `end` commits the text. The keys of the result equal those of `replayVoiceStreamEvents` |
| `probe_capabilities(recognizer=None, *, languages=DEFAULT_CAPABILITY_LANGUAGES)` | `ProviderCapabilities` with one `CapabilityDetail` for each language, for `hotwords` and for `timestamps`. A `CapabilityStatus` is `available` or `unavailable`, and `unavailable` has a reason |
| `default_pocketsphinx_capabilities()` | The same for the bundled model: English only |
| `apply_hotwords(recognizer, hotwords)` | Passes words to a recognizer with `set_hotwords`, and says if it took them |

Limits: `VOICE_STREAM_MAX_WIRE_BYTES`, `VOICE_STREAM_MAX_TEXT_BYTES`, `VOICE_STREAM_MAX_SEGMENT_ID_LENGTH`, `VOICE_STREAM_MAX_RECORDING_ID_LENGTH`, `VOICE_STREAM_MAX_LANGUAGE_LENGTH`, `VOICE_STREAM_MAX_TIMESTAMP_WORDS`, `DEFAULT_MAX_SEGMENTS` and `DEFAULT_MAX_BUFFERED_EVENTS` have the [values of the TypeScript package](#recording-isolated-sessions). `VOICE_ERROR_CODES` lists the codes of an `error` event.

### Longer recordings with `LongAudioSession`

For new code use [`LiveSession`](#livesession): it does not block, and it has partial text and a journal. This is the segmented path of 0.1.

```python
from local_voice import transcribe_long_audio

result = transcribe_long_audio("meeting.wav", resample=True)
print(result.state, result.text)
```

- `transcribe_long_audio(path, recognizer=None, *, segment_seconds=30, overlap_seconds=1, resample=False, collect_text=True, on_segment=None)` reads one file and returns a `LongAudioProgress`. Use `text` as a whole only when `state` is `completed` and `gaps` is empty.
- `iter_wav_pcm(path, *, chunk_frames=1600, resample=False)` checks the file and yields its audio. `resample=True` averages the channels and interpolates, without an anti-aliasing filter. It takes 4,000 to 768,000 Hz (`MIN_RESAMPLE_RATE`, `MAX_RESAMPLE_RATE`) and 32 channels (`MAX_RESAMPLE_CHANNELS`).
- `LongAudioSession(recognizer=None, *, segment_seconds=30, overlap_seconds=1, on_segment=None, collect_text=True)` takes audio as it arrives. It blocks while the engine works: do not call it on an audio callback thread. `AudioSegmenter` chooses the cut.
- `feed(pcm, *, start_sample=None)` returns the **bytes consumed**. On a short return, stop and keep the rest. `start_sample` says where the audio belongs: a repeated part is dropped, and audio after a missing part is refused until that part arrives.
- A `TimeoutError` or `ConnectionError` of the engine pauses the session, and so does `interrupt(reason, *, recoverable=True)`. `resume()` tries again. Then send what was not consumed, in any order and size.
- `finish(*, end_sample=None)` commits the rest. It says `recoverable` with the reason `missing-input` when refused audio never came back, or when no audio arrived. `end_sample` is the exact end, when the source knows it.
- `progress()` returns a `LongAudioProgress`: `state`, `input_range`, `confirmed_range`, `pending_tail_range`, `segment_index`, `gaps` (`AudioGap`: range, `reason`, `retry_hint`), `text`, `retry_from_sample`, `reason`, and `trailing_bytes`, which is 1 when the audio ended inside a sample.
- `on_segment` gets a `SegmentResult`: range, `segment_index`, `text`, `words`. An exception in it fails the session. `cancel()` drops the text, and `close()` too.
- A `SegmentRecognizer` has `recognize(pcm, *, initial_prompt)` and returns `TimedWord`s relative to its window, with their leading spaces. `PocketSphinxRecognizer(fast=False)` and `FasterWhisperRecognizer(model="base", language=None, cpu_threads=4, use_prompt=False)` are included. The second one never downloads.
- Each window hears the end of the last one again. A word is left out when an equal word is committed at the same time; a repeated word at another time stays. [Limitations](LIMITATIONS.md#the-older-clip-tools) says what can still go wrong at a cut.

### Command `local-voice`

```sh
local-voice clip.wav                                   # {"text": "..."}
local-voice meeting.wav --long --resample --json       # Any length and rate
local-voice meeting.wav --long --recognizer faster-whisper --model small --language zh --json
local-voice --capabilities
```

`--segment-seconds` and `--overlap-seconds` change the windows of `--long`. The bundled model takes `en` and `en-US` only. The command exits with 0 when the text is complete, and with 2 and one line that names the fix when it is not. With `--long --json` it prints what it has in both cases.

### Exceptions of `local_voice`

| Exception | When | What to do |
| --- | --- | --- |
| `InvalidAudioError` (a `ValueError`) | A broken or unsupported WAV file, half a sample at the end, more than `max_bytes` | Convert the file, or start a new recording |
| `BackpressureError` (a `RuntimeError`) | A full queue with `raise_on_backpressure=True` | `drain()`, then feed again |
| `OSError` | The file cannot be read | Check the path and the permission |
| Any exception of the recognizer | Passed on after `end_utt()` ran once | Drop that recognizer and make a new one |

## TypeScript API

ES modules without dependencies. It works without Python, and it does not recognize speech. The [README](../README.md#receive-the-events-in-typescript) has the install command.

| You receive | Use |
| --- | --- |
| Events of `local-voice-live` or another producer with sample positions | [`createLongAudioSession`](#indexed-long-sessions) |
| Provisional and final text of a provider, tagged by recording | [`createVoiceSession`, `createRecordingRouter`](#recording-isolated-sessions) |
| Raw audio in a browser or in Electron | [`createPcmNormalizer`](#convert-captured-audio) |
| Optional display formatting and bidirectional span mapping | [`formatTranscriptDisplay`, `createTranscriptDisplaySession`](#optional-display-layer) |

### Indexed long sessions

```ts
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const recordingId = "note-42"
const session = createLongAudioSession({ recordingId })
session.push({ type: "input", recordingId, endSample: 16000 })
session.push({ type: "transcript", recordingId, segmentIndex: 0, revision: 0,
  startSample: 0, endSample: 16000, text: "check", isFinal: true })
console.log(session.finish().finalText) // check
```

`createLongAudioSession({ recordingId, maxSegments = 4096, collectText = true, startIndex = 0, startSample = 0 })` returns a `LongAudioSession`. [examples/long.mjs](../examples/long.mjs) shows an error and a resume.

- `push(raw)` takes a `LongAudioEvent` or its JSON. It returns a `LongAudioPushResult`: `accepted` with ordered `commits`, `ignored` with a `reason`, or `backpressure`.
- An index is a number from 0, without holes, and each index owns one range. Silence needs an empty final. A final that comes too early waits for the ones before it, at most `maxSegments` of them; above that `push` says `backpressure`, so send it again later.
- `state()` returns a `LongAudioProgress`: `state`, `inputRange`, `confirmedRange`, `pendingTail`, `gaps`, `gapSamples`, `error`, `segmentIndex`, `elapsedMs`, `retryFromSample`, `partialText`, `stableText`, `finalText`. `stableText` is the start of `partialText` that later partials keep.
- `finish()` completes only when every sample has a final or a gap. `resume()` continues after a recoverable `error`: send again from `retryFromSample`. A `resume` event of the producer does the same, so a host of `local-voice-live` or `WireEncoder` calls nothing. `cancel()` ends it.
- One session can read several runs of a producer, for example of `local-voice-live stream --journal` that was killed and started again. It refuses what it has with `stale-or-duplicate`, and that is no error. After an `end`, make a new session.
- The reason `invalid` also stands for a transcript whose `endSample` is above the last `input`, because the session cannot tell a late `input` from a wrong position. The final is then not kept: push it again after the `input`. If your transport can change the order, push `{type:"input", recordingId, endSample}` with the `endSample` of each transcript or gap before it. A lower `input` than the last one does nothing.
- `finalText` grows with the recording. With `collectText: false` it stays empty: store `commits` yourself.
- Types: `LongAudioSessionOptions`, `LongAudioSegment`, `LongAudioGapEvent`, `LongAudioResumeEvent`, `LongAudioEndEvent`, `LongAudioRange`, `LongAudioWord`, `LongAudioGap`, `LongAudioError`.

### Gaps, end and optional fields

- `{type:"gap", recordingId, segmentIndex, startSample, endSample, reason}` stands for audio without a transcript. It arrives in `commits` with `text: ""`, `kind: "gap"` and `reason`, so code that reads `commit.text` still works.
- `{type:"resume", recordingId}` says that the producer goes on with the first sample that has no final. It ends the pause after a recoverable `error`, and drops partial text of a producer that is gone.
- `{type:"end", recordingId, state, endSample}` does the work of `finish()` or `cancel()`. In a pause, `completed` is `ignored` with the reason `paused` and changes nothing, so it must come again after the pause. The state `failed` ends with the error `producer-failed`. If `endSample` is above what arrived, the session stays `recoverable` and shows the missing tail.
- An `end` can also have `segments`, the number of all finals and gaps of the recording, as `local-voice-live` and `WireEncoder` write it. If some of them have not arrived, the `end` is `accepted` and waits: `state` stays as it was until the last one is here. If the transport closes first, call `finish()`: the session is then `recoverable`, and `segmentIndex` is the first one that is missing. `cancel()` does not wait.

**A recording with gaps can be `completed`.** Check `gaps` too. The list keeps the first 1,000 gaps and joins those that touch with the same reason; `gapSamples` counts all of them.

A segment can also carry `kind`, `stableText`, `language`, `forced`, `revised`, `levelDbfs` and `words` (at most 2,048). They are copied when valid and left out when not. A bad optional field never costs you a final.

`joinTranscript(parts)` joins finals: no space between two Chinese or Japanese characters, one space at every other border. `finalText` uses it.

To restore a session after a restart, push what you stored:

```ts
import { readFileSync } from "node:fs"
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const [header, ...lines] = readFileSync("recording.jsonl", "utf8").trim().split("\n").map((line) => JSON.parse(line))
const session = createLongAudioSession({ recordingId: header.recordingId }) // Line 1 is the header of the file.
for (const event of lines) {
  session.push({ type: "input", recordingId: header.recordingId, endSample: event.endSample })
  session.push(event)
}
console.log(session.state().retryFromSample) // Continue the capture here.
```

If you store the text yourself, keep the last commit instead of all events, and start behind it:

```ts
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const last = { segmentIndex: 4999, endSample: 80_000_000 } // From your storage.
const session = createLongAudioSession({ recordingId: "note-42", startIndex: last.segmentIndex + 1, startSample: last.endSample })
console.log(session.state().segmentIndex) // 5000
```

Earlier events are then `stale-or-duplicate`. `finalText`, `gaps` and `gapSamples` hold only what comes after the start. Give both options or none: one alone throws `RangeError`.

### Unified transcript receiver

`createTranscriptReceiver(options?)` (`@phil8-li/open-local-voice-runtime`) unifies disconnect/reconnect handling across both `segmentIndex` (`local-voice-live`) and `segmentId` event families behind one shared core ledger while preserving every legacy API unchanged.

```ts
import { createTranscriptReceiver } from "@phil8-li/open-local-voice-runtime"

const rx = createTranscriptReceiver({ maxSegments: 4096, join: "script" })
rx.push({ type: "transcript", segmentId: "s1", revision: 1, text: "hello", isFinal: true })
rx.push({ type: "transcript", segmentId: "s2", revision: 1, text: "draft", isFinal: false })
rx.disconnect("socket-drop")                  // Finals stay; open partials move to state().unconfirmed.
rx.reconnect()                                // Accepts restarted revisions on open segments; blocks replayed finals.
rx.push({ type: "transcript", segmentId: "s2", revision: 0, text: "world", isFinal: true })
console.log(rx.finish().status, rx.state().finalText) // completed hello world
```

- **Both families, one receiver:** The first segment locks the key family (`segmentIndex` or `segmentId`). A later segment of the other family returns `{ status: "ignored", reason: "invalid" }`.
- **Disconnect-safe & no partial leaks:** `disconnect(reason?)` pauses delivery, preserves already confirmed finals and their keys (blocking duplicates on replay), and moves open partial text into `state().unconfirmed` (never `finalText`). `reconnect()` (or a `resume` event) resumes and allows lower revisions for open segments after a producer restart. `finish()` returns `completed` only when nothing is open and (for indexed streams) no sample is missing. A segment that was refused because its range does not fit, or because it came during a pause, counts as missing until a final covers it. Without sample positions, a new segment that came during a pause stays in `unconfirmed`, and after `reconnect()` in `partialText`, until its key is accepted. An `end` with the state `completed` that comes during a pause is `ignored` as `paused`, but its `endSample` counts: the samples up to there are missing until finals cover them. When something is open or missing, `finish()` returns `incomplete` with `error.code === "missing-final"`, and `unconfirmed` lists the open segments. `cancel()` clears all text. `finish()` without a `reconnect()` judges only what the receiver has seen: it can be `completed`, and the error `disconnected` is then gone. If the producer can have more to send, call `reconnect()` and wait for its `end`.
- **Optional `recordingId`:** Untagged events are accepted until the first tagged event arrives (even if `options.recordingId` is set), after which untagged events return `recording-mismatch`. A wrong tag is always `recording-mismatch`.
- **Explicit overflow:** Exceeding `maxSegments` returns `{ status: "overflow", code: "segment-overflow", maxSegments }` and sets `state().error` (`TranscriptReceiverError`) with zero silent drops.

Types: `TranscriptReceiverOptions`, `ReceivedSegment`, `TranscriptReceiverError`, `TranscriptReceiverState`, `TranscriptReceiverPushResult`, `TranscriptReceiver`.

**Host code you can delete:** seen-segment ID sets, per-segment revision comparators, reconnect final caches, cross-family text joiners, missing-`recordingId` guards, and separate overflow counters.

### Convert captured audio

```ts
import { createPcmNormalizer, encodePcm16 } from "@phil8-li/open-local-voice-runtime/pcm"

const pcm = createPcmNormalizer({ sampleRate: 48000, channels: 2 })
const planes = [new Float32Array(480), new Float32Array(480)] // 10 ms from an audio worklet.
for (const { startSample, samples } of [...pcm.push(planes, 0), ...pcm.flush()]) {
  console.log(startSample, encodePcm16(samples).length) // Mono 16 kHz, little endian.
}
```

- `createPcmNormalizer({ sampleRate, channels = 1, startSample = 0, mode = "filter" })` (`PcmNormalizerOptions`) returns a `PcmNormalizer`. `push(input, frameIndex?)` takes interleaved `Float32Array` or `Int16Array` samples, or one `Float32Array` for each channel, and returns `PcmChunk`s. Any split of the input gives the same samples as the Python `PcmNormalizer`.
- `mode: "filter"` (default) uses the anti-aliasing windowed-sinc filter and stays the recommended choice for speech recognition. `mode: "area"` mixes channels *before* clamping via a box average and maps non-finite floats (`NaN`, `Infinity`) to `0`, matching Python `PcmNormalizer(..., mode="area")` bit-for-bit (tones above 8 kHz fold back). Callers can delete custom pre-clamp channel downmixers.
- `frameIndex` is the source position of the first frame, `currentFrame` in a worklet. A jump ahead starts a chunk at its real position: send that `startSample`, and the runtime records the gap. A repeated range is dropped.
- `flush()` returns the last samples when capture stops. For a device with another rate, make a new normalizer with `startSample: old.nextSample`.
- In `"filter"` mode, floats are clamped and rounded, and a NaN, missing channel, broken frame or position above `Number.MAX_SAFE_INTEGER` throws `RangeError` without moving the stream.
- Rates are whole numbers from 8,000 to 192,000 Hz. A rate that shares no factor with 16,000, for example 47,999 Hz, needs a large filter table on first use.

[examples/browser-capture](../examples/browser-capture/) shows it with an audio worklet.

### Recording-isolated sessions

For a provider that sends `ready`, `transcript`, `end` and `error` events. A late final of a cancelled recording never reaches the next draft.

```ts
import { createRecordingRouter } from "@phil8-li/open-local-voice-runtime"

const router = createRecordingRouter({ maxRecordings: 16 })
const recording = router.register("note-42", {
  onReleaseDevice: () => console.log("release the microphone"),
  onTerminal: ({ status }) => console.log(status),
})
router.push({ type: "transcript", recordingId: "note-42", segmentId: "s", revision: 1, text: "hello", isFinal: true })
router.push({ type: "end", recordingId: "note-42" })
console.log(recording.drainEvents()[0]?.text) // hello
console.log(router.push({ type: "end", recordingId: "note-42" }).status) // ignored
```

| Name | What it does |
| --- | --- |
| `parseVoiceStreamEvent(raw)` | JSON text to a `VoiceStreamEvent`, or `null`. Unknown fields are left out |
| `createVoiceStreamTranscriptReducer({ recordingId, maxSegments = 4096, onOverflow = "drop" })` | A function from each `VoiceTranscriptEvent` to a `VoiceTranscript`, or `null` when it is stale, repeated or above the limit |
| `createVoiceSession({ recordingId, maxSegments, maxBufferedEvents = 256, onTerminal, onReleaseDevice })` | One recording with a bounded queue. Returns a `BufferedVoiceSession` |
| `createRecordingRouter({ maxRecordings = 256, maxSegments, maxBufferedEvents })` | Many recordings on one transport: `register(id, options?)`, `push(raw)`, `stats()` |
| `createHeadlessTranscriptConsumer(options)` | A session that keeps the text: `push`, `stop`, `abort`, `revoke`, `interimText`, `confirmedText`, `confirmedSegments`, `state`, `stats`. `stop()` commits, `abort()` drops |
| `replayVoiceStreamEvents(events, options)` | The same for a finite list. Only an `end` commits the text |

`push()` returns a `VoiceSessionPushResult`: `accepted`, `ignored` with a `reason`, or `backpressure`. After `backpressure` call `drain()` and push again. `end` and `error` always pass.

A session has `drain(maxEvents?)` for text, `drainEvents(maxEvents?)` for whole events from the same queue, `cancel(reason?)`, `revoke(reason?)`, `state()` and `stats()`. Queued text stays readable after `end` and `error`; `cancel` and `revoke` drop it. `onReleaseDevice` runs once, before `onTerminal`. `stats()` has counts only.

- **Use a new recording ID each time.** The router forgets an ID when its recording ends. An ID is not authentication.
- Pass an ID to `createVoiceSession` and to the reducer too, and tag the events with it. Without an ID, one session takes every event.
- Objects must have plain data properties: getters are not read.
- The consumer and the replay take `onOverflow: "drop" | "throw"` and `join: "space" | "script"`. **A result with `droppedSegments` is incomplete, also with the status `end`.** `"script"` joins with the rule of `joinTranscript`.
- `timestamps` on a transcript is optional: `{ startMs, endMs, words? }`, at most 2,048 words.

| Limit | Value |
| --- | --- |
| `VOICE_STREAM_MAX_WIRE_BYTES` | 65,536 for one event |
| `VOICE_STREAM_MAX_TEXT_BYTES` | 32,768 for one text |
| `VOICE_STREAM_MAX_SEGMENT_ID_LENGTH`, `VOICE_STREAM_MAX_RECORDING_ID_LENGTH` | 128 bytes |
| `VOICE_STREAM_MAX_LANGUAGE_LENGTH` | 64 bytes |
| `VOICE_STREAM_MAX_TIMESTAMP_WORDS` | 2,048 |
| `DEFAULT_MAX_SEGMENTS`, `DEFAULT_MAX_BUFFERED_EVENTS` | 4,096 and 256 |

Types: `VoiceErrorCode`, `VoiceWordTimestamp`, `VoiceTranscriptTimestamps`, `VoiceStreamTranscriptReducer`, `VoiceStreamTranscriptReducerOptions`, `VoiceSession`, `VoiceSessionOptions`, `VoiceSessionState`, `VoiceSessionStatus`, `VoiceSessionStats`, `VoiceSessionTerminalEvent`, `VoiceSessionTerminalStatus`, `RecordingRouterOptions`, `HeadlessTranscriptConsumer`, `VoiceTranscriptOptions`, `VoiceConfirmedSegment`, `VoiceStreamReplayOptions`, `VoiceStreamReplayResult`.

### Capabilities

`probeVoiceProviderCapabilities(provider?, languages?)` says what a provider declares, for languages, hotwords and timestamps. Everything undeclared is `unavailable`, with a reason.

```ts
import { probeVoiceProviderCapabilities } from "@phil8-li/open-local-voice-runtime"

const { languages } = probeVoiceProviderCapabilities({ provider: "my-engine", languages: ["en"], timestamps: true })
console.log(languages.en?.status, languages.zh?.status) // available unavailable
```

Without a provider it describes PocketSphinx, which is `DEFAULT_POCKETSPHINX_CAPABILITIES`: English only. `DEFAULT_CAPABILITY_LANGUAGES` is the list that it checks. Types: `VoiceProviderDescriptor`, `VoiceProviderCapabilities`, `VoiceCapabilityDetail`, `VoiceCapabilityStatus`.

### Optional display layer

Import from `@phil8-li/open-local-voice-runtime/display`. Zero runtime dependencies, isolated from the core entry so `dist/index.js` stays unchanged.

```ts
import {
  createTranscriptDisplaySession,
  formatTranscriptDisplay,
  mapDisplayToRaw,
  mapRawToDisplay,
} from "@phil8-li/open-local-voice-runtime/display"

const view = formatTranscriptDisplay(
  [
    { text: "3", startSample: 0, endSample: 1600, forced: true },
    { text: ".", startSample: 1600, endSample: 2400, forced: true },
    { text: "14", startSample: 2400, endSample: 4000 },
  ],
  { locale: "preserve" },
)
console.log(view.displayText) // 3.14
console.log(mapRawToDisplay(view, 0, 4).display) // { start: 0, end: 4 }
console.log(mapDisplayToRaw(view, 0, 4).raw) // { start: 0, end: 4 }

const live = createTranscriptDisplaySession({ recordingId: "r1", collectText: false })
live.push({ type: "transcript", recordingId: "r1", segmentIndex: 0, revision: 0, text: "A", isFinal: true, forced: true })
live.push({ type: "transcript", recordingId: "r1", segmentIndex: 1, revision: 0, text: "-007", isFinal: true })
```

| Name | What it does |
| --- | --- |
| `formatTranscriptDisplay(segments, options?)` | Formats strings or `DisplaySegment`s (`LongAudioSegment`, `VoiceConfirmedSegment`, and `VoiceTranscriptEvent` fit directly) into a `TranscriptDisplay` (`rawText`, `displayText`, `spans`, `ambiguities`, `timestampStatus`). Only adjusts `""` vs `" "` at segment borders; never alters characters or digits |
| `joinPunctuation(parts)` | Joins pieces of **one continuous utterance** using punctuation-spacing rules without altering any character (`joinPunctuation(["增长１０％", "-5%"]) === "增长１０％ -5%"`, `["12:", "05"]` -> `"12:05"`, `["3．", "14"]` -> `"3．14"`). Parity with Python `join_punctuation`. Callers can delete custom boundary-spacing regexes |
| `mapRawToDisplay(display, start, end)` / `mapDisplayToRaw(display, start, end)` | Bidirectional UTF-16 offset mapping returning `DisplayMapping` (`raw`, `display`, `sourceIndexes`, `sourceSegmentIds`) |
| `toCodePointOffset(text, utf16Offset)` / `toUtf16Offset(text, codePointOffset)` | Convert UTF-16 code units to/from Unicode code points for cross-runtime parity with Python |
| `createTranscriptDisplaySession(options?)` | Streaming `TranscriptDisplaySession` (`push`, `state`, `cancel`, `revoke`) separating immutable settled commits (`SettledDisplay`) from provisional partials, enforcing recording isolation, revision monotonicity, zero duplicate commits, and bounded memory with `segmentIndex` + `collectText: false` |

Options and types: `DisplayContinuity` (`"continuous" | "boundary" | "unknown"`), `DisplayLocale` (`"preserve" | "zh" | "en"`), `DisplayRange`, `DisplayTimeRange`, `DisplaySegment`, `TranscriptDisplayOptions`, `DisplaySpan`, `DisplayAmbiguityKind` (`"decimal-vs-sentence-period" | "id-vs-subtraction" | "leading-zero-id-or-date" | "time-gap-boundary" | "missing-continuity" | "numeric-adjacency" | "fullwidth-numeric-punctuation"`), `DisplayAmbiguity`, `TranscriptDisplay`, `DisplayMapping`, `TranscriptDisplaySessionOptions`, `SettledDisplay`, `TranscriptDisplayPushResult`, `TranscriptDisplayState`, `TranscriptDisplaySession`.

See [limitations](LIMITATIONS.md#optional-display-layer) for explicit boundaries and [migration](MIGRATION.md#optional-display-layer-display) for rollback instructions.

### Optional review layer

Import from `@phil8-li/open-local-voice-runtime/review`. Zero runtime dependencies, offline, identical 15-rule validator to `local_voice_runtime.review`, using native JavaScript UTF-16 offsets (with helpers to convert to/from Python code-point offsets). Recognized text is never mutated.

```ts
import {
  createReviewController,
  glossaryReviewer,
  validateReview,
} from "@phil8-li/open-local-voice-runtime/review"

const reviewer = glossaryReviewer([{ source: "cooper netties", target: "Kubernetes", kind: "homophone" }])
const checked = validateReview("in cooper netties", reviewer({ text: "in cooper netties" }))
console.log(checked.text) // in Kubernetes

const controller = createReviewController(reviewer, { timeoutMs: 3000 })
controller.commit("u1", "in cooper netties")
await controller.wait()
console.log(controller.snapshot("u1").displayText) // in Kubernetes
console.log(controller.undo("u1").displayText)     // in cooper netties
```

| Name | What it does |
| --- | --- |
| `validateReview(text, proposals, options?)` | Pure 15-rule validator returning `ReviewOutcome` (`text`, `edits`, `rejected`) in UTF-16 offsets. Rejects number/date/amount/unit/code changes (also a comma inside a number or date, or one that goes between two), negation edits, repetition deletions, control characters and look-alike letters, added or removed sentences (more than two words added or three removed by all edits together), unapproved translations, and >40% batch rewrites (>=20 code points) |
| `glossaryReviewer(terms)` | Offline non-AI reviewer matching `ReviewTerm[]` (longest source first, then leftmost, ASCII case-insensitive, word boundaries, `notAfter`/`notBefore` guards). Capitals as in Python |
| `createReviewController(reviewer, options?)` | Async per-utterance `ReviewController` (`commit`, `supersede`, `cancel`, `undo`, `redo`, `snapshot`, `wait`, text-free `stats()`, `close`) with AbortSignal timeout (default 3000 ms), stale-result dropping, and utterance isolation |
| `toCodePointEdits(text, edits)` / `toUtf16Edits(text, edits)` | Convert `ReviewEdit[]` offsets between UTF-16 code units and Python/wire Unicode code points |

Types: `ReviewKind`, `ReviewState`, `ReviewErrorCode`, `ReviewRejection`, `ReviewEdit`, `ReviewRequest`, `ReviewTerm`, `ReviewOutcome`, `ReviewSnapshot`, `Reviewer`, `ReviewControllerOptions`, `ReviewStats`, `ReviewController`.

**Host code you can delete:** custom post-utterance review queues, `AbortController` timeout/supersede guards, number/negation/prompt-injection guardrails, UTF-16/code-point span converters, and display undo/redo stacks.

### Incremental decoding, latency splits, and `sherpa-onnx` (Python)

- **`StreamingDecoder` / `IncrementalEngine`**: additive protocols in `local_voice_runtime.contracts` for engines that keep state between chunks (`open(request) -> StreamingDecoder` with `push(pcm)`, `finish()`, `close()`). Declared via `EngineInfo(..., streaming=True, streaming_final=..., alternatives=...)`. Existing clip-based `Engine` adapters keep working unchanged.
- **`LiveSession.flush()`**: immediately closes the open utterance without waiting for `endpoint_ms` silence or inserting a gap, preserving any carried odd byte.
- **`LiveSession.level` and `on_level`**: `0.0` to `1.0` normalized audio peak updated up to ~20 Hz without exposing raw PCM samples (`level_errors` counted in `stats()`).
- **`FinalTiming` and `PartialTiming`**: text-free latency breakdowns (`detector_wait_ms`, `queue_wait_ms`, `engine_time_ms`, `store_ms`, `total_ms`) exposed via `LiveSession.timings()` and `LiveSession.partial_timings()`. `LOW_LATENCY` is an opt-in `LiveOptions` preset (`first_partial_ms=200`, `partial_interval_ms=160`, `speculate_ms=96`, `endpoint_ms=320`); default `LiveOptions()` is unchanged.
- **`SherpaOnnxEngine` and `SherpaStreamingDecoder`**: optional offline ONNX engine adapter (`select_engine("sherpa-onnx", ...)` or `pip install '.[sherpa]'`), supporting streaming Zipformer bilingual zh-en (with hotwords), streaming Paraformer bilingual zh-en, and SenseVoice-Small INT8 (`zh`, `en`, `ja`, `ko`, `yue`).

### Evidence-based review and user-wins lock (Python & TypeScript)

- **`ReviewController.lock(utterance_id)` / `lock(utteranceId)`**: cancels any open review, keeps the current text, disables undo/redo, and causes later `commit`/`supersede` calls for that ID to stay locked without invoking the reviewer (bounded at 4,096 locked IDs). `ReviewRequest` accepts optional `alternatives` (N-best engine readings, also populated via `LiveOptions(alternatives=N)` on supported engines such as `faster-whisper`) and `context`.
- **`evidence_reviewer` and `compose_reviewers`** (`local_voice_runtime.evidence`): combines corroborating `Signal` values (`ALL_SIGNALS`: `"alternatives"`, `"terms"`, `"context"`, `min_signals=2` default) with the phonetic sound gate, context veto, strict tie rejection, and `validate_review`.

### Uninterrupted sessions across views (Python & TypeScript)

See [docs/SESSIONS.md](SESSIONS.md) for runnable Python and TypeScript examples.

- **Python (`local_voice_runtime.session`, lazily exported from `local_voice_runtime`)**: `RecordingSession`, `SessionHub`, `SessionSnapshot`, `SessionUpdate`, `Delivery`, `SessionStatus`, `SessionState`, `UpdateKind`, `LockReason`.
- **TypeScript (`@phil8-li/open-local-voice-runtime/session`)**: `createRecordingSession`, `RecordingSessionOptions`, `RecordingSession`, `SessionSnapshot`, `SessionUpdate`, `Delivery`, `SessionStatus`, `SessionState`, `LockReason`.

### Personal terms profile and display hints (Python & TypeScript)

See [docs/PROFILES.md](PROFILES.md) for runnable Python and TypeScript examples.

- **Python (`local_voice_runtime.profile`, lazily exported from `local_voice_runtime`)**: `TermProfile`, `ProfileStore`, `FileProfileStore`, `ProfileTerm`, `DisplayHints`, `TermStatus`, `TermMode`, `LearnReason`, `NumberStyle`, `PunctuationStyle`, `are_similar_sounding`, `sound_key`, `PROFILE_VERSION`, `MAX_PHRASES`, `MAX_PHRASE_CHARS`, `MAX_PROFILE_TERMS`, `MAX_CONTEXT_WORDS`, `MAX_TERM_CHARS`, `MAX_TERM_UNITS`.
- **TypeScript (`@phil8-li/open-local-voice-runtime/profile`)**: `createTermProfile`, `openTermProfile`, `TermProfile`, `TermProfileOptions`, `ProfileStore`, `ProfileTerm`, `DisplayHints`, `FormatKey`, `TermStatus`, `TermMode`, `LearnReason`, `NumberStyle`, `PunctuationStyle`, `areSimilarSounding`, `soundKey`, `PROFILE_VERSION`, `MAX_PHRASES`, `MAX_PHRASE_CHARS`, `MAX_PROFILE_TERMS`, `MAX_CONTEXT_WORDS`, `MAX_TERM_CHARS`, `MAX_TERM_UNITS`.

### Offline model manifests, verification, and atomic activation (Python)

See [docs/MODELS.md](MODELS.md) for runnable examples and integrity boundaries.

- **Python (`local_voice_runtime.models`, lazily exported from `local_voice_runtime`)**: `ModelManifest`, `ModelFile`, `ModelRequirements`, `ModelReadiness`, `ModelState`, `ModelCheckMode`, `ModelError`, `ModelErrorCode`, `create_manifest`, `parse_manifest`, `serialize_manifest`, `manifest_digest`, `activate_model`, `model_readiness`, `model_path`, `remove_unused`, `current_platform`, `MANIFEST_VERSION`, `MAX_MANIFEST_FILES`, `MAX_MANIFEST_BYTES`, `MAX_FILE_PATH_BYTES`.
