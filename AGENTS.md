# Working on Open Local Voice Runtime

## Purpose

Local speech-to-text for applications: live sessions on any engine that transcribes clips, a crash-safe ledger of every sample, and a TypeScript receiver. The host owns the microphone, the permission, the transport and the approval of text.

Read [architecture](docs/ARCHITECTURE.md) before you edit. The code is the truth: when a document disagrees, fix the document in the same change.

## Map

| Path | Job | May import |
| --- | --- | --- |
| `local_voice_runtime/contracts.py` | Types, wire encoding, join rule | `local_voice` types |
| `local_voice_runtime/core.py` | State machine | Contracts only. No clock, thread, lock or I/O |
| `local_voice_runtime/live.py`, `host.py` | Threads, buffer, engine worker | Standard library |
| `local_voice_runtime/audio.py`, `journal.py`, `files.py`, `__main__.py` | Audio, storage, files, command | Standard library. numpy only as a faster path |
| `local_voice_runtime/vad.py`, `engines.py`, `mlx_qwen.py`, `sherpa_onnx.py` | Detectors and engines | Optional packages, inside functions |
| `local_voice.py` | Clip tools and events of 0.1 | Standard library. Must work as one copied file |
| `local_voice_runtime/display.py` | Optional display layer, span mapping, streaming projector | Standard library, `contracts` (`is_cjk`) |
| `local_voice_runtime/review.py`, `evidence.py` | Optional review layer: rules for edits, glossary, evidence reviewer, controller | Standard library (`evidence` imports `review` and `profile`) |
| `local_voice_runtime/session.py`, `profile.py`, `models.py` | Uninterrupted sessions, personal terms profile, offline model manifests | Standard library (`session` imports `contracts`, `live`, `review`; `profile` imports `review`, `contracts`) |
| `src/index.ts`, `src/pcm.ts`, `src/display.ts`, `src/review.ts`, `src/session.ts`, `src/profile.ts` | Event receiver, PCM converter, optional display, review, session and profile layers | Nothing external (`session.ts` and `profile.ts` may import sibling entry points) |
| `dist/` | Built from `src/`, committed | |
| `site/` | Landing page. `entity.json` is the source of its generated files | |
| `examples/`, `bench_*`, `test*` | Examples, measurements, tests | |

## Commands

```sh
npm ci && npm run test:regression   # Everything, before a commit
npm run test:smoke                  # Examples, no model
npm run build                       # After each change of src/
python3 -m unittest test_live_core  # One part
node site/aeo-gen.mjs && node site/check.mjs --only static && node site/aeo-audit.mjs
```

All seven `test:*` commands are in [tests](docs/TESTING.md).

## Invariants

The ten in [architecture](docs/ARCHITECTURE.md#invariants) hold after every change. Above all: each sample is committed once, named as a gap, or still buffered; a commit is stored before the host sees it; no text, audio or path in stats, problems or logs.

## Budgets

| What | Limit | Checked by |
| --- | --- | --- |
| `dist/index.js`, `dist/pcm.js`, `dist/display.js`, `dist/review.js` with gzip | 3% above the last release / measured baseline | `test_package.mjs` |
| Runtime dependencies of the npm package and of the Python core | 0 | `test_package.mjs`, the CI job `python-core` |
| `feed`, p99 | 2 ms | `bench_runtime.py` |
| Memory growth in 8 hours, without the text | 5 MB | `bench_runtime.py` |
| Lost samples, repeated commits | 0 | `bench_runtime.py`, `test_live_core.py` |

[Performance](docs/PERFORMANCE.md) has the measured values. Do not change a target to call it met.

## Must not change

- Exports, flags, event fields and journal format 1. Add; do not rename or remove. [What stays stable](docs/COMPATIBILITY.md#what-stays-stable).
- Recognized text. Never rewrite it or remove repeated words: repeats are speech.
- The existing tests, `fixtures/consumer-0.1.0.mts` and `fixtures/resample-vectors.json`, to make a change pass.
- The old behaviors listed in [limitations](docs/LIMITATIONS.md#the-older-clip-tools). They look like defects and stay on purpose.
- Privacy: no network call, no download of a model, no engine import when the package is imported, no log of text or audio.

Do not call a file that is replayed at real speed a microphone test, or accelerated work real time. Use synthetic fixtures. Do not depend on a private service.

## Add a feature

1. Write a test that fails.
2. Change the place that owns the behavior:

   | To change | Edit | Then run |
   | --- | --- | --- |
   | When a partial, final or cut happens | `core.py` | `test_live_core` |
   | Threads, buffer, callbacks | `live.py`, `host.py` | `test_live_session`, `test_engine_host` |
   | Files on disk | `journal.py`. A new format needs a new version number | `test_journal` |
   | The filter | `audio.py` **and** `src/pcm.ts` | `test_audio`, `test_pcm.mjs`, `test_integration` |
   | The join rule | `join_transcript`, its copy in `local_voice.py`, **and** `joinTranscript` | `test_long_audio`, `test.mjs` |
   | A rule for edits | `review.py` **and** `src/review.ts`, with a case in `fixtures/review-parity.json` for both | `test_review`, `test_review.mjs` |
   | Event fields and lines | `to_wire` and `WireEncoder` in `contracts.py` **and** `src/index.ts` | `npm run test:compatibility` |
   | An engine | `engines.py`: a probe, a builder, its place in `select_engine`, its memory in `MODEL_MEMORY_MB` | `test_engines`, then `bench_live.py` with real speech |

3. Add new public names to [API](docs/API.md): `test_docs.py` fails without them. Add a line to the [changelog](CHANGELOG.md).
4. Run `npm run test:regression`.

## Release

1. Set the version in `package.json`, `package-lock.json`, `pyproject.toml`, `site/entity.json` and the head of `DESIGN.md`.
2. Run `npm run test:regression` on each supported Python and Node, then `test:performance`, `test:stress` and `test:soak`.
3. Put the counts that the tests printed on the site: `node site/aeo-gen.mjs --set pythonTests=N --set typescriptTests=N`. Commit.
4. Pin the install commands to that commit: `node site/aeo-gen.mjs --set pinnedSha=<full SHA>`. Commit. A commit cannot contain its own SHA, so this is always the last one.
5. Merge without squash, so that the pinned commit stays reachable. A push to `main` publishes the site.

The project is not on PyPI or npm. **Never print an install command with the bare package name:** someone else could register it. A test scans for it.

## Traps

- `mlx-audio` is pinned to one version, because the engine uses some of its private methods. It checks them at load.
- V8 14.6 (Node 26) does not match characters above U+FFFF before `$` in a regular expression. `joinTranscript` tests the last character by itself.
- PocketSphinx has ready builds for Python 3.11 and 3.13 only. CI refuses source builds, since their build tools would arrive without hashes.
- The comparisons with 0.1.0 read that build from the Git history. A shallow clone skips them.
- With the neural detector installed, a test tone is silence. Tests must pass their own detector.
- A test that replaces a module of the package must replace the attribute of the package too, not only `sys.modules`.
- The checks of Windows and Linux in CI see things that a Mac hides: an open file cannot be deleted on Windows, `signal.SIGKILL` does not exist there, and Linux reads the memory of a process from `/proc`.
- `pip install .` and `pip install *.whl` have no hash. CI writes the hash of its own wheel with `requirements/wheel_hash.py`.
- A YAML value with a colon and a space needs quotes, or GitHub reads no job of the workflow.
