# Quality record of 0.1.0

Measurements from the development of 0.1.0, on another machine and with synthetic voices. They are history: test counts, file sizes and scores belong to those revisions. [Performance](PERFORMANCE.md) has the numbers of 0.2.0.

- Sections 1 and 2 compare revision `0f4ded03b5a046739e482e99fe9a247597bc002e` (baseline) with a revision before 0.1.0 was complete (candidate). They measure the event pipeline and a synthetic test bank. No engine and no human speech was involved.
- Section 3 has runs of PocketSphinx and faster-whisper `base` on synthetic speech.

## Environment & Measurement Protocol

- **Platform:** Linux `x86_64` (AMD EPYC 7B13, 64 vCPUs, 117 GiB RAM), no `/dev/snd` PCM capture device, Linux RAPL energy counter unreadable (`unavailable`)
- **Runtimes:** Python `3.13.18` (Python 3.10 AST syntax checked), Node `v24.23.0` (`npm 11.21.3`), TypeScript `5.9.3`, zero new runtime dependencies
- **Baseline commit:** `0f4ded03b5a046739e482e99fe9a247597bc002e`
- **Protocol:** Same machine, same build mode (`tsc` ESM output), same deterministic inputs and seeds (`seed=20260401` for holdout, `seed=42` for lifecycle stress). Interleaved single-machine independent runs for cold-start vs warm-state latency (`warmup=3`, `trials=20`, `exploratory=false`, timing strictly inside process callbacks excluding subprocess exit teardown).

---

## 1. Event pipeline

### Core Pipeline Throughput & Memory (Before vs After)

| Workload | Baseline (`0f4ded0`) | Candidate | Delta |
| --- | ---: | ---: | --- |
| Node queue 65,536 × 64 B revisions (`medianPushMs`, `--expose-gc`) | 29.645 ms | **27.542 ms** | **-7.1%** (faster) |
| Node drain 65,536 singly (`medianDrainMs`) | 6.874 ms (9.53M/s) | **3.591 ms (18.25M/s)** | **1.91× faster** |
| Node drain P95 (`p95DrainMs`) | 13.883 ms | **6.256 ms** | **2.22× lower tail** |
| Node queued heap delta (`65,536` events, post-GC) | 5,780,192 B | **4,730,968 B** | **-18.2% heap** |
| Node 8M scale replay (warm, 4,096 segments, 256 cap) | 3,536.1 ms | **3,307.2 ms** | **-6.5%** (faster) |
| Python 60 s raw PCM `decode()` (1.92 MB) | 0.383 ms (4,778 MB/s) | **0.379 ms (4,827 MB/s)** | Parity (10.2 KiB peak) |
| Python 4,096-token exact alignment (`--stress`, 5 trials) | 12.590 ms (P95 12.868 ms) | **12.702 ms (P95 13.546 ms)** | Parity (~460× vs `f3bc3ce`) |
| Python 300 s PCM 32 B chunks / 640 B frames (9.6 MB) | 298.633 ms (15,000 calls) | **298.289 ms (15,000 calls)** | Parity (SHA-256 verified) |
| `dist/` compiled bundle (`index.js` + `index.d.ts`) | 20,005 B (15,004 + 5,001) | 44,880 B (36,901 + 7,979) | +24,875 B (new APIs) |
| Packed npm tarball (`.tgz`) | 11,419 B | 15,789 B | +4,370 B |
| `local_voice.py` module size | 25,811 B | 45,409 B | +19,598 B (new APIs) |

### Cold-Start vs Warm-State Interleaved Latency (Pipeline Overhead Only)

Measured with interleaved independent runs (`warmup=3`, `N=20`, `exploratory=false`), strictly at in-process event callback boundaries (excluding subprocess teardown and excluding acoustic ASR inference):

