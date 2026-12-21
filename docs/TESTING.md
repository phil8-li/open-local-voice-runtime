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
