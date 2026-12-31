# Compatibility

"Development machine" is a Mac with Apple M5 Pro and macOS 27.3.1, where 0.3.0 was tested. "CI" lists the jobs of [test.yml](../.github/workflows/test.yml); the badge in the README shows their last result.

## Runtimes

| | Supported | Development machine | CI |
| --- | --- | --- | --- |
| Python | 3.10 and later | All tests on 3.15 without packages and 3.12 with the neural detector and Qwen3-ASR | 3.10, 3.12, 3.14 without packages; 3.11, 3.13 installed |
| Node | 24 and later | All tests on 26.8. 22.24 passes too, but `package.json` does not promise it | 24, 26 |
| TypeScript | Strict, with `exactOptionalPropertyTypes` | 5.9.3 | 5.9.3 |
| macOS | 15 and later | 27.3.1, Apple silicon | macOS 15, Python 3.12, without packages |
| Linux | Yes | Not tested | Ubuntu |
| Windows | Audio, journal, state machine. The review layer and the Step 1 demo have a CI job that is new in 0.3.0 | Not tested | `test_audio`, `test_journal`, `test_live_core`, `test_review`, and `examples/review_live.py --demo` on Python 3.12. Engines and `local-voice-live` do not run there |
| Browsers | Current versions with ES modules. Capture needs `AudioWorklet` and a secure page | Headless Chromium, with synthetic audio | None |

Not tested: Intel Macs, Firefox, Safari, mobile browsers, Electron, and any real microphone.

## Engines

| Engine | Runs on | Tested with real speech |
| --- | --- | --- |
| `qwen-mlx` | macOS on Apple silicon | 0.6B and 1.7B, 8-bit, `mlx-audio` 0.6.9, Python 3.12 |
| `sherpa-onnx` | Any CPU (ONNX Runtime) | SenseVoice-Small INT8, Streaming Zipformer zh-en INT8, Streaming Paraformer zh-en INT8 (`sherpa-onnx` 2.0.3, Linux x86_64) |
| `faster-whisper` | Any processor that CTranslate2 supports. No GPU | `tiny`, `base`, and `small`, version 1.2.1 |
| `pocketsphinx` | Any processor | Version 5.1.1 |

PocketSphinx 5.1.1 has ready builds for Python 3.11 and 3.13. With other versions, `pip` compiles it and needs a C compiler. The live runtime itself never imports it unless you select it.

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
| 0.2.0 that went on after an `error`, or was started again | 0.1.0 | The `resume` line is ignored, and the recording ends as `recoverable`. The host calls `resume()` before the new lines, or makes a new session |
| 0.2.0 with gaps | 0.1.0 | The gap is ignored, and the recording ends as `recoverable`. It is never reported as complete |

`npm run test:compatibility` compares 5,000 random event streams with the 0.1.0 build, and `npm test` compiles strict hosts written for 0.1.0 and 0.2.0.