| Metric | Target Budget (Warm P95) | Python Cold P50 / P95 | Python Warm P50 / P95 | Node 24 Cold P50 / P95 | Node 24 Warm P50 / P95 | Budget Status (Pipeline) |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| First voiced sample → first valid interim text | ≤ 500 ms | 49.22 / 73.56 ms | **0.022 / 0.029 ms** | 2.70 / 3.51 ms | **0.015 / 0.024 ms** | PASS (pipeline) |
| Stop → confirmed final committed | ≤ 800 ms | 0.070 / 0.085 ms | **0.061 / 0.089 ms** | 0.179 / 0.253 ms | **0.009 / 0.030 ms** | PASS (pipeline) |
| Real-Time Factor (RTF / RTF proxy) | ≤ 0.70 | 0.0493 / 0.0737 | **0.00012 / 0.00018** | 0.0035 / 0.0046 | **0.00014 / 0.00041** | PASS (pipeline) |
| Peak Memory | Bounded | 5.4 KiB traced / 23,412 KiB RSS | 4.6 KiB traced / 28,572 KiB RSS | 5.83 MB V8 heap | 6.42 MB V8 heap | Bounded |

### 1,000 Start/Stop Lifecycle & 30-Minute Segmented Replay Stress

Both stress suites preserve the original default caps (`MAX_CLIP_SECONDS = 300`, `MAX_CLIP_BYTES = 9,600,000`, `max_buffered_bytes = 65,536`, `DEFAULT_MAX_BUFFERED_EVENTS = 256`, `DEFAULT_MAX_SEGMENTS = 4,096`):

| Stress Scenario | Workload | Peak Queue | Post-Termination Resources | Leaks / Duplicate Commits | Energy / CPU | Status |
| --- | --- | --- | --- | --- | --- | --- |
| Python 1,000 start/stop (`--stress-lifecycle`) | 200 complete / 200 cancel / 200 revoke / 200 fault_process / 200 fault_start (`seed=42`) | 640 B | 0 surviving session/recognizer weakrefs; RSS +276 KiB (28,848 KiB max) | **0 leaks, 200/200 exact commits, 0 duplicate finals, 0 abort commits** | 36.8 ms wall | **PASS** |
| Node 24 1,000 start/stop (`--lifecycle-cycles`) | 200 end / 200 cancel / 200 revoke / 200 error / 200 release-fault | 4 events / 497 B (42 text B) | `activeRecordings: 0`; post-GC heap +66.4 KB | **0 leaks, 0 duplicate finals/terminals/releases** | 20.4 ms wall | **PASS** |
| Python 30-min segmented replay (`--stress-30min`) | 6 × 300 s = 57,600,000 B, odd 319/321 B chunks, SHA-256 verified | **65,280 B** (≤ 65,536 B cap; 882 drains) | Traced peak 273.5 KiB → **2.0 KiB** post-GC; 0 weakrefs; RSS 29,028 KiB | **0 leaks, 0 duplicate commits** | CPU user 3,248.3 ms / sys 0.0 ms; RAPL `unavailable` | **PASS** |
| Node 24 30-min segmented replay (`--replay-30m`) | 6 × 300 s, 18,900 events, 900 finals + 900 duplicate finals + 6 cross-recording late finals | **256 / 256 events / 34,552 B** (4,988 text B; 72 backpressure) | `activeRecordingsAfter: 0`; post-GC heap +52.1 KB (peak 7.44 MB) | **0 leaks, 0 duplicate commits** | CPU user 116.5 ms / sys 0.0 ms | **PASS** |

---

## 2. Deterministic Synthetic Holdout Evaluation (150 Clips, `sample_origin: "synthetic"`)

> **Note:** All 150 clips in `--holdout` are **deterministically generated synthetic 16 kHz mono s16le PCM WAVs** (`seed=20260401`, labeled `sample_origin: "synthetic"`). They exercise `transcribe()` WAV validation, real 16-bit PCM RMS VAD gating (`threshold=800.0`), `local_voice.apply_hotwords()` lexicon biasing, fixed tokenization/normalization, proper-noun recall, false/spurious insertion tracking, and the comparison gate without touching external audio or private data.

### Tokenization

