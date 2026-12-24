# Performance

**These are development-machine numbers, not product claims.** Apple M5 Pro, 15 cores, 48 GB, macOS 27.2. Other work used the same processor and GPU, with a load average from 50 to 250. So times are upper bounds, and nobody has repeated them on a quiet machine yet. Run the commands before you rely on a number.

"0.1.0" is commit `63d456a`, and "0.2.0" is commit `b6d0691` unless a line names another one. p95 is the value that 95% of the measurements stay below.

## Accuracy on human speech

Recordings from public corpora, without added noise: LibriSpeech test-clean (read English), FLEURS (read Mandarin), ASCEND (conversation in Mandarin and English). 200 whole clips for each language, 4,649 s together. Commit `d838daa`; the engine code is unchanged since then.

| Error rate | Qwen3-ASR 1.7B | Qwen3-ASR 0.6B | Target |
| --- | --- | --- | --- |
| English, words | 2.1% | 2.8% | 5% |
| Mandarin, characters | 2.9% (raw 6.2%) | 3.2% (raw 6.9%) | 5% |
| Mixed | **10.2%, missed** (raw 9.9%) | **10.9%, missed** (raw 11.1%) | 10% |

"Raw" counts `二十` against `20` as an error. The normalized rate does not. The runtime never changes the text. The scorer of this run did not read a number word before a full stop as a number, which is why the normalized rate can be above the raw one. That is fixed, and these clips were not scored again.

faster-whisper `small` ran on 20 clips for each language, commit `b6d0691`: 7.0% English, 19.0% Mandarin, 40.2% mixed. It misses all three targets. PocketSphinx, the default engine of 0.1.0, made 34.9% word errors on 200 clips of the same English corpus, and knows no other language.

Through a live session, which cuts the speech at pauses, 20 clips for each language gave with the 0.6B model 4.8%, 2.5% and 9.8%. The same clips as whole files gave 4.5%, 2.2% and 9.6%.

Words in 5 minutes of silence, noise, hum and clicks: 0 with the neural detector. 0.1.0 sent 8 of the 10 windows of such audio to the engine, which can invent text.

The highest memory of the process was 3,673 MB with the 1.7B model, 2,166 MB with 0.6B and 911 MB with faster-whisper `small`.

## Delay of live text

60 clips, played on a virtual clock: audio arrives at real speed, and the measured engine time is added. This is not a microphone.

| Measure, p95 (median) | 0.1.0 | 1.7B | 0.6B | Target |
| --- | --- | --- | --- | --- |
| End of speech to final text | 27.98 s (14.48) | **1.34 s (0.89), missed** | **1.34 s (0.73), missed** | 0.8 s |
| End of the utterance to final text | No live path | **826 ms (379), missed** | **825 ms (218), missed** | 250 ms |
| First partial text | No live path | **1,123 ms (630), missed** | **1,070 ms (566), missed** | 800 ms |
| Engine time for one second of audio | Not measured | 0.087 s | 0.064 s | 0.1 s |
| Stable words that the final changed, of 62 utterances | No partials | **9.7%, missed** | **11.3%, missed** | 8% |

- The 0.1.0 value is for 180 clips with 1 s pauses between them, with a formula for the engine time: 0.04 s, plus 0.027 s for each second of audio. The delay comes from its session, which waits for up to 30 s of audio.
- The first three rows have fixed parts: 320 ms of speech before the first partial, and 500 ms of silence before an utterance ends. The rest is engine time and grows with the load.
- With faster-whisper `small` on the busy processor, one second of audio took 1.08 s, so it was slower than speech.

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
| 100 sessions on one engine of 20 ms that stop together: longest wait | No shared engine | 2,466 ms | 2,500 ms |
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
| Commit 28,800 finals, 8 hours of one-second segments, processor time | 13.4 ms | 14.5 ms: 3% to 9% more in five runs | 10% more at most |
| Convert one second of 48 kHz stereo to 16 kHz, processor time | No converter | 4.0 ms | 10 ms |
| `dist/index.js`, gzip | 8,810 B | **11,151 B: 2,341 more, missed** | 1,536 B more at most |
| `dist/pcm.js`, gzip | No converter | 2,044 B | 2,048 B |

```sh
git worktree add /tmp/voice-0.1.0 63d456aac28a8795c0b2a7e34dbd5b881a942fc7   # The build of 0.1.0 is in Git
npm run build && node bench_web.mjs --baseline /tmp/voice-0.1.0
```

Node 24.24.0. The times are the middle one of five runs. Each run takes the median of 66 sessions for each build, both in one process and in turns, and of 60 conversions of 10 s of noise in blocks of 128 frames. The machine was too busy for a stable wall time, so nobody has a wall time yet.

## Older measurements

[The quality record of 0.1.0](QUALITY_REPORT.md): another machine, synthetic voices.
