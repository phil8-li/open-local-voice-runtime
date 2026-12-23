# Troubleshooting

Start with `local-voice-live doctor`. It lists the engines, what is missing and the detector in use. It loads no model.

## Error codes

The code is in `Problem.code`, in `reason` of an `error` event, and at the start of the command's message.

| Code | What happened | Fix |
| --- | --- | --- |
| `engine-unavailable` | No engine could start | Run `doctor`, install what it names, then `resume()` or run the command again |
| `engine-failed` | The engine failed twice on one utterance | `resume()` to try again, or `resume(skip_utterance=True)` to record a gap and go on |
| `engine-timeout` | One request took longer than the limit, 30 s by default | The same. If it repeats, use a smaller model or a higher `timeout_s` |
| `engine-stalled` | A request that timed out still runs, so no new one can start | Wait and `resume()`. Use `EngineHost(..., isolation="process")` so that a hung call can be stopped |
| `storage-failed` | The journal or the spool could not write | Free disk space, then `resume()`. The audio is still in memory |
| `journal-busy` | Another process has this recording open | Stop that process, or use another recording ID |
| `journal-corrupt` | A record before the last one is damaged | Keep the file. Continue in a new folder. The error has the byte offset, and earlier lines are readable JSON |
| `journal-version` | A newer version wrote the file | Install that version, or use another folder |
| `invalid-audio` | Not PCM audio, or an unreadable file | Convert it: `ffmpeg -i input.m4a -c:a pcm_s16le output.wav`. For a recording that stopped early, add `--repair` |

The TypeScript session has three reasons of its own:

| Reason | What happened | Fix |
| --- | --- | --- |
| `missing-final` | `finish()` came before every sample had a final | `resume()`, then send the audio again from `retryFromSample` |
| `range-mismatch` | A segment does not start where the last one ended | The same |
| `producer-failed` | The producer ended as `failed` | Send the audio in a new recording, if you kept it |

## Symptoms

| You see | Likely cause | Fix |
| --- | --- | --- |
| No text, state `completed` | Everything was silence, or too quiet | Read `level_dbfs` of the silence commits. If it is far below that of normal speech, check the input device and its gain |
| Text comes late at the start | The model still loads | Load it before you record: `EngineHost.start(done)`, as in [live.py](../examples/live.py) |
| `feed` returns `False` | The buffer is full: the engine is slower than speech | Use a smaller model, or `overflow="gap"` to go on with a named gap |
| Gaps with reason `overrun` | The same, with `overflow="gap"` | The same |
| Gaps with reason `discontinuity` | The source skipped samples | Check the capture callback. In a browser, other work may block the page |
| Partials change a lot | Normal for text after the stable part | Show `pending` in a lighter style, and insert commits only |
| The final differs from the partial | `revised` is true: the engine had more context | Insert commits only |
| Fan or music is taken for speech | The energy detector is in use | Install an extra with the neural detector. `doctor` names the detector |
| A cut in the middle of a sentence | A pause longer than `endpoint_ms`, or 20 s without a pause | Raise `endpoint_ms`. `forced` marks a cut at the length limit |
| Spaces between Chinese words after your own join | `" ".join(...)` | Use `join_transcript` or `joinTranscript` |
| `pip` compiles PocketSphinx for minutes | No ready build for this Python version | Use Python 3.11 or 3.13 |
| `Cannot find module .../pcm` | A package older than 0.2.0 | Install the current pin from the README |

## Report a bug

Include the output of `local-voice-live doctor --json`, the error code, and `session.stats()`. None of them holds text, audio or a path. Do not attach recordings or journals.
