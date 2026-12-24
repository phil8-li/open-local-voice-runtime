# Performance

Measured on a development machine: Apple M5 Pro, 15 cores, 48 GB, macOS 27.2, Node 24.24.0. Other work ran at the same time. Run the commands on your own machine before you rely on a number.

## Live text on human speech

Read recordings from public corpora, played on a virtual clock: audio arrives at real speed and the measured engine time is added. This is not a microphone.

| Measure | 0.1.0 | 0.2.0 | Target |
| --- | --- | --- | --- |
| End of speech to final text, p95 | TODO(integration) | TODO(integration) | 0.8 s |
| Endpoint to final text, p95 | No live path | TODO(integration) | 250 ms |
| First useful partial, p95 | No live path | TODO(integration) | 800 ms |
| Word error rate, English | Not measured on human speech | TODO(integration) | 5% |
| Character error rate, Mandarin | No engine | TODO(integration) | 5% |
| Mixed error rate, Mandarin and English | No engine | TODO(integration) | 10% |
| Engine time for one second of audio | Not measured | TODO(integration) | 0.1 s |
| Words in 5 minutes without speech | Possible | TODO(integration) | 0 |

```sh
python bench_live.py MANIFEST.json --json
```

The report gives a raw and a normalized error rate. The difference is number format, not recognition. The runtime never changes the text.

## Runtime without a model

| Measure | 0.1.0 | 0.2.0 | Target |
| --- | --- | --- | --- |
| Time in `feed` while the engine works, p99 | TODO(integration) | TODO(integration) | 2 ms |
| Samples lost after 200 kills of the process | Everything | TODO(integration) | 0 |
| Memory growth in 8 hours, accelerated | Not comparable | TODO(integration) | 5 MB |
| Journal append with sync, p95 | No journal | TODO(integration) | 20 ms |
| Paced run at real speed | None | TODO(integration) | 60 minutes, 0 samples lost |

## TypeScript

| Measure | 0.1.0 | 0.2.0 | Target |
| --- | --- | --- | --- |
| Commit 28,800 finals, 8 hours of one-second segments, CPU time | 12.3 ms | 12.8 ms | 10% more at most |
| Convert 48 kHz stereo to 16 kHz, CPU time for one second of audio | No converter | 3.5 ms | 10 ms |
| A 12 kHz tone after conversion | No converter | -79.9 dB | -60 dB |
| `dist/index.js`, gzip | 8,810 B | 10,341 B | 1,536 B more at most |
| `dist/pcm.js`, gzip | No converter | 2,044 B | 2,048 B |

```sh
git worktree add /tmp/voice-0.1.0 63d456aac28a8795c0b2a7e34dbd5b881a942fc7   # The build of 0.1.0 is in Git
npm run build && node bench_web.mjs --baseline /tmp/voice-0.1.0
```

The times are the middle one of five runs of this command. Each run takes the median of 66 sessions for each build, both in one process and in turns, and of 60 conversions of 10 s of noise in blocks of 128 frames. The session took 2.9% to 7.7% longer than in 0.1.0, and the conversion 3.4 to 3.6 ms.

These rows use CPU time, because the machine was too busy for a stable wall time. Nobody has measured the wall time on a free machine yet.

## Older measurements

[The quality report](QUALITY_REPORT.md) and [the handoff](HANDOFF.md#record-of-010) have the numbers of 0.1.0 on another machine, with synthetic voices.
