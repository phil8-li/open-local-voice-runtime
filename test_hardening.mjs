// Tests for text that must not get lost or hidden in the consumer, the replay and the long session.
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import test from "node:test"
import {
  createHeadlessTranscriptConsumer,
  createLongAudioSession,
  createTranscriptReceiver,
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

function lehmer(seed) {
  let state = seed
  return (limit) => {
    state = (state * 48271) % 2147483647
    return state % limit
  }
}

test("a drop never confirms partial text across 10,000 random streams", () => {
  const pick = lehmer(20261230)
  let partialInConfirmed = 0
  let falseCompleted = 0
  let receiverPreservedFinals = 0
  let receiverFlaggedIncomplete = 0

  for (let run = 0; run < 10000; run++) {
    const segCount = 1 + pick(6)
    const idEvents = []
    for (let i = 0; i < segCount; i++) {
      const hasFinal = pick(10) < 6
      const partialCount = 1 + pick(3)
      for (let r = 0; r < partialCount; r++) {
        idEvents.push({ type: "transcript", segmentId: `s${i}`, revision: r, text: `PARTIAL_${run}_${i}_${r}`, isFinal: false })
      }
      if (hasFinal) {
        idEvents.push({ type: "transcript", segmentId: `s${i}`, revision: 9, text: `FINAL_${run}_${i}`, isFinal: true })
      }
    }
    const cut = pick(idEvents.length + 1)
    const seen = idEvents.slice(0, cut)
    const mode = ["stop", "abort", "revoke", "error", "nothing"][pick(5)]

    // Legacy headless consumer
    const consumer = createHeadlessTranscriptConsumer()
    for (const ev of seen) consumer.push(ev)
    if (mode === "stop") consumer.stop()
    else if (mode === "abort") consumer.abort()
    else if (mode === "revoke") consumer.revoke()
    else if (mode === "error") consumer.push({ type: "error", code: "network" })
    if (/PARTIAL_/.test(consumer.confirmedText())) partialInConfirmed++
    if (mode !== "stop" && consumer.confirmedText() !== "") partialInConfirmed++

    // Legacy replay without end
    const replayed = replayVoiceStreamEvents(mode === "error" ? [...seen, { type: "error", code: "network" }] : seen)
    if (replayed.confirmedText !== "" || /PARTIAL_/.test(replayed.confirmedText)) partialInConfirmed++

    // Legacy long audio session
    const longSession = createLongAudioSession({ recordingId: "r" })
    longSession.push({ type: "input", recordingId: "r", endSample: segCount * 10 })
    let finalizedPrefix = 0
    let blocked = false
    for (let i = 0; i < segCount; i++) {
      longSession.push({
        type: "transcript", recordingId: "r", segmentIndex: i, revision: 0,
        startSample: i * 10, endSample: i * 10 + 10, text: `PARTIAL_${i}`, isFinal: false,
      })
      if (pick(10) < 7 && !blocked) {
        longSession.push({
          type: "transcript", recordingId: "r", segmentIndex: i, revision: 1,
          startSample: i * 10, endSample: i * 10 + 10, text: `FINAL_${i}`, isFinal: true,
        })
        finalizedPrefix++
      } else {
        blocked = true
      }
    }
    if (pick(2)) {
      longSession.push({ type: "error", recordingId: "r", reason: "network", recoverable: true, retryHint: "replay" })
    }
    const longState = longSession.finish()
    if (/PARTIAL_/.test(longState.finalText)) partialInConfirmed++
    if (longState.state === "completed" && finalizedPrefix !== segCount) falseCompleted++

    // Unified receiver: never confirms partials, preserves finals on disconnect/error, flags open partials on finish
    const rx = createTranscriptReceiver()
    const seenFinals = []
    const openIds = new Set()
    for (const ev of seen) {
      rx.push(ev)
      if (ev.isFinal) {
        seenFinals.push(ev.text)
        openIds.delete(ev.segmentId)
      } else {
        openIds.add(ev.segmentId)
      }
    }
    if (mode === "error") {
      rx.push({ type: "error", code: "network" })
      if (seenFinals.length > 0 && rx.state().finalText === joinTranscript(seenFinals)) receiverPreservedFinals++
    } else if (mode === "stop") {
      const endState = rx.finish()
      if (openIds.size > 0) {
        if (endState.status === "completed") falseCompleted++
        if (endState.status === "incomplete" && endState.error?.code === "missing-final") receiverFlaggedIncomplete++
      }
    } else if (mode === "nothing") {
      rx.disconnect("drop")
      if (seenFinals.length > 0 && rx.state().finalText === joinTranscript(seenFinals)) receiverPreservedFinals++
    }
    if (/PARTIAL_/.test(rx.state().finalText)) partialInConfirmed++
  }

  assert.equal(partialInConfirmed, 0)
  assert.equal(falseCompleted, 0)
  assert.ok(receiverPreservedFinals > 500, `expected preserved finals on drop, got ${receiverPreservedFinals}`)
  assert.ok(receiverFlaggedIncomplete > 500, `expected incomplete flags on open stop, got ${receiverFlaggedIncomplete}`)
})

test("unified receiver: explicit overflow error in both ID and index modes (no silent drop)", () => {
  // ID mode overflow is explicit and prevents completed status
  const byId = createTranscriptReceiver({ maxSegments: 2 })
  assert.equal(byId.push(final(0, "alpha")).status, "accepted")
  assert.equal(byId.push(final(1, "beta")).status, "accepted")
  assert.deepEqual(byId.push(final(2, "gamma")), { status: "overflow", code: "segment-overflow", maxSegments: 2 })
  assert.deepEqual(byId.state().error, { code: "segment-overflow" })
  const idEnd = byId.finish()
  assert.equal(idEnd.status, "incomplete")
  assert.deepEqual(idEnd.error, { code: "segment-overflow" })
  assert.equal(idEnd.finalText, "alpha beta")

  // Index mode overflow is explicit, and clears once the head advances and the refused key is accepted
  const byIndex = createTranscriptReceiver({ maxSegments: 2 })
  assert.equal(byIndex.push({ type: "input", endSample: 48000 }).status, "accepted")
  const seg = (i, text) => ({
    type: "transcript", segmentIndex: i, revision: 0, text, isFinal: true,
    startSample: i * 16000, endSample: (i + 1) * 16000,
  })
  assert.deepEqual(byIndex.push(seg(2, "third")), { status: "overflow", code: "segment-overflow", maxSegments: 2 })
  assert.deepEqual(byIndex.state().error, { code: "segment-overflow" })
  assert.equal(byIndex.push(seg(0, "first")).status, "accepted")
  assert.deepEqual(byIndex.state().error, { code: "segment-overflow" }) // Key 2 not accepted yet
  assert.equal(byIndex.push(seg(2, "third")).status, "accepted")
  assert.equal(byIndex.state().error, null) // Cleared once key 2 is accepted
  const drain = byIndex.push(seg(1, "second"))
  assert.equal(drain.status, "accepted")
  assert.deepEqual(drain.commits.map((c) => c.text), ["second", "third"])
  const idxEnd = byIndex.finish()
  assert.equal(idxEnd.status, "completed")
  assert.equal(idxEnd.finalText, "first second third")
  assert.equal(idxEnd.error, null)
})

const ranged = (segmentIndex, startSample, endSample, text, extra = {}) =>
  ({ type: "transcript", segmentIndex, revision: 0, text, isFinal: true, startSample, endSample, ...extra })

test("unified receiver: a refused range is missing audio, never a completed result", () => {
  const plain = { type: "transcript", segmentIndex: 0, revision: 0, text: "a", isFinal: true }
  for (const [name, events, text] of [
    ["overlap", [ranged(0, 0, 100, "a"), ranged(1, 90, 200, "LOST")], "a"],
    ["hole", [ranged(0, 0, 100, "a"), ranged(1, 150, 200, "LOST")], "a"],
    ["late start", [ranged(0, 500, 1000, "LOST")], ""],
    ["index only, then a range", [plain, ranged(1, 100, 200, "LOST")], "a"],
    ["gap", [ranged(0, 0, 100, "a"), { type: "gap", segmentIndex: 1, startSample: 90, endSample: 200, reason: "sleep" }], "a"],
    ["partial", [ranged(0, 0, 100, "a"), ranged(1, 90, 200, "LOST", { isFinal: false })], "a"],
    ["inside confirmed audio", [ranged(0, 0, 100, "a"), ranged(1, 20, 80, "LOST")], "a"],
    ["behind the head", [ranged(0, 0, 100, "a"), ranged(2, 50, 200, "LOST")], "a"],
  ]) {
    for (const end of ["finish", "event"]) {
      const receiver = createTranscriptReceiver()
      const results = events.map((event) => receiver.push(event))
      assert.deepEqual(results.at(-1), { status: "ignored", reason: "invalid" }, name)
      assert.equal(receiver.state().retryFrom?.segmentIndex, events.length - 1, name)
      if (end === "finish") receiver.finish()
      else receiver.push({ type: "end" })
      const { status, finalText, error } = receiver.state()
      assert.deepEqual([status, finalText, error], ["incomplete", text, { code: "missing-final" }], `${name}, ${end}`)
    }
  }
  // The same event that comes early is refused when its turn comes. A host that goes on without a repair must see the loss.
  for (const goOn of [true, false]) {
    const early = createTranscriptReceiver()
    early.push(ranged(1, 60, 70, "LOST"))
    early.push(ranged(0, 0, 100, "a"))
    assert.deepEqual(early.state().error, { code: "producer-error", detail: "range-mismatch" })
    if (goOn) early.reconnect()
    assert.deepEqual([early.finish().status, early.state().error, early.state().finalText], ["incomplete", { code: "missing-final" }, "a"])
  }
  const repaired = createTranscriptReceiver()
  repaired.push(ranged(0, 0, 100, "a"))
  repaired.push(ranged(1, 90, 200, "b"))
  assert.equal(repaired.push(ranged(1, 100, 200, "b")).status, "accepted")
  assert.deepEqual([repaired.finish().status, repaired.state().finalText], ["completed", "a b"])
})

test("unified receiver: 10,000 random streams with wrong ranges never end as completed without a final", () => {
  const pick = lehmer(20261232)
  let refused = 0, completed = 0, incomplete = 0, repairs = 0
  for (let run = 0; run < 10000; run++) {
    const receiver = createTranscriptReceiver({ maxSegments: 32 })
    const count = 1 + pick(6), plain = pick(4) === 0 ? pick(count) : -1
    const got = new Set()
    const push = (i, start, end) => {
      const text = `w${i}`
      const event = i === plain ? { type: "transcript", segmentIndex: i, revision: 0, text, isFinal: true } : ranged(i, start, end, text)
      const result = receiver.push(event)
      if (result.status === "accepted") for (const { key } of result.commits) got.add(key)
      else if (result.reason === "invalid") refused++
    }
    const order = Array.from({ length: count }, (_, i) => i)
    if (pick(2)) order.sort(() => pick(3) - 1)
    for (const i of order) {
      const wrong = pick(5) === 0
      const start = i * 100 + (wrong ? pick(90) - 45 + (i ? 0 : 45) : 0)
      push(i, start, wrong && pick(3) === 0 ? start + 1 + pick(40) : i * 100 + 100)
      if (wrong && pick(2)) {
        repairs++
        if (receiver.state().status === "paused") receiver.reconnect()
        push(i, i * 100, i * 100 + 100)
      }
    }
    if (receiver.state().status === "paused") receiver.reconnect()
    const { status, finalText, retryFrom } = receiver.finish()
    assert.equal(finalText, [...got].sort((a, b) => a - b).map((i) => `w${i}`).join(" "), `run ${run}`)
    if (status === "completed") {
      completed++
      assert.equal(got.size, count, `run ${run}: completed without a final`)
    } else {
      incomplete++
      assert.equal(status, "incomplete", `run ${run}`)
      assert.equal(retryFrom?.segmentIndex, got.size, `run ${run}`)
    }
  }
  assert.ok(refused > 1000 && completed > 1000 && incomplete > 1000 && repairs > 1000, `${[refused, completed, incomplete, repairs]}`)
})

test("unified receiver: a segment that arrives during a pause and never again is missing, not completed", () => {
  const plain = (key) => ({ type: "transcript", segmentIndex: key, revision: 0, text: "LOST", isFinal: true })
  const streams = {
    ranged: [ranged(0, 0, 100, "a"), ranged(1, 100, 200, "LOST")],
    gap: [ranged(0, 0, 100, "a"), { type: "gap", segmentIndex: 1, startSample: 100, endSample: 200, reason: "overrun" }],
    "wrong range": [ranged(0, 0, 100, "a"), ranged(1, 40, 60, "LOST")],
    "without samples": [{ ...plain(0), text: "a" }, plain(1)],
    "segment IDs": [final(0, "a"), final(1, "LOST")],
    "partial with an ID": [final(0, "a"), final(1, "LOST", { isFinal: false })],
    "a second kind of key": [final(0, "a"), ranged(1, 100, 200, "LOST")],
  }
  const pauses = [(rx) => rx.disconnect("drop"), (rx) => rx.push({ type: "error", reason: "network", retryHint: "replay", recoverable: true })]
  for (const [name, [first, late]] of Object.entries(streams)) {
    for (const pause of pauses) {
      const receiver = createTranscriptReceiver()
      assert.equal(receiver.push(first).status, "accepted", name)
      pause(receiver)
      assert.deepEqual(receiver.push(late), { status: "ignored", reason: "paused" }, name)
      assert.deepEqual(receiver.push(first), { status: "ignored", reason: "paused" }, name)
      receiver.reconnect()
      if (name === "a second kind of key") { // It can never be accepted here, so it is no part of this stream.
        assert.equal(receiver.finish().status, "completed", name)
        continue
      }
      const { status, finalText, error } = receiver.finish()
      assert.deepEqual([status, finalText, error], ["incomplete", "a", { code: "missing-final" }], name)
    }
  }
  // Also when nothing came before the pause, and when the end of the stream asks.
  const early = createTranscriptReceiver()
  early.disconnect()
  early.push(ranged(0, 0, 100, "LOST"))
  assert.deepEqual(early.reconnect().retryFrom, { segmentIndex: 0, sample: 0 })
  early.push({ type: "end", state: "completed", endSample: 0, segments: 0 })
  assert.equal(early.state().status, "incomplete")
  // A replay repairs it.
  for (const [name, [first, late]] of Object.entries(streams)) {
    if (name === "wrong range" || name === "a second kind of key") continue
    const receiver = createTranscriptReceiver()
    receiver.push(first)
    receiver.disconnect()
    receiver.push(late)
    receiver.push({ type: "resume" })
    assert.equal(receiver.push(late.type === "gap" ? late : { ...late, isFinal: true }).status, "accepted", name)
    assert.equal(receiver.finish().status, "completed", name)
  }
  // Segments of an ID stream are listed in the order in which they came, also when the IDs are numbers in text.
  const listed = createTranscriptReceiver()
  listed.push({ type: "transcript", segmentId: "10", revision: 0, text: "first", isFinal: false })
  listed.disconnect()
  listed.push({ type: "transcript", segmentId: "9", revision: 0, text: "second", isFinal: true })
  assert.deepEqual(listed.state().unconfirmed.map(({ key, text, isFinal }) => [key, text, isFinal]), [["10", "first", false], ["9", "second", false]])
  assert.equal(listed.state().finalText, "")
  // What came again after the pause in larger pieces is complete too: the samples count, not the keys.
  const merged = createTranscriptReceiver()
  merged.disconnect()
  merged.push(ranged(0, 0, 100, "a"))
  merged.push(ranged(1, 100, 200, "b"))
  merged.reconnect()
  merged.push(ranged(0, 0, 200, "a b"))
  assert.deepEqual([merged.finish().status, merged.state().finalText], ["completed", "a b"])
})

test("unified receiver: 10,000 random streams without input events never end as completed without a segment that was sent", () => {
  const pick = lehmer(20261233)
  let refused = 0, completed = 0, incomplete = 0
  for (let run = 0; run < 10000; run++) {
    const family = run % 3, count = 1 + pick(8) // Samples, bare indexes, IDs.
    const receiver = createTranscriptReceiver({ maxSegments: 32 })
    const sent = new Set(), got = new Set()
    const push = (i, isFinal) => {
      const event = family === 2 ? final(i, `w${i}`, { isFinal }) : { type: "transcript", segmentIndex: i, revision: 0, text: `w${i}`, isFinal,
        ...(family === 0 ? { startSample: i * 100, endSample: i * 100 + 100 } : {}) }
      sent.add(i)
      const result = receiver.push(event)
      if (result.status === "accepted") for (const { key } of result.commits) got.add(family === 2 ? Number(key.replace(/\D/g, "")) : key)
      else if (result.reason === "paused") refused++
    }
    let replay = 0
    for (let i = 0; i < count; i++) {
      if (receiver.state().status === "recording" && pick(3) === 0) {
        if (pick(2)) receiver.disconnect("drop")
        else receiver.push({ type: "error", reason: "network", retryHint: "replay", recoverable: true })
        replay = i
      }
      if (pick(3) === 0) push(i, false)
      push(i, true)
      if (receiver.state().status === "paused" && pick(2)) {
        receiver.reconnect()
        if (pick(3)) for (let k = replay; k <= i; k++) push(k, true) // Else the producer goes on and the segments are lost.
      }
    }
    if (pick(2)) receiver.reconnect()
    const { status, finalText } = receiver.finish()
    assert.equal(finalText, [...got].sort((a, b) => a - b).map((i) => `w${i}`).join(" "), `run ${run}`)
    assert.equal(status, got.size === sent.size ? "completed" : "incomplete", `run ${run}`)
    if (status === "completed") completed++
    else incomplete++
  }
  assert.ok(refused > 1000 && completed > 1000 && incomplete > 1000, `${[refused, completed, incomplete]}`)
})

test("unified receiver: an end that arrives during a pause still says how long the recording is", () => {
  const drop = { type: "error", reason: "network", retryHint: "replay", recoverable: true }
  const end = { type: "end", state: "completed", endSample: 200, segments: 2 }
  for (const pause of [(rx) => rx.disconnect(), (rx) => rx.push(drop)]) {
    for (const resume of [() => {}, (rx) => rx.reconnect(), (rx) => rx.push({ type: "resume" })]) {
      const receiver = createTranscriptReceiver()
      receiver.push(ranged(0, 0, 100, "a"))
      pause(receiver)
      assert.deepEqual(receiver.push(end), { status: "ignored", reason: "paused" })
      assert.equal(receiver.state().status, "paused")
      resume(receiver)
      const { status, finalText, unconfirmed, error } = receiver.finish()
      assert.deepEqual([status, finalText, unconfirmed, error], ["incomplete", "a", [], { code: "missing-final" }])
    }
  }
  // Nothing is missing, or the replay brings it: completed, with the end again and without it.
  for (const again of [true, false]) {
    for (const late of [[], [ranged(1, 100, 200, "b")]]) {
      const receiver = createTranscriptReceiver()
      receiver.push(ranged(0, 0, 100, "a"))
      receiver.disconnect()
      receiver.push({ ...end, endSample: 100 + late.length * 100, segments: 1 + late.length })
      assert.deepEqual(receiver.reconnect().retryFrom, { segmentIndex: 1, sample: 100 })
      for (const event of late) assert.equal(receiver.push(event).status, "accepted")
      if (again) receiver.push({ ...end, endSample: 100 + late.length * 100, segments: 1 + late.length })
      else receiver.finish()
      assert.deepEqual([receiver.state().status, receiver.state().finalText], ["completed", late.length ? "a b" : "a"])
    }
  }
  // It is an event of its recording as any other: its tag binds, a wrong tag is refused and counts nothing.
  const tagged = createTranscriptReceiver({ recordingId: "rec-a" })
  tagged.push(ranged(0, 0, 100, "a"))
  tagged.disconnect()
  assert.deepEqual(tagged.push({ ...end, recordingId: "rec-b" }), { status: "ignored", reason: "recording-mismatch" })
  assert.deepEqual(tagged.push({ ...end, endSample: 100, segments: 1, recordingId: "rec-a" }), { status: "ignored", reason: "paused" })
  tagged.reconnect()
  assert.deepEqual(tagged.push(ranged(1, 100, 200, "b")), { status: "ignored", reason: "recording-mismatch" })
  assert.equal(tagged.finish().status, "completed")
})

test("unified receiver: 10,000 random streams whose end can come during a pause complete only with every sample", () => {
  const pick = lehmer(20261234)
  let early = 0, completed = 0, incomplete = 0
  for (let run = 0; run < 10000; run++) {
    const count = 1 + pick(8), size = 100
    const receiver = createTranscriptReceiver({ maxSegments: 32 })
    const got = new Set()
    let known = 0 // Samples that the receiver has heard of.
    const push = (event) => {
      const result = receiver.push(event)
      known = Math.max(known, event.endSample)
      if (result.status === "accepted") for (const { key } of result.commits) got.add(key)
      return result
    }
    const segment = (i) => ranged(i, i * size, (i + 1) * size, `w${i}`)
    const end = { type: "end", state: "completed", endSample: count * size, segments: count }
    const lost = pick(3) ? pick(count + 1) : count // From here on the segments are on their way when the connection drops.
    for (let i = 0; i < lost; i++) push(segment(i))
    if (pick(2)) receiver.disconnect("drop")
    else receiver.push({ type: "error", reason: "network", retryHint: "replay", recoverable: true })
    for (let i = lost; i < count; i++) if (pick(2)) push(segment(i))
    if (pick(4)) {
      assert.deepEqual(push(end), { status: "ignored", reason: "paused" })
      early++
    }
    if (pick(3)) {
      receiver.reconnect()
      if (pick(2)) for (let i = pick(lost + 1); i < count; i++) if (pick(8)) push(segment(i))
    }
    const { status, finalText } = receiver.finish()
    assert.equal(finalText, [...got].sort((a, b) => a - b).map((i) => `w${i}`).join(" "), `run ${run}`)
    assert.equal(status, got.size * size === known ? "completed" : "incomplete", `run ${run}`)
    if (status === "completed") completed++
    else incomplete++
  }
  assert.ok(early > 5000 && completed > 1000 && incomplete > 1000, `${[early, completed, incomplete]}`)
})

test("unified receiver: missing recordingId works seamlessly and binds on first tag", () => {
  // Completely untagged ID stream
  const untaggedId = createTranscriptReceiver()
  assert.equal(untaggedId.push(final(0, "hello", { isFinal: false })).status, "accepted")
  assert.equal(untaggedId.push(final(0, "hello world", { revision: 1 })).status, "accepted")
  assert.equal(untaggedId.push({ type: "end" }).status, "accepted")
  assert.equal(untaggedId.state().status, "completed")
  assert.equal(untaggedId.state().recordingId, undefined)
  assert.equal(untaggedId.state().finalText, "hello world")

  // Completely untagged Index stream (with gap, resume, error, end)
  const untaggedIdx = createTranscriptReceiver()
  assert.equal(untaggedIdx.push({ type: "input", endSample: 32000 }).status, "accepted")
  assert.equal(untaggedIdx.push({
    type: "transcript", segmentIndex: 0, revision: 0, text: "你好", isFinal: true, startSample: 0, endSample: 16000,
  }).status, "accepted")
  assert.equal(untaggedIdx.push({
    type: "gap", segmentIndex: 1, startSample: 16000, endSample: 32000, reason: "overrun",
  }).status, "accepted")
  assert.equal(untaggedIdx.push({ type: "end", state: "completed", endSample: 32000, segments: 2 }).status, "accepted")
  assert.equal(untaggedIdx.state().status, "completed")
  assert.equal(untaggedIdx.state().recordingId, undefined)
  assert.equal(untaggedIdx.state().finalText, "你好")

  // Option recordingId set: untagged accepted until first tagged arrives; wrong tag always mismatched
  const preTagged = createTranscriptReceiver({ recordingId: "rec-a" })
  assert.equal(preTagged.push(final(0, "before-tag")).status, "accepted")
  assert.deepEqual(preTagged.push(final(1, "wrong", { recordingId: "rec-b" })), { status: "ignored", reason: "recording-mismatch" })
  assert.equal(preTagged.push(final(1, "still-untagged")).status, "accepted")
  assert.equal(preTagged.push(final(2, "now-tagged", { recordingId: "rec-a" })).status, "accepted")
  assert.deepEqual(preTagged.push(final(3, "untagged-after-bind")), { status: "ignored", reason: "recording-mismatch" })
  assert.equal(preTagged.finish().finalText, "before-tag still-untagged now-tagged")

  // No option recordingId: first tagged binds the receiver
  const lateBind = createTranscriptReceiver()
  assert.equal(lateBind.push(final(0, "first")).status, "accepted")
  assert.equal(lateBind.push(final(1, "second", { recordingId: "rec-x" })).status, "accepted")
  assert.equal(lateBind.state().recordingId, "rec-x")
  assert.deepEqual(lateBind.push(final(2, "no-tag")), { status: "ignored", reason: "recording-mismatch" })
  assert.deepEqual(lateBind.push(final(2, "other-tag", { recordingId: "rec-y" })), { status: "ignored", reason: "recording-mismatch" })
  assert.equal(lateBind.push(final(2, "third", { recordingId: "rec-x" })).status, "accepted")
  assert.equal(lateBind.finish().finalText, "first second third")
})

test("unified receiver: family locking, disconnect/reconnect revision reset, cancel, repair, and defensive snapshots", () => {
  // First segment decides family
  const idLocked = createTranscriptReceiver()
  assert.equal(idLocked.push(final(0, "one")).status, "accepted")
  assert.deepEqual(idLocked.push({
    type: "transcript", segmentIndex: 1, revision: 0, text: "two", isFinal: true, startSample: 0, endSample: 16000,
  }), { status: "ignored", reason: "invalid" })
  assert.deepEqual(idLocked.push({
    type: "gap", segmentIndex: 1, startSample: 0, endSample: 16000, reason: "sleep",
  }), { status: "ignored", reason: "invalid" })

  const idxLocked = createTranscriptReceiver()
  assert.equal(idxLocked.push({
    type: "transcript", segmentIndex: 0, revision: 0, text: "one", isFinal: true, startSample: 0, endSample: 16000,
  }).status, "accepted")
  assert.deepEqual(idxLocked.push(final(1, "two")), { status: "ignored", reason: "invalid" })

  // Disconnect moves open text to unconfirmed; reconnect allows lower revision on open segment while blocking finalized replay
  const rx = createTranscriptReceiver()
  rx.push(final(0, "committed"))
  rx.push(final(1, "draft v5", { revision: 5, isFinal: false }))
  assert.equal(rx.state().partialText, "draft v5")
  const paused = rx.disconnect("network-drop")
  assert.equal(paused.status, "paused")
  assert.equal(paused.finalText, "committed")
  assert.equal(paused.partialText, "")
  assert.equal(paused.unconfirmed.length, 1)
  assert.equal(paused.unconfirmed[0].text, "draft v5")
  assert.deepEqual(paused.error, { code: "disconnected", detail: "network-drop" })
  assert.deepEqual(rx.push(final(1, "while-paused", { revision: 6 })), { status: "ignored", reason: "paused" })

  // Mutating returned snapshot cannot corrupt state
  paused.unconfirmed[0].text = "MUTATED"
  assert.equal(rx.state().unconfirmed[0].text, "draft v5")

  // Reconnect: finalized s0 replay is ignored; open s1 accepts restarted revision 0
  assert.equal(rx.reconnect().status, "recording")
  assert.deepEqual(rx.push(final(0, "duplicate", { revision: 0 })), { status: "ignored", reason: "stale-or-duplicate" })
  const restarted = rx.push(final(1, "restarted v0", { revision: 0, isFinal: false }))
  assert.equal(restarted.status, "accepted")
  assert.equal(rx.state().partialText, "restarted v0")
  assert.deepEqual(rx.push(final(1, "stale v0", { revision: 0, isFinal: false })), { status: "ignored", reason: "stale-or-duplicate" })
  assert.equal(rx.push(final(1, "resolved", { revision: 1, isFinal: true })).status, "accepted")
  assert.equal(rx.finish().status, "completed")
  assert.equal(rx.state().finalText, "committed resolved")
  assert.deepEqual(rx.state().unconfirmed, [])

  // Cancel clears all text
  const cancelled = createTranscriptReceiver()
  cancelled.push(final(0, "secret"))
  cancelled.push(final(1, "draft", { isFinal: false }))
  const cState = cancelled.cancel()
  assert.equal(cState.status, "cancelled")
  assert.equal(cState.finalText, "")
  assert.equal(cState.partialText, "")
  assert.deepEqual(cState.unconfirmed, [])
  assert.deepEqual(cancelled.push(final(2, "after")), { status: "ignored", reason: "terminal" })

  // Lone surrogates and -0 normalized
  const half = "\ud800"
  const clean = createTranscriptReceiver({ recordingId: `r${half}` })
  const res = clean.push({
    type: "transcript", recordingId: `r${half}`, segmentIndex: -0, revision: -0,
    text: `hi${half}`, isFinal: true, startSample: -0, endSample: 16000, language: `en${half}`,
  })
  assert.equal(res.status, "accepted")
  assert.equal(res.commits[0].text, "hi\ufffd")
  assert.equal(res.commits[0].language, "en\ufffd")
  assert.ok(Object.is(res.commits[0].key, 0))
  assert.ok(Object.is(res.commits[0].revision, 0))
  assert.ok(Object.is(res.commits[0].startSample, 0))
  assert.doesNotMatch(JSON.stringify(clean.state()), /\\ud/)

  // Invalid options throw
  assert.throws(() => createTranscriptReceiver({ maxSegments: 0 }), RangeError)
  assert.throws(() => createTranscriptReceiver({ join: "auto" }), RangeError)
  assert.throws(() => createTranscriptReceiver({ collectText: "yes" }), TypeError)
  assert.throws(() => createTranscriptReceiver({ startIndex: 2, startSample: 1 }), RangeError)
  assert.throws(() => createTranscriptReceiver({ recordingId: "" }), RangeError)

  // collectText: false, join: "space", non-recoverable error, overtaken end, and index-only stream
  const noCollect = createTranscriptReceiver({ collectText: false, join: "space" })
  const ncRes = noCollect.push(final(0, "你好"))
  assert.equal(ncRes.status, "accepted")
  assert.equal(ncRes.commits[0].text, "你好")
  assert.equal(noCollect.finish().finalText, "")

  const spaced = createTranscriptReceiver({ join: "space" })
  spaced.push(final(0, "你好"))
  spaced.push(final(1, "世界"))
  assert.equal(spaced.finish().finalText, "你好 世界")

  const failed = createTranscriptReceiver()
  failed.push(final(0, "kept"))
  failed.push(final(1, "open", { isFinal: false }))
  failed.push({ type: "error", code: "aborted" })
  assert.equal(failed.state().status, "failed")
  assert.deepEqual(failed.state().error, { code: "producer-error", detail: "aborted" })
  assert.equal(failed.state().finalText, "kept")
  assert.equal(failed.state().unconfirmed.length, 1)
  assert.equal(failed.state().retryFrom, null)

  // Overtaken end waits for missing finals in index mode
  const overtaken = createTranscriptReceiver()
  overtaken.push({ type: "input", endSample: 32000 })
  overtaken.push({ type: "end", state: "completed", endSample: 32000, segments: 2 })
  assert.equal(overtaken.state().status, "recording")
  overtaken.push({ type: "transcript", segmentIndex: 1, revision: 0, text: "two", isFinal: true, startSample: 16000, endSample: 32000 })
  assert.equal(overtaken.state().status, "recording")
  overtaken.push({ type: "transcript", segmentIndex: 0, revision: 0, text: "one", isFinal: true, startSample: 0, endSample: 16000 })
  assert.equal(overtaken.state().status, "completed")
  assert.equal(overtaken.state().finalText, "one two")

  // Index-only stream (no startSample/endSample) and JSON wire string input
  const indexOnly = createTranscriptReceiver()
  assert.equal(indexOnly.push(JSON.stringify({ type: "transcript", segmentIndex: 1, revision: 0, text: "b", isFinal: true })).status, "accepted")
  assert.equal(indexOnly.state().finalText, "")
  assert.equal(indexOnly.state().unconfirmed.length, 1)
  const drainBoth = indexOnly.push({ type: "transcript", segmentIndex: 0, revision: 0, text: "a", isFinal: true })
  assert.deepEqual(drainBoth.commits.map((c) => c.text), ["a", "b"])
  assert.equal(indexOnly.finish().status, "completed")
  assert.equal(indexOnly.state().finalText, "a b")

  // Range mismatch pauses and lets producer replay the corrected segment
  const mismatch = createTranscriptReceiver()
  mismatch.push({ type: "input", endSample: 32000 })
  mismatch.push({ type: "transcript", segmentIndex: 1, revision: 0, text: "bad-start", isFinal: true, startSample: 20000, endSample: 32000 })
  mismatch.push({ type: "transcript", segmentIndex: 0, revision: 0, text: "ok", isFinal: true, startSample: 0, endSample: 16000 })
  assert.equal(mismatch.state().status, "paused")
  assert.deepEqual(mismatch.state().error, { code: "producer-error", detail: "range-mismatch" })
  assert.deepEqual(mismatch.state().retryFrom, { segmentIndex: 1, sample: 16000 })
  mismatch.reconnect()
  mismatch.push({ type: "transcript", segmentIndex: 1, revision: 0, text: "fixed", isFinal: true, startSample: 16000, endSample: 32000 })
  assert.equal(mismatch.finish().status, "completed")
  assert.equal(mismatch.state().finalText, "ok fixed")
})

test("unified receiver: 10,000 random disconnect/reconnect replays with 0 duplicates and 0 silent drops", () => {
  const pick = lehmer(20261231)
  const phrases = [
    "hello", "world", "very very very", "你好", "世界", "test 42", "open source", "再来一次", "check", "done",
  ]
  let totalCommits = 0
  let completedRuns = 0
  let incompleteOrPausedRuns = 0
  let overflowRuns = 0
  let totalDisconnects = 0

  for (let run = 0; run < 10000; run++) {
    const byIndex = run % 2 === 0
    const useTag = pick(2) === 1
    const tag = useTag ? { recordingId: `rec-${run % 17}` } : {}
    const smallCap = run % 10 === 0
    const segCount = 1 + pick(12)
    const maxSegments = smallCap ? 1 + pick(3) : 64
    const rx = createTranscriptReceiver({
      ...(useTag && pick(2) ? { recordingId: tag.recordingId } : {}),
      maxSegments,
    })

    // Build ground-truth segments
    const truth = []
    for (let i = 0; i < segCount; i++) {
      const isGap = byIndex && pick(6) === 0
      const text = isGap ? "" : phrases[pick(phrases.length)]
      const partials = isGap ? [] : Array.from({ length: 1 + pick(3) }, (_, r) => `PARTIAL_${i}_${r}`)
      truth.push({
        key: byIndex ? i : `s${i}`,
        isGap,
        text,
        partials,
        startSample: i * 16000,
        endSample: (i + 1) * 16000,
      })
    }

    const committedKeys = new Set()
    const committedTexts = []
    const shownUnconfirmed = new Map() // key -> last accepted text when not committed
    let sawOverflow = false
    const overflowedKeys = new Set()
    let disconnects = pick(5) // 0 to 4 disconnects

    const makeEvent = (seg, rev, isFinal, text) => {
      if (seg.isGap) {
        return { type: "gap", ...tag, segmentIndex: seg.key, startSample: seg.startSample, endSample: seg.endSample, reason: "overrun" }
      }
      if (byIndex) {
        return {
          type: "transcript", ...tag, segmentIndex: seg.key, revision: rev, text, isFinal,
          startSample: seg.startSample, endSample: seg.endSample,
        }
      }
      return { type: "transcript", ...tag, segmentId: seg.key, revision: rev, text, isFinal }
    }

    const applyAndCheck = (ev) => {
      const res = rx.push(ev)
      if (res.status === "accepted") {
        if (ev.type === "transcript" || ev.type === "gap") {
          const key = byIndex ? ev.segmentIndex : ev.segmentId
          overflowedKeys.delete(key)
          if (!committedKeys.has(key)) {
            shownUnconfirmed.set(key, ev.type === "gap" ? "" : ev.text)
          }
        }
        for (const commit of res.commits) {
          assert.equal(committedKeys.has(commit.key), false, `duplicate commit for key ${commit.key} on run ${run}`)
          committedKeys.add(commit.key)
          shownUnconfirmed.delete(commit.key)
          if (commit.kind !== "gap") committedTexts.push(commit.text)
          totalCommits++
        }
      } else if (res.status === "overflow") {
        assert.equal(res.code, "segment-overflow")
        assert.equal(res.maxSegments, maxSegments)
        assert.equal(rx.state().error?.code, "segment-overflow")
        sawOverflow = true
        const key = byIndex ? ev.segmentIndex : ev.segmentId
        overflowedKeys.add(key)
      }
      const st = rx.state()
      assert.equal(st.finalText, joinTranscript(committedTexts), `finalText mismatch on run ${run}`)
      assert.doesNotMatch(st.finalText, /PARTIAL_/, `partial leaked into finalText on run ${run}`)
    }

    // Deliver events with reordering, duplicates, drops, and disconnects
    const dropFinalIndex = pick(5) === 0 ? pick(segCount) : -1
    const order = truth.map((_, i) => i)
    // Reorder within a small window
    for (let i = 0; i < order.length; i++) {
      const swapWith = Math.min(order.length - 1, i + pick(3))
      const tmp = order[i]
      order[i] = order[swapWith]
      order[swapWith] = tmp
    }

    if (byIndex) applyAndCheck({ type: "input", ...tag, endSample: segCount * 16000 })

    const sentSoFar = []
    for (const idx of order) {
      const seg = truth[idx]
      for (let r = 0; r < seg.partials.length; r++) {
        const pEv = makeEvent(seg, r, false, seg.partials[r])
        sentSoFar.push(pEv)
        applyAndCheck(pEv)
        if (pick(4) === 0) applyAndCheck(pEv) // random duplicate
      }
      if (idx !== dropFinalIndex) {
        const fEv = makeEvent(seg, seg.partials.length + 1, true, seg.text)
        sentSoFar.push(fEv)
        applyAndCheck(fEv)
        if (pick(3) === 0) applyAndCheck(fEv) // random duplicate final
      }

      if (disconnects > 0 && pick(3) === 0) {
        disconnects--
        totalDisconnects++
        if (pick(2) === 0) {
          rx.disconnect("drop")
        } else {
          applyAndCheck(byIndex
            ? { type: "error", ...tag, reason: "network", retryHint: "replay", recoverable: true }
            : { type: "error", ...tag, code: "network" })
        }
        assert.equal(rx.state().status, "paused")
        // Verify transcript pushed while paused is ignored
        const pausedRes = rx.push(makeEvent(seg, 99, true, "SHOULD_IGNORE"))
        assert.deepEqual(pausedRes, { status: "ignored", reason: "paused" })

        // Reconnect or send resume event
        if (pick(2) === 0) rx.reconnect()
        else applyAndCheck({ type: "resume", ...tag })
        assert.equal(rx.state().status, "recording")

        // Replay from retryFrom or from the start, sometimes with restarted revision 0
        const restartRev = pick(2) === 0
        const retryIndex = rx.state().retryFrom?.segmentIndex ?? 0
        const fromStart = pick(2) === 0
        if (fromStart) {
          for (const prev of sentSoFar) {
            const replayed = prev.type === "transcript"
              ? (restartRev ? { ...prev, revision: prev.isFinal ? 1 : 0 } : (pick(3) === 0 ? { ...prev, revision: prev.revision + 1 } : prev))
              : prev
            applyAndCheck(replayed)
          }
        } else if (byIndex) {
          for (let j = retryIndex; j < segCount; j++) {
            const s = truth[j]
            if (j === dropFinalIndex) continue
            if (j <= idx) applyAndCheck(makeEvent(s, restartRev ? 0 : 10, true, s.text))
          }
        }
      }
    }

    // If no final was intentionally dropped and no small-cap permanent ID overflow, finish recovery for remaining index items
    const doRecovery = dropFinalIndex === -1 && !(smallCap && !byIndex) && pick(2) === 0
    if (doRecovery && byIndex) {
      for (const seg of truth) {
        if (!committedKeys.has(seg.key)) {
          applyAndCheck(makeEvent(seg, 20, true, seg.text))
        }
      }
    }

    const finalState = pick(10) === 0 ? rx.disconnect("end-drop") : rx.finish()
    if (sawOverflow) overflowRuns++

    if (finalState.status === "completed") {
      completedRuns++
      assert.equal(committedKeys.size, segCount, `completed with missing keys on run ${run}`)
      const expectedAll = byIndex
        ? joinTranscript(truth.filter((s) => !s.isGap).map((s) => s.text))
        : joinTranscript(order.map((i) => truth[i].text))
      assert.equal(finalState.finalText, expectedAll, `completed text mismatch on run ${run}`)
      assert.deepEqual(finalState.unconfirmed, [])
      if (!byIndex) assert.equal(sawOverflow, false, `ID stream completed despite overflow on run ${run}`)
      else assert.equal(overflowedKeys.size, 0, `Index stream completed with unresolved overflow on run ${run}`)
    } else {
      incompleteOrPausedRuns++
      assert.ok(finalState.status === "incomplete" || finalState.status === "paused", `unexpected status ${finalState.status}`)
      const unconfirmedByKey = new Map(finalState.unconfirmed.map((u) => [u.key, u]))
      for (const [key] of shownUnconfirmed) {
        assert.ok(unconfirmedByKey.has(key), `silently dropped unconfirmed segment ${key} on run ${run}`)
      }
    }
  }

  assert.ok(totalCommits > 20000, `expected >20000 commits, got ${totalCommits}`)
  assert.ok(completedRuns > 1000, `expected >1000 completed runs, got ${completedRuns}`)
  assert.ok(incompleteOrPausedRuns > 1000, `expected >1000 incomplete/paused runs, got ${incompleteOrPausedRuns}`)
  assert.ok(overflowRuns > 200, `expected >200 overflow runs, got ${overflowRuns}`)
  assert.ok(totalDisconnects > 5000, `expected >5000 disconnects, got ${totalDisconnects}`)
})
