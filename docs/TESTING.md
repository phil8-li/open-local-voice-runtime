# Tests

## One command for each purpose

You need `npm ci`, Node 24 or later, and `python3` 3.10 or later. The tests need no Python package, no model, no microphone and no network. Tests of an engine that is not installed are skipped.

| Command | What it runs | Time |
| --- | --- | --- |
| `npm run test:smoke` | Build, then the examples without a model | 6 s |
| `npm run test:regression` | Types, all Node tests, all Python tests | 4 minutes |
| `npm run test:integration` | The packed archive in an empty folder, a live session from capture to the TypeScript receiver, a killed `stream` that continues, files, the journal and the examples | 40 s |
| `npm run test:compatibility` | The 0.1.0 build against this one, a 0.1.0 host, the older Python tests | 75 s |
| `npm run test:performance` | Speed of the event queues, `feed`, the journal, sessions of 8 hours, the PCM converter and the metrics. No engine | 4 minutes |
| `npm run test:stress` | 1,000 sessions, 30 minutes of events, one hour of audio through the converter, all accelerated, and 200 kills of a recording process | 5 minutes |
| `npm run test:soak` | One session at real speed with a stand-in engine that dies every 5 minutes. `-- --minutes 5` changes the length | 60 minutes |

The times are from the development machine of [performance](PERFORMANCE.md), with other work on it.

Run one part alone with `node --test test_pcm.mjs` or `python3 -m unittest -v test_live_core`. After a change in `src/`, run `npm run build` and commit `dist/`; `git status --porcelain -- dist` prints nothing when both match.

## What is covered where

| Files | Subject |
| --- | --- |
| `test_live_core.py` | Every order of speech, results, endpoints, failures and cancellation, against a model that sees the whole recording |
| `test_live_session.py`, `test_engine_host.py` | Threads, callbacks, timeouts, crashes, many sessions |
| `test_audio.py`, `test_pcm.mjs` | The converter in both languages, against `fixtures/resample-vectors.json` |
| `test_journal.py`, `test_files.py` | Torn writes, full disks, locks, repair, the command |
| `test_vad.py`, `test_engines.py`, `test_bench_live.py` | Detectors, engine choice, scoring |
| `test_voice.py`, `test_long_audio.py`, `test_bench_wer_cer.py`, `test_examples.py`, `test.mjs` | The clip tools, the event sessions and the examples. Many of these tests are from 0.1.0 |
| `test_hardening.py`, `test_hardening.mjs` | Random models for cuts, pauses and lost audio |
| `test_integration.py`, `test_package.mjs`, `test_docs.py` | The parts together, one receiver over a killed and a new `stream`, both converters on the same captures with holes, the npm archive, and the documents and their samples against the code |

`fixtures/consumer-0.1.0.mts` is a host written for 0.1.0. Do not edit it to make a change compile. The comparisons with 0.1.0 read that build from the Git history and are skipped in a shallow clone.

CI installs the Python packages like this. The hashes cover CPython 3.11 and 3.13:

```sh
python3 -m pip install --require-hashes --only-binary :all: -r requirements/ci.txt
folder="$(mktemp -d)"
python3 -m pip wheel --no-deps --no-build-isolation --wheel-dir "$folder" .
python3 requirements/wheel_hash.py "$folder"/*.whl > "$folder/wheel.txt"   # A local wheel needs a hash too.
python3 -m pip install --no-deps --require-hashes -r "$folder/wheel.txt"
```

`npm test` already installs the packed npm archive in an empty folder. For the Python wheel, run `python3 -m pip wheel --no-deps --wheel-dir "$(mktemp -d)" .` and install the file in a new virtual environment. [test.yml](../.github/workflows/test.yml) does both.

## Score your own recordings

```json
[
  {"wav": "example.wav", "reference": "go forward ten meters", "language": "en",
   "device": "handset", "noise": "quiet", "model": "pocketsphinx-en-us"}
]
```

```sh
python3 bench_live.py manifest.json --json              # A live session with your engine: errors and delays
python3 bench_live.py manifest.json --pace 1            # The same at real speed
python3 bench_wer_cer.py --manifest manifest.json --json   # Whole clips with PocketSphinx
```

- The files are mono 16 kHz WAV, with paths relative to the manifest. `language` is `en`, `zh`, `zh-en` or `mixed`. The other fields group the results.
- Optional fields: `sample_origin` (`real` or `synthetic`), `proper_nouns` and `category`.
- `bench_live.py` takes `--engine`, `--model` and `--vad`, and ends with 1 when a group is not complete. By default a virtual clock delivers the audio at real speed and adds the measured engine time.
- `bench_wer_cer.py` takes `--recognizer your_module:factory` for another engine. It runs that code, so use only code that you trust. `factory(language, model)` returns a `Recognizer`, or with `--long` a `SegmentRecognizer`.
- The reports have totals only: no path, reference or recognized text.

