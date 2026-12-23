// Tests for text that must not get lost or hidden in the consumer, the replay and the long session.
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import test from "node:test"
import {
  createHeadlessTranscriptConsumer,
  createLongAudioSession,
  joinTranscript,
  parseVoiceStreamEvent,
  replayVoiceStreamEvents,
} from "./dist/index.js"

const final = (number, text = `w${number}`, extra = {}) =>
  ({ type: "transcript", segmentId: `s${number}`, revision: 0, text, isFinal: true, ...extra })
const long = (extra) => ({ type: "transcript", recordingId: "r", segmentIndex: 0, revision: 0, text: "a", isFinal: true,
  startSample: 0, endSample: 16000, ...extra })

test("a consumer says how many finals it refused, in every place that reports the end", () => {
  let told = null
  let released = null
  const consumer = createHeadlessTranscriptConsumer({ maxSegments: 4096, onTerminal: (event) => { told = event },
    onReleaseDevice: (event) => { released = event } })
  for (let i = 0; i < 4200; i++) {
    const result = consumer.push(final(i))
    assert.equal(result.status, i < 4096 ? "accepted" : "ignored")
    assert.equal(consumer.stats().droppedSegments, i < 4096 ? undefined : i - 4095)
  }
  consumer.push(final(9999, "draft", { isFinal: false })) // Never a final: nothing of the result is missing.
  assert.equal(consumer.state().terminal, null)
  const end = { status: "end", droppedSegments: 104 }
  assert.deepEqual(consumer.stop(), end)
  assert.deepEqual(consumer.stop(), end)
  assert.deepEqual(consumer.state().terminal, end)
  assert.deepEqual(told, end)
  assert.deepEqual(released, end)
  assert.equal(consumer.confirmedSegments().length, 4096)
  assert.equal(consumer.stats().rejections["segment-limit"], 105)
})

test("a complete result has no such field, and a cancelled one stays as it was", () => {
  const complete = createHeadlessTranscriptConsumer({ recordingId: "r" })
  complete.push(final(0, "a", { recordingId: "r" }))
  assert.deepEqual(complete.stop(), { status: "end", recordingId: "r" })
  assert.equal("droppedSegments" in complete.stats(), false)
  assert.equal("droppedSegments" in replayVoiceStreamEvents([final(0), { type: "end" }]), false)
  const cancelled = createHeadlessTranscriptConsumer({ maxSegments: 1 })
  cancelled.push(final(0))
  cancelled.push(final(1))
  assert.deepEqual(cancelled.abort("user"), { status: "cancelled", reason: "user" })
})

test("overflow can throw instead, and the refused final still counts", () => {
  const consumer = createHeadlessTranscriptConsumer({ maxSegments: 1, onOverflow: "throw" })
  consumer.push(final(0))
  assert.throws(() => consumer.push(final(1)), /Too many voice transcript segments/)
  assert.equal(consumer.push(final(0)).reason, "stale-or-duplicate")
  assert.deepEqual(consumer.stop(), { status: "end", droppedSegments: 1 })
  assert.equal(consumer.confirmedText(), "w0")
  const events = [final(0), final(1), { type: "end" }]
  assert.throws(() => replayVoiceStreamEvents(events, { maxSegments: 1, onOverflow: "throw" }), /Too many/)
  assert.equal(replayVoiceStreamEvents(events, { maxSegments: 2, onOverflow: "throw" }).confirmedText, "w0 w1")
  const dropped = replayVoiceStreamEvents(events, { maxSegments: 1 })
  assert.deepEqual([dropped.status, dropped.droppedSegments, dropped.confirmedText], ["end", 1, "w0"])
  for (const wrong of [{ onOverflow: "keep" }, { join: "auto" }]) {
    assert.throws(() => createHeadlessTranscriptConsumer(wrong), RangeError)
    assert.throws(() => replayVoiceStreamEvents([], wrong), RangeError)
  }
})

test("join by script is the rule of joinTranscript; the default stays", () => {
  const texts = ["我们明天", "", "再讨论", "open", "", "source", "项目"]
  const events = [...texts.map((text, i) => final(i, text)), { type: "end" }]
  assert.equal(replayVoiceStreamEvents(events).confirmedText, texts.join(" "))
  assert.equal(replayVoiceStreamEvents(events, { join: "script" }).confirmedText, joinTranscript(texts))
  for (const [join, interim] of [["space", "我们 明天"], ["script", "我们明天"]]) {
    const consumer = createHeadlessTranscriptConsumer({ join })
    consumer.push(final(8, "我们", { isFinal: false }))
    consumer.push(final(9, "明天", { isFinal: false }))
    assert.equal(consumer.interimText(), interim)
    for (const event of events) consumer.push(event)
    assert.equal(consumer.confirmedText(), join === "script" ? "我们明天再讨论 open source 项目" : texts.join(" "))
  }
})

