# Troubleshooting

Start with `local-voice-live doctor`. It lists the engines, what is missing with the command that installs it, and the detector in use. It loads no model.

## Error codes

The code is in `Problem.code`, in `EngineError.code` and `JournalError.code`, in `reason` of an `error` event, and in the message of the command. After a recoverable problem the audio is still in memory.

| Code | What happened | What the host does |
| --- | --- | --- |
| `engine-unavailable` | No engine could start, the engine process died 4 times in 10 minutes, or the engine cannot do what the options ask | Run `doctor`, install what it names, then `resume()` or run the command again. When `recoverable` is false, change `language` or `phrases` and start a new session |
| `engine-failed` | The engine failed twice on one utterance. `detail` has the type of the error, `output-limit` for text that repeats, or `process-died` | `resume()` to try again, or `resume(skip_utterance=True)` to record a gap and go on. For the command: `--on-engine-error gap` |
| `engine-timeout` | One request took longer than the limit, 30 s by default | The same. If it repeats, use a smaller model or a higher `timeout_s` |
| `engine-stalled` | A request that timed out still runs, so no new one can start | Wait and `resume()`. Use `EngineHost(..., isolation="process")` so that a hung call can be stopped |
| `storage-failed` | The journal or the spool could not write, or the spool is full | Free disk space, then `resume()`. For the spool, feed again from `next_sample` |
| `journal-busy` | Another process has this recording open | Stop that process, or use another recording ID |
| `journal-corrupt` | A record before the last one is damaged | Keep the file. Continue in a new folder. The error has the byte offset, and earlier lines are readable JSON |
| `journal-version` | A newer version wrote the file | Install that version, or use another folder |
| `invalid-audio` | Not PCM audio, or an unreadable file | Convert it: `ffmpeg -i input.m4a -c:a pcm_s16le output.wav`. For a recording that stopped early, add `--repair`. In Python it is an `InvalidAudioError` |

The command has four messages of its own: `invalid-options` (a wrong value of an option), `journal-ended` (`stream` with the ID of a finished recording: pass a new `--recording-id`), `io-error` (a file could not be read or written), and `Incomplete ...` with the command that continues.

The TypeScript session has three reasons of its own:

| Reason | What happened | Fix |
| --- | --- | --- |
| `missing-final` | `finish()` came before every sample had a final | `resume()`, then send the audio again from `retryFromSample` |
| `range-mismatch` | A segment does not start where the last one ended | The same |
| `producer-failed` | The producer ended as `failed` | Send the audio in a new recording, if you kept it |

`createTranscriptReceiver` reports `TranscriptReceiverError` codes: `segment-overflow` (more than `maxSegments` open/tracked segments; never drops silently), `disconnected` (the host called `disconnect()`, or an `error` event with `recoverable: true` or the code `network` came), `producer-error` (another `error` event, an `end` event with the state `failed`, or `detail: "range-mismatch"`: a final that came early does not start where the one before it ended), and `missing-final` (`finish()` came while a segment had no final, or audio had none). A segment that `push()` refused because its range does not fit counts as missing: call `reconnect()`, then send the segments from `retryFrom` again.

### Optional review error codes

These belong to `ReviewErrorCode` in `local_voice_runtime.review` and `@phil8-li/open-local-voice-runtime/review` (separate from runtime `ErrorCode`). When any of them occurs, the recognized text stays untouched and `state` becomes `skipped`.

| Code | What happened | What the host does |
| --- | --- | --- |
| `review-timeout` | Reviewer exceeded `timeout_ms` / `timeoutMs` (default 3,000 ms) | Keep showing `raw_text` / `rawText`; late results are dropped automatically |
| `review-failed` | Reviewer raised an exception or rejected its Promise | Keep showing raw text; inspect reviewer health without logging speech text |
| `review-malformed` | Reviewer returned a non-list or more than 256 proposals | Fix the reviewer's response shape; raw text stays intact |
| `review-rejected` | Reviewer returned proposals, and every edit failed validation or the batch exceeded safety rules | Keep showing raw text; check `validate_review` / `validateReview` rejections |
| `review-busy` | More than `max_pending` / `maxPending` (default 16) reviews were already queued | Show raw text for the skipped utterance, or reduce reviewer latency |

