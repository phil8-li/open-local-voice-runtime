# Verification

## One command for each purpose

| Command | What it runs | Time |
| --- | --- | --- |
| `npm run test:smoke` | Build, then the examples without a model | Under 30 s |
| `npm run test:regression` | Types, all Node tests, all Python tests | A few minutes |
| `npm run test:integration` | The packed archive in an empty folder, a live session from capture to the TypeScript receiver, a killed `stream` that continues, files, the journal and the examples | About a minute |
| `npm run test:compatibility` | The 0.1.0 build against this one, a 0.1.0 host, the older Python tests | About a minute |
| `npm run test:performance` | Speed of the event queues, `feed`, the journal, sessions of 8 hours, the PCM converter and the metrics. No engine | Minutes |
| `npm run test:stress` | 1,000 sessions, 30 minutes of events, one hour of audio through the converter, all accelerated, and 200 kills of a recording process | Minutes |
| `npm run test:soak` | One session at real speed with a stand-in engine that dies every 5 minutes. `-- --minutes 5` changes the length | 60 minutes |
| `python bench_live.py MANIFEST.json --pace 1` | Your engine and recordings at real speed | The length of the recordings |

`python3` must be 3.10 or later. The manifest has the format in [the API reference](API.md#evaluate-licensed-local-recordings). Only the last two run at real speed, and a file at real speed is still not a microphone.

`fixtures/consumer-0.1.0.mts` is a host written for 0.1.0. Do not edit it to make a change compile.

## By hand

Run from the repository root with Node 24 and Python 3.10+ (in a virtual environment when installing Python packages). See [setup instructions](../README.md) for prerequisites and [QUALITY_REPORT.md](QUALITY_REPORT.md) for recorded baseline vs candidate measurements.

## TypeScript & Node 24

```sh
npm ci
npm run typecheck
npm test
npm pack --dry-run
node examples/replay_parity.mjs --demo
node examples/headless_stream.mjs --demo --json
node examples/fault_scenarios.mjs --scenario all --json
```

Confirm rebuilt `dist/` matches the checked-in output:

```sh
test -z "$(git status --porcelain -- dist)"
```

## Python & Cross-Runtime Parity

```sh
python3 -m unittest -v
python3 bench_wer_cer.py
python3 local_voice.py --help
python3 local_voice.py --capabilities
python3 -O examples/replay_parity.py --json
python3 examples/cli_transcribe.py --demo --json
python3 examples/cli_transcribe.py --demo --abort --json
python3 examples/headless_stream.py --demo --json
python3 examples/fault_scenarios.py --scenario all --json
```

When `pip` and `pocketsphinx` are available in a virtual environment:

```sh
python3 -m pip install --require-hashes --only-binary :all: -r requirements/ci.txt
python3 -m pip install --no-deps --no-build-isolation .
local-voice --help
local-voice-live doctor
local-voice --capabilities
```

## Long audio

`python3 -m unittest -v test_long_audio` and `npm test` exercise the short-limit fake engine and indexed event transport without a model. In particular, they force rotation during continuous speech, drive the exact 119/120/121 and 299/300/301 second boundaries, retain repetitions, reject stale finals, and verify resume and terminal failure. `node examples/long.mjs` is the minimal ESM consumer.

### Real acoustic benchmark (optional, not a CI dependency)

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

WER uses lowercase word tokens and preserves contractions. CER drops punctuation and spacing after NFC/lowercase; MER uses NFKC/lowercase Han characters plus Latin word and digit runs. Entity recall requires matching labeled tokens, retaining currency and decimal punctuation; spelled-out numbers are not rewritten. No LLM correction. Long-file metrics attribute each recognized word by its midpoint, splitting unoccupied or overlapping intervals halfway between clips. Timing errors can therefore hurt neighboring scores. Grouped edits are micro-averaged; seam groups count utterances centered within five seconds of an actual commit. Compare the final labeled clip with the same audio decoded alone, in percentage points, not as a distribution. A single final phrase is a noisy control.

Run each benchmark command separately for process peak RSS. The scoring client retains per-utterance text; it is not the bounded transport itself. `rtf` includes model construction and streaming I/O but excludes scoring and the isolated tail control. `--fast` narrows PocketSphinx search (no flat or best-path pass, max 500 HMMs and 5 words/frame); do not compare that profile to the baseline as a pure runtime improvement. The paced benchmark uses monotonic deadlines and reads genuine frames from a WAV, not an OS microphone. One long stream supplies one start and stop observation. The independent short sessions provide start/stop percentiles; do not infer tail percentiles from one run.

## Acceptance scenarios

1. **Code-switched interim correction & single final:** In a Chinese-English code-switched utterance over 16 kHz mono PCM with odd-byte half-sample splits, interim revisions update text, a proper noun is corrected, and `stop()` / `end` commits confirmed text **once** identically in Python and TypeScript. Old `recordingId`, duplicate finals, and open-segment out-of-order revisions never overwrite confirmed text.
2. **Abort & cancel-vs-final race:** `abort()` / `cancel()` / `revoke()` discards uncommitted text, releases the device once, and rejects racing or late finals — committing **zero** text.
3. **Capability probing:** `probe_capabilities` and `probeVoiceProviderCapabilities` probe languages (`en`, `en-US`, `zh`, `zh-CN`, `zh-en`), `hotwords`, and `timestamps`, explicitly returning `unavailable` with reasons for unsupported items. Default PocketSphinx US English never advertises Chinese support.
4. **Fault & recovery scenarios:** Verify stream disconnect (odd-byte truncation & mid-stream exception), no audio device (`unsupported`), and permission denied (`permission-denied` / `revoke()`).

## Distribution check (clean directory)

### npm tarball + copied examples

Run `npm pack --dry-run`, inspect the file list, then pack and install the tarball in a clean `/tmp` directory outside this checkout and verify both legacy and new exports (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, `createVoiceSession`, `createRecordingRouter`, `probeVoiceProviderCapabilities`, `replayVoiceStreamEvents`, `createHeadlessTranscriptConsumer`), strict TypeScript compilation (`tsc --strict --exactOptionalPropertyTypes --noUncheckedIndexedAccess`), and copied `examples/*.mjs`:

```sh
TMPDIR="$(mktemp -d)"
npm pack --pack-destination "$TMPDIR"
cp -R examples "$TMPDIR/examples"
(
  cd "$TMPDIR"
  npm init -y >/dev/null
  npm install ./phil8-li-open-local-voice-runtime-0.2.0.tgz
  node examples/replay_parity.mjs --demo
  node examples/headless_stream.mjs --demo --json
  node examples/fault_scenarios.mjs --scenario all --json
)
rm -rf "$TMPDIR"
```

### Python wheel / standalone module

In an environment with `pip` and `venv`, install a built wheel into a fresh virtual environment in `mktemp -d`, `cd` to that directory, run `local-voice --help`, `local-voice --capabilities`, import `transcribe`, `decode`, `DecodeSession`, `probe_capabilities`, `replay_voice_stream_events`, and `InvalidAudioError`, and execute copied `examples/*.py`. In offline environments without `pip`, copy `local_voice.py` into a clean temp directory and verify via `PYTHONPATH` and `python3 -m local_voice`. Record skipped dependency checks separately in [HANDOFF.md](HANDOFF.md).

## Stress, holdout, and comparative measurements (separate from CI)

Fast regressions run in `npm test` and `python3 -m unittest -v` (<5 s). Run long stress, holdout, and comparative benchmarks explicitly:

```sh
npm run build
# Baseline comparison (default pinned baseline f3bc3ce, or pass a trusted checkout path)
node --expose-gc bench_stream.mjs --scale
node bench_web.mjs --baseline /path/to/older/checkout   # Session and PCM converter, both builds in turns
python3 bench_wer_cer.py --stress --json --trials 5

# 150-clip synthetic holdout (50 EN / 50 ZH / 50 ZH-EN; sample_origin="synthetic")
python3 bench_wer_cer.py --holdout --json

# Cold vs warm interleaved latency (N=20), 1,000 start/stop cycles, and 30-min segmented replay
python3 bench_wer_cer.py --stress-suite --json
node --expose-gc bench_stream.mjs --stress-suite

# Extended 100k-session / 1 GiB odd-chunk Python stress
VOICE_STRESS_SESSIONS=100000 VOICE_STRESS_PAIRS=1677722 \
  python3 -m unittest test_voice.StreamingTests
```

- Keep **synthetic pipeline measurements** strictly distinct from **real acoustic ASR accuracy**.
- For licensed local audio fixtures (`en`, `zh`, or `zh-en`), run `python3 bench_wer_cer.py --manifest fixtures.json --recognizer your_module:factory --json`. The manifest runner emits grouped aggregates only (zero raw audio paths, references, hypotheses, or proper nouns in stdout or error messages). Never commit real audio or private transcripts.
