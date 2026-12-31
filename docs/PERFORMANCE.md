# Performance

**These are development-machine numbers, not product claims.** Apple M5 Pro, 15 cores, 48 GB, macOS 27.2. Other work used the same processor and GPU, with a load average from 50 to 290. So times are upper bounds, and nobody has repeated them on a quiet machine yet. Run the commands before you rely on a number.

"0.1.0" is commit `63d456a`, and "0.2.0" is commit `b6d0691` unless a line names another one. p95 is the value that 95% of the measurements stay below.

## Accuracy on human speech

Recordings from public corpora: LibriSpeech test-clean (read English), FLEURS (read Mandarin), ASCEND (conversation in Mandarin and English). 200 whole clips for each language, 4,649 s together. Commit `df65c73`, scored with the rules of commit `460c664`.

| Error rate | Qwen3-ASR 1.7B | Qwen3-ASR 0.6B | Target |
| --- | --- | --- | --- |
| English, words | 2.0% | 2.7% | 5% |
| Mandarin, characters | 2.9% (raw 6.2%) | 3.2% (raw 6.9%) | 5% |
| Mixed | 10.0%, at the limit | **10.8%, missed** | 10% |

"Raw" counts `二十` against `20` as an error. The normalized rate does not. The runtime never changes the text. In English and mixed speech the two rates differ by about 0.1 points or less.

### Numbers and negations

How many of the numbers and negations in the reference texts are also in the transcript of the same clip. `twenty five`, `二十五` and `25` are equal. The same 600 clips without noise.

| Found | Qwen3-ASR 1.7B | Qwen3-ASR 0.6B | Target |
| --- | --- | --- | --- |
| Numbers, English | **23 of 24, missed** | **23 of 24, missed** | 99% |
| Numbers, Mandarin | **158 of 162, missed** | **158 of 162, missed** | 99% |
| Numbers, mixed | **78 of 82, missed** | **80 of 82, missed** | 99% |
| Negations, English | 69 of 69 | 69 of 69 | 99% |
| Negations, Mandarin | 63 of 63 | 63 of 63 | 99% |
| Negations, mixed | **48 of 49, missed** | **48 of 49, missed** | 99% |

The samples are small: with fewer than 100 cases, one miss is already below 99%. A number that the engine invents does not show here. Amounts of money are among the numbers and were not counted alone. PocketSphinx, the default engine of 0.1.0, found 31 of 41 numbers and 55 of 69 negations in the same English clips, with a rule that counts each number word.

### Noise and quiet speech

The first 30 clips of each language, changed by a program. This is not a recording in a noisy place.

| Error rate, normalized | 1.7B: unchanged | White noise, 15 dB below the speech | 30 dB quieter | 0.6B: unchanged | White noise | 30 dB quieter |
| --- | --- | --- | --- | --- | --- | --- |
| English, words | 2.3% | 2.6% | 2.6% | 3.8% | 4.5% | 3.9% |
| Mandarin, characters | 2.6% | 3.1% | 3.4% | 2.5% | 4.2% | 3.0% |
| Mixed | 11.7% | **15.7%** | 11.4% | 11.7% | **12.6%** | 10.8% |

