// Characterize the original entry point only. A display defect means a known
// token looks split if a host shows finalText directly, NOT a join API bug.
// The synthetic labels supply token intent; adjacent times alone cannot.
import assert from "node:assert/strict"
import test from "node:test"
import { createHeadlessTranscriptConsumer, createLongAudioSession, joinTranscript } from "./dist/index.js"

const defect = "reproduced-defect"
const convention = "existing-convention"
const gap = "capability-gap"
const seed = 20261225
const recordingId = "synthetic"

// Keep unmeasured scenarios in the inventory, not in the passing test count.
const scenarios = new Map([["real microphone", "unverified"]])
function scenario(label, name, run) {
  scenarios.set(name, label)
  test(`[${label}] ${name}`, run)
}

// Name, original chunks, documented script join, timed display classification.
// A leading zero is significant, but timing can't tell a date from a code.
const cases = [
  ["decimal", ["3", ".", "14"], "3 . 14", defect],
  ["Chinese sentence stop", ["3", "。", "14"], "3 。 14", convention],
  ["identifier", ["A", "-", "007"], "A - 007", defect],
  ["leading-zero code or date", ["03", "-", "04"], "03 - 04", gap],
  ["subtraction", ["10", "-", "3"], "10 - 3", convention],
  ["time", ["12", ":", "05"], "12 : 05", defect],
  ["grouped decimal", ["1", ",", "234", ".", "50"], "1 , 234 . 50", defect],
  ["percentage", ["2", ".", "50", "%"], "2 . 50 %", defect],
  ["ordinal", ["第", "12", "页"], "第 12 页", defect],
  ["counter", ["一共", "12", "件"], "一共 12 件", defect],
  ["sentence end", ["Step", "3.", "Next"], "Step 3. Next", convention],
  ["CJK borders", ["今天", "，", "继续"], "今天，继续", convention],
  ["independent numbers", ["3", "14"], "3 14", convention],
  ["verbatim spaces and repeated text", [" 🚀 ", " 🚀 "], " 🚀   🚀 ", convention],
]

// A: 100 ms per segment, at 16 kHz. Verify both the evidence and the raw
// reconstruction, independently of all three strings a host might show.
function timed(parts) {
  const long = createLongAudioSession({ recordingId })
  const consumer = createHeadlessTranscriptConsumer({ recordingId })
  const script = createHeadlessTranscriptConsumer({ recordingId, join: "script" })
  const endSample = parts.length * 1600
  assert.equal(long.push({ type: "input", recordingId, endSample }).status, "accepted")
  const commits = []
  const ranges = []
  for (const [i, text] of parts.entries()) {
    const final = { type: "transcript", recordingId, text, revision: 0, isFinal: true }
    const event = { ...final, segmentIndex: i, startSample: i * 1600, endSample: (i + 1) * 1600 }
    const result = long.push(event)
    assert.deepEqual(result, { status: "accepted", commits: [event] })
    commits.push(...result.commits)
    const timestamps = { startMs: i * 100, endMs: (i + 1) * 100 }
    ranges.push(timestamps)
    for (const c of [consumer, script]) {
      assert.equal(c.push({ ...final, segmentId: String(i), timestamps }).status, "accepted")
    }
  }
  const state = long.finish()
  assert.equal(state.state, "completed")
  assert.deepEqual(state.confirmedRange, { startSample: 0, endSample })
  for (const c of [consumer, script]) {
    assert.equal(c.stop().status, "end")
    assert.deepEqual(c.confirmedSegments().map(s => s.timestamps), ranges)
  }
  for (const raw of [commits, consumer.confirmedSegments(), script.confirmedSegments()]) {
    const chunks = raw.map(s => s.text)
    assert.deepEqual(chunks, parts)
    assert.equal(chunks.join(""), parts.join(""))
  }
  assert.equal(consumer.confirmedText(), parts.join(" "))
  assert.equal(script.confirmedText(), state.finalText)
  return state.finalText
}

