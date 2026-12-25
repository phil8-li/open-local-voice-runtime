# Open Local Voice Runtime

Open Local Voice Runtime (`v0.2.1`, active 0.x release) by [Phil Li (Haoyang Li)](https://www.haoyangli.com) ([`@phil8-li`](https://github.com/phil8-li)) brings live and long speech-to-text to engines that run on your own machine. Partial text while someone speaks, final text soon after a pause, and an exact record of every audio sample that reached it. With a journal and a spool, that record survives a crash.

[![Tests](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml/badge.svg)](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml) · [Live site](https://phil8-li.github.io/open-local-voice-runtime/) · [Setup runbook](https://phil8-li.github.io/open-local-voice-runtime/setup.md) · [Compare](https://phil8-li.github.io/open-local-voice-runtime/compare/) · [llms.txt](https://phil8-li.github.io/open-local-voice-runtime/llms.txt) · [MIT License](LICENSE)

For developers who build dictation, notes or captions and want the speech to stay on the device.

- **Live text from any engine.** The engine only transcribes finished clips. The runtime adds partials, pauses, retries and cancellation.
- **No silent loss.** Each sample that you feed is in a commit, in a named gap, or still buffered. After `kill -9` a journal keeps the text and a spool keeps the audio without text. What was lost while nothing ran becomes a gap when you [say where the audio goes on](docs/API.md#crash-safety).
- **Local.** No network calls, no telemetry, no transcript logs. It never downloads a model by itself.
- **Small.** The Python core needs only the standard library. The TypeScript package has no dependencies.

It does not record: your application owns the microphone. It has no speaker names, no translation and no user interface.

## Quick start

You need Python 3.10 or later. 3.11 or 3.13 installs fastest, because PocketSphinx has ready builds for them.

1. Install it in a virtual environment. On a Mac with Apple silicon use the extra `mlx`, elsewhere `whisper`.

   ```sh
   git clone https://github.com/phil8-li/open-local-voice-runtime.git && cd open-local-voice-runtime
   python3 -m venv .venv && . .venv/bin/activate
   pip install '.[mlx]'
   ```

2. See live text without a model or a microphone.

   ```sh
   python examples/live.py --demo
   ```

3. Download a speech model, about 1 GB. Elsewhere take `Systran/faster-whisper-small`. Then ask what this machine can run.

   ```sh
   hf download mlx-community/Qwen3-ASR-0.6B-8bit
   local-voice-live doctor
   ```

4. Transcribe a WAV file of any length.

   ```sh
   local-voice-live transcribe meeting.wav
   ```

   No recording at hand? On a Mac, `say -o meeting.wav --data-format=LEI16@16000 "The meeting starts at nine."` makes one.

5. Stream audio. Any program that writes PCM to standard output works. Here a file takes the place of a recorder:

   ```sh
   ffmpeg -loglevel error -i meeting.wav -f s16le -ar 16000 -ac 1 - | local-voice-live stream
   ```

   Each line of output is a JSON event.

## Use it in Python

```python
import sys
from local_voice_runtime import Commit, LiveSession, Partial, Problem, open_audio, select_engine

def on_event(event):
    if isinstance(event, Partial):
        print("...", event.stable + event.pending)     # Preview only.
    elif isinstance(event, Commit) and event.kind == "speech":
        print(event.text)                              # Final. It never changes.
    elif isinstance(event, Problem):
        print(f"{event.code}: {event.hint}", file=sys.stderr)

with open_audio("meeting.wav") as audio, LiveSession(select_engine(), on_event=on_event) as session:
    for pcm in audio.read():
        session.feed(pcm, timeout=None)
report = session.finish()                              # The block has ended the session. This reads the result.
if report.state != "completed" or report.gaps:
    raise SystemExit(f"Not all of the audio has text: {report.state}, {report.gaps} gaps")
```

**Check the result.** An engine that fails does not raise out of the block: it arrives as a `Problem`, and the state is then not `completed`.

A file arrives faster than speech, so here you see mostly finals. From a microphone, call `session.feed(pcm, start_sample=position)` for each block. It returns at once, and it returns `False` when the buffer is full. `position` lets the session name audio that the capture lost.

## The concepts

| Word | Meaning |
| --- | --- |
| Sample | The unit of every position: 16,000 for each second, counted from the start of the recording |
| Partial | Text that can still change. Show it, never store it |
| Commit | A closed piece of the timeline: `speech` with final text, `silence`, or a `gap` |
| Gap | Audio that was lost or skipped, with its range and a reason. A complete recording can have gaps |
| Problem | An error that keeps the audio. `resume()` tries again |
| Journal, spool | Optional files for commits and for audio without a commit. They let the next process continue |
| Host | One loaded model that several sessions share |

## Receive the events in TypeScript

```sh
npm install https://codeload.github.com/phil8-li/open-local-voice-runtime/tar.gz/209969835eaf08ac7134340f484bc2208cb7af8e
```

```ts
import { createInterface } from "node:readline"
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const session = createLongAudioSession({ recordingId: "stream" })
for await (const line of createInterface({ input: process.stdin })) { // From `local-voice-live stream`.
  const result = session.push(line)
  if (result.status !== "accepted") continue
  for (const { kind, text, reason } of result.commits) {
    if (kind === "gap") console.log(`(missing audio: ${reason})`)
    else if (text) console.log(text)
  }
}
console.log(session.state().state) // completed
```

`@phil8-li/open-local-voice-runtime/pcm` turns browser or Electron audio of any rate into the samples that the runtime needs. [examples/browser-capture](examples/browser-capture/) is a complete page. For other transcript providers the package has [recording-isolated sessions](docs/API.md#recording-isolated-sessions): a late final from a cancelled recording never reaches the next draft.

## Engines

| Engine | Runs on | Languages | Memory | Notes |
| --- | --- | --- | --- | --- |
| `qwen-mlx` | Apple silicon | 30, with Mandarin, English and mixed speech | 2.2 GB (0.6B) or 3.7 GB (1.7B) | Phrases. No word times |
| `faster-whisper` | Any processor | Multilingual | 0.9 GB (`small`) | Word times, phrases. Slower, and less exact in Mandarin |
| `pocketsphinx` | Any processor | US English only | 0.2 GB | Installed by default. High error rate: use it for tests and commands |
| Your own | | | | A class with `run` and `close`. [Example](docs/API.md#engines) |

`auto` takes the first one that is installed, cached and within the memory budget, in this order. The budget is a quarter of the memory: on a Mac with 8 GB, `qwen-mlx` needs `--memory-mb 2200`.

## Limits

- An utterance is cut after 20 s, or 30 s at most. A recording has no length limit.
- The buffer holds 60 s of audio by default, and 10 minutes at most.
- On clear human speech, Qwen3-ASR 0.6B had 2.7% word errors in English, 3.2% character errors in Mandarin and 10.8% in mixed speech. It missed 7 of 268 spoken numbers. Names, numbers and amounts need a check by a person. [Values with noise](docs/PERFORMANCE.md#noise-and-quiet-speech).
- On a very busy Mac the final text came 0.8 to 3.4 s after the end of the speech in the middle case, and up to 10.7 s for the slowest 5%. The target of 0.8 s for 95% is not reached. [All values](docs/PERFORMANCE.md#delay-of-live-text).
- **Not verified:** real microphones, Bluetooth changes, sleep, and engines on Windows and Linux.

More: [limitations](docs/LIMITATIONS.md), [performance](docs/PERFORMANCE.md), [compatibility](docs/COMPATIBILITY.md).

## Privacy

The host owns the microphone, asks for permission and approves what is inserted. Two options store data, and both are off by default: **a journal holds transcript text, and a spool holds speech audio**. Neither is encrypted. `on_event`, the `stream` command and the examples output transcript text.

## Documentation

| To | Read |
| --- | --- |
| Look up a function, event or exit code | [API](docs/API.md) |
| Fix an error | [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Run more examples | [Examples](examples/README.md) |
| Transcribe short clips with `local-voice`, as in 0.1 | [Clip tools](docs/API.md#clips-and-events-with-local_voice) |
| Upgrade from 0.1 or go back | [Migration](docs/MIGRATION.md), [changelog](CHANGELOG.md) |
| Understand the design | [Architecture](docs/ARCHITECTURE.md), [requirements](docs/REQUIREMENTS.md), [roadmap](docs/ROADMAP.md) |
| Test a real device | [Device protocol](docs/DEVICE_PROTOCOL.md) |
| Change the code | [Contributing](CONTRIBUTING.md), [AGENTS.md](AGENTS.md), [tests](docs/TESTING.md), [handoff](docs/HANDOFF.md) |

## License

[MIT](LICENSE). Engines and models have their own licenses: [third-party notices](THIRD_PARTY_NOTICES.md).
