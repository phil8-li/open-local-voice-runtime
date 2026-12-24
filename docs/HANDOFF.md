# Handoff

For the person who maintains this next. [AGENTS.md](../AGENTS.md) has the map, the rules, and the steps for a feature and a release.

## State of 0.2.1

New: the live runtime in `local_voice_runtime/`, the command `local-voice-live`, `gap` and `end` events, the `./pcm` entry, hashed installs in CI. Everything of 0.1.0 still works.

Read in this order: [architecture](ARCHITECTURE.md) for the invariants, [API](API.md), [tests](TESTING.md), then the module you change.

## Open

| Open point | Why it is open | Next step |
| --- | --- | --- |
| Real microphones, Bluetooth, sleep, 4 and 8 hours at real speed, energy | Automated tests record no audio | The [device protocol](DEVICE_PROTOCOL.md) |
| Error rates for names, dates, acronyms, code words, fast speech, several speakers and real background noise | No labeled recordings | Collect or find a set with an open license, then `bench_live.py` with the field `category` or `noise` |
| Delay targets are missed | They were measured on a busy machine. Only a quiet run can show if the targets hold | `bench_live.py` on a quiet machine. It drives the real session |
| Mixed speech is at or above 10% errors, and 2 to 5% of spoken numbers are wrong | A limit of the models | Another model, or a lower expectation |
| With the 0.6B model, 10.3% of the stable texts change in the final. The target is 8% | The model changes early words when it hears more | `stable_holdback=4` changed fewer, and showed 10% less stable text |
| `dist/index.js` grew by 2,642 bytes. The plan was 1,536 | Gap and resume events, an end that waits, a start at a cursor, repair of broken characters, overflow reports, the join rule | None planned |
| A word can be lost at a forced cut of the old `LongAudioSession` | 465 of 650,987 words in a model with moving times | Use `LiveSession` |
| Windows and Linux with a neural engine | No machine | Run `bench_live.py` there |

## Regular work

- **Engines.** To move `mlx-audio` to a new version, change the pin in `pyproject.toml`, run `test_engines` with the package installed, then score real speech. The engine falls back to the public `generate` when the private methods changed, and its name then ends with `(generate-fallback)`.
- **Hashed packages of CI.** `requirements/ci.in` has the command that locks them again. Read the diff.
- **Python and Node versions.** Change the matrix in `test.yml`, then [compatibility](COMPATIBILITY.md).
- **Memory of a model.** `MODEL_MEMORY_MB` in `engines.py` decides what `auto` picks. Measure the peak of the process when you add a model. The entry of the 1.7B model, 3,628 MB, is a little below its last measured peak of 3,673 MB.

## Decisions that look like mistakes

- PocketSphinx stays a required dependency, because `local-voice clip.wav` must work after an upgrade. The live runtime imports it only when you select it.
- The clip tools keep some [old behaviors](LIMITATIONS.md#the-older-clip-tools).
- `LiveSession` decodes the whole utterance again for each partial. [The other ways](ARCHITECTURE.md#decisions) made more errors.

## Related library

[Open Note Editor](https://github.com/phil8-li/open-note-editor): use an explicit speech adapter and a confirmation step before you insert text.
