# Open Local Voice Runtime handoff

The offline Python decoder (`local_voice.py`) and the TypeScript event parser/session runtime (`src/index.ts`) are independent. Call `parseVoiceStreamEvent` on wire text, `createVoiceStreamTranscriptReducer({ recordingId })` for single-recording revision merging, or `createVoiceSession({ recordingId })` for recording-isolated sessions with backpressure, single device release, and single terminal notification. Cross-recording isolation on a shared transport requires configuring unique `recordingId` values per recording (and tagging wire events with that `recordingId`); omitting `recordingId` preserves legacy single-stream behavior.

## Start here

Read [requirements](REQUIREMENTS.md), [architecture](ARCHITECTURE.md), and [roadmap](ROADMAP.md).

User outcome: a speaker cancels dictation and starts again. A late final from the first recording must never affect the second draft.

## Latest verification record

- **Branch**: `agent/open-local-voice-runtime`
- **Verified implementation commit**: `840a846767c2b56c468c045a280ba5cfeb94ba5d` (built on `3b12e48`)
- **Operating system**: Linux x86_64 (`Debian`, kernel `7.1.6-1rodete1-amd64`)
- **Toolchains**: Node `v24.23.0`, npm `11.21.3`, TypeScript `5.9.3`, Python `3.13.18` (stdlib only — no `pip`/`setuptools`/`pocketsphinx` installed on host)
- **Commands executed & results**:
  - `npm run typecheck` — passed (0 errors)
  - `npm test` (`tsc && node --test test.mjs`) — 11 / 11 tests passed (up from 2)
  - `python3 -m unittest -v` (`test_voice.py` + `test_bench_wer_cer.py`) — 51 / 51 tests passed (up from 5: 43 in `test_voice.py` + 8 in `test_bench_wer_cer.py`)
  - `python3 local_voice.py --help` — passed (exit 0)
  - `python3 bench_wer_cer.py` — passed; synthetic 60 s / 1.92 MB clip: `transcribe` `~1.2 ms`, `decode` `~1.6 ms` (`>1,100 MB/s`), `DecodeSession` `~3.6 ms`, peak Python allocation `~4.3 MiB`, process max RSS (`VmHWM`) `~21 MiB`
  - `npm pack --dry-run` + clean `/tmp` tarball install & public export smoke test (`parseVoiceStreamEvent`, `createVoiceStreamTranscriptReducer({ recordingId })`, `createVoiceSession({ recordingId })`) — passed
  - Clean `/tmp` standalone `local_voice.py` import & CLI `--help` smoke test + `tomllib` validation of `pyproject.toml` — passed
  - `test -z "$(git status --porcelain -- dist)"` after fresh `npm run build` — verified `dist/` matches compiled `src/index.ts`

## Unverified on this host (limitations)

The following items could **not** be verified on this Linux host and must not be claimed complete without running in an appropriate environment:

1. **Python wheel installation (`pip install .` & `local-voice` console script)**: `pip` and `setuptools` are not installed in this Linux environment. `pyproject.toml` (PEP 639 `license = "MIT"`, `license-files = ["LICENSE"]`, `setuptools>=77`) was validated structurally via `tomllib` and wired into `.github/workflows/test.yml` for CI verification.
2. **Real PocketSphinx acoustic model inference**: `pocketsphinx` is not installed and external audio (`goforward.raw`) was not downloaded offline. Python tests verify WAV/PCM framing, session lifecycles, and CLI JSON/error paths using deterministic synthetic fixtures and stub recognizers.
3. **Licensed multi-device & multi-noise-level English WER / Chinese CER**: `bench_wer_cer.py` implements and tests the standard WER/CER metrics and synthetic runtime throughput/RSS benchmark, but real accuracy benchmarks by device and noise level require external licensed English/Chinese audio datasets, physical microphones, and an offline Mandarin model.
4. **Physical hardware microphone capture & OS permission revocation**: device acquisition and OS revocation events belong to the host; verified here through `DecodeSession` (`on_release`, `revoke()`) and `createVoiceSession` (`onReleaseDevice`, `revoke()`) contract tests only.

## Related library

[Open Note Editor](https://github.com/phil8-li/open-note-editor) — Use an explicit speech adapter and a confirmation step before inserting text.
