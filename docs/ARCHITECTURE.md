# Architecture

Three parts with one timeline. Each works without the others.

| Part | Files | Depends on |
| --- | --- | --- |
| Live runtime | `local_voice_runtime/` | `local_voice.py` for shared types. Engines on demand |
| Optional display, review & evidence | `local_voice_runtime/display.py`, `review.py`, `evidence.py`; `src/display.ts`, `src/review.ts` | Standard library / nothing external |
| Uninterrupted sessions, profiles & offline models | `local_voice_runtime/session.py`, `profile.py`, `models.py`; `src/session.ts`, `src/profile.ts` | Standard library / sibling entry points only |
| Clip and event tools | `local_voice.py` | Nothing. PocketSphinx on demand |
| Event receiver, PCM converter | `src/index.ts`, `src/pcm.ts` | Nothing |

## Live runtime

### Life of a sample

```text
 host thread          pump thread                              engine worker
 -----------          -----------                              -------------
 capture
   -> PcmNormalizer   exact 16 kHz, absolute position
   -> feed()          copy into the ring, optional spool
                 ---> detector      speech probability of one frame
                      LiveCore      which range to decode, and when
                                                          ---> Engine.run(clip)
                      stable text   agreement of two partials <---
                      Commit        range closed, text final
                      Journal       written and synced
                      on_event      the host sees it
                      release       the ring and the spool drop the audio
```

### Who owns what

| Thread | Owns | Never does |
| --- | --- | --- |
| The host's | Capture, `feed`, `skip`, `finish` | Wait for the engine in `feed` |
| Pump, one for each session | The state machine, detector, journal and every callback | Run the engine |
| Engine worker, one for each `EngineHost` | The model: load, run, close | Touch a session |

An engine is made and used on one thread, because some runtimes bind their streams to it. A host can share one `EngineHost` between sessions. Finals go before partials.

`core.py` has no clock, thread, lock or I/O. Each input returns a list of actions, and time enters as samples only. So a test can replay every order of speech, results, endpoints, failures and cancellation.

### States of an utterance

```text
        2 loud frames              160 ms of silence            500 ms of silence
 idle ----------------> speaking ----------------> trailing ----------------> closing ---> committed
                          ^   |                       |                          |
                          |   | length limit:         | speech again:            | result is there,
                          |   | cut at the            | drop the early final     | stored in index order
                          |   | quietest frame        |                          |
                          +---+                       +-----> speaking           +---> 2 failures: Problem
```

The final decode starts at `trailing`, not at the endpoint. When the endpoint is confirmed the text is often ready. Several utterances can be `closing`; they commit in timeline order.

### Invariants

A change that breaks one of these is a bug, whatever else it improves.

1. Commits tile the timeline from sample 0, in index order, without a hole or an overlap.
2. A commit reaches the host only after the store has it. After a crash between the two, the journal replays it.
3. Each index is committed once. A late result for a job that is not current changes nothing except a counter.
4. Every sample that `feed` accepted is committed, a named gap, or still buffered. `completed` means that nothing is left. Over the end of a process this holds with a spool, or when the host says with `start_sample` where the new audio belongs. A session cannot know of audio that it was never told about.
5. Stable text only grows inside an utterance. A final that differs sets `revised`.
6. `revision` grows with each event of an utterance, and the commit has the highest. It starts at 0 again in a new process, which says so with a `resume` line.
7. `End` comes once and last. No event follows after `cancel()` returned.
8. Audio leaves memory and the spool only after its commit is stored. `cancel()` is the exception: the host asks to drop it.
9. The ring, queues, jobs and retries have fixed limits. Only the text grows with the recording.
10. No text, audio, file name or path in `stats()`, `Problem`, exceptions or logs. No network call. The spool is off by default.

### Decisions

| Choice | Instead of | Because |
| --- | --- | --- |
| Decode the whole utterance for each final; decode partials from start up to `partial_full_s` (4 s), then a rolling ~1 s tail | Continue finals from stable text | Continuing finals raised errors from ~8% to 13% in Mandarin and mixed speech; keeping full finals preserves final accuracy while cutting repeated partial audio >10x on 20 s continuous speech |
| Start the final after 160 ms, confirm at 500 ms | Start at 500 ms | It saves the decode time after the endpoint |
| Cut a long utterance at its quietest frame, with no overlap | Overlap and compare text | A repeated phrase is always real speech, and is never removed |
| Stable text is what two partials agree on, minus two units | A longer hold | Fewer stable words change, and little text waits |
| A journal of JSON lines with a checksum | A database | One append for each commit, readable by any tool and by TypeScript |
| A `resume` line when a producer goes on, after an error or in a new process | Revisions that start above a clock | One rule for both cases. A clock can step back, and then a receiver would refuse the text again |
| Integer filter with shared test vectors | Floating point | The same samples in Python and JavaScript on every machine |
| `LiveSession` in a new package | A larger `local_voice.py` | People copy that file alone |

### Journal

The host chooses the folder (mode 0700). Files have mode 0600. Their name is the first 32 hex digits of the SHA-256 of the recording ID, so an ID never becomes a path. Line 1 is the header with `version: 1`; each next line is one commit in the [wire format](API.md#wire-format); an `end` is last. `crc32` is the last key of every line and covers the bytes before it.

When it opens a journal, the runtime checks every line. A bad last line is a torn write: it is cut and reported in `dropped_bytes`. A bad line with a good one after it is `journal-corrupt`, and the file is not changed. A lock keeps a second writer out, and a killed process frees it.

## Clip tools and TypeScript

`local_voice.py` and `src/index.ts` do not know each other. They share the JSON events and two rules: the join rule and the replacement of broken characters. `examples/replay_parity.py` runs one stream through both and compares the results.

`src/pcm.ts` gives the same samples as `PcmNormalizer` in Python: one integer filter, and the vectors in `fixtures/resample-vectors.json` for both. Both count output samples from the first input frame of the stream, also after a jump or a flush, so many small losses never add up to a shift. A test sends the same random captures with holes through both.

### Two kinds of session in TypeScript

| | `createLongAudioSession` | `createVoiceSession`, router, consumer, replay |
| --- | --- | --- |
| A segment has | An index and a range of samples | An ID and a revision |
| Order | By index. An early final waits in a window | By arrival |
| Memory | A watermark: a commit needs no memory | One entry for each segment, so there is a limit |
| Missing audio | A gap, or the session stays `recoverable` | Not visible |
| Use | A producer that counts samples, such as `local-voice-live` | Any provider that sends text |

### `LongAudioSession`

The segmented path of 0.1. It holds one window of audio. At a pause, or at the limit, it sends the window with the last second of the one before to the recognizer. A word belongs to the window that holds its right edge. A word that the overlap repeats is left out only when its text and time match a committed word. The cursor moves before `on_segment` runs, so a pause inside the callback cannot deliver a segment again; an exception there takes the segment back and fails the session.

## Consumer boundary

The host requests permission, provides devices, controls transport, and approves transcript insertion. The runtime makes no network calls and writes no logs. A journal and a spool exist only when the host passes them. Recording IDs separate recordings; they do not prove who sent an event.

## Composition

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.

Treat the exported contract as the integration point. Keep optional adapters separate from the core. A breaking change needs a migration example and a way to read existing data.
