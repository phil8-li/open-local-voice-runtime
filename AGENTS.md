# Working on Open Local Voice Runtime

Read [the handoff](docs/HANDOFF.md) before editing. Start with local_voice.py, src/index.ts. Run [the project tests](docs/TESTING.md) from this checkout and test an installed consumer before publishing.

The host requests permission, provides devices, controls transport, and approves transcript insertion. No implicit network fallback or transcript logging.

Use synthetic fixtures and preserve MIT and third-party notices. Keep the public API compatible. Update source, generated outputs, tests and the handoff together. Do not depend on a sibling checkout, a production account or a private endpoint.
