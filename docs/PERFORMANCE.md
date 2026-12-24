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
| `dist/index.js`, gzip | 8,810 B | **11,273 B: 2,463 more, missed** | 1,536 B more at most |
| `dist/pcm.js`, gzip | No converter | 2,044 B | 2,048 B |

```sh
git worktree add /tmp/voice-0.1.0 63d456aac28a8795c0b2a7e34dbd5b881a942fc7   # The build of 0.1.0 is in Git
npm run build && node bench_web.mjs --baseline /tmp/voice-0.1.0
```

Node 24.24.0. The times are the middle one of the first five runs. Each run takes the median of 66 sessions for each build, both in one process and in turns, and of 60 conversions of 10 s of noise in blocks of 128 frames. The machine was too busy for a stable wall time, so nobody has a wall time yet.

## Older measurements

[The quality record of 0.1.0](QUALITY_REPORT.md): another machine, synthetic voices.
