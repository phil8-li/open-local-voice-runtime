# Open Local Voice Runtime — Setup Runbook for Coding Agents & Developers

This runbook provides exact, deterministic commands to install, verify, and integrate **Open Local Voice Runtime** `v0.3.0` (`@phil8-li/open-local-voice-runtime` and Python `open-local-voice-runtime`) by [Phil Li (Haoyang Li)](https://www.haoyangli.com) (`phil8-li`).

## Prerequisites

- **TypeScript / ESM runtime**: Node.js 24+ (zero runtime npm dependencies; `typescript` is a devDependency for building).
- **Python offline decoder**: Python 3.10+ (the standard library runs the 558 tests; tests of an installed engine skip without it; `pocketsphinx>=5.0.4,<6` is installed when running `pip install .` for default US English CPU decoding).
- **Audio conversion (optional)**: `ffmpeg` to normalize recordings into mono 16 kHz signed 16-bit LE PCM WAV.

## Path 1 — Install the TypeScript package (no Python required)

```sh
npm install https://codeload.github.com/phil8-li/open-local-voice-runtime/tar.gz/f39e120e687d9203d244aec565265e4ba389a6e2
```

### Smoke verification (Node 24+ ESM)

```sh
node --input-type=module -e '
import assert from "node:assert/strict";
import {
  parseVoiceStreamEvent,
  createVoiceStreamTranscriptReducer,
  createVoiceSession,
  createRecordingRouter,
} from "@phil8-li/open-local-voice-runtime";

const router = createRecordingRouter({ maxRecordings: 8, maxBufferedEvents: 64 });
const recA = router.register("rec-A");
const parsed = parseVoiceStreamEvent(JSON.stringify({
  type: "transcript", recordingId: "rec-A", segmentId: "s1", revision: 0, text: "draft a", isFinal: false
}));
assert.ok(parsed);
assert.equal(router.push(parsed).status, "accepted");
assert.equal(recA.cancel("restarted").status, "cancelled");

const recB = router.register("rec-B");
assert.equal(
  router.push({ type: "transcript", recordingId: "rec-A", segmentId: "s1", revision: 1, text: "late final", isFinal: true }).reason,
  "recording-mismatch"
);
assert.equal(
  router.push({ type: "transcript", recordingId: "rec-B", segmentId: "s1", revision: 0, text: "clean draft", isFinal: true }).status,
  "accepted"
);
assert.equal(recB.drainEvents()[0].text, "clean draft");
console.log("OK: recording isolation verified");
'
```

## Path 2 — Install the Python decoder & CLI

```sh
git clone https://github.com/phil8-li/open-local-voice-runtime.git
cd open-local-voice-runtime
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/local-voice --help
```

Convert any input recording to the required WAV contract and transcribe offline:

```sh
ffmpeg -i input.m4a -ac 1 -ar 16000 -c:a pcm_s16le clip.wav
.venv/bin/local-voice clip.wav
```

Add live text and a multilingual engine:

```sh
.venv/bin/python -m pip install '.[mlx]'     # Apple silicon. Every other machine: '.[whisper]'
.venv/bin/local-voice-live doctor             # Names what is missing and the command that installs it
.venv/bin/local-voice-live transcribe clip.wav
```

## Run full repository verification (720 tests)

```sh
npm ci
npm run typecheck
npm test
python3 -m unittest -v
python3 bench_wer_cer.py --json
```

Expected results:
- `npm test`: 162 passing Node 24 tests, 0 failures.
- `python3 -m unittest -v`: 558 Python tests, 0 failures. Tests of an engine that is not installed are skipped.
- `git diff --exit-code dist/`: clean (compiled `dist/` matches `src/`).

## Failure handling & consumer rules

1. **Never recycle a `recordingId`**: `createRecordingRouter` deletes terminated IDs on teardown and does not keep tombstones. Generate a fresh ID per recording.
2. **Handle backpressure explicitly**: When `session.push()` returns `{ status: "backpressure" }` (or Python `DecodeSession.feed()` returns `False`), call `drain()` / `drainEvents()` and retry. Control events (`end`, `error`) are never blocked by backpressure.
3. **Never log raw transcripts**: Retain `stats()` for telemetry; it deliberately excludes recording IDs, transcript text, and error reasons.
4. **Invalid WAV inputs**: Catch `InvalidAudioError` (subclass of `ValueError`) and re-encode to mono 16 kHz signed 16-bit LE PCM within 5 minutes (9,600,000 bytes).
5. **Lost audio**: A live recording can complete with gaps. Check `gaps` before you treat its text as whole.
6. **Stored speech**: A journal holds transcript text and a spool holds audio. Both are off unless the host passes them.
7. **Accuracy on your speech**: Run `bench_live.py manifest.json --json` with your engine and licensed recordings that stay outside the repo. PocketSphinx knows US English only.
