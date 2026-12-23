#!/usr/bin/env node
// Run `npm run build && node examples/long.mjs`. No device, model or network.
import assert from "node:assert/strict"
import { createLongAudioSession } from "@phil8-li/open-local-voice-runtime"

const recordingId = "synthetic-demo"
const session = createLongAudioSession({ recordingId, maxSegments: 2 })
const send = event => {
  const result = session.push({ recordingId, ...event })
  assert.equal(result.status, "accepted")
  return result.commits
}
send({ type: "input", endSample: 32000 })
const first = { type: "transcript", segmentIndex: 0, startSample: 0, endSample: 16000,
  text: "check", revision: 0, isFinal: false }
send(first)
assert.equal(session.state().partialText, "check")
send({ ...first, revision: 1, isFinal: true })
send({ type: "error", reason: "disconnect", recoverable: true, retryHint: "Reconnect and replay" })
const { retryFromSample, segmentIndex } = session.resume()
send({ ...first, segmentIndex, startSample: retryFromSample, endSample: 32000, isFinal: true })
const result = session.finish()
assert.equal(result.state, "completed")
assert.equal(result.finalText, "check check")
// Request host approval before inserting result.finalText. Never log transcript text.
console.log(result.state, result.elapsedMs, "ms", result.gaps.length, "gaps")
