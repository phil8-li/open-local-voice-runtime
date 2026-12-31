# Limitations

What each error means, and what to do, is in [troubleshooting](TROUBLESHOOTING.md). Measured numbers and missed targets are in [performance](PERFORMANCE.md).

## Not verified

- **Real microphones.** No automated test records audio. Device changes, Bluetooth, sleep, background tabs and permission changes need the [device protocol](DEVICE_PROTOCOL.md). No result has been recorded yet.
- **4 and 8 hours at real speed.** Accelerated runs prove the bookkeeping, not eight hours of a real device. The longest run at real speed is 62 minutes.
- **Energy use, power loss, and a Mac with 8 GB.** Not measured.
- **Names, dates, amounts, acronyms, code words, and several speakers.** No real-speech manifest here is labeled for amounts, dates, or multi-speaker overlap (embedded words, numbers, and negations are scored on public corpora; rare English words are tested separately with Zipformer hotwords; homophones are tested in `bench_evidence.py`). Real background noise, such as a street or a café, and natural fast/hesitant speech were not recorded either: the [noise and category values](PERFORMANCE.md#v040-measurements-compact-engines-streaming-sessions-profiles-evidence-review) use programmatic white noise, tempo, and pause augmentations.
- **Windows, Intel Macs, and mobile hardware with an engine.** Linux CPU was speech-tested with `sherpa-onnx` and `faster-whisper` on frozen public corpora; CI runs PocketSphinx on Linux and unit tests on Windows/macOS. [Compatibility](COMPATIBILITY.md) has the matrix.

## Audio

- Input is PCM. Convert compressed formats first.
- One utterance is at most 30 s, by default 20 s. A longer one is cut at its quietest point, which can still fall inside a word. `forced` marks the cut.
- **Windowed partials after 4 s (`partial_full_s=4`).** Installed `mlx-audio` 0.6.9 (Qwen3-ASR) and `faster-whisper` 1.2.1 expose no public API to resume encoder or KV cache state across incremental audio chunks. To reduce repeated partial audio without touching model internals, partials after 4 s decode a rolling ~1 s tail instead of the full utterance. Finals still decode the whole utterance, so final accuracy does not change, but live preview accuracy degrades on speech longer than 4 s ([measured values](PERFORMANCE.md#real-20-clip-qwen3-asr-benchmark-before-vs-after)). Set `LiveOptions(partial_full_s=30)` to restore full-utterance previews.
- **`PcmNormalizer` `area` mode is a box average.** It mixes channels before clamping and maps non-finite floats to `0`, but frequencies above 8 kHz fold back into speech. Keep `mode="filter"` (default) for speech recognition.
- Overlapping speakers become one text. There are no speaker names, no noise removal and no punctuation repair.
- Without `onnxruntime` the detector works on loudness only. Fans, music and keyboards can fool it.
- **A source that sends no `start_sample` cannot learn that its capture lost audio.** The session puts the next chunk right after the last one. This includes a restart: see [storage](#storage).

## Text

- Accuracy belongs to the engine. The runtime never rewrites what an engine returned.
- Engines can write a number as `20` or as `二十`, and can miss a negation. Do not act on amounts, dates or commands without a confirmation.
- A final can change words that a partial showed as stable. `revised` marks it. Insert commits only.
- No engine here reports a confidence value. Word times exist only when `EngineInfo.word_times` is true: not with `qwen-mlx`.

## Storage

- A journal survives the end of the process. After a power loss, the last commits can be missing if the drive did not write its own cache.
- Journals and spools are not encrypted, and nothing deletes them by itself.
- **Without a spool, a crash loses the audio after the last commit, and what a recorder sent while nothing ran is lost with any option.** The next run cannot know how much that was. Tell it with `start_sample`, or `--start-sample` for `stream`: the loss then becomes a gap. `stream` names its position on standard error when it goes on with a journal, but it cannot see a loss. If you do not tell it, the recording can end as `completed` with 0 gaps, and all later times are too early.
- One process writes a recording at a time.
- Bounds: 1 MiB for one journal line; 10 minutes of audio in a spool by default. A full spool refuses audio with `storage-failed`. One long utterance or silence can fill a spool that is shorter than `max_buffered_s`, and then nothing frees it.

## Engine host

- With `isolation="thread"`, a call that hangs cannot be stopped. New work waits until it returns.
- faster-whisper cannot stop inside one decode window, up to 30 s of audio. Cancellation waits for it, or use `isolation="process"`.
- faster-whisper can loop on noise with many phrases. The engine then reports `engine-failed` with `output-limit` instead of the invented text.

## TypeScript

- The package receives events and converts audio. It does not recognize speech.
- `finalText` grows with the recording. Use `collectText: false` and store the commits for bounded memory.
- **`createVoiceSession`, `createHeadlessTranscriptConsumer` and `replayVoiceStreamEvents` take 4,096 segments by default**, about 2 hours at one sentence every 2 seconds. Later segments are refused, and the status can still be `end`. The consumer and the replay then have `droppedSegments`, the number of refused finals. Set `onOverflow: "throw"` or a higher `maxSegments`, or use `createLongAudioSession`, which has no such limit. `createVoiceSession` reports only `segment-limit`, in `push()` and in `stats().rejections`. `replay_voice_stream_events` in Python has the same limit, key and option.
- `confirmedText` puts one space between segments, also between Chinese ones. `join: "script"` uses the rule of `joinTranscript`.
- **Untagged streams in `createTranscriptReceiver`.** When events omit `recordingId`, the receiver accepts them until the first tagged event arrives. Untagged streams cannot distinguish two concurrent recordings on one shared transport; use one receiver per recording or tag events with `recordingId`.

## Optional display layer

- **Separator-only scope.** `@phil8-li/open-local-voice-runtime/display` and `local_voice_runtime.display` only decide `""` vs `" "` at segment borders. They never rewrite characters, fold full-width text in output, or detect wrong numbers already emitted inside one segment by an engine.
- **`join_punctuation` / `joinPunctuation` caller promise.** This lightweight border-only joiner assumes every input piece comes from one continuous utterance, which is why `12:` + `05` joins to `12:05` and `3．` + `14` joins to `3．14` (while `增长１０％` + `-5%` stays `增长１０％ -5%`). If parts cross sentence boundaries, `Step 3.` + `14 items` becomes `Step 3.14 items`; use `formatTranscriptDisplay` when continuity is unknown.
- **Continuity evidence in `LiveSession`.** Commits tile the timeline even across pauses, so touching sample ranges alone do not prove continuous speech. `forced: true` is treated as continuous and `forced: false` (or a `silence`/`gap` commit) as a boundary; in `LiveSession` output, split numbers therefore join only across forced cuts. A third-party producer that sends touching ranges across pauses without `forced` supplies false continuity evidence.
- **Conservative split preservation.** Trailing punctuation cuts such as `3.` + `14` or `12:` + `05` stay split and flagged because they cannot be separated from sentence boundaries (`Step 3.` + `14 items`). Chinese numerals (`二十` + `三`) join as ordinary CJK characters without a flag. Decimal commas (`3,14`) are not recognized and never merge (`3` + `,` + `14` is flagged; `3,` + `14` reads as a list). Continuous `10` + `,` + `200` merges to `10,200`, which looks identical to a spaceless list.
- **Missing timestamps.** When timing fields are absent or invalid, `locatable` is `false` and `timeRange` is `null`; the layer never interpolates times or invents confidence scores.
- **Streaming holdback cap and memory.** A continuous tail of ambiguous suffix characters settles hard at 64 segments, treating the next border as `unknown`; only then can streamed output differ from batch formatting. With `segmentIndex` and `collectText: false`, memory stays bounded by the tail and open window; with `segmentId`, committed IDs must be retained to prevent duplicate commits, so memory grows by one ID per commit.
- **Synthetic metrics are not microphone accuracy.** `bench_display.py` evaluates handwritten synthetic fixtures and seeded splits whose labels follow the display contract; 100% synthetic pass rate proves contract compliance, not accuracy on real speech or real microphones.

## Optional review layer

- **Display-only and conservative by design.** `local_voice_runtime.review` and `@phil8-li/open-local-voice-runtime/review` never modify recognized commits, journals, or raw events. The validator blocks edits of numbers, dates, currency amounts, the word after a number, codes (including `二十` -> `20`), negations, repeated words, whole sentences (also in parts: all fixes together may add two words and remove three, so a text with more such fixes needs them as pairs in `terms`), unapproved translations, or more than 40% of units in sentences of 20+ code points.
- **The rules are lists, not understanding.** They know digits of every script, number words, weekdays, months, relative dates with their start and end (`今年初`, `end of June`), `before` and `after`, parts of the day, common units and currencies in English and Chinese. They do not know: names of holidays and seasons (`春节`, `summer`), a unit or a period without a number or a word such as `next` (`公斤`, `minutes`, `the week`), other words for a limit or a part (`top half`, `at least`), a code without a digit unless it is capitals joined by `-` (`ABC-XYZ`) or a Roman numeral of the letters I, V and X, with or without `MM` in front, a code that is spelled (`T K dash 9`, `A B C one two`: the numbers in it stay, its letters can change), an opposite without a negation word (`possible` to `impossible`, `agree` to `refuse`), or numbers and negations of other languages in words. Ask a person before you use reviewed text for such facts.
- **Numbers side by side are one number.** `今天下午三点`, `April 14` and `3 and a half` hold several numbers, dates or their words with nothing between them, so the rules cannot tell a useful comma from one that makes another number. Both are refused: `四月十四号，下午三点` never becomes `四月十四号下午三点`, nor the other way. With a space between them, two plain numbers (`3 5 7`) and two Chinese ones (`三点 五个人`) are a list and may get a comma, so `1 500` can become `1, 500`.
- **Some forms of a number or a sign are not in the lists.** A comma can still enter `half a million`, `two oh five`, `three halves`, `三又二分之一` and `星期三`. `5 degrees below zero` can become `5 degrees above zero`, although `零下` to `零上` is refused. A word that makes a number vague can go when it is not `几`: `数十个人` can become `十个人`, `近百个人` can become `百个人`, and `好几百元` can become `几百元`.
- **The word after a number needs a listed pair.** For the rules, `3 pool requests` could name a unit. So a custom reviewer cannot change `pool` there, unless the pair `pool requests` -> `pull requests` is in `terms`. A glossary reviewer in a controller and `--review-terms` pass their pairs by themselves.
- **Glossary scope vs custom reviewers.** `glossary_reviewer` / `glossaryReviewer` fixes only explicit glossary pairs; it does not understand context beyond `not_after` / `not_before` guards. Custom AI reviewers supplied by a host are still bounded by the validator and must not be trusted for unverified numbers, names, or commands.
- **One reviewer thread in Python.** `ReviewController` asks the reviewer on one thread, and a thread cannot be stopped. If a call never returns, that utterance and each later one end as `skipped` with `review-timeout` or `review-busy`, for the life of the controller, and their text stays raw. Give a reviewer that calls a model its own time limit, or make a new controller. TypeScript does not wait for a reviewer that hangs.
- **A slow `on_change` in Python uses the time of the review.** The reviewer is asked after `on_change` has heard of the review, and snapshots come one at a time. Many commits at once with a slow callback can end as `review-timeout`: 12 commits with 50 ms for each call need more than 500 ms. Return from `on_change` quickly.
- **Evidence-based correction (`evidence_reviewer`) requires corroborating signals.** At default `min_signals=2`, real public speech without personal terms (615 frozen clips, `11,383` correct words reviewed) yielded `1` correction and `0` damaged words (`0.53 / 2,000` exact 95% upper bound, missing the `>= 25%` general-speech error-removal goal) — single-signal modes (`alternatives_only`, `context_only`, `all_min1`) damaged `31–294` words per `2,000` in ablation and are never default. An un-vetoed real-word homophone where both an alternative reading and host context contain the wrong homophone (while the spoken word is absent from context) can still be damaged. Requesting `alternatives > 0` on `faster-whisper` runs a second encoder + beam pass (~2x final decode time); default `alternatives=0` has zero overhead.

## Compact engines, sessions, profiles, and offline models

- **Compact phone-class engine trade-offs (`sherpa-onnx`).** SenseVoice-Small INT8 (`228.5 MiB`, `402 MiB` isolated RSS) achieves `3.88%` English WER and `3.85%` Mandarin CER on 180 frozen clips with `0 ms` median / `139 ms` p95 endpoint-to-final latency, but as a bidirectional CTC model its stable preview prefix was revised in `23.5%` of utterances (missing the `<= 5%` target) and mixed zh-en MER (`22.4%`) and embedded-word accuracy (`71.4%`) miss the `8%` / `90%` targets. Streaming Zipformer INT8 (`189.3 MiB`, `303 MiB` isolated RSS) achieves `0.0%` stable revisions and `0.0 ms` p95 endpoint-to-final latency, but its chunk lookahead increases first-partial median from `362 ms` (clip) to `594 ms` (incremental), and its `tokens.txt` skips phrases containing digits, apostrophes, or out-of-vocabulary scripts without printing to stderr.
- **Personal terms sound gate (`profile`).** Zero-dependency Chinese phonetic lookup covers the 3,755 GB2312 level-1 characters (one primary reading each); Traditional characters outside GB2312 and Node builds without the `gb2312` decoder fall back to orthographic similarity. Single ordinary words stay in `"evidence"` mode so they never rewrite correct text unconditionally.
- **Offline model integrity boundary (`models`).** `model_readiness(..., deep=True)` and `activate_model(...)` verify SHA-256 digests and flag unlisted store files (including `._*.safetensors`, skipping only `.DS_Store`). This guards against partial downloads and accidental corruption, assuming only the host writes to the registry folder; it does not defend against a local attacker with write access to both the manifest and pointer file.
- **TypeScript `RecordingSession` callbacks.** Asynchronous listeners and sinks are isolated via promises; a synchronous infinite loop in a JS listener still blocks the JS event loop.

## The older clip tools

An application written for 0.1.0 can depend on these, so they stay. The new way avoids each one.

| Stays | New way |
| --- | --- |
| Without `on_event`, a release callback that raises gives `DecodeSession` the status `error` | The text is in `outcome.text`. With `on_event`, and in TypeScript, the status is not changed |
| `parseVoiceStreamEvent` returns a lone half of a surrogate pair | The consumer, the replay, `createLongAudioSession` and the Python functions replace it by U+FFFD |
| `LongAudioSession.feed()` ends the session when a value is no buffer | `LiveSession.feed()` raises and changes nothing |
| `local-voice` prints the recognizer's own error text, without the folders that a rule finds | `local-voice-live` prints codes and names of exceptions only |

- `iter_wav_pcm(resample=True)` has no anti-aliasing filter. Use `open_audio`.
- `LongAudioSession` skips speech below about -50 dBFS, blocks while the engine works, and ends on most engine errors. Use `LiveSession`.
- At a forced cut in `LongAudioSession`, when the engine gives a word other times in its second pass, that word can be lost or, rarely, written twice. A cut can also leave a piece of a word. `LiveSession` decodes each sample for one commit only.
- `LongAudioSession` without `start_sample` finds refused audio by its bytes. It can miss a lost chunk that is equal to a later one, for example digital silence, and it compares only the first minute.
- `local-voice` accepts at most five minutes without `--long`.
- A capability descriptor in Python uses `{"status": ...}`. TypeScript also takes `true` and a list of languages.
