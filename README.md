# Open Local Voice Runtime

Transcribe short WAV files on CPU. The command reads one local file and writes a JSON object with a text field. The default PocketSphinx model recognizes US English. After installation it runs offline. No microphone permissions, web service or API key are required.

## Quickstart

With Python 3.10+ in a virtual environment, run `pip install .`. Convert your recording with `ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav`, then run `local-voice clip.wav`. Use clips up to five minutes.

For a reproducible example use the public PocketSphinx sample (downloaded separately).

```sh
curl -fLO https://raw.githubusercontent.com/cmusphinx/pocketsphinx/master/test/data/goforward.raw
ffmpeg -f s16le -ar 16000 -i goforward.raw example.wav
local-voice example.wav
```

## Integrate

Use `from local_voice import transcribe` and call `transcribe("clip.wav")`. Supply a fresh Recognizer instance as a second argument to substitute another offline model. For raw PCM streams call decode with an iterator of little-endian 16-bit mono chunks at 16 kHz. The host controls duration and endpoint detection for raw input. No audio or transcripts are saved by the library.

Run `python -m unittest -v` for model-independent tests. PocketSphinx and its models are separate dependencies with their own licenses.
