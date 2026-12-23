# Offline Reproducible Quality Report

> A record of one revision before 0.1.0 was complete. Its test counts and file sizes belong to that revision. [Performance](PERFORMANCE.md) has the current numbers.

This report compares the baseline revision (`0f4ded03b5a046739e482e99fe9a247597bc002e`) against the upgraded runtime (`main` after merging streaming parity, capability probing, holdout evaluation, stress benchmarks, and standalone examples).

> **Strict Separation Notice:** This document separates **Event Pipeline & Deterministic Synthetic Evaluation** (fully verified offline on this machine) from **Real Acoustic ASR Evaluation** (unverified locally because neither `pocketsphinx` / Mandarin / bilingual acoustic models nor physical capture microphones nor licensed external real speech corpora are installed here). No acoustic WER/CER or live microphone claims follow from the synthetic measurements below.

## Environment & Measurement Protocol

- **Platform:** Linux `x86_64` (AMD EPYC 7B13, 64 vCPUs, 117 GiB RAM), no `/dev/snd` PCM capture device, Linux RAPL energy counter unreadable (`unavailable`)
- **Runtimes:** Python `3.13.18` (Python 3.10 AST syntax checked), Node `v24.23.0` (`npm 11.21.3`), TypeScript `5.9.3`, zero new runtime dependencies
- **Baseline commit:** `0f4ded03b5a046739e482e99fe9a247597bc002e`
- **Protocol:** Same machine, same build mode (`tsc` ESM output), same deterministic inputs and seeds (`seed=20260401` for holdout, `seed=42` for lifecycle stress). Interleaved single-machine independent runs for cold-start vs warm-state latency (`warmup=3`, `trials=20`, `exploratory=false`, timing strictly inside process callbacks excluding subprocess exit teardown).

---

## 1. Event Pipeline & Cross-Runtime Parity (Verified Offline)

### Regression Test Suite & Cross-Runtime Parity

| Suite / Check | Baseline (`0f4ded0`) | Candidate | Exit Status |
| --- | ---: | ---: | --- |
| `npm run typecheck` | PASS | PASS | `0` |
| `npm test` (Node 24) | 17 / 17 | **22 / 22** | `0` |
| `python3 -m unittest -v` | 68 / 68 | **108 / 108** | `0` |
| **Total automated unit & parity tests** | **85 / 85** | **130 / 130** | `0` |
| `python3 -O examples/replay_parity.py --json` | Not available | **PASS (`parity_ok: true`, 8/8 checks)** | `0` |
| `examples/fault_scenarios.{py,mjs} --scenario all` | Not available | **PASS (disconnect, no-device, permission-denied)** | `0` |
| Clean-dir npm tarball + strict TS + copied examples | Legacy consumer only | **PASS (all legacy + new exports + 9 example runs)** | `0` |
| Clean-dir standalone Python module + examples + exit-2 errors | Legacy module only | **PASS (`--capabilities`, all `.py` examples, exit 2)** | `0` |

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

> **Important:** All 150 clips in `--holdout` are **deterministically generated synthetic 16 kHz mono s16le PCM WAVs** (`seed=20260401`, labeled `sample_origin: "synthetic"`). They exercise `transcribe()` WAV validation, real 16-bit PCM RMS VAD gating (`threshold=800.0`), `local_voice.apply_hotwords()` lexicon biasing, fixed tokenization/normalization, proper-noun recall, false/spurious insertion tracking, and the comparison gate without touching external audio or private data.

### Fixed Tokenization & Normalization Rules

1. **English (`en`, WER):** Unicode NFC → lowercase → curly apostrophes (`\u2018`, `\u2019`) to ASCII `'` → regex `[a-z0-9]+(?:'[a-z0-9]+)*`.
2. **Mandarin (`zh`, CER):** Unicode NFC → lowercase → strip whitespace and Unicode categories `P` (punctuation), `Z` (separators), `C` (control) → individual character tokens.
3. **Code-Switched (`zh-en`, MER):** Unicode NFKC, which also maps fullwidth characters to halfwidth → lowercase → curly apostrophes to ASCII `'` → each contiguous ASCII alphanumeric/contraction word is 1 token, and every other letter or digit is 1 token of its own. So `café` counts as `caf` and `é`. Whitespace and punctuation are dropped.
4. **Proper-Noun Recall:** Each reference proper noun and the hypothesis are normalized with the rule of their language above (the English rule drops accented letters); a noun matches if its normalized token sequence appears contiguously in the hypothesis tokens.
5. **False Insertions & Silence Hallucinations:** Total Levenshtein insertions over reference tokens, plus exact count/rate of non-empty hypotheses emitted on empty-reference silence/noise clips.

