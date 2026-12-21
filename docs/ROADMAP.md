# Roadmap

## P0 · Before integrating a change

Test silence, odd sample counts, wrong sample rates, truncated headers and duplicate finals. Verify an entire WAV and PCM chunks separately.

## P1 · Before enabling by default

Add bounded streaming sessions with backpressure and exactly one terminal notification. Release the device after cancel, revocation and engine failure.

## P2 · Follow-up work

Compare English WER and Chinese CER on licensed fixtures by device and noise level. Publish resource and model requirements.

For each milestone, link the implementation, tests, and remaining limitations. The list describes targets and does not certify completion.