These scores used tokenizer version 1. [Version 2](TESTING.md#how-text-is-compared) counts accented words, other scripts and full-width digits in another way, so its scores do not compare with these for such text.

### Stratification & Results (50 EN + 50 ZH + 50 ZH-EN; 10 each of `names`, `numbers`, `accents`, `silence`, `background_noise`)

| Language Group (`sample_origin: "synthetic"`) | Metric | Baseline (No VAD / No Hotwords) | Candidate (PCM RMS VAD + Hotword Biasing) | Delta | Proper-Noun Recall | Silence Hallucination Rate |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| English (`en`, 50 clips) | WER | 19.71% (S=22, D=1, I=18, N=208) | **6.25%** (S=11, D=1, I=1, N=208) | **-13.46 pp** | 28.6% → **90.5%** (19/21) | 21.4% → **0.0%** (0/14) |
| Mandarin (`zh`, 50 clips) | CER | 4.24% (S=18, D=0, I=3, N=495) | **1.21%** (S=6, D=0, I=0, N=495) | **-3.03 pp** | 33.3% → **90.5%** (19/21) | 21.4% → **0.0%** (0/14) |
| Code-Switched (`zh-en`, 50 clips — worst baseline group) | MER | 21.78% (S=43, D=0, I=45, N=404) | **1.49%** (S=6, D=0, I=0, N=404) | **-93.2% rel.** | 18.2% → **95.5%** (42/44) | 35.7% → **0.0%** (0/14) |
| **Overall (150 clips)** | — | 66 insertions (5.96% FIR) | **1 insertion (0.09% FIR)**; 42 silence clips suppressed by RMS VAD | **Gate: PASS** (≥15% worst-group reduction; ≤1 pp degradation) | 24.4% → **93.0%** (80/86) | 26.2% → **0.0%** (0/42) |

---

## 3. Long recordings: files, faults and paced streams

The five-minute guard still applies to `transcribe()` and the default `DecodeSession`. At baseline `0964fd6`, 119/120/121 and 299/300 s passed with a deterministic engine; 301 s failed with “Expected complete PCM samples up to five minutes” / “Audio stream exceeded max_bytes limit (9600000)”. There was no two-minute cutoff. At 300 s the legacy reader delivered one 9,600,000-byte buffer. The old event session ignored segment 4,097 with `segment-limit` after 4,096 distinct opaque IDs.

**Reproduction:** [test guide](TESTING.md#the-acoustic-benchmarks-of-010). Linux x86-64, AMD EPYC 7B13 (32 cores, 64 vCPUs), 117.9 GiB RAM, Python 3.13.18, PocketSphinx 5.1.1, faster-whisper 1.2.1, CTranslate2 4.9.3 CPU INT8, Edge TTS 7.4.2, Node 24.23.0, npm 11.21.3, TypeScript 5.9.3. Tests ran concurrently on a shared host. Timings are observations, not isolated speedups. Offline recordings are synthetic, not microphone capture. No audio, labels or hypotheses are shipped.

**Transport, not ASR:** 119/120/121/299/300/301/600/1,800/3,600/7,200 s ended at the expected sample with a deterministic sink, 30 s windows and 1 s context. `tracemalloc` peaks at 5/10/30/60/120 min were 2,979,175 / 2,981,823 / 2,998,442 / 3,004,818 / 3,005,514 bytes, excluding a model, caller-held audio and collected text. This bound depends on `collect_text=False` and a streaming sink. The model-independent five-second-cap tests separately cover forced rotation during non-stop speech. The TypeScript indexed path accepted all 7,200 ordered one-second finals even with a one-entry reorder window and rejected replays. In a 119 s real acoustic probe both PocketSphinx profiles and Whisper base had zero word midpoints in the 32 s digital silence. That is not a guarantee for background noise.

**Injected failures:** With a five-second cap and real first-pass PocketSphinx on synthetic English, replaying a 1 s or 30 s source backlog from sample 80,000 reached 96,000 or 560,000 respectively. A timeout on the second call resumed to 192,000. A permission error there kept the prefix, reported `[80000,192000)` missing and never completed. Cancel discarded the pending second, rejected new input and cleared text. Stopping one second after the first commit drained through sample 96,000. A host sent three real finals in reverse to the indexed Node session; it emitted `0,1,2` once each, ignored the duplicate and reconstructed the same text. Disconnections were simulated by withholding source samples, not real network outages; authentication, recording IDs, physical devices and account revocation are host-owned.

**Acoustic quality:** Raw output, no rewriting. Each class contains 100 distinct synthesized prompts (two voices; 50 clean, 25 white and 25 pink at +15 dB SNR). Exact entity recall preserves the written numeral form. Language is fixed for English and Mandarin in isolation, auto for mixed. Separate tests reuse this bank in longer playlists, with overlaps, nominal seam probes, 32 s silence and one unique final per duration. Word midpoint assignment and label spelling differences can raise error rates. No run establishes real-world accuracy or reliable 98% entity recall.

| Isolated clips | Error | Proper noun recall | Number recall |
| --- | ---: | ---: | ---: |
| PocketSphinx English | 58.24% WER | 29% | 0% |
| PocketSphinx fast English | 65.14% WER | 28% | 0% |
| Whisper base English | 4.46% WER | 81% | 100% |
| Whisper base Mandarin | 36.69% CER | 10% | 96.67% |
| Whisper base mixed | 47.09% MER | 12.5% | 83.33% |

**Five-minute control:** One-shot English WER was 63.59% (RTF 0.219, peak 243,260 KiB) vs 64.83% segmented default (0.572, 150,408 KiB) and 70.69% segmented fast (0.154, 143,392 KiB). Those WERs use the whole recording, not per-utterance timestamp attribution. On a trilingual recording, Whisper base auto with previous-text feedback repeated errors across windows (184.59% CER, 168.38% MER); removing feedback gave 66.23% and 56.36%. A 1.1 repetition penalty made the latter scores worse (75.08% and 69.07%). Default to acoustic overlap only. Whisper small on the same recording improved CER/MER to 40.00%/22.68% but worsened English WER from 34.97% to 72.13% and RTF from 0.117 to 0.347. The base and small comparison used four threads, VAD, beam 1; no language-specific routing by reference labels.

**Language-specific comparison, 300 s each:** Whisper base with four threads gave 4.26% WER on English (`en`), 41.14% CER on Mandarin (`zh`) and 50.13% MER on mixed speech (auto), RTF 0.058/0.099/0.109 respectively. These dedicated playlists differ from the trilingual playlist. All three committed exactly 4,800,000 samples. Specifying a known language is useful; do not assume detection works equally well when the dominant language changes.

### Real file runs through 120 minutes

Both profiles below covered the entire input once in all ten runs: zero missing samples, duplicate commits, overlapping commits or missing tails. PocketSphinx fast (PS) used the English series; multilingual Whisper base used a different trilingual series, auto language, four CPU threads, INT8 and VAD. These are not matched accuracy comparisons. Both used 30 s windows including 1 s acoustic context. RTF = total file wall time / duration; MiB = process peak RSS including scoring client and manifest. Errors are raw, micro-averaged per attributed utterance. Tail Δ is one final phrase's WER (PS) or MER (Whisper) minus its standalone score, in percentage points. A zero delta does **not** mean no errors.

| Seconds | PS fast RTF / MiB | EN WER | Tail Δ pp | Whisper base RTF / MiB | WER / CER / MER | Tail Δ pp |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 119 | 0.108 / 135.2 | 66.1% | +20.0 | 0.111 / 407.8 | 43.1% / 52.9% / 60.9% | -28.6 |
| 120 | 0.153 / 137.5 | 66.1% | 0.0 | 0.130 / 402.4 | 43.1% / 52.9% / 54.8% | -28.6 |
| 121 | 0.173 / 133.8 | 65.6% | 0.0 | 0.102 / 403.2 | 43.1% / 52.9% / 56.7% | 0.0 |
| 299 | 0.161 / 139.3 | 71.0% | 0.0 | 0.103 / 419.9 | 42.1% / 56.7% / 56.7% | +85.7 |
| 300 | 0.154 / 140.0 | 71.0% | 0.0 | 0.117 / 419.7 | 35.0% / 66.2% / 56.4% | +42.9 |
| 301 | 0.197 / 137.2 | 70.9% | 0.0 | 0.103 / 420.9 | 38.3% / 56.7% / 58.3% | +85.7 |
| 600 | 0.176 / 140.9 | 76.9% | 0.0 | 0.120 / 426.9 | 28.6% / 62.5% / 55.0% | -28.6 |
| 1,800 | 0.133 / 141.1 | 78.1% | +40.0 | 0.122 / 448.7 | 30.0% / 60.8% / 67.0% | +42.9 |
| 3,600 | 0.137 / 141.8 | 77.8% | -40.0 | 0.112 / 452.4 | 34.9% / 63.2% / 65.6% | 0.0 |
| 7,200 | 0.110 / 141.0 | 77.8% | 0.0 | 0.087 / 454.5 | 32.2% / 64.1% / 64.5% | -28.6 |

At 7,200 s, the 115,200,000 samples spanned 259 PS / 258 Whisper commits. PS took 794.0 s (0.7 s model construction, 0.3 s read, 788.9 s inference, 4.0 s other); Whisper took 624.6 s (1.1 s construction, 0.3 s read, 619.3 s inference, 3.9 s other). PS WER by third was 78.4/77.6/77.3%, 76.4% within ±5 s of actual seams. Whisper WER by third was 33.4/30.6/32.7%, CER 59.5/68.0/64.7%, MER 68.0/60.5/65.2%; near seams these were 37.2/67.4/76.8%. Exact noun/number recall was 23.5/0% PS and 26.1/65.7% Whisper. Final-phrase errors remained at 20.0% PS and 14.3% Whisper. The 0.25 file RTF target held for these profiles, but not default PS, and the 98% entity and ≤+2 pp tail drift targets did **not** hold across conditions.

### Paced streaming is a different measurement

PocketSphinx `DecodeSession` received a genuine 300 s English WAV at 1× monotonic deadlines, including silence; a decoder probe observed changed partials before finalization. Each stream processed 9,600,000 bytes without dropped chunks. The two frame sizes yielded 11,825 and 2,427 speech-frame lag samples respectively. Lag is the age of the most recent changed partial's lexical end, not a guarantee that the words are correct. It can exceed 32 s on return from silence. A WAV can hold backlog and replay; a live capture device may not.

| Search, frame | First partial | Lag p95 | Scheduled stop to final | Whole WER |
| --- | ---: | ---: | ---: | ---: |
| Default, 20 ms | 367 ms | 711 ms | 19.882 s | 63.41% |
| Default, 100 ms | 442 ms | 718 ms | 19.755 s | 63.59% |
| Fast, 20 ms | 342 ms | 653 ms | 0.014 s | 73.71% |
| Fast, 100 ms | 411 ms | 626 ms | 0.020 s | 72.65% |

Each row has **one** start and stop. An earlier default run under heavier contention took 35.208/35.543 s to finalize; neither default run met the 1 s target. Fast first-pass search traded about 9–10 WER percentage points for latency. In 100 independent warm short sessions per profile, first-partial/stop p95 was 459/985 ms (default) and 342/34 ms (fast). Separately, 100 consecutive unpaced start/cancel cycles per profile left no open WAV tracks, retained decoder objects or buffered audio. The synchronous 30 s `LongAudioSession` comparison had no incremental partials and stopped in 11.278 s default or 1.635 s fast; do not present it as the low-latency path.

### Verification notes

All original offline and paced runs began before the subsequent reentrant sink fix (`8bc4f02`). The acoustic benchmark sinks never interrupted from inside a callback. The fix stages the cursor before callback delivery, so a synchronous pause cannot duplicate the segment. Afterward all seven injected faults and 119 s controls for both first-pass English PocketSphinx and trilingual Whisper were repeated; coverage, detailed scores and tail matched the earlier controls. Python tests cover both full and short final reentrancy. Tests also verify cancellation and rollback on sink failure. The legacy `DecodeSession` pacing path did not use this callback.

After merging upstream `origin/main` (`5927b30`: revisioned streaming `on_event`, capability probing, replay parity, headless consumer, fault scenarios, holdout & stress harnesses), all 27 Node tests, all 131 Python tests (`test_voice.py`, `test_bench_wer_cer.py`, `test_long_audio.py`, `test_examples.py`), all 8 standalone examples (`examples/*`), site/AEO checks, clean-directory npm tarball and Python wheel installs, and post-merge 119 s PocketSphinx-fast + Whisper-base parity checks passed with exact transport, score, and tail agreement.

## Repeat it

[Tests](TESTING.md#measurements) has the commands. The baseline commits are `f3bc3ce`, `0964fd6` and `0f4ded0`.