Never commit real speech or private transcripts. A file at real speed is not a microphone: for that, use the [device protocol](DEVICE_PROTOCOL.md).

### How text is compared

1. All languages: Unicode NFKC, lowercase, curly apostrophes to `'`. Punctuation, symbols, currency signs and spaces do not count. A combining mark stays with its letter.
2. `en` (word errors) and `zh-en` or `mixed` (mixed errors): a run of letters and digits of any script is one word, with its accents and inner apostrophes. Each Chinese or Japanese character is one word.
3. `zh` (character errors): each letter, digit or character is one token.
4. Proper nouns: the rule of their language; the tokens must follow each other.

Reports name this as `tokenizer_version` 2. `bench_live.py` also gives a normalized rate, which reads `twenty`, `二十` and `20` as equal.

## Measurements

```sh
python3 bench_runtime.py                           # feed, journal, 8 hours of memory
python3 bench_runtime.py --only kills --kills 200
node bench_web.mjs --baseline /path/to/older/checkout   # Both builds in one process, in turns
node --expose-gc bench_stream.mjs --scale
node --expose-gc bench_stream.mjs --stress-suite
python3 bench_wer_cer.py --stress --json --trials 5
python3 bench_wer_cer.py --holdout --json          # 150 synthetic clips. Not recognition of speech
python3 bench_wer_cer.py --stress-suite --json
```

`bench_stream.mjs` and `--stress` compare with commit `f3bc3ce` from the Git history. Run each command alone when you compare times.

### The acoustic benchmarks of 0.1.0

Use a separate environment with PocketSphinx, NumPy, faster-whisper and its pre-cached multilingual `base` model. The generator additionally needs `edge-tts` and `ffmpeg` for the initial online synthesis. Review the provider's terms before using or redistributing outputs. **Only** `--synthesize` sends fixed synthetic prompts to a remote TTS service. Keep generated assets outside the checkout, never supply private data. Cache the clips; third-party voices can change.

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
corpus=/absolute/path/outside/checkout/audio-corpus
python bench_corpus.py "$corpus" --synthesize
# Rebuild offline from existing clips without --synthesize:
python bench_corpus.py "$corpus"
for n in 119 120 121 299 300 301 600 1800 3600 7200; do
  python bench_long_audio.py --backend pocketsphinx --fast "$corpus/en-$n.json"
  python bench_long_audio.py --backend faster-whisper --threads 4 "$corpus/tri-$n.json"
done
# Compare the original unsegmented path with the default search profile.
python bench_long_audio.py --backend legacy "$corpus/en-300.json"
python bench_long_audio.py --backend pocketsphinx "$corpus/en-300.json"
for lang in en zh mixed; do
  python bench_long_audio.py --backend faster-whisper --threads 2 --clips-language "$lang" "$corpus/clips.json"
done
python bench_long_audio.py --backend pocketsphinx --clips-language en "$corpus/clips.json"
# Dedicated languages and the additional model comparison, if installed.
for series in en zh mixed; do
  python bench_long_audio.py --backend faster-whisper --threads 4 "$corpus/$series-300.json"
done
python bench_long_audio.py --backend faster-whisper --threads 4 --model small "$corpus/tri-300.json"
python bench_realtime.py "$corpus/en-300.wav"
python bench_realtime.py --fast "$corpus/en-300.wav"
```

The synthetic labels cover 100 distinct prompts in each language class, with two speakers per class, clean and +15 dB white/pink noise, plus distinct finals. The same bank is reused in longer recordings, not thousands of independent utterances. Each file has a sample-accurate manifest of whole clips including overlap, pause and nominal seam probes. Labels are prompts, not manually verified transcriptions. Score actual commit boundaries separately from nominal probes.

Entity recall requires matching labeled tokens, retaining currency and decimal punctuation; spelled-out numbers are not rewritten. No LLM correction. Long-file metrics attribute each recognized word by its midpoint, splitting unoccupied or overlapping intervals halfway between clips. Timing errors can therefore hurt neighboring scores. Grouped edits are micro-averaged; seam groups count utterances centered within five seconds of an actual commit. Compare the final labeled clip with the same audio decoded alone, in percentage points, not as a distribution. A single final phrase is a noisy control.

Run each benchmark command separately for process peak RSS. The scoring client retains per-utterance text; it is not the bounded transport itself. `rtf` includes model construction and streaming I/O but excludes scoring and the isolated tail control. `--fast` narrows PocketSphinx search (no flat or best-path pass, max 500 HMMs and 5 words/frame); do not compare that profile to the baseline as a pure runtime improvement. The paced benchmark uses monotonic deadlines and reads genuine frames from a WAV, not an OS microphone. One long stream supplies one start and stop observation. The independent short sessions provide start/stop percentiles; do not infer tail percentiles from one run.