test("a lone surrogate becomes U+FFFD before the size check", () => {
  const half = "\ud800"
  const session = createLongAudioSession({ recordingId: "r" })
  session.push({ type: "input", recordingId: "r", endSample: 16000 })
  const [commit] = session.push(long({ text: `a${half}`, stableText: `a${half}`, language: half,
    words: [{ text: half, startSample: 0, endSample: 1 }] })).commits
  assert.deepEqual([commit.text, commit.stableText, commit.language, commit.words[0].text], ["a\ufffd", "a\ufffd", "\ufffd", "\ufffd"])
  assert.equal(session.state().finalText, "a\ufffd")
  const limit = createLongAudioSession({ recordingId: "r" })
  limit.push({ type: "input", recordingId: "r", endSample: 16000 })
  assert.equal(limit.push(long({ text: "a".repeat(32766) + half })).reason, "invalid")
  assert.equal(limit.push(long({ text: "a".repeat(32765) + half })).status, "accepted")
  const events = [final(0, `x${half}`, { isFinal: false }), final(1, `${half}😀`), { type: "end" }]
  const replay = replayVoiceStreamEvents(events)
  assert.deepEqual([replay.interimHistory[0].text, replay.confirmedText], ["x\ufffd", "\ufffd😀"])
  const consumer = createHeadlessTranscriptConsumer()
  consumer.push(events[0])
  assert.equal(consumer.interimText(), "x\ufffd")
  consumer.push(events[1])
  consumer.stop()
  assert.equal(consumer.confirmedText(), "\ufffd😀")
})

test("no string of a result has a lone surrogate", () => {
  const half = "\ud800"
  const recordingId = `r${half}`
  const extra = { recordingId, segmentId: `s${half}`, detectedLanguage: `en${half}`,
    timestamps: { startMs: 0, endMs: 9, words: [{ word: `w${half}`, startMs: 0, endMs: 9 }] } }
  const events = [final(0, `x${half}`, { ...extra, isFinal: false }), final(1, `y${half}`, { ...extra, revision: 1 }),
    { type: "end", recordingId }]
  const whole = (value) => assert.doesNotMatch(JSON.stringify(value), /\\ud/)
  const consumer = createHeadlessTranscriptConsumer({ recordingId, onTerminal: whole, onReleaseDevice: whole })
  for (const event of events.slice(0, 2)) whole(consumer.push(event))
  whole([consumer.state(), consumer.stop(), consumer.state(), consumer.confirmedSegments()])
  assert.equal(consumer.confirmedText(), "y\ufffd")
  const replay = replayVoiceStreamEvents(events, { recordingId })
  whole(replay)
  assert.deepEqual([replay.recordingId, replay.confirmedText, replay.interimHistory.length], ["r\ufffd", "y\ufffd", 1])
  assert.equal(events[0].recordingId, recordingId) // The host's event stays.
  // The same recording and the same segment, whichever half arrives.
  assert.equal(replayVoiceStreamEvents([final(0, "a", { recordingId: "r\udfff" })], { recordingId }).acceptedEvents, 1)

  const session = createLongAudioSession({ recordingId })
  session.push({ type: "input", recordingId, endSample: 32000 })
  whole(session.push({ type: "gap", recordingId, segmentIndex: 0, startSample: 0, endSample: 8000, reason: `why${half}` }))
  whole(session.push(long({ recordingId, segmentIndex: 1, startSample: 8000, text: "", kind: "gap", reason: `why${half}` })))
  session.push({ type: "error", recordingId, reason: `err${half}`, retryHint: `hint${half}`, recoverable: true })
  assert.equal(session.state().gaps.length, 2)
  whole(session.state())
})

test("a browser without String.prototype.toWellFormed can use the long session", () => {
  const method = Object.getOwnPropertyDescriptor(String.prototype, "toWellFormed")
  delete String.prototype.toWellFormed
  try {
    const session = createLongAudioSession({ recordingId: "r" })
    session.push({ type: "input", recordingId: "r", endSample: 16000 })
    assert.equal(session.push(long({ text: "a\udfff😀" })).commits[0].text, "a\ufffd😀")
    assert.equal(replayVoiceStreamEvents([final(0, "a"), { type: "end" }]).confirmedText, "a")
  } finally {
    Object.defineProperty(String.prototype, "toWellFormed", method)
  }
})

test("no number of a result is -0", () => {
  const session = createLongAudioSession({ recordingId: "r" })
  session.push({ type: "input", recordingId: "r", endSample: -0 })
  assert.ok(Object.is(session.state().inputRange.endSample, 0))
  assert.ok(Object.is(session.state().elapsedMs, 0))
  session.push({ type: "input", recordingId: "r", endSample: 16000 })
  const [commit] = session.push(long({ levelDbfs: -0, words: [{ text: "a", startSample: -0, endSample: -0 }] })).commits
  const zeros = [commit.levelDbfs, commit.words[0].startSample, commit.words[0].endSample]
  assert.ok(zeros.every((value) => Object.is(value, 0)))
  const ended = createLongAudioSession({ recordingId: "r" })
  ended.push({ type: "end", recordingId: "r", state: "completed", endSample: -0 })
  assert.ok(Object.is(ended.state().inputRange.endSample, 0))
  const event = parseVoiceStreamEvent('{"type":"transcript","segmentId":"s","revision":-0,"text":"","isFinal":true}')
  assert.ok(Object.is(event.revision, 0))
})

test("a strict host compiles with the new options", () => {
  const flags = "--noEmit --strict --exactOptionalPropertyTypes --noUncheckedIndexedAccess --module nodenext --target es2022 --lib es2022"
  execFileSync(process.execPath, ["node_modules/typescript/bin/tsc", ...flags.split(" "), "fixtures/consumer-overflow.mts"],
    { cwd: import.meta.dirname, encoding: "utf8" })
})
