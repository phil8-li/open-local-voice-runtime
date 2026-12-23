# Verification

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
python3 -m pip install .
local-voice --help
local-voice --capabilities
```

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
  npm install ./phil8-li-open-local-voice-runtime-0.1.0.tgz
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
