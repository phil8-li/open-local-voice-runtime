# Verification

Run from the repository root with Node 24. Use a virtual environment for Python. Apple builds require Xcode and XcodeGen. See [setup instructions](../README.md) for additional prerequisites.

```sh
npm ci
npm run typecheck
npm test
python -m unittest -v
python -m pip install .
local-voice --help
```

## Acceptance scenario

A speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

Test silence, odd sample counts, wrong sample rates, truncated headers and duplicate finals. Verify an entire WAV and PCM chunks separately.

## Distribution check

Run `npm pack --dry-run`, inspect the file list, then install the actual archive outside this checkout. Check `createVoiceStreamTranscriptReducer()` through the public export. Verify the example without parent dependencies. Record skips separately from successful checks. For repositories with tracked dist output compare a fresh build to the checked-in files.
