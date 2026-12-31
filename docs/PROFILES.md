# Personal Terms Profile and Display Hints

`local_voice_runtime.profile` and `@phil8-li/open-local-voice-runtime/profile` learn a speaker's names and technical terms on-device from corrections while keeping every profile isolated, plain-data, and completely offline.

## Core guarantees

- **Sound-similarity gate:** `learn(recording_id, recognized, edited, now=...)` diffs edits with LCS and only records a candidate when the pair passes both `review`'s safety rules (never numbers, dates, currency amounts, negations, or hidden characters) and the zero-dependency phonetic gate (Latin consonant skeleton + GB2312 level-1 Chinese syllable table + spelling similarity).
- **Two-recording promotion:** The first correction creates a `candidate`. A second correction in a **different** `recording_id` promotes it to `active` and deletes the temporary `recording_id`. One edit (or repeated edits in one recording) never activates a rule.
- **Real-word protection (`"always"` vs `"evidence"`):** Ordinary single words (such as `fail` -> `file`) and any source observed in accepted speech via `seen(text)` are stored in `"evidence"` mode: they bias engine `phrases()` and feed `evidence_reviewer`, but never rewrite text unconditionally in `review_terms()`.
- **Bounded phrase ranking:** `phrases(context=..., now=...)` returns deduplicated active targets ranked by context overlap, manual priority, recency, and confirmations within `MAX_PHRASES` (64) and `MAX_PHRASE_CHARS` (1,024 code points).
- **Undo weakens and suppresses:** `undo(source, target)` decrements confirmations and increments undo count; after repeated undo (`undone >= 2` or `confirmations == 0`) the term becomes `suppressed` and stops applying.
- **Host-owned plain data and isolation:** Profiles are strictly isolated per `profile_id` with zero global state. The library stores nothing unless the host passes a `ProfileStore` (such as `FileProfileStore` in Python, using SHA-256 filenames, mode `0600`, and atomic replace). `export()` / `import_()` serialize plain JSON without audio or whole sentences; `erase_all()` clears memory and deletes backing storage. Set `track_context=False` (`trackContext: false`) to disable storing up to 8 single non-numeric context words per term.
- **Format preferences as display hints:** `observe_format(recording_id, key, value)` learns `number_style`, `punctuation_style`, and `pause_paragraphs` across two separate recordings and exposes them via `display_hints()` without ever altering recognized text.

## Python example

```python
from local_voice_runtime import TermProfile

profile = TermProfile("workspace-a")
assert profile.learn("rec-1", "check the alpha beta cluster", "check the AlphaBeta cluster", now=1000) == ("learned",)
assert profile.phrases(now=1000) == ()
assert profile.learn("rec-2", "restart alpha beta now", "restart AlphaBeta now", now=2000) == ("promoted",)
assert profile.phrases(context="cluster", now=3000) == ("AlphaBeta",)
assert len(profile.review_terms()) == 1
profile.erase_all()
assert profile.list() == ()
```

## TypeScript example

```ts
import { createTermProfile } from "@phil8-li/open-local-voice-runtime/profile"

const profile = createTermProfile("workspace-a")
profile.learn("rec-1", "check the alpha beta cluster", "check the AlphaBeta cluster", { now: 1000 })
profile.learn("rec-2", "restart alpha beta now", "restart AlphaBeta now", { now: 2000 })
const phrases = profile.phrases({ context: "cluster", now: 3000 }) // ["AlphaBeta"]
profile.eraseAll()
```