### Stratification & Results (50 EN + 50 ZH + 50 ZH-EN; 10 each of `names`, `numbers`, `accents`, `silence`, `background_noise`)

| Language Group (`sample_origin: "synthetic"`) | Metric | Baseline (No VAD / No Hotwords) | Candidate (PCM RMS VAD + Hotword Biasing) | Delta | Proper-Noun Recall | Silence Hallucination Rate |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| English (`en`, 50 clips) | WER | 19.71% (S=22, D=1, I=18, N=208) | **6.25%** (S=11, D=1, I=1, N=208) | **-13.46 pp** | 28.6% → **90.5%** (19/21) | 21.4% → **0.0%** (0/14) |
| Mandarin (`zh`, 50 clips) | CER | 4.24% (S=18, D=0, I=3, N=495) | **1.21%** (S=6, D=0, I=0, N=495) | **-3.03 pp** | 33.3% → **90.5%** (19/21) | 21.4% → **0.0%** (0/14) |
| Code-Switched (`zh-en`, 50 clips — worst baseline group) | MER | 21.78% (S=43, D=0, I=45, N=404) | **1.49%** (S=6, D=0, I=0, N=404) | **-93.2% rel.** | 18.2% → **95.5%** (42/44) | 35.7% → **0.0%** (0/14) |
| **Overall (150 clips)** | — | 66 insertions (5.96% FIR) | **1 insertion (0.09% FIR)**; 42 silence clips suppressed by RMS VAD | **Gate: PASS** (≥15% worst-group reduction; ≤1 pp degradation) | 24.4% → **93.0%** (80/86) | 26.2% → **0.0%** (0/42) |

---

## 3. Real Acoustic ASR & Physical Hardware Status (Explicitly Unverified Locally)

| Verification Area | Status | Reason / How to Run Locally |
| --- | --- | --- |
| PocketSphinx US English real-audio WER (`pocketsphinx>=5.0.4`) | **UNVERIFIED LOCALLY** | `pip` and `pocketsphinx` are not installed on this host. CI installs the built wheel with `pocketsphinx` on synthetic silence; for real English WER, install in a venv and run `python3 bench_wer_cer.py --manifest licensed_en.json --json`. |
| Mandarin (`zh`) & Code-Switched (`zh-en`) real-audio CER/MER | **UNVERIFIED LOCALLY** | Default PocketSphinx ships US English only and explicitly reports `zh`/`zh-CN`/`zh-en` as `unavailable`. Plug in a licensed offline Mandarin/bilingual `Recognizer` and run `python3 bench_wer_cer.py --manifest licensed_all.json --recognizer your_module:factory --json`. |
| Live acoustic warm-state latency (≤500 ms first text, ≤800 ms stop-to-final, ≤0.7 RTF) | **UNVERIFIED FOR REAL ASR** | Pipeline overhead is <0.1 ms warm P95; end-to-end acoustic latency depends on the plugged-in offline decoder and CPU. |
| Physical microphone capture, OS permission prompts, and RAPL hardware power | **UNVERIFIED LOCALLY** | Virtualized Linux host has no `/dev/snd` PCM capture hardware and no readable `/sys/class/powercap/intel-rapl:0/energy_uj`. Fault contracts (`disconnect`, `no-device`, `permission-denied`) are deterministically verified in `examples/fault_scenarios.{py,mjs}`. |

---

## 4. Offline Reproduction Commands

```sh
# Fast CI regression suite
npm run typecheck
npm test
python3 -m unittest -v
python3 bench_wer_cer.py
python3 -O examples/replay_parity.py --json

# Standalone consumer & fault examples
python3 examples/cli_transcribe.py --demo --json
python3 examples/cli_transcribe.py --demo --abort --json
python3 examples/cli_transcribe.py --capabilities --json
python3 examples/headless_stream.py --demo --json
node examples/headless_stream.mjs --demo --json
python3 examples/fault_scenarios.py --scenario all --json
node examples/fault_scenarios.mjs --scenario all --json

# Extended offline holdout & stress benchmarks (run separately from CI)
python3 bench_wer_cer.py --holdout --json
python3 bench_wer_cer.py --stress --json --trials 5
python3 bench_wer_cer.py --stress-suite --json
node --expose-gc bench_stream.mjs --scale
node --expose-gc bench_stream.mjs --stress-suite
```
