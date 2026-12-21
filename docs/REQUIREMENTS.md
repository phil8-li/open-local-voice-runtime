# Product requirements

## User outcome

A speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Acceptance criteria

- **Compatibility** — Test silence, odd sample counts, wrong sample rates, truncated headers and duplicate finals. Verify an entire WAV and PCM chunks separately.
- **Interaction and failure** — Add bounded streaming sessions with backpressure and exactly one terminal notification. Release the device after cancel, revocation and engine failure.
- **Independent use** — The host requests permission, provides devices, controls transport, and approves transcript insertion. No implicit network fallback or transcript logging.
- **Distribution** — Verify a minimal example from the shipped artifact in a clean directory. Document inputs, outputs, errors and how callers recover.

## Quality target

Compare English WER and Chinese CER on licensed fixtures by device and noise level. Publish resource and model requirements.
