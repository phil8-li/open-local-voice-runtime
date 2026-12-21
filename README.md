# Open Local Voice Runtime

Transcribe WAV files offline with Python and PocketSphinx. Run on a CPU, stream PCM audio, or plug in your own speech recognizer.

[![Tests](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml/badge.svg)](https://github.com/phil8-li/open-local-voice-runtime/actions/workflows/test.yml) · [MIT License](LICENSE)

The default model recognizes US English. After installation the CLI runs locally and prints a JSON object with a `text` field.

## Quickstart

With Python 3.10+ in a virtual environment, run `pip install .`. Convert your recording with `ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav`, then run `local-voice clip.wav`. Use clips up to five minutes.

For a reproducible example use the public PocketSphinx sample (downloaded separately).

```sh
curl -fLO https://raw.githubusercontent.com/cmusphinx/pocketsphinx/master/test/data/goforward.raw
ffmpeg -f s16le -ar 16000 -i goforward.raw example.wav
local-voice example.wav
```

The sample should produce `{"text": "go forward ten meters"}` with PocketSphinx 5.0.4.

## Integrate

```python
from local_voice import transcribe
print(transcribe("example.wav"))
```

Supply a fresh Recognizer instance as a second argument to substitute another offline model. For raw PCM streams call decode with an iterator of little-endian 16-bit mono chunks at 16 kHz. The host controls duration and endpoint detection for raw input. No audio or transcripts are saved by the library.

Run `python -m unittest -v` for model-independent tests. PocketSphinx and its models are separate dependencies with their own licenses.

## License

Released under the [MIT License](LICENSE).

## Maintainer handoff

The offline Python decoder and the optional TypeScript event parser are independent. Call parseVoiceStreamEvent on wire text. Create a reducer per recording. A revision replaces its preview and a final locks its segment.

Read the [handoff](docs/HANDOFF.md), [requirements](docs/REQUIREMENTS.md) and [test guide](docs/TESTING.md).