Reasons of a gap: `discontinuity` (`start_sample` jumped), `overrun` (a full buffer with `overflow="gap"`), `engine-failed` (you skipped the utterance), and every reason that your host gave to `skip`.

`push` can also refuse a single event:

| Reason of `ignored` | What happened | Fix |
| --- | --- | --- |
| `invalid` | Broken JSON or fields, or a transcript whose `endSample` is above the last `input` | In Python send the lines of `WireEncoder`, not of `to_wire`. If the transport changes the order, see [indexed long sessions](API.md#indexed-long-sessions) |
| `paused` | An `error` came, and nobody said that it goes on | A producer sends `resume`. Without one, call `resume()` and send again from `retryFromSample`, with the `end` |
| `stale-or-duplicate` | You have it already. Normal after a producer started again | None |

If an `end` was `accepted` and the state is still `recording`, finals that it counts are missing. They complete it when they arrive. If they cannot, call `finish()` and send again from `retryFromSample`.

If each push gives `backpressure`, the session waits for an earlier index. After a restart, begin with `startIndex` and `startSample`.

`session.error` holds the exception when the state is `failed`: your callback, the detector or the store raised it. Open the store again in a new session.

## Symptoms

| You see | Likely cause | Fix |
| --- | --- | --- |
| No text, state `completed`, `endSample` 0 | The recorder sent nothing, for example because it stopped with an error | Run the recorder alone and read its message |
| No text, state `completed` | Everything was silence, or too quiet | Read `level_dbfs` of the silence commits. If it is far below that of normal speech, check the input device and its gain |
| Text comes late at the start | The model still loads | Load it before you record: `EngineHost.start(done)`, as in [live.py](../examples/live.py) |
| `feed` returns `False` | The buffer is full: the engine is slower than speech | Keep the chunk and offer it again. Use a smaller model, or `overflow="gap"` to go on with a named gap |
| `feed` returns `False` also with `timeout=None` | The session is over, a problem waits for `resume()`, or the chunk is longer than 2 s and cannot fit | Read `stats()["state"]`, and feed smaller chunks |
| `RuntimeError` from `feed`, `skip` or `finish` | You called it in `on_event` | Call it from another thread |
| The program hangs after Ctrl+C, or ends with `release unlocked lock` | `KeyboardInterrupt` came in the middle of a call | Call the session from another thread than the main one. [Why](API.md#events) |
| The process engine does not start | The script has no `__main__` guard, or `pickle` refuses the factory | Add `if __name__ == "__main__":`, and use a function of a module |
| The result has `droppedSegments` | More than `maxSegments` segments: the text is incomplete | Raise `maxSegments`, or use `createLongAudioSession` |
| Gaps with reason `overrun` | The same, with `overflow="gap"` | The same |
| Gaps with reason `discontinuity` | The source skipped samples | Check the capture callback. In a browser, other work may block the page |
| Partials change a lot | Normal for text after the stable part | Show `pending` in a lighter style, and insert commits only |
| After a restart all times are too early, and no gap | The recorder went on while nothing listened, and the new run did not know | Pass `start_sample`, or `--start-sample` to `stream`. `--spool` keeps the audio that had arrived. A second run of `stream` names its position on standard error |
| The final differs from the partial | `revised` is true: the engine had more context | Insert commits only |
| Fan or music is taken for speech | The energy detector is in use | Install an extra with the neural detector. `doctor` names the detector |
| A cut in the middle of a sentence | A pause longer than `endpoint_ms`, or 20 s without a pause | Raise `endpoint_ms`. `forced` marks a cut at the length limit |
| Spaces between Chinese words after your own join | `" ".join(...)` | Use `join_transcript` or `joinTranscript` |
| `pip` compiles PocketSphinx for minutes | No ready build for this Python version | Use Python 3.11 or 3.13 |
| `Cannot find module .../pcm` | A package older than 0.2.0 | Install the current pin from the README |

## Report a bug

Include the output of `local-voice-live doctor --json`, the error code, and `session.stats()`. None of them holds text, audio or a path. Do not attach recordings or journals.
