# Uninterrupted Sessions Across Views

A recording belongs to the host application, not to a view. `RecordingSession` (Python) and `createRecordingSession` (`@phil8-li/open-local-voice-runtime/session`) separate capture and commit delivery from view mount/unmount cycles.

## Core guarantees

- **View independence:** Detaching every view never pauses, stops, or cancels a recording. Only explicit `stop()`, `cancel()`, `suspend()`, or a host lifecycle rule ends or pauses capture.
- **Snapshot then live events:** `attach(listener)` returns `(snapshot, view_id)` (or `{ snapshot, viewId }` in TypeScript) and emits `"snapshot"` as the first callback at sequence `seq`, followed by strictly consecutive `seq + 1, seq + 2, ...` updates with zero lost or duplicated events. Attaching the same listener twice returns the same `view_id` without duplicate delivery.
- **Fixed destination (`target`):** Named once at session start and immutable. Every `SessionUpdate` and `Delivery` carries `target`. Opening another document never redirects text.
- **Undelivered queue:** If the destination returns `False` or raises, the commit and every later commit stay queued in index order under `undelivered()` until the host calls `retry_undelivered()` or `take_undelivered()`.
- **Headless status and level meter:** Even with zero views attached, `status()` and `on_status` expose `state`, `level` (`0.0` to `1.0`, up to ~20 Hz without touching audio samples), `elapsed_ms`, `target`, `undelivered_count`, and `attached_views`.
- **Automatic review with person-wins lock:** When a `reviewer` is supplied, automatic review runs with a default **1,500 ms** timeout (distinct from standalone `ReviewController`'s 3,000 ms default). By default `deliver_when="committed"` delivers raw text immediately so final text is usable at once, with an optional `revise` callback for in-place updates; set `deliver_when="reviewed"` for append-only destinations that prefer waiting up to 1.5 s. Calling `lock(index, reason)` (or `lock(None, reason)`) drops any in-flight or late review for edits, sends, navigation, or cancels.
- **Host-owned background policy:** The library never decides background behavior. Call `suspend()` when leaving the foreground to refuse new audio and flush buffered speech through `LiveSession.flush()`, preserving audio captured before that point; call `resume()` to continue.

## Python example (model-free)

```python
from array import array
from local_voice_runtime import (
    EnergyVad, EngineInfo, Recognition, RecordingSession,
    ReviewTerm, glossary_reviewer,
)

class DemoEngine:
    info = EngineInfo("demo")
    def run(self, request):
        return Recognition("open the road map" if any(request.pcm) else "")
    def close(self):
        pass

delivered = []
session = RecordingSession(
    DemoEngine,
    target="doc-alpha",
    deliver=lambda item: (delivered.append((item.target, item.commit.text)), True)[1],
    reviewer=glossary_reviewer([ReviewTerm("road map", "roadmap", "spacing")]),
    vad=EnergyVad(),
)
snap, view_id = session.attach(lambda update: None)
assert snap.target == "doc-alpha"
session.detach(view_id)
assert session.status().attached_views == 0
tone = array("h", [12000, -12000] * 4000).tobytes()
session.feed(tone)
report = session.stop()
assert report.state == "completed"
assert delivered == [("doc-alpha", "open the road map")]
```

## TypeScript example

```ts
import { createRecordingSession } from "@phil8-li/open-local-voice-runtime/session"
import { glossaryReviewer } from "@phil8-li/open-local-voice-runtime/review"

const delivered: Array<[string, string]> = []
const session = createRecordingSession({
  recordingId: "rec-1",
  target: "doc-alpha",
  deliver: (item) => {
    delivered.push([item.target, item.commit.text])
    return true
  },
  review: { reviewer: glossaryReviewer([{ source: "road map", target: "roadmap", kind: "spacing" }]) },
})
const { viewId } = session.attach(() => {})
session.detach(viewId)
session.push({ type: "input", recordingId: "rec-1", endSample: 16000 })
session.push({
  type: "transcript", recordingId: "rec-1", segmentIndex: 0, revision: 1,
  startSample: 0, endSample: 16000, text: "open the road map", isFinal: true, kind: "speech",
})
await session.stop()
```