No target was set for noise. Names, dates, acronyms, code words, fast speech and several speakers were [not measured](LIMITATIONS.md#not-verified).

### Other engines, silence and memory

faster-whisper `small` ran on 20 clips for each language, commit `b6d0691`: 7.0% English, 19.0% Mandarin, 40.2% mixed. It misses all three targets. PocketSphinx, the default engine of 0.1.0, made 34.9% word errors on 200 clips of the same English corpus, and knows no other language.

Through a live session, which cuts the speech at pauses, 20 clips for each language gave with the 0.6B model 4.8%, 2.5% and 9.6%. The same clips as whole files gave 4.5%, 2.2% and 9.6%. With the 1.7B model it was 3.2%, 2.8% and 7.8% against 2.9%, 2.0% and 8.1%.

Words in 5 minutes of silence, noise, hum and clicks: 0 with the neural detector. 0.1.0 sent 8 of the 10 windows of such audio to the engine, which can invent text.

The highest memory of the process was 3,673 MB with the 1.7B model, 2,166 MB with 0.6B and 911 MB with faster-whisper `small`.

## Delay of live text

20 clips for each language through the shipped `LiveSession`, measured by `bench_live.py` at commit `5f05fe3`, with a load average of 100 to 270. "Real" plays the audio at real speed. "Virtual" uses a made-up clock: audio arrives at real speed, and the measured engine time is added. Neither is a microphone. Each cell has the median, then p95. **No p95 value meets its target.**

| End of speech to final text, target 800 ms | English | Mandarin | Mixed |
| --- | --- | --- | --- |
| 1.7B, real | 1,709, 5,724 ms | 1,504, 2,234 ms | 1,090, 1,946 ms |
| 1.7B, virtual | 1,881, 3,327 ms | 2,196, 4,894 ms | 1,471, 3,452 ms |
| 0.6B, real | 1,032, 5,396 ms | 1,321, 1,816 ms | 1,260, 2,002 ms |
| 0.6B, virtual | 862, 1,678 ms | 973, 1,909 ms | 1,085, 2,460 ms |

| End of the utterance to final text, target 250 ms | English | Mandarin | Mixed |
| --- | --- | --- | --- |
| 1.7B, real | 1,309, 5,224 ms | 1,013, 1,755 ms | 571, 1,434 ms |
| 1.7B, virtual | 1,361, 2,832 ms | 1,716, 4,406 ms | 931, 2,964 ms |
| 0.6B, real | 555, 4,896 ms | 837, 1,344 ms | 734, 1,563 ms |
| 0.6B, virtual | 408, 1,173 ms | 477, 1,429 ms | 566, 1,952 ms |

| First partial text, target 800 ms | English | Mandarin | Mixed |
| --- | --- | --- | --- |
| 1.7B, real | 1,065 ms, too few for p95 | 1,114, 2,354 ms | 872, 2,053 ms |
| 1.7B, virtual | 1,023, 2,454 ms | 918, 3,099 ms | 1,247, 2,884 ms |
| 0.6B, real | 580, 1,558 ms | 677, 1,076 ms | 851, 1,689 ms |
| 0.6B, virtual | 550, 1,295 ms | 534, 978 ms | 730, 1,480 ms |

- **These are the values of a busy machine, and they move a lot with its load.** An earlier run of the same 12 cases, with the same engine code, had medians from 0.8 to 3.4 s and p95 values from 1.5 to 10.7 s for the end of speech to the final text.
- A harness outside the repository repeats the rules of the session in its own loop. Its p95 values for the same measure were 1.3 to 9.2 s. It is a model of the session, so its best run is no result.
- 0.1.0 needed 14.5 s in the middle case and 28.0 s for p95: its session waits for up to 30 s of audio. That is for 180 clips with 1 s pauses between them, with a formula for the engine time: 0.04 s, plus 0.027 s for each second of audio.
- Two parts are fixed: 320 ms of speech before the first partial, and 500 ms of silence before an utterance ends. The rest is engine time and grows with the load.

| Engine time for one second of audio, target 0.1 s | 1.7B | 0.6B |
| --- | --- | --- |
| 60 clips | 0.087 s | 0.064 s |
| 600 clips, busier machine | **0.229 s, missed** | **0.182 s, missed** |
| 780 clips, the run of the accuracy table | **0.196 s, missed** | **0.107 s, missed** |

With faster-whisper `small` on the busy processor, one second of audio took 1.08 s, so it was slower than speech.

The final changed words that a partial had shown as stable in 24 of 234 utterances with the 0.6B model (**10.3%, missed**, target 8%) and in 7 of 173 with the 1.7B model (4.0%), in both runs together.

```sh
python3 bench_live.py manifest.json --engine qwen-mlx --json   # Your recordings. The format is in docs/TESTING.md
```

## Runtime without a model

| Measure | 0.1.0 | 0.2.0 | Target |
| --- | --- | --- | --- |
| Time in `feed` while the engine works for 3 s, p99 of 1,000 calls | 3,013 ms | 0.20 ms (max 0.58) | 2 ms |
| Lost samples and repeated commits after 200 `SIGKILL` of a session with journal and spool | Nothing on disk | 0 and 0 | 0 |
| Missing samples and repeated commits, 15 lengths from 10 s to 8 h, about 1,000 times real speed | No session that reports it | 0 and 0 | 0 |
| Memory growth in 8 hours, the same | Not comparable | 3.2 MB (one run) | 5 MB |
| 100 sessions on one engine of 20 ms that stop together: longest wait | No shared engine | 2,466 ms. **2,588 ms, missed**, in a second run on a busier machine | 2,500 ms |
| Restart of a killed engine process, p95 of 30 | None | 203 ms | 1,000 ms |
| Journal append with sync, p95 of 1,000 | No journal | 0.19 ms | 20 ms |
| Open a journal with 6,000 commits, p95 of 30 | No journal | 135 ms | 200 ms |
| Real speed, 62 minutes, engine killed 12 times: missing samples, repeated commits | None | 0 and 0 in 59.5 million samples, commit `600e640` | 0 |
| Time in `feed` during that run, p99 of 37,200 calls | None | 0.60 ms (max 87) | 2 ms |

The table comes from a harness outside the repository. These commands repeat its main rows. On the same commit they gave 0.38 ms for `feed`, 0.12 ms for the journal and 1.8 MB of growth.

```sh
python3 bench_runtime.py                              # feed, journal, 8 hours of memory
python3 bench_runtime.py --only kills --kills 200
python3 bench_runtime.py --only soak --minutes 60
```

## Audio conversion

| Measure | 0.1.0 | 0.2.0 | Target |
| --- | --- | --- | --- |
| A 12 kHz tone after 48 to 16 kHz | 0 dB: it folds into speech | -80.0 dB in Python, -79.9 dB in TypeScript | -60 dB |
| One second of 48 kHz stereo, Python without packages, median (p95) | 0.060 s, no filter | 0.099 s (**0.24, missed**) | 0.15 s |
| The same with numpy, median (p95) | None | 0.0017 s (**0.016, missed**) | 0.01 s |

## TypeScript

| Measure | 0.1.0 | 0.2.0 | Target |
| --- | --- | --- | --- |
| Commit 28,800 finals, 8 hours of one-second segments, processor time | 13.4 ms | 14.5 ms: 3% to 10% more in eleven runs | 10% more at most |
| Convert one second of 48 kHz stereo to 16 kHz, processor time | No converter | 4.0 ms | 10 ms |
| `dist/index.js`, gzip | 8,810 B | **11,452 B: 2,642 more, missed** | 1,536 B more at most |
| `dist/pcm.js`, gzip | No converter | 2,044 B | 2,048 B |

```sh
git worktree add /tmp/voice-0.1.0 63d456aac28a8795c0b2a7e34dbd5b881a942fc7   # The build of 0.1.0 is in Git
npm run build && node bench_web.mjs --baseline /tmp/voice-0.1.0
```

Node 24.24.0. The times are the middle one of the first five runs. Each run takes the median of 66 sessions for each build, both in one process and in turns, and of 60 conversions of 10 s of noise in blocks of 128 frames. The machine was too busy for a stable wall time, so nobody has a wall time yet.

## v0.3.0 measurements (windowed partials, review, receiver)

**Machine:** Apple M5 Pro (`arm64`), 15 cores, 48.0 GiB RAM, macOS 27.3.1 (26C91), Node `v26.8.2`, Python `3.15.2` (system, stdlib-only core) and `3.12.16` (voice environment with `mlx-audio` 0.6.9). Baseline: `e6a71fa` (v0.2.1). **Not verified on real human microphone recordings:** all speech clips below are replayed public corpus files (LibriSpeech, FLEURS, ASCEND) on a virtual 1x clock.

### Continuous 20-second speech decode repetition

Default `LiveOptions()` (`first_partial_ms=320`, `partial_interval_ms=240`, `max_utterance_s=20`, `frame_samples=512`) over 20.0 s (`320,000` samples) of continuous speech with an instant engine (`partial_full_s=30` matches v0.2.1 `e6a71fa`; `partial_full_s=4` is the v0.3.0 default):

| Measure | Before (`e6a71fa` / `partial_full_s=30`) | After (`partial_full_s=4`) | Change |
| --- | ---: | ---: | ---: |
| Emitted `Partial` events | 77 | 77 | Unchanged |
| Final decode calls | 2 | 2 | Unchanged |
| Unique audio | 20.000 s | 20.000 s | Unchanged |
| Total audio sent to engine | 793.696 s | 91.360 s | **8.69x less** |
| Repeated audio sent to engine | 773.696 s | 71.360 s | **10.84x less** |
| Repetition ratio (`sent / unique`) | 39.685x | 4.568x | **-88.5%** |

### Real 20-clip Qwen3-ASR benchmark (before vs after)

Frozen 20-clip manifest (7 LibriSpeech `en`, 7 FLEURS `zh`, 6 ASCEND `mixed`; 24 speech utterances; 123.896 s of speech commits; 165.625 s total stream including 1 s inter-clip low-noise gaps), run via `bench_live.py manifest.json --engine qwen-mlx --model <model> --vad auto --pace 0 --json`. Every row below had **`without_partial = 0`** (all 24 of 24 utterances emitted at least one partial).

| Configuration | Final WER/CER/MER (en / zh norm / mixed) | Partial audio sent | Repeated audio sent | First partial median / p95 (ms) | End of speech to final median / p95 (ms) | Preview prefix error (mean) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 0.6B, baseline `e6a71fa` | 4.60% / 4.22% / 3.25% | ~1,396 s (1,622.6 s total) | 1,498.7 s | 396.8 / 657.6 (`without_partial=0`) | 500.0 / 599.3 | — |
| 0.6B, v0.3.0 `--partial-full-s 30` | 4.60% / 4.22% / 3.25% | 1,421.1 s (1,647.5 s total) | 1,523.6 s | 376.2 / 624.8 (`without_partial=0`) | 498.5 / 541.8 | 3.23% |
| 0.6B, v0.3.0 default (`partial_full_s=4`) | **4.60% / 4.22% / 3.25%** | **689.3 s** (915.7 s total, **2.06x less partial audio**) | **791.8 s** | **374.4 / 625.7** (`without_partial=0`) | **498.5 / 541.8** | **6.14%** |
| 1.7B, v0.3.0 `--partial-full-s 30` | 2.30% / 3.80% / 1.95% | 1,372.1 s (1,598.5 s total) | 1,474.6 s | 405.0 / 422.6 (`without_partial=0`) | 500.0 / 604.8 | 3.53% |
| 1.7B, v0.3.0 default (`partial_full_s=4`) | **2.30% / 3.80% / 1.95%** | **689.8 s** (916.2 s total, **1.99x less partial audio**) | **792.3 s** | **403.6 / 423.3** (`without_partial=0`) | **498.5 / 541.8** | **6.51%** |

The two 1.7B rows are one pair of runs, one after the other, with a load average of 1 to 3. `--partial-full-s 30` uses full previews, as `e6a71fa` does. An earlier run of the 1.7B default on a busier machine had a p95 of 592.8 ms for the first partial and 854.9 ms for the end of speech, with the same error rates.

**Trade-off note:** Because Qwen3-ASR (`mlx-audio` 0.6.9) and `faster-whisper` 1.2.1 expose no public streaming encoder/KV resume API, windowing applies only to partials after 4 s (`partial_full_s=4`). Finals still decode the complete utterance, so final WER/CER/MER is identical by construction. On 2–20 s real utterances, partial audio drops ~2.06x (10.84x applies to continuous 20 s speech with an engine that keeps up), while live preview prefix error rises from 3.23% to 6.14% on 0.6B (`en` 3.06% -> 5.32%, `zh` 2.33% -> 4.69%, `mixed` 4.47% -> 8.62%). Pass `LiveOptions(partial_full_s=30)` if preview stability matters more than partial decode volume.

### Post-utterance review layer (`bench_review.py --json`)

Command: `python3 bench_review.py --json` against `fixtures/review-eval-corpus.json` and frozen glossary `fixtures/review-glossary-default.json` (108 terms, 231 pairs; the rules let **231 of 231** pairs through in neutral carriers).

| Mode | Cases (must-fix / must-not-touch) | Recall | Precision | FP / FN | Broken edits / applied | Number / negation edits | Review time median / p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Glossary-only (`glossary_reviewer`) | 64 (38 / 26) | 100.0% (76/76) | 100.0% (76/76) | 0 / 0 | 0.0% (0/76) | 0 / 0 | 0.21 ms / 0.66 ms |
| Proposals stored in the corpus, no model (validator gate) | 88 (30 / 58) | 100.0% (35/35) | 100.0% (35/35) | 0 / 0 | 0.0% (0/35) | 0 / 0 | 0.07 ms / 0.27 ms |

The second row replays good and bad proposals that a person wrote into the corpus. Its 100% measures the rules, not a model: what a reviewer of your own finds is not measured here. The corpus was frozen before the rules were finished. It has no case for relative dates, changed units, a sentence that is added in parts, or a comma inside a number; `fixtures/review-parity.json` tests those with 475 vectors in both languages, and they are not in this table.

On the corpus's mixed-speech cases, error rate moved from 7.10% to 0.00% (glossary, 7 cases) and 30.00% to 0.00% (custom proposals, 2 cases). On the 20 real Qwen3-ASR 0.6B corpus transcripts (general read/conversational speech containing none of the software glossary mishearings), `glossary_reviewer` applied **0 edits** (0 false positives), leaving `en` (4.60%), `zh` (4.22%), and `mixed` (3.25%) unchanged.

### Unified receiver and v0.3.0 TypeScript bundles

- **10,000-replay disconnect fuzz (`test_hardening.mjs`):** 5,000 index-mode + 5,000 ID-mode seeded runs (5,050 without `recordingId`, 12,147 disconnects, 58,986 commits, 726 overflow runs) completed in ~0.3 s with **0 duplicate commits**, **0 silent drops**, and **0 partial leaks into `finalText`**. A second run of 10,000 index streams with wrong ranges ended 0 times as `completed` without a final. A third run of 10,000 streams without `input` events, with samples, with bare indexes and with IDs, sends segments also during a pause: 0 ended as `completed` without one of them. A fourth run of 10,000 streams, where the `end` can come during the pause, completed only when finals cover every sample that the receiver had heard of.
- **Published gzip-9 bundle sizes (`test_package.mjs`):** `dist/index.js` **11,460 B** (budget 11,479 B), `dist/pcm.js` **2,104 B** (budget 2,105 B), `dist/display.js` **8,985 B** (budget 9,734 B), `dist/review.js` **8,131 B** on macOS / **8,267 B** on Linux CI (budget 8,516 B). Most of `review.js` is lists: numbers, dates, units, currencies and negations in two languages, and character ranges that must be the same in Python.

## v0.4.0 measurements (compact engines, streaming, sessions, profiles, evidence review)

**Machine:** Linux `x86_64` (`Linux-7.3.3-1rodete1-amd64-x86_64-with-glibc2.43`), 64 logical CPUs, 117 GiB RAM, Python `3.13.18` (system stdlib core; isolated benchmark venv with `sherpa-onnx 2.0.3`, `faster-whisper 1.2.1`, `onnxruntime 1.32.0`, `numpy 2.5.5`), Node `v24.23.0`. Baseline: `0c158bf` (v0.3.0). v0.4.0 benchmarks were run sequentially in isolated subprocesses at commit `7ec2369` (all v0.4 feature branches merged). **Not verified on physical microphones, real room acoustics, mobile hardware, or Intel Macs:** all speech runs replay public corpus WAV files on a virtual 1x clock (`pace=0`).

### Evaluation corpus split and provenance

Public corpora only: LibriSpeech `test-clean` (`en`, CC-BY-4.0), FLEURS `cmn_hans_cn` (`zh`, CC-BY-4.0), and ASCEND (`zh-en` conversational code-switching, CC-BY-SA-4.0), strictly disjoint by speaker/sentence across three splits:

- `dev`: 87 clean + 45 augmented clips (`1,975` real clean tokens)
- `select`: 88 clean + 45 augmented clips (`2,059` real clean tokens)
- `test_frozen`: 616 clean + 90 augmented clips (`14,003` real clean tokens; `376 en`, `120 zh`, `120 zh-en`; bundle SHA-256 `78c1bfe3ab85...`). Frozen manifests used below: `manifest_live_60.json` (60 clips stratified 20/language: 11 clean + 3 noise + 3 fast + 3 hesitant, SHA-256 `011f09e284e3...`), `manifest_live_subset.json` (180 clips stratified 60/language: 30 clean + 10 noise + 10 fast + 10 hesitant, SHA-256 `eb538f553c23...`), and `manifest_clean.json` (616 clean clips, SHA-256 `bce77eecf0ab...`).

### Compact model comparison (`<= 250 MiB` on disk)

Five compact local models (`74.6–228.5 MiB` on disk) were evaluated head-to-head on the exact same 60-clip frozen manifest (`manifest_live_60.json`, 617.2 s of audio), and the two strongest `sherpa-onnx` candidates were then evaluated on the 180-clip frozen subset (`manifest_live_subset.json`, 1,753.2 s of audio).

| Candidate (license) | Disk | Isolated VmHWM | Multi-session `bench_live` RSS | Clean `en` / `zh` / `zh-en` | Single / Mixed (`by_language_type`) | Embedded `en` in `zh` | First partial med / p95 (`first_any` p95) | End-to-final med / p95 | Stable revised | Wall / RTF |
| --- | ---: | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |
| `faster-whisper-tiny` (MIT, 60 clips) | 74.6 MiB | 228.5 MiB | 762.5 MiB | 7.99% / 37.75% / 69.92% | 27.77% / 66.15% | 15.19% (24/158) | 688.9 / 2,001.9 ms (1,307.0 ms) | 230.9 / 448.2 ms | 44.8% (30/67) | 491.2 s / 0.80 |
| `faster-whisper-base` (MIT, 60 clips) | 141.0 MiB | 318.3 MiB | **1,117.5 MiB** | 4.86% / 30.26% / 55.86% | 21.82% / 56.03% | 38.61% (61/158) | 1,554.8 / 3,037.0 ms (2,757.7 ms) | 766.9 / 1,711.8 ms | 9.1% (3/33) | 523.2 s / 0.85 |
| `sherpa-onnx` Zipformer INT8 (Apache-2.0, inc, 60 clips) | 189.3 MiB | 303.4 MiB | **1,632.8 MiB** | 9.03% / 53.89% / 56.64% | 35.35% / 66.34% | 54.43% (86/158) | 594.0 / 1,361.2 ms (1,361.2 ms) | **0.0 / 0.0 ms** | **0.0% (0/76)** | 69.7 s / 0.11 |
| `sherpa-onnx` SenseVoice-Small INT8 (FunASR v1.1, clip, 60 clips) | 228.5 MiB | 402.0 MiB | **1,282.3 MiB** | **2.78% / 3.17%** / **23.83%** | **4.42%** / 23.35% | 72.78% (115/158) | 370.3 / 1,159.7 ms (373.8 ms) | **0.0 / 215.1 ms** | 31.0% (27/87) | 197.2 s / 0.32 |
| `sherpa-onnx` Paraformer INT8 (FunASR v1.1, inc, 60 clips) | 226.2 MiB | 412.5 MiB | **1,987.3 MiB** | 23.96% / 7.20% / 37.89% | 17.49% / 44.16% | 54.43% (86/158) | 624.6 / 809.6 ms (681.9 ms) | **0.0 / 175.5 ms** | **0.0% (0/81)** | 87.0 s / 0.14 |
| **SenseVoice-Small INT8 (180 clips)** | 228.5 MiB | 402.0 MiB | **1,288.9 MiB** | **3.88% / 3.85%** / **22.38%** | **4.13%** / **23.56%** | **71.36%** (294/412) | **368.5** / **905.9 ms** (371.4 ms) | **0.0 / 139.4 ms** | **23.5%** (60/255) | 532.3 s / 0.30 |
| **Zipformer INT8 inc (180 clips)** | 189.3 MiB | 303.4 MiB | **1,542.2 MiB** | 9.64% / 47.76% / 66.51% | 32.01% / 65.41% | 48.30% (199/412) | 594.6 / 1,375.1 ms (1,363.6 ms) | **0.0 / 0.0 ms** | **0.0% (0/236)** | 170.8 s / 0.10 |

- **Memory nuance (both numbers reported):** In an isolated single-process load + transcribe check (`VmHWM` via `/proc/self/status`), all 5 candidates stay well below `800 MiB` (`228.5–412.5 MiB`). Inside a single long-lived `bench_live.py` process running 9 sequential multi-clip sessions back-to-back, ONNX Runtime and CTranslate2 allocator arenas pushed peak process RSS to `1,117.5–1,987.3 MiB` for candidates 2–5 (only `faster-whisper-tiny` stayed under `800 MiB` at `762.5 MiB`). Process isolation (`EngineHost(..., isolation="process")`) bounds arena retention across long host lifetimes.
- **Category breakdown on 180-clip SenseVoice-Small (micro-averaged normalized error rate):** `clean` `8.92%`, `fast` `10.02%`, `hesitant` `9.42%`, `noise` `11.47%`.
- **Entity coverage caveat:** On the 180-clip frozen subset, SenseVoice-Small found `8/8` (`100%`) annotated spoken numbers and `46/47` (`97.9%`) negations (Zipformer: `0/8` numbers, `39/47` negations). Those public speech manifests only contain annotations for embedded words, numbers (`n=8`), and negations (`n=47`) — they contain `0` annotated amounts, dates, proper nouns, or homophones. Names/terms are measured separately in the D8 profile lift benchmark below, and homophones are measured in the C7/C8 evidence benchmark below.
- **Targets met vs missed (180-clip compact winner, SenseVoice-Small INT8):**
  - Clean `en` WER `<= 4%`: **3.88% (MET)**
  - Clean `zh` CER `<= 4%`: **3.85% (MET)**
  - Clean `zh-en` MER `<= 8%`: **22.38% (MISSED)** — no compact `<= 250 MiB` candidate tested here meets `<= 8%` on conversational ASCEND code-switching; Qwen3-ASR 1.7B (`10.0%`) / 0.6B (`10.8%`) on Apple silicon remain closer when larger RAM is available.
  - Embedded English-in-Mandarin words `>= 90%`: **71.36% (MISSED)** (`294/412`).
  - First partial `<= 400 ms` median, `<= 700 ms` p95: **368.5 ms median (MET)**, **905.9 ms p95 (MISSED)**. Delay split on 180 clips shows `first_any_partial` was `365.7 ms` median / `371.4 ms` p95 (`engine_time_ms` p95 `71.3 ms`, `queue_wait_ms` `0.0 ms`), while `detector_wait_ms` p95 reached `832.0 ms` because `first_partial` waits until the first word actually matches the final transcript.
  - End-of-utterance to final `<= 300 ms` p95: **139.4 ms p95 (MET)** (`0.0 ms` median; `speech_end_to_final` `475.9 / 611.3 ms`).
  - Stable words revised by final `<= 5%`: **23.5% (MISSED)** on SenseVoice clip decoding; **0.0% (MET)** on incremental Zipformer (`0/236`) and incremental Paraformer (`0/81`).

### Streaming speed experiments (60-clip frozen manifest)

Controlled experiments on `manifest_live_60.json` comparing incremental streaming, clip re-decode, and the opt-in `LOW_LATENCY` preset:

| Variant | Wall time (RTF) | First partial med / p95 | End-to-final med / p95 | Speech-end-to-final med / p95 | Clean `en` / `zh` / `zh-en` | Stable revised |
| --- | ---: | ---: | ---: | ---: | --- | ---: |
| Zipformer clip re-decode (`LiveOptions`) | 225.9 s (0.37) | 362.2 / 1,061.0 ms | 0.0 / 362.5 ms | 479.1 / 815.3 ms | 9.03% / 53.89% / 56.64% | 0.0% (0/78) |
| Zipformer incremental partials + clip final | 108.8 s (0.18) | 594.5 / 1,363.1 ms | 0.0 / 300.5 ms | 476.0 / 826.3 ms | 9.03% / 53.89% / 56.64% | 0.0% (0/76) |
| Zipformer incremental partials + streaming final | **69.7 s (0.11)** | 594.0 / 1,361.2 ms | **0.0 / 0.0 ms** | 466.4 / 527.9 ms | 9.03% / 53.89% / 56.64% | 0.0% (0/76) |
| Zipformer incremental + `LOW_LATENCY` | **60.4 s (0.10)** | 562.7 / 1,202.6 ms | **0.0 / 0.0 ms** | **224.0 / 344.2 ms** | 8.68% / 50.14% / 62.50% | 0.0% (0/108) |
| SenseVoice clip + `LiveOptions` (default) | 197.2 s (0.32) | 370.3 / 1,159.7 ms | 0.0 / 215.1 ms | 476.0 / 669.0 ms | 2.78% / 3.17% / 23.83% | 31.0% (27/87) |
| SenseVoice clip + `LOW_LATENCY` (opt-in) | 262.1 s (0.42) | **269.0 / 936.0 ms** | **0.0 / 136.8 ms** | **224.0 / 451.5 ms** | 3.82% / 3.17% / 26.56% | 26.6% (33/124) |

- **Incremental streaming vs clip re-decode:** Incremental Zipformer cut total compute **3.24x** (`69.7 s` vs `225.9 s`), reduced `endpoint_to_final` p95 from `362.5 ms` to `0.0 ms`, and preserved identical accuracy and `0.0%` stable revisions. However, `first_partial` median rose by `+232 ms` (`594.0 ms` vs `362.2 ms`) because chunked transducer lookahead waits for full streaming frames without tail padding.
- **`LOW_LATENCY` kept opt-in:** Shortening `first_partial_ms` / `endpoint_ms` improved SenseVoice `first_partial` median (`370.3 -> 269.0 ms`) and `speech_end_to_final` p95 (`669.0 -> 451.5 ms`), but degraded clean `en` (`2.78% -> 3.82%`) and `zh-en` (`23.83% -> 26.56%`) and increased partial compute by 33%. It is therefore exposed as an explicit opt-in preset rather than changing `LiveOptions()` defaults.
- **Skipping `word_timestamps` on `faster-whisper` partials (not shipped):** Measured on 15 `dev` clips; disabling word timestamps during partials saved only `3.4%–3.9%` because Whisper's fixed 30-second encoder accounts for ~96% of CPU decode time. Left unchanged.

### Personal terms profile lift (D8)

- **Real ASR hotword test (`sherpa-onnx` Zipformer, `phrases=True`):** Evaluated on 80 frozen LibriSpeech English clips (`15` target clips containing `25` distinct `>= 6`-letter words missed by baseline Zipformer + `65` control clips). Passing those 25 active `TermProfile` phrases via `modified_beam_search` hotwords recovered **5 of 25 missed words (`20.0%`, MISSED the 95% target by hotwords alone)**, reduced target-clip WER from `13.53%` to `10.61%`, and caused **0 control regression** (control WER moved from `7.44%` to `7.18%`).
- **Synthetic oracle coverage (`python3 bench_profile.py --json`, not real ASR accuracy):** Across 48 utterances (`40` personal term occurrences + `8` control utterances), baseline hit `0/40` (`0.0%`, error rate `14.69%`), profile review-only hit `29/40` (`72.5%`, error rate `2.81%`), and combined profile phrases + review hit `38/40` (`95.0%`, error rate `0.43%`) with **0 damaged controls** and `0.32 ms` p95 overhead.

### Evidence-based post-utterance review (C7/C8)

Evaluated with `bench_evidence.py` across three strictly separated groups on commit `7ec2369`:
1. **`real_engine_speech` (frozen):** `615` of `616` clean clips from `test_frozen/manifest_clean.json` (SHA-256 `bce77eecf0ab...`; 1 clip hit `faster-whisper` `output-limit` loop protection and was skipped cleanly), decoded with `faster-whisper-base` (`alternatives=4`, neighboring-utterance `--neighbor-context`, no personal terms): `13,990` reference tokens (`11,383` correct words reviewed, `2,607` error tokens). Empirical signal ceiling: **32.91%** (`alternatives` `28.54%`, `context` `7.17%`, `terms` `0.0%`; **MET** `>= 25%` ceiling).
2. **`real_word_errors` (synthetic targeted suite):** `37` handwritten English/Mandarin/mixed homophone, term, and trap cases (`331` tokens, `301` correct words reviewed, `30` error tokens). Empirical ceiling: `100.0%` (`alternatives` `86.7%`, `context` `80.0%`, `terms` `73.3%`).
3. **`clean_control` (synthetic distinct regression suite):** `60` distinct clean sentences (`688` correct words) with homophone distractors.

| Configuration | `real_engine_speech` (615 frozen clips, 11,383 correct words) | `real_word_errors` (37 targeted cases) | `clean_control` (60 clean sentences, 688 words) |
| --- | --- | --- | --- |
| **`all_min2` (default shipped)** | **1** corrected, **2,606** missed, **0** damaged (`0.0 / 2,000`, **exact 95% upper `0.53 / 2,000`, MET `<= 1/2,000`**); `0.04%` err removed (**MISSED** `>= 25%`); `0.86 ms`/utt | **25** corrected, **5** missed, **1** damaged (explicit un-vetoed trap); **81.8%** errors removed | **0** damaged (`0/688`) |
| `no_alternatives` (min 2) | 0 corrected, 2,607 missed, 0 damaged (`u95 0.53 / 2,000`) | 16 corrected, 14 missed, 0 damaged (`57.6%` removed; drop delta `8`, 95% CI `[3, 14]`) | 0 damaged |
| `no_terms` (min 2) | 1 corrected, 2,606 missed, 0 damaged (`u95 0.53 / 2,000`) | 16 corrected, 14 missed, 1 damaged (`45.5%` removed; drop delta `12`, 95% CI `[5, 19]`) | 0 damaged |
| `no_context` (min 2) | 0 corrected, 2,607 missed, 0 damaged (`u95 0.53 / 2,000`) | 13 corrected, 17 missed, 1 damaged (`36.4%` removed; drop delta `15`, 95% CI `[7, 23]`) | 2 damaged (`5.8 / 2,000`) |
| `alternatives_only` (min 1, unsafe) | 98 corrected, 2,509 missed, **177 damaged** (`31.1 / 2,000`, `u95 35.2 / 2,000`, `-2.3%` net, **FAILED**) | 21 corrected, 9 missed, 3 damaged (`54.5%` removed) | 4 damaged |
| `terms_only` (min 1, unsafe) | 0 corrected, 2,607 missed, 0 damaged (no personal terms supplied) | 19 corrected, 11 missed, 2 damaged (`60.6%` removed) | 12 damaged |
| `context_only` (min 1, unsafe) | 12 corrected, 2,595 missed, **1,671 damaged** (`293.6 / 2,000`, `u95 304.7 / 2,000`, `-58.6%` net, **FAILED**) | 18 corrected, 12 missed, 7 damaged (`39.4%` removed) | 22 damaged |
| `all_min1` (min 1, unsafe) | 56 corrected, 2,551 missed, **1,650 damaged** (`289.9 / 2,000`, `u95 301.0 / 2,000`, `-56.1%` net, **FAILED**) | 27 corrected, 3 missed, 5 damaged (`75.8%` removed) | 32 damaged |

- **Key finding:** Requiring `>= 2` corroborating signals (`all_min2`) is essential for safety: every single-signal ablation damaged `31–294` words per `2,000` on real speech and increased total WER. At `min_signals=2`, `evidence_reviewer` damaged **0 of 11,383** real correct words (`0.53 / 2,000` exact 95% upper bound, **MET** `<= 1 / 2,000`), and on targeted real-word errors every signal (`alternatives`, `terms`, `context`) contributed a statistically significant gain (paired bootstrap 95% CIs all exclude 0). On generic real speech without domain/personal terms, however, `all_min2` removed only `1/2,607` errors (`0.04%`, **MISSED** `>= 25%` real-speech error removal) because standalone N-best + neighboring sentences rarely corroborate the same substitution safely.

### Runtime, sessions, offline isolation, and v0.4.0 bundles

- **Core runtime (`python3 bench_runtime.py`, baseline `0c158bf` load `3.5/4.2/2.5` vs v0.4.0 `7ec2369` load `6.3/12.0/16.5`):**
  - `feed` p99 (1,000 calls while engine blocks 3 s): `0.107 ms -> 0.160 ms` (max `0.204 ms`; **MET** `<= 2 ms`).
  - Journal append with `fsync` p95 (1,000 calls): `2.926 ms -> 2.130 ms` (**MET** `<= 20 ms`).
  - 8-hour simulated recording (`956x` real speed): memory growth `0.6 MB -> 1.0 MB` (**MET** `<= 5 MB`), **0** missing samples, **0** repeated commits, **0** wrong words.
- **Uninterrupted sessions (`test_session.py`, `test_session.mjs`):** `1,200+` randomized attach/detach/reorder view changes completed with **0 lost**, **0 repeated**, and **0 misdirected** commits. Holding `10,000` undelivered commits in the bounded session update log used ~`2 MB` memory (storing only sequence metadata rather than duplicating commit payloads).
- **Blocked-network offline proof:** Running `unshare -rn python3 -m unittest test_models test_full_flow` inside an isolated Linux network namespace with no external network interfaces passed all `25` model-readiness/atomic-swap/path-fuzz tests and the full-flow example with **0 network calls** (plus `200,000` random path-attack vectors rejected).
- **Published TypeScript gzip-9 bundle sizes (Node `v24.23.0`, `test_package.mjs`):**
  - `dist/index.js`: **11,478 B** (unchanged from v0.3.0; budget `11,479 B`)
  - `dist/pcm.js`: **2,105 B** (unchanged from v0.3.0; budget `2,105 B`)
  - `dist/display.js`: **9,049 B** (unchanged from v0.3.0; budget `9,734 B`)
  - `dist/review.js`: **8,407 B** (budget `8,516 B`)
  - `dist/session.js`: **5,727 B** (budget `5,899 B`)
  - `dist/profile.js`: **11,936 B** (budget `12,238 B`)

## Older measurements

[The quality record of 0.1.0](QUALITY_REPORT.md): another machine, synthetic voices.
