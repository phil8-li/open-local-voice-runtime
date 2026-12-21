import test from "node:test"
import assert from "node:assert/strict"

import { parseVoiceStreamEvent, createVoiceStreamTranscriptReducer } from "./dist/index.js"
test("interim revisions replace text and a segment closes once", () => {
  const reduce = createVoiceStreamTranscriptReducer()
  const send = (revision, isFinal = false, segmentId = "one") =>
    reduce(
      parseVoiceStreamEvent(
        JSON.stringify({
          type: "transcript",
          segmentId,
          revision,
          text: String(revision),
          isFinal,
        }),
      ),
    )
  assert.equal(send(1).text, "1")
  assert.equal(send(3).text, "3")
  assert.equal(send(2), null)
  assert.equal(send(4, true).isFinal, true)
  assert.equal(send(5, true), null)
  assert.equal(send(1, false, "two").text, "1")
})
test("reject malformed, oversized and unsupported events", () => {
  for (const raw of [
    "bad",
    "x".repeat(65537),
    '{"type":"error","code":"other"}',
    '{"type":"transcript","revision":-1}',
  ])
    assert.equal(parseVoiceStreamEvent(raw), null)
})
