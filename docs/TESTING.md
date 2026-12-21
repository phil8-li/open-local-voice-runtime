# Verification

Run from the repository root with Node 24 and Python 3.10+ (in a virtual environment when installing Python packages). See [setup instructions](../README.md) for prerequisites.

## TypeScript & Node 24

```sh
npm ci
npm run typecheck
npm test
npm pack --dry-run
```

Confirm rebuilt `dist/` matches the checked-in output:

```sh
test -z "$(git status --porcelain -- dist)"
```

## Python

```sh
python3 -m unittest -v
python3 bench_wer_cer.py
python3 local_voice.py --help
```

When `pip` and `pocketsphinx` are available in a virtual environment:

```sh
python3 -m pip install .
local-voice --help
```

## Acceptance scenario

A speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

Verify:
- Python whole WAV (`transcribe`) and raw PCM chunks (`decode`, `DecodeSession`) separately for silence, odd sample counts (including 16-bit samples split across chunks), wrong sample rates/channels/bit depths, truncated headers/data, backpressure, cancellation, revocation, and engine failures.
- TypeScript `parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, and `createVoiceSession` for UTF-8 byte limits, invalid shapes, duplicate finals, stale revisions, segment overflow, recording isolation, backpressure, single device release, and single terminal notification.

## Distribution check

### npm tarball (clean directory)

Run `npm pack --dry-run`, inspect the file list, then pack and install the tarball in a clean `/tmp` directory outside this checkout and verify `parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer`, and `createVoiceSession` through `@phil8-li/open-local-voice-runtime`:

```sh
TMPDIR="$(mktemp -d)"
TARBALL="$(npm pack --pack-destination "$TMPDIR" | tail -n 1)"
(
  cd "$TMPDIR"
  npm init -y >/dev/null
  npm install "./$TARBALL"
  node --input-type=module -e '
    import assert from "node:assert/strict";
    import {
      parseVoiceStreamEvent,
      createVoiceStreamTranscriptReducer,
      createVoiceSession,
    } from "@phil8-li/open-local-voice-runtime";
    const reduce = createVoiceStreamTranscriptReducer();
    const ev = parseVoiceStreamEvent(JSON.stringify({ type: "transcript", segmentId: "s1", revision: 0, text: "hello", isFinal: true }));
    assert.equal(reduce(ev)?.text, "hello");
    const session = createVoiceSession({ recordingId: "r1" });
    assert.equal(session.push({ type: "transcript", recordingId: "r1", segmentId: "s1", revision: 0, text: "ok", isFinal: true }).status, "accepted");
    assert.equal(session.cancel("done").status, "cancelled");
  '
)
rm -rf "$TMPDIR"
```

### Python wheel / standalone module (clean directory)

In an environment with `pip` and `venv`, install into a fresh virtual environment in `mktemp -d`, `cd` to that directory, run `local-voice --help`, and import `transcribe`, `decode`, `DecodeSession`, and `InvalidAudioError`. Record any skipped packaging or model-inference checks separately from passing checks in [HANDOFF.md](HANDOFF.md).

## Stress and comparative measurements

The standard suite includes 106,496 revisions across 4,096 segments, 65,536 single drains, 10,000 seeded lifecycle cases per runtime, a 10 MiB odd-chunk stream with a digest oracle, and exact S/D/I comparisons to the full-matrix recurrence. To extend it:

```sh
npm run build
node --expose-gc bench_stream.mjs --scale
python3 bench_wer_cer.py --stress --json --trials 5
VOICE_STRESS_SESSIONS=100000 VOICE_STRESS_PAIRS=1677722 \
  python3 -m unittest test_voice.StreamingTests
```

Both benchmarks default to the pinned baseline `f3bc3ce7e507650ae07c416dfa2cddaecc220c82` in local Git history. In shallow clones or archives, supply a **trusted** matching baseline checkout explicitly: `node --expose-gc bench_stream.mjs /path/to/baseline --scale` and `python3 bench_wer_cer.py --stress --baseline /path/to/baseline --json`. Both load and execute code from that checkout; no network access or sibling directories are required. Use the same machine and runtime versions for both measurements. For longer runs use `TRIALS=20` for Node and `--trials 20` for Python.

- Node: three smaller warmups and five timed trials by default. Compare median/p95 FIFO drains and median admission time separately. Every 64-byte text is checked in order. Only compare heap deltas with `--expose-gc`; the separate heap trial excludes prebuilt input strings. `--scale` adds warmed 1/2/4/8-million revision replays with retries and duplicate finals. Check the peak count, growth and ratios rather than enforcing wall-clock thresholds on shared CI.
- Python: compare the original tuple DP and exact widening bands on 4,096 distinct tokens with eight substitutions. Verify 9,600,000 PCM bytes via length **and** digest; drain every 40 × 32-byte chunks. Only the new session enables 640-byte batching. Report decoder calls separately from time: a counter is not an acoustic model. Default three trials; small-sample p95 is effectively the maximum. The synthetic 1/10/60-second fixtures profile traced allocations separately from timed runs. Confirm English D=1/N=9 and Chinese S=1/N=10. The extended odd-chunk test checks a full GiB with under 2 MiB of incremental traced Python allocations, excluding the recognizer's own model memory.
- See the [manifest example](../README.md#evaluate-licensed-local-recordings) for licensed local input. The CLI test uses a temporary deterministic factory, not live inference. Never commit real audio, references or hypotheses.

For the installed npm consumer, also exercise `createRecordingRouter().register(id)`, `drainEvents()` and `stats()`; compile an `.mts` consumer with `tsc --strict --module nodenext --target es2022` against the installed declarations. CI installs a built Python wheel **with dependencies** in a fresh environment and invokes `local-voice` on synthetic silence. This does not establish a known-answer speech result.
