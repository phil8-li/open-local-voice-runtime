#!/usr/bin/env node
// Preview, final text, review, undo: how suggested fixes are shown beside the text that was recognized.
//   node examples/review_live.mjs --demo      # At once. The same output each time.
//   node examples/review_live.mjs             # The same events at the speed of speech: about 4 seconds.
//   recorder | local-voice-live stream | node examples/review_live.mjs -
// No model, no microphone, no network. It prints transcript text, so treat the output like the recording.
import { createInterface } from "node:readline"
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const { createReviewController, glossaryReviewer } = await import("@phil8-li/open-local-voice-runtime/review").catch((error) => {
  if (error.code !== "ERR_PACKAGE_PATH_NOT_EXPORTED") throw error
  return import("../dist/review.js") // A checkout whose package.json does not name this entry point.
})

const RATE = 16000
const WORD = RATE / 4 // One word in each 250 ms.
const SENTENCES = ["we in the cooper netties cluster", "the pool request is not ready before five"]
const reviewer = glossaryReviewer([
  { source: "cooper netties", target: "Kubernetes", kind: "homophone" },
  { source: "pool request", target: "pull request", kind: "homophone" },
  { source: "road map", target: "roadmap", kind: "spacing" },
])

/** The lines that `local-voice-live stream` writes for the two sentences. */
function* events() {
  let startSample = 0
  for (const [segmentIndex, sentence] of SENTENCES.entries()) {
    const words = sentence.split(" ")
    const line = (count, revision, isFinal) => ({ type: "transcript", recordingId: "demo", segmentIndex, revision, startSample,
      endSample: startSample + count * WORD, text: words.slice(0, count).join(" "), isFinal, ...isFinal && { kind: "speech" } })
    const steps = [2, words.length - 1, words.length]
    for (const [i, count] of steps.entries()) {
      const event = line(count, i + 1, i === steps.length - 1)
      yield { type: "input", recordingId: "demo", endSample: event.endSample }
      yield event
    }
    startSample += words.length * WORD
  }
  yield { type: "end", recordingId: "demo", state: "completed", endSample: startSample, segments: SENTENCES.length, gaps: 0 }
}

const mode = process.argv[2]
if (![undefined, "--demo", "-"].includes(mode)) {
  console.error("Usage: review_live.mjs [--demo | -]")
  process.exit(2)
}

async function* source() {
  if (mode === "-") {
    for await (const line of createInterface({ input: process.stdin })) if (line.trim()) yield line
    return
  }
  const started = performance.now()
  for (const event of events()) {
    const due = started + event.endSample / RATE * 1000
    if (!mode) await new Promise((resolve) => setTimeout(resolve, Math.max(0, due - performance.now())))
    yield JSON.stringify(event)
  }
}

const say = (step, text) => console.log(step.padEnd(8) + text)
const shown = new Set()
const controller = createReviewController(reviewer, {
  onChange({ utteranceId, state, displayText, edits, error }) {
    if (!["reviewed", "unchanged", "skipped"].includes(state) || shown.has(utteranceId)) return
    shown.add(utteranceId)
    say("review", `${displayText}  (${edits.map(({ before, after }) => `"${before}" -> "${after}"`).join(", ") || error || state})`)
  },
})

let session
let preview = ""
for await (const line of source()) {
  try {
    session ??= createLongAudioSession({ recordingId: JSON.parse(line).recordingId })
  } catch { continue } // Not JSON, or no usable recording ID.
  const result = session.push(line)
  if (result.status !== "accepted") continue
  const { partialText } = session.state()
  if (partialText && partialText !== preview) say("preview", partialText)
  preview = partialText
  for (const { segmentIndex, kind, text } of result.commits) {
    if (kind === "gap" || !text) continue
    say("commit", text)
    controller.commit(String(segmentIndex), text)
    if (mode === "--demo") await controller.wait() // Only to print in one order. A host goes on, and gets the review when it is ready.
  }
}
await controller.wait()
const first = [...shown].find((id) => controller.snapshot(id).canUndo)
if (first) { // The other utterances keep their review.
  say("undo", controller.undo(first).displayText)
  say("redo", controller.redo(first).displayText)
}
process.exitCode = session?.finish().state === "completed" ? 0 : 3
