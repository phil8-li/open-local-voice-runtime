# Product requirements

## User outcomes

1. A speaker sees text while speaking, and the final text soon after a pause. After a crash the recording continues without lost or repeated text.
2. A speaker cancels dictation and starts again. A late final from the first recording never affects the second draft.

## Acceptance criteria

- **Compatibility.** Silence, odd sample counts, wrong sample rates, truncated headers and duplicate finals have tests. Whole WAV files and PCM chunks are tested apart.
- **Interaction and failure.** Sessions are bounded and refuse audio openly. One terminal notification, after the device was released, also after cancel, revoked permission and engine failure. Missing audio has a name.
- **Independent use.** The host requests permission, provides devices, controls transport, and approves transcript insertion. No network fallback and no transcript logging.
- **Distribution.** A minimal example works from the shipped artifact in a clean directory. Inputs, outputs, errors and recovery are documented.

The numeric targets and the results are in [performance](PERFORMANCE.md).
