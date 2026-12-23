# Open Local Voice Runtime

Live and long speech-to-text on engines that run on your own machine. Partial text while someone speaks, final text right after, and an exact record of every audio sample, even after a crash.

[![Tests](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml/badge.svg)](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml) · [Live site](https://phil8-li.github.io/open-local-voice-runtime/) · [Setup runbook](https://phil8-li.github.io/open-local-voice-runtime/setup.md) · [Compare](https://phil8-li.github.io/open-local-voice-runtime/compare/) · [llms.txt](https://phil8-li.github.io/open-local-voice-runtime/llms.txt) · [MIT License](LICENSE)

- **Live text from any engine.** The engine only transcribes finished clips. The runtime adds partials, pauses, retries and cancellation.
- **No silent loss.** Each sample is in a commit, in a named gap, or still buffered. A journal survives `kill -9`.
- **Local.** No network calls, no telemetry, no transcript logs. It never downloads a model by itself.
- **Small.** The Python core needs only the standard library. The TypeScript package has no dependencies.

## Quick start

About five minutes, plus the model download. You need Python 3.10 or later; 3.11 or 3.13 installs fastest, because PocketSphinx has ready builds for them.

1. Install it in a virtual environment.

   ```sh
   git clone https://github.com/phil8-li/open-local-voice-runtime.git && cd open-local-voice-runtime
   python3 -m venv .venv && . .venv/bin/activate
   pip install '.[mlx]'       # Mac with Apple silicon
   pip install '.[whisper]'   # Every other machine
   ```

2. See the live flow without a model or a microphone.

   ```sh
   python examples/live.py --demo
   ```

3. Get a speech model, then ask what this machine can run.

   ```sh
   hf download mlx-community/Qwen3-ASR-0.6B-8bit    # Mac with Apple silicon
   hf download Systran/faster-whisper-small         # Every other machine
   local-voice-live doctor
   ```

4. Transcribe a WAV file of any length.

   ```sh
   local-voice-live transcribe meeting.wav
   ```

5. Stream live audio. Any recorder that writes PCM to standard output works, for example `sox`:

   ```sh
   sox -d -q -t raw -r 16000 -c 1 -b 16 -e signed-integer - | local-voice-live stream
   ```

   Each line of output is a JSON event. With Node, `npm run build` once and add `| node examples/live_view.mjs` to read it as captions.

## Use it in Python

```python
from local_voice_runtime import Commit, LiveSession, Partial, select_engine

def on_event(event):
    if isinstance(event, Partial):
        show(event.stable, event.pending)      # Preview only.
    elif isinstance(event, Commit) and event.kind == "speech":
        insert(event.text)                     # Final. It never changes.

with LiveSession(select_engine(), on_event=on_event) as session:
    for pcm in microphone:                     # Mono 16 kHz PCM16 bytes.
        session.feed(pcm)                      # Returns at once.
```

`feed` returns `False` when the buffer is full. Tell the session about audio that you lost with `skip(samples, reason)`. Pass a `Journal` to continue after a crash. See the [API reference](docs/API.md).

## Receive the events in TypeScript

```sh
npm install https://codeload.github.com/phil8-li/open-local-voice-runtime/tar.gz/0f4ded03b5a046739e482e99fe9a247597bc002e
```

```ts
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const session = createLongAudioSession({ recordingId: "stream" })
for await (const line of lines) {               // From `local-voice-live stream`.
  const result = session.push(line)
  if (result.status !== "accepted") continue
  for (const { kind, text, reason } of result.commits) {
    if (kind === "gap") showMissing(reason)
    else insert(text)
  }
  showPreview(session.state().partialText)
}
```

`@phil8-li/open-local-voice-runtime/pcm` turns browser or Electron audio of any rate into the samples that the runtime needs. [examples/browser-capture](examples/browser-capture/) is a complete page.

The package also has recording-isolated sessions for other transcript providers: a late final from a cancelled recording never reaches the next draft. See [the TypeScript API](docs/API.md#typescript-api).

## Engines

| Engine | Runs on | Languages | Memory | Notes |
| --- | --- | --- | --- | --- |
| `qwen-mlx` | Apple silicon | 30, with Mandarin, English and mixed speech | 2.0 GB (0.6B) or 3.6 GB (1.7B) | No word times |
| `faster-whisper` | Any CPU | Multilingual | 0.5 GB (`base`) to 3.1 GB (`large-v3`) | Word times, phrases |
| `pocketsphinx` | Any CPU | US English only | 0.2 GB | Installed by default. High error rate: use it for tests and commands |
| Your own | | | | A class with `run` and `close`. [Example](docs/API.md#engines) |

`auto` takes the first one that is installed, cached and within the memory budget, in this order. The budget is 25% of physical memory unless you set `memory_mb`.

## Limits

- One utterance is at most 30 s. A longer one is cut at its quietest point. A recording has no length limit.
- The buffer holds 60 s of audio by default, and 10 minutes at most.
- Accuracy depends on the engine. Names, numbers and amounts need a check by a person.
- Real microphones, Bluetooth changes and sleep are not verified by automated tests. [The device protocol](docs/DEVICE_PROTOCOL.md) tells how to test them.

The complete list is in [limitations](docs/LIMITATIONS.md). Measured numbers with their commands are in [performance](docs/PERFORMANCE.md).

## Privacy

The host owns the microphone, asks for permission and approves what is inserted. This package makes no network calls and writes no logs. Two options store data, and both are off by default: **a journal holds transcript text, and a spool holds speech audio**. Neither is encrypted. `on_event`, the `stream` command and the examples output transcript text.

## The older clip tools

`local-voice clip.wav` transcribes a mono 16 kHz WAV of up to five minutes with PocketSphinx, as before. All exports and flags of 0.1.0 still work: [migration](docs/MIGRATION.md).

```sh
curl -fLO https://raw.githubusercontent.com/cmusphinx/pocketsphinx/master/test/data/goforward.raw
ffmpeg -f s16le -ar 16000 -i goforward.raw example.wav
local-voice example.wav   # {"text": "go forward ten meters"}
```

More terminal examples, with no model needed:

```sh
python3 -O examples/replay_parity.py --json                  # Python and TypeScript agree on one stream
python3 examples/cli_transcribe.py --demo                    # Partial, correction, one final
node examples/headless_stream.mjs --demo --json              # A consumer without a user interface
python3 examples/fault_scenarios.py --scenario all --json    # Disconnect, no device, permission denied
```

## Documentation

| To | Read |
| --- | --- |
| Look up a function, event or exit code | [API](docs/API.md) |
| Fix an error | [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Upgrade or go back | [Migration](docs/MIGRATION.md), [compatibility](docs/COMPATIBILITY.md), [changelog](CHANGELOG.md) |
| Understand the design | [Architecture](docs/ARCHITECTURE.md), [requirements](docs/REQUIREMENTS.md), [roadmap](docs/ROADMAP.md) |
| Change the code | [Contributing](CONTRIBUTING.md), [tests](docs/TESTING.md), [handoff](docs/HANDOFF.md) |
| Compare quality | [Performance](docs/PERFORMANCE.md), [0.1.0 quality report](docs/QUALITY_REPORT.md) |

## License

[MIT](LICENSE). Engines and models have their own licenses: [third-party notices](THIRD_PARTY_NOTICES.md).
