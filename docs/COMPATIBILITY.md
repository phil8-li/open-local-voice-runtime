# Compatibility

| | Supported | Checked in CI |
| --- | --- | --- |
| Python | 3.10 and later | 3.10, 3.12, 3.14 without packages; 3.11, 3.13 installed |
| Node | 24 and later | 24, 26 |
| Browsers | Current versions with ES modules. Capture needs `AudioWorklet` and a secure page | Not in CI |
| Linux, macOS | Yes | Ubuntu, macOS 15 |
| Windows | Audio, journal and state machine | `windows-latest`, those tests only |

| Engine | macOS, Apple silicon | macOS, Intel | Linux | Windows |
| --- | --- | --- | --- | --- |
| `qwen-mlx` | Yes | No | No | No |
| `faster-whisper` | CPU | CPU | CPU | Not tested |
| `pocketsphinx` | Yes | Yes | Yes | Not tested |

PocketSphinx 5.1.1 has ready builds for Python 3.11 and 3.13. With other versions, `pip` compiles it and needs a C compiler.

## What stays stable

In all 0.x releases:

- Every export, command, flag and event field keeps its name and meaning. New ones are additions.
- A consumer that ignores unknown event types and fields keeps working.
- A journal of format 1 stays readable. A newer format is refused with `journal-version`, never changed.

`examples/`, `bench_*.py`, names that start with `_`, and the wording of `detail` and `hint` can change.

## Mixed versions

| Producer | Receiver | Result |
| --- | --- | --- |
| 0.1.0 | 0.2.0 | Works. No gaps or end events arrive, so call `finish()` |
| 0.2.0, no gaps | 0.1.0 | Works. `end` is ignored, so call `finish()` |
| 0.2.0 with gaps | 0.1.0 | The gap is ignored, and the recording ends as `recoverable`. It is never reported as complete |

`npm run test:compatibility` compares 5,000 random event streams with the 0.1.0 build, and compiles a strict host that was written for 0.1.0.
