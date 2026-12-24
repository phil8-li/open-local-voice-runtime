# Working on Open Local Voice Runtime

Local speech-to-text: live sessions on any engine, a crash-safe ledger, and a TypeScript receiver. Read [the handoff](docs/HANDOFF.md) before editing. Run [the project tests](docs/TESTING.md) from this checkout and test an installed consumer before publishing.

## Modules

| Path | Job | May import |
| --- | --- | --- |
| `local_voice_runtime/contracts.py` | Types, wire encoding, join rule | `local_voice` types |
| `local_voice_runtime/core.py` | State machine | Contracts only. No clock, thread, lock or I/O |
| `local_voice_runtime/live.py`, `host.py` | Threads, buffer, engine worker | Standard library |
| `local_voice_runtime/audio.py`, `journal.py`, `files.py`, `__main__.py` | Audio, storage, files, command | Standard library. numpy only as a faster path |
| `local_voice_runtime/vad.py`, `engines.py`, `mlx_qwen.py` | Detectors and engines | Optional packages, inside functions |
| `local_voice.py` | Clip tools and events of 0.1 | Standard library. Must work as one copied file |
| `src/index.ts`, `src/pcm.ts` | Event receiver, PCM converter | Nothing |

## Commands

```sh
npm ci && npm run test:regression   # Everything, before a commit
npm run test:smoke                  # Examples, no model
npm run build                       # dist/ is committed: build after each change of src/
node site/aeo-gen.mjs && node site/check.mjs --only static && node site/aeo-audit.mjs
```

## Never break

The ten [invariants](docs/ARCHITECTURE.md#invariants). Above all: each sample is committed once, named as a gap, or still buffered; a commit is stored before the host sees it; no text, audio or path in stats, problems or logs.

## Do not

- Rewrite recognized text, or remove repeated words. Repeats are speech.
- Download a model, or import an engine when the package is imported.
- Add a runtime dependency to the core or to the npm package.
- Change one side of a shared rule: the wire format, the join rule and the filter exist in Python and TypeScript.
- Edit an existing test, `fixtures/consumer-0.1.0.mts` or `fixtures/resample-vectors.json` to make a change pass.
- Call a file that is replayed at real speed a microphone test, or accelerated work real time.

## Ownership

The host requests permission, provides devices, controls transport, and approves transcript insertion. No implicit network fallback or transcript logging.

Use synthetic fixtures and preserve MIT and third-party notices. Keep the public API compatible. Update source, generated outputs, tests and the handoff together. Do not depend on a sibling checkout, a production account or a private endpoint.
