#!/usr/bin/env node
// Shows the events of `local-voice-live stream` as live captions in a terminal:
//   recorder | local-voice-live stream | node examples/live_view.mjs
//   node examples/live_view.mjs --demo
// It prints transcript text, so treat the output like the recording. Exit code 0 means nothing is
// pending. Missing audio is printed where it belongs, so check for it before you use the text.
import { createInterface } from "node:readline"
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const RATE = 16000

function demo() {
  const event = (type, fields) => JSON.stringify({ type, recordingId: "demo", ...fields })
  const span = (segmentIndex, start, end) => ({ segmentIndex, startSample: start * RATE, endSample: end * RATE })
  return [
    event("input", { endSample: 2 * RATE }),
    event("transcript", { ...span(0, 0, 1), revision: 1, isFinal: false, text: "我们明天", stableText: "我们" }),
    event("transcript", { ...span(0, 0, 2), revision: 2, isFinal: true, kind: "speech", text: "我们明天再讨论" }),
    event("input", { endSample: 5 * RATE }),
    event("gap", { ...span(1, 2, 5), reason: "device-change" }),
    event("input", { endSample: 7 * RATE }),
    event("transcript", { ...span(2, 5, 7), revision: 1, isFinal: true, kind: "speech", text: "open source 项目" }),
    event("end", { state: "completed", endSample: 7 * RATE, segments: 3, gaps: 1 }),
  ]
}

const terminal = process.stdout.isTTY
const clear = terminal ? "\r\x1b[K" : ""
const clock = (sample) => new Date(sample / RATE * 1000).toISOString().slice(11, 19)
const line = (text) => process.stdout.write(`${clear}${text}\n`)

let session
let ignored = 0
let problem // The reason that was printed last.
for await (const text of process.argv.includes("--demo") ? demo() : createInterface({ input: process.stdin })) {
  if (!text.trim()) continue
  if (!session) {
    try {
      session = createLongAudioSession({ recordingId: JSON.parse(text).recordingId, collectText: false })
    } catch { ignored++; continue } // Not JSON, or no usable recording ID.
  }
  const result = session.push(text)
  if (result.status !== "accepted") {
    if (result.reason !== "stale-or-duplicate") ignored++ // A producer that starts again repeats what it stored.
    continue
  }
  for (const commit of result.commits) {
    if (commit.kind === "gap") {
      line(`${clock(commit.startSample)}  (${((commit.endSample - commit.startSample) / RATE).toFixed(1)} s missing: ${commit.reason})`)
    } else if (commit.text) line(`${clock(commit.startSample)}  ${commit.text}`)
  }
  const { partialText, stableText, error } = session.state()
  if (error?.reason !== problem) {
    problem = error?.reason
    line(error ? `${error.reason}: ${error.retryHint}` : "(it goes on)")
  }
  // Stable text is plain, text that can still change is dim. A pipe gets commits only.
  if (terminal) process.stdout.write(`${clear}${stableText}\x1b[2m${partialText.slice(stableText.length)}\x1b[0m`)
}

const { state, gapSamples, inputRange } = session?.finish() ?? { state: "recoverable", gapSamples: 0, inputRange: { endSample: 0 } }
line(`${state}: ${clock(inputRange.endSample)}, ${(gapSamples / RATE).toFixed(1)} s missing`)
if (ignored) console.error(`${ignored} events were not valid here`) // Counts only, never their text.
process.exitCode = state === "completed" ? 0 : 3