for (const [name, parts, expected, classification] of cases) {
  scenario(classification, `A timed: ${name}`, () => {
    const actual = timed(parts)
    assert.equal(actual, expected)
    if (classification === defect) assert.notEqual(actual, parts.join(""))
  })
  // B: independent utterances. Never assume an intended token from spelling.
  scenario(convention, `B strings only: ${name}`, () => {
    assert.equal(joinTranscript(parts), expected)
  })
}

test(`[${defect}] seed=${seed}: minimal one-cut traces for known tokens`, t => {
  // Shuffle the possible cuts with a Lehmer generator. One cut is minimal:
  // the unsplit control must succeed. Record cut indices, not transcript text.
  let state = seed
  const traces = {}
  for (const [name, parts, , classification] of cases) {
    if (classification !== defect) continue
    const token = parts.join("")
    assert.equal(timed([token]), token)
    const cuts = parts.slice(1).map((_, i) => i + 1)
    const failures = []
    while (cuts.length) {
      state = state * 48271 % 2147483647
      const [i] = cuts.splice(state % cuts.length, 1)
      const split = [parts.slice(0, i).join(""), parts.slice(i).join("")]
      const shown = timed(split)
      assert.equal(shown, split.join(" "))
      if (shown !== token) failures.push(i)
    }
    traces[name] = failures
  }
  assert.deepEqual(traces, {
    decimal: [1, 2], identifier: [1, 2], time: [2, 1], "grouped decimal": [3, 4, 2, 1],
    percentage: [2, 3, 1], ordinal: [2, 1], counter: [1, 2],
  })
  t.diagnostic(`seed=${seed}; cuts after chunk (1-based): ${JSON.stringify(traces)}`)
})

scenario(gap, "a flat string cannot recover source offsets or segment boundaries", () => {
  const split = ["3", "."]
  const literal = ["3 ."]
  assert.equal(timed(split), timed(literal))
  assert.notEqual(split.join(""), literal.join(""))
  assert.equal(split.join("").indexOf("."), 1)
  assert.equal(literal.join("").indexOf("."), 2)
})

scenario(convention, "partial rewrites and final replay commit only once", () => {
  const long = createLongAudioSession({ recordingId })
  const consumer = createHeadlessTranscriptConsumer({ recordingId })
  assert.equal(long.push({ type: "input", recordingId, endSample: 1600 }).status, "accepted")
  function send(revision, text, isFinal) {
    const event = { type: "transcript", recordingId, revision, text, isFinal }
    return [long.push({ ...event, segmentIndex: 0, startSample: 0, endSample: 1600 }),
      consumer.push({ ...event, segmentId: "one", timestamps: { startMs: 0, endMs: 100 } })]
  }
  for (const [revision, text] of ["30", "3.1"].entries()) {
    const [a, b] = send(revision, text, false)
    assert.deepEqual(a, { status: "accepted", commits: [] })
    assert.equal(b.status, "accepted")
    assert.equal(long.state().partialText, text)
    assert.equal(consumer.interimText(), text)
    assert.equal(long.state().finalText, "")
    assert.deepEqual(consumer.confirmedSegments(), [])
  }
  const [a, b] = send(2, "3.14", true)
  assert.deepEqual(a.commits.map(s => s.text), ["3.14"])
  assert.equal(b.status, "accepted")
  for (const replay of send(2, "3.14", true)) {
    assert.deepEqual(replay, { status: "ignored", reason: "stale-or-duplicate" })
  }
  assert.equal(long.finish().finalText, "3.14")
  assert.equal(consumer.stop().status, "end")
  assert.deepEqual(consumer.confirmedSegments().map(s => s.text), ["3.14"])
})

test("classification summary (synthetic only; real microphones remain unverified)", t => {
  // The seeded test revisits already classified tokens, not new scenarios.
  const counts = {}
  for (const label of scenarios.values()) counts[label] = (counts[label] ?? 0) + 1
  assert.equal(scenarios.get("real microphone"), "unverified")
  assert.deepEqual(counts, { "reproduced-defect": 7, "existing-convention": 21, "capability-gap": 2, unverified: 1 })
  t.diagnostic(JSON.stringify(counts))
})
