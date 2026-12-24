import test from "node:test"
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { createHash } from "node:crypto"

import {
  DEFAULT_MAX_SEGMENTS,
  VOICE_STREAM_MAX_TEXT_BYTES,
  VOICE_STREAM_MAX_WIRE_BYTES,
  VOICE_STREAM_MAX_TIMESTAMP_WORDS,
  DEFAULT_CAPABILITY_LANGUAGES,
  DEFAULT_POCKETSPHINX_CAPABILITIES,
  parseVoiceStreamEvent,
  createVoiceStreamTranscriptReducer,
  createVoiceSession,
  createRecordingRouter,
  createLongAudioSession,
  joinTranscript,
  probeVoiceProviderCapabilities,
  replayVoiceStreamEvents,
  createHeadlessTranscriptConsumer,
} from "./dist/index.js"

const encoder = new TextEncoder()

// --- Existing backward-compatibility tests ---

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

// --- P0: UTF-8 byte limits ---

test("UTF-8 byte limits are enforced for wire payload and text field", () => {
  // Exact 32,768 bytes of ASCII text passes; 32,769 fails.
  const exactAscii = JSON.stringify({
    type: "transcript",
    segmentId: "s1",
    revision: 0,
    text: "a".repeat(VOICE_STREAM_MAX_TEXT_BYTES),
    isFinal: false,
  })
  assert.equal(parseVoiceStreamEvent(exactAscii)?.text.length, VOICE_STREAM_MAX_TEXT_BYTES)

  const overAscii = JSON.stringify({
    type: "transcript",
    segmentId: "s1",
    revision: 0,
    text: "a".repeat(VOICE_STREAM_MAX_TEXT_BYTES + 1),
    isFinal: false,
  })
  assert.equal(parseVoiceStreamEvent(overAscii), null)

  // Multi-byte UTF-8 (3-byte CJK): 10,922 chars = 32,766 bytes (ok), 10,923 chars = 32,769 bytes (reject)
  // Notice UTF-16 .length is only 10,923 << 32,768!
  const okCjk = "你".repeat(10_922) + "ab"
  assert.equal(encoder.encode(okCjk).byteLength, VOICE_STREAM_MAX_TEXT_BYTES)
  const parsedCjk = parseVoiceStreamEvent(
    JSON.stringify({
      type: "transcript",
      segmentId: "cjk",
      revision: 1,
      text: okCjk,
      isFinal: true,
    }),
  )
  assert.equal(parsedCjk?.text, okCjk)

  const overCjk = "你".repeat(10_923)
  assert.ok(overCjk.length < VOICE_STREAM_MAX_TEXT_BYTES)
  assert.equal(encoder.encode(overCjk).byteLength, VOICE_STREAM_MAX_TEXT_BYTES + 1)
  assert.equal(
    parseVoiceStreamEvent(
      JSON.stringify({
        type: "transcript",
        segmentId: "cjk",
        revision: 1,
        text: overCjk,
        isFinal: true,
      }),
    ),
    null,
  )

  // 4-byte emoji: 8,192 emojis = 16,384 UTF-16 code units, 32,768 UTF-8 bytes (ok); +1 emoji fails.
  const okEmoji = "😀".repeat(8_192)
  assert.equal(encoder.encode(okEmoji).byteLength, VOICE_STREAM_MAX_TEXT_BYTES)
  assert.notEqual(
    parseVoiceStreamEvent(
      JSON.stringify({
        type: "transcript",
        segmentId: "em",
        revision: 0,
        text: okEmoji,
        isFinal: false,
      }),
    ),
    null,
  )
  assert.equal(
    parseVoiceStreamEvent(
      JSON.stringify({
        type: "transcript",
        segmentId: "em",
        revision: 0,
        text: "😀".repeat(8_193),
        isFinal: false,
      }),
    ),
    null,
  )

  // Wire limit: 65,536 UTF-8 bytes passes; 65,537 UTF-8 bytes with multi-byte chars fails even if .length < 65,536.
  const wirePrefix = '{"type":"ready","pad":"'
  const wireSuffix = '"}'
  const padBudget = VOICE_STREAM_MAX_WIRE_BYTES - encoder.encode(wirePrefix + wireSuffix).byteLength
  const exactWire = wirePrefix + "x".repeat(padBudget) + wireSuffix
  assert.equal(encoder.encode(exactWire).byteLength, VOICE_STREAM_MAX_WIRE_BYTES)
  assert.deepEqual(parseVoiceStreamEvent(exactWire), { type: "ready" })

  const multibyteOverWire = wirePrefix + "你".repeat(22_000) + wireSuffix
  assert.ok(multibyteOverWire.length < VOICE_STREAM_MAX_WIRE_BYTES)
  assert.ok(encoder.encode(multibyteOverWire).byteLength > VOICE_STREAM_MAX_WIRE_BYTES)
  assert.equal(parseVoiceStreamEvent(multibyteOverWire), null)
})

// --- P0: Invalid shapes, unknown fields, optional recordingId, detectedLanguage consistency ---

test("reject arrays, null, primitives, invalid fields, and strip unknown fields", () => {
  for (const raw of [
    null,
    undefined,
    42,
    true,
    { type: "ready" },
    "null",
    "true",
    "123",
    '"ready"',
    "[]",
    '[{"type":"ready"}]',
    "{}",
    '{"foo":"bar"}',
    '{"type":"unknown"}',
    '{"type":"ready","recordingId":""}',
    '{"type":"ready","recordingId":123}',
    JSON.stringify({ type: "ready", recordingId: "r".repeat(129) }),
    JSON.stringify({ type: "ready", recordingId: "你".repeat(43) }),
    '{"type":"error"}',
    '{"type":"error","code":123}',
    '{"type":"transcript","segmentId":"","revision":0,"text":"a","isFinal":false}',
    JSON.stringify({
      type: "transcript",
      segmentId: "s".repeat(129),
      revision: 0,
      text: "a",
      isFinal: false,
    }),
    '{"type":"transcript","segmentId":"s","revision":1.5,"text":"a","isFinal":false}',
    '{"type":"transcript","segmentId":"s","revision":9007199254740992,"text":"a","isFinal":false}',
    '{"type":"transcript","segmentId":"s","revision":0,"text":123,"isFinal":false}',
    '{"type":"transcript","segmentId":"s","revision":0,"text":"a","isFinal":"true"}',
    '{"type":"transcript","segmentId":"s","revision":0,"text":"a","isFinal":false,"detectedLanguage":42}',
    JSON.stringify({
      type: "transcript",
      segmentId: "s",
      revision: 0,
      text: "a",
      isFinal: false,
      detectedLanguage: "l".repeat(65),
    }),
  ]) {
    assert.equal(parseVoiceStreamEvent(raw), null)
  }

  // Unknown extra fields are stripped (never leaked), and __proto__ cannot pollute.
  const sanitized = parseVoiceStreamEvent(
    '{"type":"transcript","segmentId":"s1","revision":0,"text":"hi","isFinal":false,"extra":"drop","__proto__":{"polluted":true}}',
  )
  assert.deepEqual(sanitized, {
    type: "transcript",
    segmentId: "s1",
    revision: 0,
    text: "hi",
    isFinal: false,
  })
  assert.equal("extra" in sanitized, false)
  assert.equal(({}).polluted, undefined)

  // Optional recordingId is omitted when absent and preserved when valid.
  assert.deepEqual(parseVoiceStreamEvent('{"type":"ready"}'), { type: "ready" })
  assert.deepEqual(parseVoiceStreamEvent('{"type":"ready","recordingId":"rec-1"}'), {
    type: "ready",
    recordingId: "rec-1",
  })
  assert.deepEqual(parseVoiceStreamEvent('{"type":"end","recordingId":"rec-1"}'), {
    type: "end",
    recordingId: "rec-1",
  })
  assert.deepEqual(
    parseVoiceStreamEvent('{"type":"error","code":"aborted","recordingId":"rec-1"}'),
    { type: "error", code: "aborted", recordingId: "rec-1" },
  )
})

test("detectedLanguage empty string is preserved consistently across parser and reducer", () => {
  const reduce = createVoiceStreamTranscriptReducer()
  const emptyLangEvent = parseVoiceStreamEvent(
    JSON.stringify({
      type: "transcript",
      segmentId: "seg-1",
      revision: 0,
      text: "hello",
      isFinal: false,
      detectedLanguage: "",
    }),
  )
  assert.equal(emptyLangEvent.detectedLanguage, "")
  const reduced = reduce(emptyLangEvent)
  assert.deepEqual(reduced, { text: "hello", isFinal: false, detectedLanguage: "" })

  const withLangEvent = parseVoiceStreamEvent(
    JSON.stringify({
      type: "transcript",
      segmentId: "seg-1",
      revision: 1,
      text: "hello world",
      isFinal: true,
      detectedLanguage: "en-US",
    }),
  )
  assert.deepEqual(reduce(withLangEvent), {
    text: "hello world",
    isFinal: true,
    detectedLanguage: "en-US",
  })

  const noLangEvent = parseVoiceStreamEvent(
    JSON.stringify({
      type: "transcript",
      segmentId: "seg-2",
      revision: 0,
      text: "plain",
      isFinal: true,
    }),
  )
  const reducedNoLang = reduce(noLangEvent)
  assert.deepEqual(reducedNoLang, { text: "plain", isFinal: true })
  assert.equal("detectedLanguage" in reducedNoLang, false)
})

// --- P0: Duplicate finals, stale revisions, and segment overflow ---

test("duplicate finals, equal revisions, and segment overflow handled without crashing", () => {
  const reduce = createVoiceStreamTranscriptReducer({ maxSegments: 2 })
  const make = (segmentId, revision, isFinal, text = `${segmentId}-${revision}`) => ({
    type: "transcript",
    segmentId,
    revision,
    text,
    isFinal,
  })

  assert.deepEqual(reduce(make("s1", 0, false)), { text: "s1-0", isFinal: false })
  // Equal revision is stale
  assert.equal(reduce(make("s1", 0, false)), null)
  // Second segment fills cap (2)
  assert.deepEqual(reduce(make("s2", 1, true)), { text: "s2-1", isFinal: true })
  // Duplicate final at same or higher revision is rejected
  assert.equal(reduce(make("s2", 1, true)), null)
  assert.equal(reduce(make("s2", 2, true)), null)
  assert.equal(reduce(make("s2", 3, false)), null)

  // Hostile 3rd unseen segment returns null cleanly instead of throwing
  assert.equal(reduce(make("s3", 0, false)), null)
  // Existing non-final segment s1 can still advance and finalize
  assert.deepEqual(reduce(make("s1", 1, true)), { text: "s1-1", isFinal: true })
  assert.equal(reduce(make("s1", 2, true)), null)

  // Default 4096 cap returns null on 4097th unseen segment without throwing
  const defaultReduce = createVoiceStreamTranscriptReducer()
  for (let i = 0; i < DEFAULT_MAX_SEGMENTS; i += 1) {
    assert.notEqual(defaultReduce(make(`seg-${i}`, 0, true)), null)
  }
  assert.equal(defaultReduce(make("seg-overflow", 0, true)), null)

  // Opt-in throw mode preserves legacy throw behavior when requested
  const throwingReduce = createVoiceStreamTranscriptReducer({ maxSegments: 1, onOverflow: "throw" })
  assert.notEqual(throwingReduce(make("only", 0, false)), null)
  assert.throws(() => throwingReduce(make("extra", 0, false)), /Too many voice transcript segments/)

  // Invalid maxSegments throws RangeError
  assert.throws(() => createVoiceStreamTranscriptReducer({ maxSegments: 0 }), RangeError)
  assert.throws(() => createVoiceStreamTranscriptReducer({ maxSegments: -5 }), RangeError)
  assert.throws(() => createVoiceStreamTranscriptReducer({ maxSegments: 1.5 }), RangeError)
})

// --- P0/P1 Acceptance scenario: cancelled recording A late final never affects recording B ---

test("standalone reducers with recordingId reject late finals from cancelled recording A", () => {
  const reducerA = createVoiceStreamTranscriptReducer({ recordingId: "rec-A" })
  const reducerB = createVoiceStreamTranscriptReducer({ recordingId: "rec-B" })

  const firstDraft = reducerA(
    parseVoiceStreamEvent(
      JSON.stringify({
        type: "transcript",
        recordingId: "rec-A",
        segmentId: "one",
        revision: 1,
        text: "first draft",
        isFinal: false,
      }),
    ),
  )
  assert.deepEqual(firstDraft, { text: "first draft", isFinal: false, recordingId: "rec-A" })

  // Recording A is cancelled; a late final for rec-A arrives on the shared transport and is delivered to reducer B.
  const lateFinalA = parseVoiceStreamEvent(
    JSON.stringify({
      type: "transcript",
      recordingId: "rec-A",
      segmentId: "one",
      revision: 2,
      text: "late final from A",
      isFinal: true,
    }),
  )
  assert.equal(reducerB(lateFinalA), null)

  // Untagged late events are also rejected when recordingId is configured on reducer B.
  const untaggedLate = parseVoiceStreamEvent(
    JSON.stringify({
      type: "transcript",
      segmentId: "one",
      revision: 2,
      text: "untagged late final",
      isFinal: true,
    }),
  )
  assert.equal(reducerB(untaggedLate), null)

  // Recording B's segment "one" stays unlocked and accepts its own revision 1 cleanly.
  const secondDraft = reducerB(
    parseVoiceStreamEvent(
      JSON.stringify({
        type: "transcript",
        recordingId: "rec-B",
        segmentId: "one",
        revision: 1,
        text: "clean second draft",
        isFinal: true,
      }),
    ),
  )
  assert.deepEqual(secondDraft, {
    text: "clean second draft",
    isFinal: true,
    recordingId: "rec-B",
  })

  // Unconfigured reducer preserves legacy behavior (accepts untagged and tagged events).
  const unconfigured = createVoiceStreamTranscriptReducer()
  assert.deepEqual(unconfigured(untaggedLate), { text: "untagged late final", isFinal: true })
  assert.deepEqual(
    unconfigured(
      parseVoiceStreamEvent(
        JSON.stringify({
          type: "transcript",
          recordingId: "rec-A",
          segmentId: "two",
          revision: 0,
          text: "legacy tagged",
          isFinal: true,
        }),
      ),
    ),
    { text: "legacy tagged", isFinal: true, recordingId: "rec-A" },
  )

  assert.throws(() => createVoiceStreamTranscriptReducer({ recordingId: "" }), RangeError)
  assert.throws(
    () => createVoiceStreamTranscriptReducer({ recordingId: "r".repeat(129) }),
    RangeError,
  )
})

test("acceptance scenario: late final from cancelled recording A never affects recording B", () => {
  const eventsA = []
  const releasesA = []
  const eventsB = []
  const releasesB = []

  const sessionA = createVoiceSession({
    recordingId: "rec-A",
    onTerminal: (e) => eventsA.push(e),
    onReleaseDevice: (e) => releasesA.push(e),
  })

  assert.equal(
    sessionA.push(JSON.stringify({ type: "ready", recordingId: "rec-A" })).status,
    "accepted",
  )
  const provisionalA = sessionA.push(
    JSON.stringify({
      type: "transcript",
      recordingId: "rec-A",
      segmentId: "one",
      revision: 1,
      text: "wrong dictation",
      isFinal: false,
    }),
  )
  assert.equal(provisionalA.status, "accepted")
  assert.equal(provisionalA.transcript.text, "wrong dictation")

  // Speaker cancels recording A and starts recording B.
  const cancelledA = sessionA.cancel("user-cancelled")
  assert.deepEqual(cancelledA, {
    status: "cancelled",
    reason: "user-cancelled",
    recordingId: "rec-A",
  })
  assert.equal(releasesA.length, 1)
  assert.equal(eventsA.length, 1)
  assert.deepEqual(sessionA.state().transcripts, [])

  const sessionB = createVoiceSession({
    recordingId: "rec-B",
    onTerminal: (e) => eventsB.push(e),
    onReleaseDevice: (e) => releasesB.push(e),
  })
  assert.equal(
    sessionB.push(JSON.stringify({ type: "ready", recordingId: "rec-B" })).status,
    "accepted",
  )

  // Late final from cancelled recording A arrives on the shared transport.
  const lateFinalFromA = JSON.stringify({
    type: "transcript",
    recordingId: "rec-A",
    segmentId: "one",
    revision: 2,
    text: "STALE FROM A",
    isFinal: true,
  })
  assert.deepEqual(sessionA.push(lateFinalFromA), { status: "ignored", reason: "terminal" })
  assert.deepEqual(sessionB.push(lateFinalFromA), {
    status: "ignored",
    reason: "recording-mismatch",
  })

  // Untagged late event is also isolated out of recording B.
  assert.deepEqual(
    sessionB.push(
      JSON.stringify({
        type: "transcript",
        segmentId: "one",
        revision: 2,
        text: "UNTAGGED STALE",
        isFinal: true,
      }),
    ),
    { status: "ignored", reason: "recording-mismatch" },
  )

  // Recording B's own segment "one" proceeds cleanly without being locked or polluted by A.
  const finalB = sessionB.push(
    JSON.stringify({
      type: "transcript",
      recordingId: "rec-B",
      segmentId: "one",
      revision: 1,
      text: "second draft text",
      isFinal: true,
    }),
  )
  assert.equal(finalB.status, "accepted")
  assert.deepEqual(finalB.transcript, {
    text: "second draft text",
    isFinal: true,
    recordingId: "rec-B",
  })
  assert.equal(sessionB.push(JSON.stringify({ type: "end", recordingId: "rec-B" })).status, "accepted")
  assert.deepEqual(sessionB.drain(), [
    { text: "second draft text", isFinal: true, recordingId: "rec-B" },
  ])
  assert.equal(eventsA.length, 1)
  assert.equal(releasesA.length, 1)
  assert.equal(eventsB.length, 1)
  assert.equal(releasesB.length, 1)
})

// --- P1: Bounded buffering, backpressure, single terminal notification, device release ---

test("session enforces bounded buffering, backpressure recovery, and unblocked control events", () => {
  const terminals = []
  const releases = []
  const session = createVoiceSession({
    recordingId: "rec-bp",
    maxBufferedEvents: 2,
    maxSegments: 3,
    onTerminal: (e) => terminals.push(e),
    onReleaseDevice: (e) => releases.push(e),
  })

  const tx = (segmentId, revision, isFinal = false) => ({
    type: "transcript",
    recordingId: "rec-bp",
    segmentId,
    revision,
    text: `${segmentId}:${revision}`,
    isFinal,
  })

  assert.equal(session.push(tx("s1", 0)).status, "accepted")
  assert.equal(session.push(tx("s2", 0)).status, "accepted")

  // Stale event does NOT consume buffer or count as backpressure.
  assert.deepEqual(session.push(tx("s1", 0)), {
    status: "ignored",
    reason: "stale-or-duplicate",
  })

  // 3rd fresh update triggers backpressure without advancing reducer state.
  assert.deepEqual(session.push(tx("s3", 0)), {
    status: "backpressure",
    bufferedEvents: 2,
    maxBufferedEvents: 2,
  })
  assert.equal(session.state().droppedEvents, 1)
  assert.equal(session.state().bufferedEvents, 2)

  // Drain 1 slot -> retrying s3 revision 0 succeeds!
  const first = session.drain(1)
  assert.equal(first.length, 1)
  assert.equal(first[0].text, "s1:0")
  assert.equal(session.push(tx("s3", 0, true)).status, "accepted")

  // Segment limit returns ignored/segment-limit even when buffer is full.
  assert.deepEqual(session.push(tx("s4", 0)), { status: "ignored", reason: "segment-limit" })

  // Terminal control events (`end`) are never blocked by backpressure!
  assert.equal(session.state().bufferedEvents, 2)
  assert.equal(session.push({ type: "end", recordingId: "rec-bp" }).status, "accepted")
  assert.equal(terminals.length, 1)
  assert.equal(releases.length, 1)
  assert.equal(terminals[0].status, "end")

  // Accepted transcripts buffered before `end` remain drainable.
  assert.deepEqual(
    session.drain().map((t) => t.text),
    ["s2:0", "s3:0"],
  )
})

test("session fires onReleaseDevice once before onTerminal across end, error, cancel, and revoke", () => {
  // 1. error path
  const orderErr = []
  const sErr = createVoiceSession({
    onReleaseDevice: (e) => orderErr.push(["release", e]),
    onTerminal: (e) => orderErr.push(["terminal", e]),
  })
  assert.equal(sErr.push({ type: "error", code: "permission-denied" }).status, "accepted")
  assert.equal(sErr.push({ type: "end" }).status, "ignored")
  sErr.cancel("late")
  sErr.revoke()
  assert.equal(orderErr.length, 2)
  assert.equal(orderErr[0][0], "release")
  assert.equal(orderErr[1][0], "terminal")
  assert.deepEqual(orderErr[1][1], { status: "error", code: "permission-denied" })
  assert.equal(sErr.state().deviceReleased, true)
  assert.equal(sErr.state().status, "error")

  // 2. revoke path
  const orderRev = []
  const sRev = createVoiceSession({
    recordingId: "rec-rev",
    onReleaseDevice: (e) => orderRev.push(["release", e]),
    onTerminal: (e) => orderRev.push(["terminal", e]),
  })
  assert.equal(
    sRev.push({
      type: "transcript",
      recordingId: "rec-rev",
      segmentId: "s1",
      revision: 0,
      text: "partial",
      isFinal: false,
    }).status,
    "accepted",
  )
  const revOutcome = sRev.revoke()
  assert.deepEqual(revOutcome, {
    status: "revoked",
    reason: "permission-revoked",
    recordingId: "rec-rev",
  })
  assert.deepEqual(sRev.state().transcripts, [])
  assert.equal(sRev.push({ type: "end", recordingId: "rec-rev" }).status, "ignored")
  assert.deepEqual(sRev.cancel("after-revoke"), revOutcome)
  assert.equal(orderRev.length, 2)
  assert.equal(orderRev[0][0], "release")
  assert.equal(orderRev[1][0], "terminal")

  // 3. re-entrant callback and throwing onReleaseDevice still invoke onTerminal exactly once
  const terminals = []
  let releases = 0
  const sThrow = createVoiceSession({
    onReleaseDevice: () => {
      releases += 1
      sThrow.cancel("reentrant")
      throw new Error("device release error")
    },
    onTerminal: (e) => {
      terminals.push(e)
      sThrow.revoke("reentrant-revoke")
    },
  })
  assert.throws(() => sThrow.cancel("primary"), /device release error/)
  assert.equal(releases, 1)
  assert.equal(terminals.length, 1)
  assert.equal(terminals[0].status, "cancelled")
  assert.equal(terminals[0].reason, "primary")
})

test("session validates object inputs, options, and returns defensive state snapshots", () => {
  assert.throws(() => createVoiceSession({ recordingId: "" }), RangeError)
  assert.throws(() => createVoiceSession({ maxSegments: 0 }), RangeError)
  assert.throws(() => createVoiceSession({ maxBufferedEvents: 0 }), RangeError)

  const session = createVoiceSession()
  assert.deepEqual(session.push(null), { status: "ignored", reason: "invalid" })
  assert.deepEqual(session.push([]), { status: "ignored", reason: "invalid" })
  assert.deepEqual(
    session.push({
      type: "transcript",
      segmentId: "s1",
      revision: 0,
      text: "x".repeat(VOICE_STREAM_MAX_TEXT_BYTES + 1),
      isFinal: false,
    }),
    { status: "ignored", reason: "invalid" },
  )

  const accepted = session.push({
    type: "transcript",
    segmentId: "s1",
    revision: 0,
    text: "immutable",
    isFinal: false,
    extraField: "stripped",
  })
  assert.equal(accepted.status, "accepted")
  assert.equal("extraField" in accepted.event, false)

  // Mutating returned snapshot cannot mutate internal session state.
  const snap = session.state()
  snap.transcripts[0].text = "mutated"
  assert.equal(session.state().transcripts[0].text, "immutable")
  assert.throws(() => session.drain(0), RangeError)
})

const revisionEvent = (revision, extra = {}) => ({
  type: "transcript", segmentId: "s", revision, text: String(revision), isFinal: false, ...extra,
})

test("snapshots own data fields only and rechecks revocation after descriptor traps", () => {
  let calls = 0
  const session = createVoiceSession()
  for (const key of ["type", "text", "isFinal", "revision", "recordingId", "segmentId", "detectedLanguage", "timestamps"]) {
    const event = Object.defineProperty(revisionEvent(0), key, {
      get() { calls++; session.revoke(); throw Error("must not run") },
    })
    assert.equal(session.push(event).reason, "invalid")
  }
  assert.equal(calls, 0)
  assert.equal(session.push(Object.create(revisionEvent(0))).reason, "invalid")
  const revoked = Proxy.revocable({}, {})
  revoked.revoke()
  assert.equal(session.push(revoked.proxy).reason, "invalid")
  assert.equal(session.push(new Proxy({}, { getOwnPropertyDescriptor() { throw Error() } })).reason, "invalid")
  const seen = new Set()
  const proxy = new Proxy(revisionEvent(0), {
    getOwnPropertyDescriptor(target, key) {
      assert.ok(!seen.has(key))
      seen.add(key)
      if (key === "text") session.revoke()
      return Reflect.getOwnPropertyDescriptor(target, key)
    },
  })
  assert.equal(session.push(proxy).reason, "terminal")
  assert.equal(seen.size, 8)
  assert.deepEqual(session.drainEvents(), [])
  assert.equal(session.stats().acceptedEvents, 0)
})

test("reducer and session reject poisoned revisions and use exact encoder bounds", () => {
  const reduce = createVoiceStreamTranscriptReducer()
  const session = createVoiceSession()
  for (const revision of [Infinity, NaN, -1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
    assert.equal(reduce(revisionEvent(revision)), null)
    assert.equal(session.push(revisionEvent(revision)).reason, "invalid")
  }
  assert.equal(reduce(revisionEvent(0)).text, "0")
  for (const tail of ["\ud800", "\udfff", "😀", "界", "ß"]) {
    const text = "a".repeat(VOICE_STREAM_MAX_TEXT_BYTES - encoder.encode(tail).length) + tail
    assert.equal(session.push(revisionEvent(1, { text: text + "a" })).reason, "invalid")
    assert.equal(parseVoiceStreamEvent(JSON.stringify(revisionEvent(1, { text }))).text, text)
  }
})

test("ring wraps, grows under a non-power-of-two cap, and transfers unaliased events", () => {
  const session = createVoiceSession({ maxBufferedEvents: 17 })
  const events = Array.from({ length: 22 }, (_, i) => revisionEvent(i, { recordingId: "r", detectedLanguage: "" }))
  for (const event of events.slice(0, 8)) {
    const result = session.push(event)
    result.event.text = result.transcript.text = "bad"
  }
  assert.deepEqual(session.drainEvents(4), events.slice(0, 4))
  for (const event of events.slice(8)) session.push(event)
  const stats = session.stats()
  assert.equal(stats.peakBufferedEvents, 17)
  assert.equal(stats.rejections.backpressure, 1)
  stats.rejections.backpressure = 0
  assert.equal(session.stats().rejections.backpressure, 1)
  assert.equal(session.drain(1)[0].text, "4")
  assert.equal(session.push(events[21]).status, "accepted")
  session.push({ type: "error", code: "aborted" })
  assert.throws(() => session.drainEvents(0), RangeError)
  assert.deepEqual(session.drainEvents(), events.slice(5))
  assert.deepEqual(session.drain(), [])
})

test("router isolates active sessions and unregisters before reentrant release", () => {
  const router = createRecordingRouter({ maxRecordings: 2, maxBufferedEvents: 1 })
  const a = router.register("A", { onReleaseDevice() {
    assert.equal(router.push({ type: "end", recordingId: "A" }).reason, "recording-mismatch")
  } })
  assert.throws(() => router.register("A"))
  const b = router.register("B")
  assert.throws(() => router.register("C"))
  assert.equal(router.push(revisionEvent(1)).reason, "recording-mismatch")
  assert.equal(router.push("bad").reason, "invalid")
  const event = revisionEvent(0, { text: "private", recordingId: "A" })
  assert.equal(router.push(JSON.stringify(event)).status, "accepted")
  assert.equal(router.push({ ...event, revision: 1 }).status, "backpressure")
  router.push({ type: "end", recordingId: "A" })
  assert.deepEqual(a.drainEvents(), [event])
  assert.deepEqual(b.drain(), [])
  assert.equal(router.stats().activeRecordings, 1)
  assert.doesNotMatch(JSON.stringify([a.stats(), router.stats()]), /private/)
  b.revoke()
  assert.equal(router.stats().activeRecordings, 0)
})

test("100k revisions across 4096 segments, retry pressure and drain 65536 singly", () => {
  const session = createVoiceSession({ maxBufferedEvents: 65536 })
  let next = 0
  function take() { assert.equal(session.drain(1)[0].text, String(next++)) }
  for (let i = 0; i < 106496; i++) {
    const event = revisionEvent(i, { segmentId: String(i % 4096), isFinal: i >= 102400 })
    if (session.push(event).status === "backpressure") {
      take()
      assert.equal(session.push(event).status, "accepted")
    }
    if (event.isFinal) assert.equal(session.push(event).reason, "stale-or-duplicate")
  }
  assert.equal(session.stats().bufferedEvents, 65536)
  while (next < 106496) take()
  assert.equal(session.stats().bufferedEvents, 0)
})

test("10000 recordings with seeded callback faults, reentrant teardown and late finals", () => {
  const router = createRecordingRouter()
  let seed = 42, released = 0, notified = 0, failures = 0
  for (let i = 0; i < 10000; i++) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0
    const id = String(i)
    const session = router.register(id, {
      onReleaseDevice() {
        released++
        session.revoke()
        if (seed & 4) { failures++; throw Error("release") }
      },
      onTerminal() {
        notified++
        session.cancel()
        if (seed & 8) throw Error("terminal")
      },
    })
    assert.equal(router.push(revisionEvent(1, { recordingId: String(i - 1), isFinal: true })).reason, "recording-mismatch")
    assert.equal(router.push(revisionEvent(0, { recordingId: id })).status, "accepted")
    const stop = [() => session.cancel(), () => session.revoke(),
      () => router.push({ type: "end", recordingId: id }),
      () => router.push({ type: "error", code: "unknown", recordingId: id })][seed & 3]
    if (seed & 12) assert.throws(stop, seed & 4 ? /release/ : /terminal/)
    else stop()
    assert.equal(session.stats().releaseStatus, seed & 4 ? "failed" : "succeeded")
    assert.equal(session.drain().length, (seed & 2) ? 1 : 0)
    assert.equal(router.stats().activeRecordings, 0)
  }
  assert.equal(router.stats().releaseFailures, failures)
  assert.equal(released, 10000)
  assert.equal(notified, 10000)
})

function longSegment(segmentIndex, overrides = {}) {
  return { type: "transcript", recordingId: "long", segmentIndex, revision: 0, isFinal: true,
    text: "check", startSample: segmentIndex * 16000, endSample: (segmentIndex + 1) * 16000, ...overrides }
}

function longSession(seconds, options = {}) {
  const s = createLongAudioSession({ recordingId: "long", ...options })
  assert.equal(s.push({ type: "input", recordingId: "long", endSample: seconds * 16000 }).status, "accepted")
  return s
}

test("120 minutes: compact contiguous finals, preserve repetition, permanently reject replay", () => {
  for (const options of [{}, { maxSegments: 1, collectText: false }]) {
    const s = longSession(7200, options)
    for (let i = 0; i < 7200; i++) {
      const segment = longSegment(i)
      const result = s.push(segment)
      assert.deepEqual(result.commits, [segment])
      assert.equal(s.push(longSegment(i, { revision: 1 })).reason, "stale-or-duplicate")
    }
    assert.equal(s.push(longSegment(0, { revision: 9999 })).reason, "stale-or-duplicate")
    const done = s.finish()
    assert.equal(done.state, "completed")
    assert.equal(done.elapsedMs, 7200000)
    assert.equal(done.segmentIndex, 7200)
    assert.deepEqual(done.confirmedRange, done.inputRange)
    assert.deepEqual(done.gaps, [])
    assert.equal(done.finalText, options.collectText === false ? "" : "check ".repeat(7200).trim())
    assert.equal(s.push(longSegment(7200)).reason, "terminal")
  }
})

test("bounded reorder window leaves space for its head and transfers stable ordered commits", () => {
  const s = longSession(3, { maxSegments: 2 })
  const future = longSegment(1)
  assert.deepEqual(s.push(future).commits, [])
  future.text = "changed"
  assert.equal(s.push(longSegment(1, { revision: 1 })).reason, "stale-or-duplicate")
  assert.equal(s.push(longSegment(2)).status, "backpressure")
  assert.equal(s.state().confirmedRange.endSample, 0)
  assert.equal(s.state().partialText, "")
  const partial = longSegment(0, { text: "che", isFinal: false })
  assert.equal(s.push(JSON.stringify(partial)).status, "accepted")
  assert.equal(s.state().partialText, "che")
  assert.equal(s.push(longSegment(0)).reason, "stale-or-duplicate")
  const first = longSegment(0, { revision: 1 })
  assert.deepEqual(s.push(first).commits, [first, longSegment(1)])
  assert.equal(s.state().partialText, "")
  assert.equal(s.state().finalText, "check check")
  assert.deepEqual(s.push(longSegment(2, { text: "" })).commits, [longSegment(2, { text: "" })])
  assert.equal(s.finish().state, "completed")
})

test("a disconnect tracks the missing tail; an incomplete stop cannot publish partial text", () => {
  const s = longSession(2)
  s.push(longSegment(0))
  s.push(longSegment(1, { isFinal: false, text: "unconfirmed" }))
  const fault = { type: "error", recordingId: "long", reason: "network", recoverable: true, retryHint: "replay" }
  s.push(fault)
  assert.equal(s.push(longSegment(1, { revision: 1 })).reason, "paused")
  s.push({ type: "input", recordingId: "long", endSample: 32 * 16000 })
  const paused = s.finish()
  assert.equal(paused.state, "recoverable")
  assert.equal(paused.retryFromSample, 16000)
  assert.equal(paused.partialText, "")
  assert.equal(paused.finalText, "check")
  assert.deepEqual(paused.gaps, [{ startSample: 16000, endSample: 512000,
    reason: "network", retryHint: "replay", recoverable: true }])
  paused.gaps[0].endSample = paused.error.reason = 0
  assert.equal(s.state().error.reason, "network")
  assert.equal(s.state().gaps[0].endSample, 512000)
  assert.equal(s.resume().state, "recording")
  assert.equal(s.push(longSegment(0)).reason, "stale-or-duplicate")
  s.push(longSegment(1, { text: "", endSample: 511999 }))
  assert.equal(s.finish().error.reason, "missing-final")
  assert.deepEqual(s.state().pendingTail, { startSample: 511999, endSample: 512000 })
  s.resume()
  s.push(longSegment(2, { startSample: 511999, endSample: 512000, text: "tail" }))
  assert.equal(s.finish().state, "completed")
  assert.equal(s.state().finalText, "check tail")
})

test("noncontiguous out-of-order finals stop at the prefix; permanent errors cannot be resumed", () => {
  const s = longSession(3)
  s.push(longSegment(1, { startSample: 16001 }))
  assert.deepEqual(s.push(longSegment(0)).commits, [longSegment(0)])
  assert.equal(s.state().error.reason, "range-mismatch")
  assert.equal(s.resume().retryFromSample, 16000)
  s.push(longSegment(1))
  s.push({ type: "error", recordingId: "long", reason: "auth-expired", recoverable: false, retryHint: "sign in" })
  assert.equal(s.resume().state, "failed")
  assert.equal(s.finish().finalText, "check check")
  assert.equal(s.state().gaps[0].startSample, 32000)
  assert.equal(s.state().gaps[0].retryHint, "sign in")
  assert.equal(s.push(longSegment(2)).reason, "terminal")
})

test("long session rejects malformed events, recording mismatches and post-cancel finals", () => {
  assert.throws(() => longSession(1, { recordingId: "" }), RangeError)
  assert.throws(() => longSession(1, { maxSegments: 0 }), RangeError)
  const s = longSession(2)
  assert.equal(s.push(longSegment(0, { recordingId: "other" })).reason, "recording-mismatch")
  for (const bad of [null, "{", " ".repeat(65537), longSegment(-1), longSegment(0.5), longSegment(2),
    longSegment(0, { startSample: 1 }), longSegment(0, { endSample: 0 }), longSegment(0, { revision: NaN }),
    longSegment(0, { text: "界".repeat(11000) }), Object.create(longSegment(0)),
    Object.defineProperty(longSegment(0), "text", { get() { throw Error("getter") } }),
    { type: "error", recordingId: "long", reason: "network", recoverable: true },
    { type: "input", recordingId: "long", endSample: Number.MAX_SAFE_INTEGER + 1 }]) {
    assert.equal(s.push(bad).reason, "invalid")
  }
  assert.equal(s.state().segmentIndex, 0)
  s.push(longSegment(0))
  s.push(longSegment(1, { isFinal: false }))
  const late = new Proxy(longSegment(1, { revision: 1 }), {
    getOwnPropertyDescriptor(target, key) { s.cancel(); return Reflect.getOwnPropertyDescriptor(target, key) },
  })
  assert.equal(s.push(late).reason, "terminal")
  assert.equal(s.finish().state, "cancelled")
  assert.equal(s.state().finalText, "")
  assert.equal(s.state().partialText, "")
  assert.equal(s.push(longSegment(1)).reason, "terminal")
})

// --- Code-switched utterance lifecycle & headless consumer ---

test("Chinese-English code-switched utterance commits corrected final once and blocks overwrites", () => {
  const consumer = createHeadlessTranscriptConsumer({ recordingId: "rec-zh-en-1" })

  assert.equal(consumer.push({ type: "ready", recordingId: "rec-zh-en-1" }).status, "accepted")
  assert.equal(consumer.interimText(), "")
  assert.equal(consumer.confirmedText(), "")
  assert.deepEqual(consumer.confirmedSegments(), [])

  // Interim revisions culminating in a proper-noun correction
  assert.equal(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-1",
      revision: 1,
      text: "请打开 open voice",
      isFinal: false,
      detectedLanguage: "zh-en",
    }).status,
    "accepted",
  )
  assert.equal(consumer.interimText(), "请打开 open voice")
  assert.equal(consumer.confirmedText(), "")

  assert.equal(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-1",
      revision: 3,
      text: "请打开 Open Local Voice v2",
      isFinal: false,
      detectedLanguage: "zh-en",
    }).status,
    "accepted",
  )
  assert.equal(consumer.interimText(), "请打开 Open Local Voice v2")

  // Out-of-order and equal revisions are rejected without regressing interim text
  assert.deepEqual(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-1",
      revision: 2,
      text: "stale lower revision",
      isFinal: false,
    }),
    { status: "ignored", reason: "stale-or-duplicate" },
  )
  assert.deepEqual(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-1",
      revision: 3,
      text: "duplicate equal revision",
      isFinal: false,
    }),
    { status: "ignored", reason: "stale-or-duplicate" },
  )
  assert.equal(consumer.interimText(), "请打开 Open Local Voice v2")

  // Stale recordingId and untagged events are rejected
  assert.deepEqual(
    consumer.push({
      type: "transcript",
      recordingId: "rec-stale",
      segmentId: "seg-1",
      revision: 4,
      text: "stale recording text",
      isFinal: true,
    }),
    { status: "ignored", reason: "recording-mismatch" },
  )
  assert.deepEqual(
    consumer.push({
      type: "transcript",
      segmentId: "seg-1",
      revision: 4,
      text: "untagged text",
      isFinal: true,
    }),
    { status: "ignored", reason: "recording-mismatch" },
  )

  // Corrected final for seg-1 + second segment seg-2
  assert.equal(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-1",
      revision: 4,
      text: "请打开 Open Local Voice v2",
      isFinal: true,
      detectedLanguage: "zh-en",
      timestamps: {
        startMs: 0,
        endMs: 1200,
        words: [
          { word: "请打开", startMs: 0, endMs: 400 },
          { word: "Open", startMs: 410, endMs: 650 },
          { word: "Local", startMs: 660, endMs: 900 },
          { word: "Voice", startMs: 910, endMs: 1100 },
          { word: "v2", startMs: 1110, endMs: 1200 },
        ],
      },
    }).status,
    "accepted",
  )

  // Duplicate final on seg-1 is ignored
  assert.deepEqual(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-1",
      revision: 5,
      text: "OVERWRITE ATTEMPT",
      isFinal: true,
    }),
    { status: "ignored", reason: "stale-or-duplicate" },
  )

  // Second segment final
  assert.equal(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-2",
      revision: 1,
      text: "测试 16 kHz",
      isFinal: true,
      detectedLanguage: "zh-en",
    }).status,
    "accepted",
  )

  // Before stop(), finals are buffered and not yet committed
  assert.equal(consumer.confirmedText(), "")
  assert.deepEqual(consumer.confirmedSegments(), [])

  // stop() commits confirmed segments ONCE and clears interim
  const ended = consumer.stop()
  assert.deepEqual(ended, { status: "end", recordingId: "rec-zh-en-1" })
  assert.equal(consumer.interimText(), "")
  assert.equal(consumer.confirmedText(), "请打开 Open Local Voice v2 测试 16 kHz")
  const segments = consumer.confirmedSegments()
  assert.equal(segments.length, 2)
  assert.deepEqual(segments[0], {
    segmentId: "seg-1",
    revision: 4,
    text: "请打开 Open Local Voice v2",
    detectedLanguage: "zh-en",
    recordingId: "rec-zh-en-1",
    timestamps: {
      startMs: 0,
      endMs: 1200,
      words: [
        { word: "请打开", startMs: 0, endMs: 400 },
        { word: "Open", startMs: 410, endMs: 650 },
        { word: "Local", startMs: 660, endMs: 900 },
        { word: "Voice", startMs: 910, endMs: 1100 },
        { word: "v2", startMs: 1110, endMs: 1200 },
      ],
    },
  })
  assert.deepEqual(segments[1], {
    segmentId: "seg-2",
    revision: 1,
    text: "测试 16 kHz",
    detectedLanguage: "zh-en",
    recordingId: "rec-zh-en-1",
  })
  assert.equal("timestamps" in segments[1], false)

  // Mutating returned confirmedSegments cannot mutate consumer internal state
  segments[0].text = "MUTATED"
  segments[0].timestamps.words[0].word = "MUTATED"
  assert.equal(consumer.confirmedSegments()[0].text, "请打开 Open Local Voice v2")
  assert.equal(consumer.confirmedSegments()[0].timestamps.words[0].word, "请打开")

  // Idempotent stop(), late abort(), and late final never duplicate or erase confirmed text
  assert.deepEqual(consumer.stop(), ended)
  assert.deepEqual(consumer.abort("late-abort"), ended)
  assert.deepEqual(
    consumer.push({
      type: "transcript",
      recordingId: "rec-zh-en-1",
      segmentId: "seg-3",
      revision: 0,
      text: "late after stop",
      isFinal: true,
    }),
    { status: "ignored", reason: "terminal" },
  )
  assert.equal(consumer.confirmedText(), "请打开 Open Local Voice v2 测试 16 kHz")
  assert.equal(consumer.confirmedSegments().length, 2)
  assert.equal(consumer.state().status, "end")
  assert.equal(consumer.stats().rejections["stale-or-duplicate"], 3)
  assert.equal(consumer.stats().rejections["recording-mismatch"], 2)
  assert.equal(consumer.stats().rejections.terminal, 1)
})

// --- Cancel-vs-final race & abort/revoke/error semantics ---

test("abort, revoke, and abort-errors discard buffered finals and reject racing finals", () => {
  // 1. abort() before late final
  const order = []
  let textDuringTerminal = "unset"
  const c1 = createHeadlessTranscriptConsumer({
    recordingId: "rec-abort-1",
    onReleaseDevice: (e) => order.push(["release", e.status]),
    onTerminal: (e) => {
      order.push(["terminal", e.status])
      textDuringTerminal = c1.confirmedText()
    },
  })
  c1.push({ type: "ready", recordingId: "rec-abort-1" })
  c1.push({
    type: "transcript",
    recordingId: "rec-abort-1",
    segmentId: "s1",
    revision: 0,
    text: "interim before abort",
    isFinal: false,
  })
  assert.equal(c1.interimText(), "interim before abort")
  const cancelled = c1.abort()
  assert.deepEqual(cancelled, { status: "cancelled", reason: "aborted", recordingId: "rec-abort-1" })
  assert.deepEqual(order, [["release", "cancelled"], ["terminal", "cancelled"]])
  assert.equal(textDuringTerminal, "")
  assert.equal(c1.interimText(), "")
  assert.equal(c1.confirmedText(), "")
  assert.deepEqual(c1.confirmedSegments(), [])
  assert.deepEqual(
    c1.push({
      type: "transcript",
      recordingId: "rec-abort-1",
      segmentId: "s1",
      revision: 1,
      text: "late racing final",
      isFinal: true,
    }),
    { status: "ignored", reason: "terminal" },
  )
  assert.deepEqual(c1.stop(), cancelled)
  assert.equal(c1.confirmedText(), "")
  assert.deepEqual(c1.confirmedSegments(), [])

  // 2. abort() AFTER a racing final already arrived (before stop/end)
  const c2 = createHeadlessTranscriptConsumer({ recordingId: "rec-abort-2" })
  c2.push({ type: "ready", recordingId: "rec-abort-2" })
  c2.push({
    type: "transcript",
    recordingId: "rec-abort-2",
    segmentId: "s1",
    revision: 0,
    text: "racing final text",
    isFinal: true,
  })
  assert.deepEqual(c2.abort("user-cancelled"), {
    status: "cancelled",
    reason: "user-cancelled",
    recordingId: "rec-abort-2",
  })
  assert.equal(c2.interimText(), "")
  assert.equal(c2.confirmedText(), "")
  assert.deepEqual(c2.confirmedSegments(), [])
  assert.deepEqual(c2.push({ type: "end", recordingId: "rec-abort-2" }), {
    status: "ignored",
    reason: "terminal",
  })
  assert.equal(c2.confirmedText(), "")

  // 3. revoke() after racing final discards uncommitted text
  const c3 = createHeadlessTranscriptConsumer({ recordingId: "rec-revoke" })
  c3.push({ type: "ready", recordingId: "rec-revoke" })
  c3.push({
    type: "transcript",
    recordingId: "rec-revoke",
    segmentId: "s1",
    revision: 0,
    text: "buffered final before revoke",
    isFinal: true,
  })
  assert.deepEqual(c3.revoke(), {
    status: "revoked",
    reason: "permission-revoked",
    recordingId: "rec-revoke",
  })
  assert.equal(c3.confirmedText(), "")
  assert.deepEqual(c3.confirmedSegments(), [])
  assert.equal(c3.interimText(), "")

  // 4. error("aborted") and error("permission-denied") discard buffered finals
  for (const code of ["aborted", "permission-denied"]) {
    const cErr = createHeadlessTranscriptConsumer({ recordingId: `rec-${code}` })
    cErr.push({ type: "ready", recordingId: `rec-${code}` })
    cErr.push({
      type: "transcript",
      recordingId: `rec-${code}`,
      segmentId: "s1",
      revision: 0,
      text: "buffered before error",
      isFinal: true,
    })
    assert.equal(cErr.push({ type: "error", code, recordingId: `rec-${code}` }).status, "accepted")
    assert.equal(cErr.state().status, "error")
    assert.equal(cErr.confirmedText(), "")
    assert.deepEqual(cErr.confirmedSegments(), [])
    assert.equal(cErr.interimText(), "")
    assert.deepEqual(
      cErr.push({
        type: "transcript",
        recordingId: `rec-${code}`,
        segmentId: "s2",
        revision: 0,
        text: "late after error",
        isFinal: true,
      }),
      { status: "ignored", reason: "terminal" },
    )
  }

  // 5. consumer exposes confirmed text inside onTerminal even on end
  let committedOnTerminal = ""
  const cEnd = createHeadlessTranscriptConsumer({
    onTerminal: () => {
      committedOnTerminal = cEnd.confirmedText()
    },
  })
  cEnd.push({ type: "transcript", segmentId: "s1", revision: 0, text: "ready on end", isFinal: true })
  cEnd.stop()
  assert.equal(committedOnTerminal, "ready on end")
})

// --- Optional timestamps validation, security, and deep-copy snapshots ---

test("optional timestamps are preserved when valid, omitted when absent, and strictly validated", () => {
  assert.equal(VOICE_STREAM_MAX_TIMESTAMP_WORDS, 2048)

  // Omitted when absent (no timestamps: undefined key)
  const noTs = parseVoiceStreamEvent(
    JSON.stringify({ type: "transcript", segmentId: "s1", revision: 0, text: "plain", isFinal: true }),
  )
  assert.equal("timestamps" in noTs, false)
  const reduce = createVoiceStreamTranscriptReducer()
  const reducedNoTs = reduce(noTs)
  assert.equal("timestamps" in reducedNoTs, false)

  // Valid timestamps without words (no words: undefined key)
  const segOnlyRaw = JSON.stringify({
    type: "transcript",
    segmentId: "s2",
    revision: 0,
    text: "hello",
    isFinal: false,
    timestamps: { startMs: 0, endMs: 350, extra: "drop" },
  })
  const segOnly = parseVoiceStreamEvent(segOnlyRaw)
  assert.deepEqual(segOnly.timestamps, { startMs: 0, endMs: 350 })
  assert.equal("words" in segOnly.timestamps, false)
  assert.equal("extra" in segOnly.timestamps, false)

  // Valid timestamps with words and exact 256 UTF-8 byte word limit
  const ok256Word = "你".repeat(85) + "a" // 255 + 1 = 256 UTF-8 bytes
  assert.equal(encoder.encode(ok256Word).byteLength, 256)
  const withWords = parseVoiceStreamEvent(
    JSON.stringify({
      type: "transcript",
      segmentId: "s3",
      revision: 0,
      text: "hello",
      isFinal: true,
      timestamps: {
        startMs: 100,
        endMs: 100,
        words: [{ word: ok256Word, startMs: 100, endMs: 100, extraWord: "drop" }],
      },
    }),
  )
  assert.deepEqual(withWords.timestamps, {
    startMs: 100,
    endMs: 100,
    words: [{ word: ok256Word, startMs: 100, endMs: 100 }],
  })
  assert.equal("extraWord" in withWords.timestamps.words[0], false)

  // Exact 2048 words passes; 2049 words fails
  const maxWords = Array.from({ length: VOICE_STREAM_MAX_TIMESTAMP_WORDS }, (_, i) => ({
    word: "a",
    startMs: i,
    endMs: i,
  }))
  const session = createVoiceSession()
  assert.equal(
    session.push(revisionEvent(0, { timestamps: { startMs: 0, endMs: 2048, words: maxWords } })).status,
    "accepted",
  )
  assert.deepEqual(
    session.push(
      revisionEvent(1, {
        timestamps: { startMs: 0, endMs: 2049, words: [...maxWords, { word: "b", startMs: 2048, endMs: 2049 }] },
      }),
    ),
    { status: "ignored", reason: "invalid" },
  )

  // Reject malformed timestamps
  const over256Word = "你".repeat(85) + "ab" // 257 UTF-8 bytes
  assert.equal(encoder.encode(over256Word).byteLength, 257)
  const sparseWords = new Array(2)
  sparseWords[1] = { word: "ok", startMs: 0, endMs: 1 }

  for (const badTs of [
    null,
    42,
    "0-10",
    [],
    {},
    { startMs: -1, endMs: 10 },
    { startMs: 0, endMs: -1 },
    { startMs: 10, endMs: 9 },
    { startMs: 1.5, endMs: 10 },
    { startMs: 0, endMs: 10.5 },
    { startMs: NaN, endMs: 10 },
    { startMs: 0, endMs: Infinity },
    { startMs: 0, endMs: Number.MAX_SAFE_INTEGER + 1 },
    { startMs: "0", endMs: 10 },
    { startMs: 0, endMs: 10, words: null },
    { startMs: 0, endMs: 10, words: {} },
    { startMs: 0, endMs: 10, words: "hello" },
    { startMs: 0, endMs: 10, words: sparseWords },
    { startMs: 0, endMs: 10, words: [null] },
    { startMs: 0, endMs: 10, words: [[]] },
    { startMs: 0, endMs: 10, words: [{ word: "", startMs: 0, endMs: 1 }] },
    { startMs: 0, endMs: 10, words: [{ word: 123, startMs: 0, endMs: 1 }] },
    { startMs: 0, endMs: 10, words: [{ word: over256Word, startMs: 0, endMs: 1 }] },
    { startMs: 0, endMs: 10, words: [{ word: "a", startMs: -1, endMs: 1 }] },
    { startMs: 0, endMs: 10, words: [{ word: "a", startMs: 5, endMs: 4 }] },
    { startMs: 0, endMs: 10, words: [{ word: "a", startMs: 0.5, endMs: 1 }] },
    { startMs: 0, endMs: 10, words: [{ word: "a", startMs: 0, endMs: Number.MAX_SAFE_INTEGER + 1 }] },
  ]) {
    assert.equal(session.push(revisionEvent(10, { timestamps: badTs })).reason, "invalid")
    assert.equal(reduce(revisionEvent(10, { timestamps: badTs })), null)
  }

  // Own data properties only: no getters/accessors or prototype-inherited fields inside timestamps
  let getterCalls = 0
  const boomGetter = {
    get() {
      getterCalls++
      throw new Error("must not run")
    },
  }
  const tsWithStartGetter = Object.defineProperty({ endMs: 10 }, "startMs", boomGetter)
  const tsWithEndGetter = Object.defineProperty({ startMs: 0 }, "endMs", boomGetter)
  const tsWithWordsGetter = Object.defineProperty({ startMs: 0, endMs: 10 }, "words", boomGetter)
  const wordsArrayGetter = []
  Object.defineProperty(wordsArrayGetter, "0", boomGetter)
  wordsArrayGetter.length = 1
  const wordItemGetter = Object.defineProperty({ startMs: 0, endMs: 1 }, "word", boomGetter)
  const protoTs = Object.create({ startMs: 0, endMs: 10 })
  const protoWord = Object.create({ word: "proto", startMs: 0, endMs: 1 })

  for (const hostileTs of [
    tsWithStartGetter,
    tsWithEndGetter,
    tsWithWordsGetter,
    { startMs: 0, endMs: 10, words: wordsArrayGetter },
    { startMs: 0, endMs: 10, words: [wordItemGetter] },
    protoTs,
    { startMs: 0, endMs: 10, words: [protoWord] },
  ]) {
    assert.equal(session.push(revisionEvent(20, { timestamps: hostileTs })).reason, "invalid")
  }
  assert.equal(getterCalls, 0)

  // Deep-copy / defensive snapshots across push, state, drain, and drainEvents
  const sCopy = createVoiceSession()
  const inputTs = { startMs: 10, endMs: 50, words: [{ word: "orig", startMs: 10, endMs: 50 }] }
  const pushed = sCopy.push(revisionEvent(0, { timestamps: inputTs }))
  assert.equal(pushed.status, "accepted")
  inputTs.startMs = 999
  inputTs.words[0].word = "mutated-input"
  pushed.event.timestamps.words[0].word = "mutated-event"
  pushed.transcript.timestamps.words[0].word = "mutated-transcript"

  const snap = sCopy.state()
  assert.deepEqual(snap.transcripts[0].timestamps, {
    startMs: 10,
    endMs: 50,
    words: [{ word: "orig", startMs: 10, endMs: 50 }],
  })
  snap.transcripts[0].timestamps.startMs = 777
  snap.transcripts[0].timestamps.words[0].word = "mutated-state"

  const drainedEvents = sCopy.drainEvents()
  assert.deepEqual(drainedEvents[0].timestamps, {
    startMs: 10,
    endMs: 50,
    words: [{ word: "orig", startMs: 10, endMs: 50 }],
  })

  const sDrain = createVoiceSession()
  sDrain.push(revisionEvent(0, { timestamps: { startMs: 5, endMs: 25, words: [{ word: "w", startMs: 5, endMs: 25 }] } }))
  const stateBefore = sDrain.state()
  const drained = sDrain.drain()
  drained[0].timestamps.words[0].word = "changed"
  assert.equal(stateBefore.transcripts[0].timestamps.words[0].word, "w")
})

// --- Provider capability probing ---

test("provider capability probing enforces explicit unavailability and guards default PocketSphinx", () => {
  assert.deepEqual(DEFAULT_CAPABILITY_LANGUAGES, ["en", "en-US", "zh", "zh-CN", "zh-en"])
  assert.equal(Object.isFrozen(DEFAULT_CAPABILITY_LANGUAGES), true)
  assert.equal(Object.isFrozen(DEFAULT_POCKETSPHINX_CAPABILITIES), true)
  assert.equal(Object.isFrozen(DEFAULT_POCKETSPHINX_CAPABILITIES.languages), true)

  // Default PocketSphinx via constant, undefined, null, string, and descriptor
  for (const probed of [
    DEFAULT_POCKETSPHINX_CAPABILITIES,
    probeVoiceProviderCapabilities(),
    probeVoiceProviderCapabilities(undefined),
    probeVoiceProviderCapabilities(null),
    probeVoiceProviderCapabilities("pocketsphinx-en-us"),
    probeVoiceProviderCapabilities({ provider: "pocketsphinx-en-us" }),
  ]) {
    assert.equal(probed.provider, "pocketsphinx-en-us")
    assert.deepEqual(probed.languages.en, { status: "available" })
    assert.deepEqual(probed.languages["en-US"], { status: "available" })
    for (const lang of ["zh", "zh-CN", "zh-en"]) {
      assert.equal(probed.languages[lang].status, "unavailable")
      assert.ok(typeof probed.languages[lang].reason === "string" && probed.languages[lang].reason.length > 0)
    }
    assert.equal(probed.hotwords.status, "unavailable")
    assert.ok(probed.hotwords.reason.length > 0)
    assert.equal(probed.timestamps.status, "unavailable")
    assert.ok(probed.timestamps.reason.length > 0)
  }

  // Guard against false Chinese claims in a default PocketSphinx descriptor
  for (const falseClaim of [
    { provider: "pocketsphinx-en-us", languages: ["en", "en-US", "zh", "zh-CN", "zh-en"] },
    {
      provider: "pocketsphinx-en-us",
      languages: {
        en: { status: "available" },
        zh: { status: "available" },
        "zh-CN": true,
        "zh-en": { status: "available" },
      },
    },
    {
      provider: "pocketsphinx",
      capabilities: () => ({
        provider: "pocketsphinx-en-us",
        languages: { zh: { status: "available" }, "zh-en": { status: "available" } },
      }),
    },
  ]) {
    const guarded = probeVoiceProviderCapabilities(falseClaim)
    assert.equal(guarded.languages.en.status, "available")
    assert.equal(guarded.languages["en-US"].status, "available")
    for (const lang of ["zh", "zh-CN", "zh-en"]) {
      assert.equal(guarded.languages[lang].status, "unavailable")
      assert.ok(guarded.languages[lang].reason.length > 0)
    }
  }

  // Legacy / minimal provider with no declared capabilities explicitly returns unavailable for everything
  let getterRan = 0
  const hostileLegacy = Object.defineProperty(
    Object.create({ languages: ["en", "zh"], hotwords: true, timestamps: true }),
    "hotwords",
    {
      get() {
        getterRan++
        return true
      },
    },
  )
  for (const legacy of [
    {},
    { provider: "legacy-decoder" },
    { provider: "throwing-provider", capabilities: () => { throw new Error("boom") } },
    hostileLegacy,
  ]) {
    const caps = probeVoiceProviderCapabilities(legacy)
    for (const lang of DEFAULT_CAPABILITY_LANGUAGES) {
      assert.equal(caps.languages[lang].status, "unavailable")
      assert.ok(caps.languages[lang].reason.length > 0)
    }
    assert.equal(caps.hotwords.status, "unavailable")
    assert.ok(caps.hotwords.reason.length > 0)
    assert.equal(caps.timestamps.status, "unavailable")
    assert.ok(caps.timestamps.reason.length > 0)
  }
  assert.equal(getterRan, 0)

  // Bilingual provider declaring en, zh, zh-en, hotwords, timestamps fills unmentioned languages with unavailable
  const bilingual = probeVoiceProviderCapabilities({
    provider: "local-bilingual-asr",
    languages: ["en", "zh", "zh-en"],
    hotwords: true,
    timestamps: { status: "available" },
  })
  assert.equal(bilingual.provider, "local-bilingual-asr")
  assert.deepEqual(bilingual.languages.en, { status: "available" })
  assert.deepEqual(bilingual.languages.zh, { status: "available" })
  assert.deepEqual(bilingual.languages["zh-en"], { status: "available" })
  assert.equal(bilingual.languages["en-US"].status, "unavailable")
  assert.ok(bilingual.languages["en-US"].reason.length > 0)
  assert.equal(bilingual.languages["zh-CN"].status, "unavailable")
  assert.ok(bilingual.languages["zh-CN"].reason.length > 0)
  assert.deepEqual(bilingual.hotwords, { status: "available" })
  assert.deepEqual(bilingual.timestamps, { status: "available" })

  // Custom requested language list
  const customLangs = probeVoiceProviderCapabilities(
    {
      provider: "custom-asr",
      capabilities: () => ({
        languages: { en: { status: "available" }, ja: { status: "available" } },
        hotwords: { status: "unavailable" },
        timestamps: false,
      }),
    },
    ["en", "ja", "zh-en"],
  )
  assert.deepEqual(customLangs.languages.en, { status: "available" })
  assert.deepEqual(customLangs.languages.ja, { status: "available" })
  assert.equal(customLangs.languages["zh-en"].status, "unavailable")
  assert.ok(customLangs.languages["zh-en"].reason.length > 0)
  assert.equal(customLangs.hotwords.status, "unavailable")
  assert.ok(customLangs.hotwords.reason.length > 0)
  assert.equal(customLangs.timestamps.status, "unavailable")
  assert.ok(customLangs.timestamps.reason.length > 0)
})

// --- Unified event replay parity contract ---

test("replayVoiceStreamEvents enforces exact parity contract for stop, abort, errors, and long streams", () => {
  // 1. Normal stop (end) commits deduplicated finals once and preserves interimHistory
  const ts = { startMs: 0, endMs: 850, words: [{ word: "你好", startMs: 0, endMs: 300 }, { word: "OpenVoice", startMs: 310, endMs: 850 }] }
  const normalEvents = [
    JSON.stringify({ type: "ready", recordingId: "rec-1" }),
    JSON.stringify({ type: "transcript", recordingId: "rec-1", segmentId: "s1", revision: 0, text: "你好 open", isFinal: false, detectedLanguage: "zh-en" }),
    JSON.stringify({ type: "transcript", recordingId: "rec-1", segmentId: "s1", revision: 1, text: "你好 OpenVoice", isFinal: false, detectedLanguage: "zh-en" }),
    // Stale lower revision
    { type: "transcript", recordingId: "rec-1", segmentId: "s1", revision: 0, text: "stale", isFinal: false },
    // Mismatched recordingId
    { type: "transcript", recordingId: "rec-other", segmentId: "s1", revision: 2, text: "other", isFinal: true },
    // Invalid wire JSON
    "{bad-json",
    // Final for s1
    { type: "transcript", recordingId: "rec-1", segmentId: "s1", revision: 2, text: "你好 OpenVoice", isFinal: true, detectedLanguage: "zh-en", timestamps: ts },
    // Duplicate final for s1
    { type: "transcript", recordingId: "rec-1", segmentId: "s1", revision: 3, text: "DUPLICATE", isFinal: true },
    // Final for s2
    { type: "transcript", recordingId: "rec-1", segmentId: "s2", revision: 0, text: "done", isFinal: true },
    { type: "end", recordingId: "rec-1" },
    // Late final after end
    { type: "transcript", recordingId: "rec-1", segmentId: "s3", revision: 0, text: "late", isFinal: true },
  ]

  const res = replayVoiceStreamEvents(normalEvents, { recordingId: "rec-1" })
  assert.deepEqual(res, {
    recordingId: "rec-1",
    status: "end",
    acceptedEvents: 6,
    interimHistory: [
      { type: "transcript", recordingId: "rec-1", segmentId: "s1", revision: 0, text: "你好 open", isFinal: false, detectedLanguage: "zh-en" },
      { type: "transcript", recordingId: "rec-1", segmentId: "s1", revision: 1, text: "你好 OpenVoice", isFinal: false, detectedLanguage: "zh-en" },
    ],
    confirmedSegments: [
      { segmentId: "s1", revision: 2, text: "你好 OpenVoice", detectedLanguage: "zh-en", recordingId: "rec-1", timestamps: ts },
      { segmentId: "s2", revision: 0, text: "done", recordingId: "rec-1" },
    ],
    confirmedText: "你好 OpenVoice done",
    rejectedCounts: {
      invalid: 1,
      terminal: 1,
      "recording-mismatch": 1,
      "stale-or-duplicate": 2,
      "segment-limit": 0,
      backpressure: 0,
    },
  })

  // 2. Omitted recordingId is NOT present as a key on result
  const untaggedRes = replayVoiceStreamEvents([
    { type: "ready" },
    { type: "transcript", segmentId: "s1", revision: 0, text: "ok", isFinal: true },
    { type: "end" },
  ])
  assert.equal("recordingId" in untaggedRes, false)
  assert.equal(untaggedRes.status, "end")
  assert.equal(untaggedRes.confirmedText, "ok")

  // 3. abortAfterEventIndex (0-based inclusive) cancels, discards buffered finals, and rejects late finals as terminal
  const abortedMid = replayVoiceStreamEvents(
    [
      { type: "ready" }, // 0
      { type: "transcript", segmentId: "s1", revision: 0, text: "draft", isFinal: false }, // 1
      { type: "transcript", segmentId: "s1", revision: 1, text: "racing final", isFinal: true }, // 2 -> abort right after
      { type: "transcript", segmentId: "s2", revision: 0, text: "late final", isFinal: true }, // 3 -> terminal
      { type: "end" }, // 4 -> terminal
    ],
    { abortAfterEventIndex: 2 },
  )
  assert.equal(abortedMid.status, "cancelled")
  assert.equal(abortedMid.acceptedEvents, 3)
  assert.equal(abortedMid.interimHistory.length, 1)
  assert.deepEqual(abortedMid.confirmedSegments, [])
  assert.equal(abortedMid.confirmedText, "")
  assert.equal(abortedMid.rejectedCounts.terminal, 2)

  // 4. error("aborted") and error("permission-denied") discard buffered finals and reject late finals
  for (const code of ["aborted", "permission-denied", "network"]) {
    const errRes = replayVoiceStreamEvents([
      { type: "ready" },
      { type: "transcript", segmentId: "s1", revision: 0, text: "draft", isFinal: false },
      { type: "transcript", segmentId: "s1", revision: 1, text: "buffered final", isFinal: true },
      { type: "error", code },
      { type: "transcript", segmentId: "s2", revision: 0, text: "late final", isFinal: true },
    ])
    assert.equal(errRes.status, "error")
    assert.deepEqual(errRes.confirmedSegments, [])
    assert.equal(errRes.confirmedText, "")
    assert.equal(errRes.rejectedCounts.terminal, 1)
  }

  // 5. Non-terminal stream (no end event) does not commit confirmedSegments
  const openRes = replayVoiceStreamEvents([
    { type: "ready" },
    { type: "transcript", segmentId: "s1", revision: 0, text: "unended final", isFinal: true },
  ])
  assert.equal(openRes.status, "ready")
  assert.deepEqual(openRes.confirmedSegments, [])
  assert.equal(openRes.confirmedText, "")

  // 6. Long replay (> 256 events) drains per transcript and never hits backpressure
  const longStream = [{ type: "ready" }]
  for (let i = 0; i < 300; i++) {
    longStream.push({ type: "transcript", segmentId: "s1", revision: i, text: `rev-${i}`, isFinal: i === 299 })
  }
  longStream.push({ type: "end" })
  const longRes = replayVoiceStreamEvents(longStream)
  assert.equal(longRes.status, "end")
  assert.equal(longRes.interimHistory.length, 299)
  assert.equal(longRes.confirmedSegments.length, 1)
  assert.equal(longRes.confirmedText, "rev-299")
  assert.equal(longRes.rejectedCounts.backpressure, 0)

  // 7. Invalid abortAfterEventIndex throws RangeError
  assert.throws(() => replayVoiceStreamEvents([], { abortAfterEventIndex: -1 }), RangeError)
  assert.throws(() => replayVoiceStreamEvents([], { abortAfterEventIndex: 1.5 }), RangeError)
})

// --- Gaps, producer end and optional fields of long sessions ---

function gap(segmentIndex, overrides = {}) {
  return { type: "gap", recordingId: "long", segmentIndex, startSample: segmentIndex * 16000,
    endSample: (segmentIndex + 1) * 16000, reason: "overrun", ...overrides }
}

/** Deterministic numbers below `count`, the same in every runtime. */
function lehmer(seed) {
  return (count) => (seed = seed * 48271 % 2147483647) % count
}

test("a recording with a gap completes, and the gap stays visible", () => {
  for (const at of [0, 1, 2]) { // First, middle and last.
    const s = longSession(3)
    const commits = []
    for (let i = 0; i < 3; i++) commits.push(...s.push(i === at ? gap(i) : longSegment(i)).commits)
    assert.equal(commits.length, 3)
    assert.deepEqual(commits[at], { type: "transcript", recordingId: "long", segmentIndex: at, revision: 0, text: "",
      isFinal: true, startSample: at * 16000, endSample: (at + 1) * 16000, kind: "gap", reason: "overrun" })
    const done = s.finish()
    assert.equal(done.state, "completed")
    assert.equal(done.finalText, "check check")
    assert.equal(done.gapSamples, 16000)
    assert.equal(done.gaps.length, 1)
    assert.deepEqual({ ...done.gaps[0], retryHint: "" }, { startSample: at * 16000, endSample: (at + 1) * 16000,
      reason: "overrun", recoverable: false, retryHint: "" })
    assert.ok(done.gaps[0].retryHint)
    done.gaps[0].reason = "changed"
    assert.equal(s.state().gaps[0].reason, "overrun")
  }
})

test("a gap waits for earlier segments, takes one index and replaces a partial", () => {
  const s = longSession(3, { maxSegments: 2 })
  assert.deepEqual(s.push(gap(1)).commits, [])
  assert.equal(s.state().gapSamples, 0)
  assert.equal(s.push(gap(2)).status, "backpressure")
  assert.equal(s.push(gap(1)).reason, "stale-or-duplicate")
  assert.equal(s.push(longSegment(1, { revision: 9 })).reason, "stale-or-duplicate")
  s.push(longSegment(0, { isFinal: false, revision: 4, text: "che" }))
  const commits = s.push(gap(0, { reason: "engine-failed" })).commits
  assert.deepEqual(commits.map((c) => [c.kind, c.reason, c.revision]), [["gap", "engine-failed", 5], ["gap", "overrun", 0]])
  assert.equal(s.push(gap(0)).reason, "stale-or-duplicate")
  assert.equal(s.push(gap(2, { startSample: 32001 })).reason, "invalid")
  assert.equal(s.push(gap(2, { endSample: 48001 })).reason, "invalid")
  for (const bad of [{ reason: "" }, { reason: "x".repeat(129) }, { reason: 7 }, { startSample: 48000 }, { segmentIndex: -1 }]) {
    assert.equal(s.push(gap(2, bad)).reason, "invalid")
  }
  s.push({ type: "error", recordingId: "long", reason: "network", recoverable: true, retryHint: "replay" })
  assert.equal(s.push(gap(2)).reason, "paused")
  assert.deepEqual(s.state().gaps.map((g) => [g.reason, g.recoverable]),
    [["engine-failed", false], ["overrun", false], ["network", true]])
  s.resume()
  assert.equal(s.push(gap(2)).commits.length, 1)
  assert.equal(s.finish().state, "completed")
  assert.equal(s.state().gaps.length, 2) // The two "overrun" ranges touch.
  assert.equal(s.state().gapSamples, 48000)
})

test("the gap list is bounded and the sample count is not", () => {
  const s = longSession(3000)
  for (let i = 0; i < 3000; i++) s.push(i % 2 ? longSegment(i) : gap(i))
  const done = s.finish()
  assert.equal(done.state, "completed")
  assert.equal(done.gaps.length, 1000)
  assert.equal(done.gapSamples, 1500 * 16000)
})

test("the producer's end completes, cancels or fails the session", () => {
  const end = (state, endSample = 16000) => ({ type: "end", recordingId: "long", state, endSample, segments: 1, gaps: 0 })
  const one = () => { const s = longSession(1); s.push(longSegment(0)); return s }

  let s = one()
  assert.deepEqual(s.push(end("completed")), { status: "accepted", commits: [] })
  assert.equal(s.state().state, "completed")
  assert.equal(s.push(end("cancelled")).reason, "terminal")

  s = one()
  s.push(end("cancelled"))
  assert.equal(s.state().state, "cancelled")
  assert.equal(s.state().finalText, "")

  s = one()
  s.push(end("failed", 32000))
  assert.equal(s.state().state, "failed")
  assert.equal(s.state().error.reason, "producer-failed")
  assert.equal(s.state().finalText, "check")
  assert.deepEqual([s.state().gaps[0].startSample, s.state().gaps[0].endSample], [16000, 32000])

  s = one() // The end names audio that never arrived.
  s.push(end("completed", 32000))
  assert.equal(s.state().state, "recoverable")
  assert.deepEqual(s.state().pendingTail, { startSample: 16000, endSample: 32000 })

  s = createLongAudioSession({ recordingId: "long" }) // Pressed and released at once.
  assert.equal(s.push(end("completed", 0)).status, "accepted")
  assert.equal(s.state().state, "completed")
  assert.equal(createLongAudioSession({ recordingId: "long" }).finish().state, "recoverable")

  s = one()
  for (const bad of [end("done"), end(undefined), end("completed", -1), { ...end("completed"), recordingId: "" }]) {
    assert.equal(s.push(bad).reason, "invalid")
  }
  assert.equal(s.push({ ...end("completed"), recordingId: "other" }).reason, "recording-mismatch")
  assert.equal(s.state().state, "recording")
})

test("a producer that goes on says so, after an error and in a new process", () => {
  const fault = { type: "error", recordingId: "long", reason: "storage-failed", recoverable: true, retryHint: "wait" }
  const resume = { type: "resume", recordingId: "long" }
  const end = { type: "end", recordingId: "long", state: "completed", endSample: 32000 }

  let s = longSession(2)
  s.push(longSegment(0))
  s.push(fault)
  assert.equal(s.push(longSegment(1)).reason, "paused")
  const paused = s.state()
  for (const endSample of [32000, 64000]) {
    assert.deepEqual(s.push({ ...end, endSample }), { status: "ignored", reason: "paused" }) // Not accepted: nothing ended.
    assert.deepEqual(s.state(), paused) // It had moved the end of the input, so the recording could not complete.
  }
  assert.equal(paused.state, "recoverable")
  assert.deepEqual(s.push(JSON.stringify(resume)), { status: "accepted", commits: [] })
  assert.deepEqual([s.state().state, s.state().error], ["recording", null])
  assert.equal(s.push(longSegment(1)).commits.length, 1)
  assert.equal(s.push(end).status, "accepted")
  assert.equal(s.state().state, "completed")
  assert.equal(s.push(resume).reason, "terminal")

  s = longSession(2)
  s.push(longSegment(0, { isFinal: false, revision: 9 }))
  assert.equal(s.push(longSegment(0, { revision: 3 })).reason, "stale-or-duplicate")
  s.push(resume)
  assert.equal(s.state().partialText, "")
  assert.equal(s.push(longSegment(0, { revision: 3 })).commits.length, 1)
  assert.equal(s.push(longSegment(0, { revision: 10 })).reason, "stale-or-duplicate") // A commit stays.
  assert.equal(s.push({ type: "resume", recordingId: "other" }).reason, "recording-mismatch")
  assert.equal(s.push({ type: "resume" }).reason, "invalid")

  s.push({ ...fault, recoverable: false })
  assert.equal(s.push(resume).reason, "terminal")
  assert.equal(s.state().state, "failed")
})

test("valid optional fields arrive, bad ones never cost a final", () => {
  const extras = { kind: "speech", stableText: "ch", language: "zh", forced: true, revised: false, levelDbfs: -51.5,
    words: [{ text: "check", startSample: 100, endSample: 9000 }] }
  const s = longSession(3)
  assert.deepEqual(s.push(JSON.stringify(longSegment(0, { ...extras, revision: 1, isFinal: false, unknown: 1 }))).commits, [])
  assert.equal(s.state().stableText, "ch")
  assert.deepEqual(s.push(longSegment(0, { ...extras, revision: 2, unknown: 1 })).commits,
    [longSegment(0, { ...extras, revision: 2 })])
  assert.equal(s.state().stableText, "")

  const revoked = Proxy.revocable([], {})
  revoked.revoke()
  const bad = { kind: "music", stableText: "other", language: "", forced: 1, revised: "no", levelDbfs: NaN, reason: "no gap", words: [
    { text: "check", startSample: 2, endSample: 1 }] }
  const accessor = Object.defineProperty(longSegment(1, { ...bad }), "language", { get() { throw Error("getter") } })
  for (const event of [longSegment(1, bad), longSegment(1, { kind: "gap", reason: "overrun" }), longSegment(1, { ...bad, words: revoked.proxy }),
    longSegment(1, { words: Array(2049).fill({ text: "a", startSample: 0, endSample: 1 }) }),
    longSegment(1, { words: [null] }), longSegment(1, { words: [{ text: "a".repeat(257), startSample: 0, endSample: 1 }] }), accessor]) {
    const copy = longSession(2)
    copy.push(longSegment(0))
    assert.deepEqual(copy.push(event).commits, [longSegment(1)])
  }
  const longest = Array.from({ length: 2048 }, (_, i) => ({ text: "a", startSample: i, endSample: i }))
  assert.equal(s.push(longSegment(1, { words: longest })).commits[0].words.length, 2048)
})

test("words come from the first 2,048 own elements only", () => {
  const word = { text: "a", startSample: 0, endSample: 1 }
  const endless = Object.assign([word], { *[Symbol.iterator]() { for (let i = 0; i < 5000; i++) yield word } })
  assert.deepEqual(longSession(1).push(longSegment(0, { words: endless })).commits, [longSegment(0, { words: [word] })])

  let reads = 0
  const growing = new Proxy([word], { get: (target, key) => key === "length" && reads++ ? 1e9 : target[key] })
  assert.deepEqual(longSession(1).push(longSegment(0, { words: growing })).commits, [longSegment(0, { words: [word] })])

  let ran = false
  const getter = Object.defineProperty([word], "0", { get() { ran = true; return word } })
  assert.deepEqual(longSession(1).push(longSegment(0, { words: getter })).commits, [longSegment(0)])
  assert.equal(ran, false)
  assert.deepEqual(longSession(1).push(longSegment(0, { words: [, word] })).commits, [longSegment(0)])
})

test("a host restores a session from the commits it stored", () => {
  const live = longSession(4)
  live.push(longSegment(0, { kind: "speech", language: "en" }))
  live.push(gap(1))
  const journal = [
    { type: "journal", version: 1, recordingId: "long", sampleRate: 16000, crc32: "00000000" },
    longSegment(0, { kind: "speech", forced: false, revised: false, crc32: "00000000" }), gap(1, { crc32: "00000000" }),
  ].map((line) => JSON.stringify(line))
  const own = [longSegment(0), { ...longSegment(1), text: "", kind: "gap", reason: "overrun" }] // From push().commits.
  for (const stored of [journal, own]) {
    const restored = createLongAudioSession({ recordingId: "long" })
    for (const line of stored) {
      const event = typeof line === "string" ? JSON.parse(line) : line
      if (event.type === "journal") continue
      restored.push({ type: "input", recordingId: "long", endSample: event.endSample })
      assert.equal(restored.push(event).commits.length, 1)
    }
    const { finalText, gaps, retryFromSample, segmentIndex } = restored.state()
    assert.deepEqual({ finalText, gaps, retryFromSample, segmentIndex },
      { finalText: "check", gaps: live.state().gaps, retryFromSample: 32000, segmentIndex: 2 })
    restored.push({ type: "input", recordingId: "long", endSample: 48000 })
    restored.push(longSegment(2))
    assert.equal(restored.finish().state, "completed")
  }
})

test("finals join like the Python runtime", () => {
  assert.equal(joinTranscript(["我们明天", "再讨论", "", "open source", "项目。", "ok"]), "我们明天再讨论 open source 项目。 ok")
  // Every character, at the end and at the start of a part. Some engines fail only above U+FFFF.
  const wide = [[0x3000, 0x30ff], [0x3400, 0x4dbf], [0x4e00, 0x9fff], [0xf900, 0xfaff], [0xff00, 0xffef], [0x20000, 0x3ffff]]
  for (let point = 1; point < 0x40100; point++) {
    if (point >= 0xd800 && point < 0xe000) continue
    const char = String.fromCodePoint(point)
    const space = wide.some(([low, high]) => point >= low && point <= high) ? "" : " "
    if (joinTranscript(["我" + char, "我"]) !== "我" + char + space + "我") assert.fail(`end ${point.toString(16)}`)
    if (joinTranscript(["我", char + "我"]) !== "我" + space + char + "我") assert.fail(`start ${point.toString(16)}`)
  }
  const alphabet = [..."aZ9 .。，！　のカー我们㐀龥豈Ａ￥𠀀𫝀한글éя😀\u2fff\u3100\u33ff\u4dc0\ua000\ufb00\ufff0"]
  const pick = lehmer(7)
  const joined = Array.from({ length: 500 }, () => joinTranscript(Array.from({ length: pick(6) }, () =>
    Array.from({ length: pick(4) }, () => alphabet[pick(alphabet.length)]).join(""))))
  // The digest of join_transcript in local_voice_runtime/contracts.py on the same 500 inputs.
  assert.equal(createHash("sha256").update(joined.join("\n")).digest("hex"), "a75ec150f21ba3c0951292fe3d51acb8eb41bf7b930e0d9394c52497c967cbf9")

  const s = longSession(3)
  for (const [i, text] of ["我们明天", "再讨论", "ok"].entries()) s.push(longSegment(i, { text }))
  assert.equal(s.finish().finalText, "我们明天再讨论 ok")
})

// The 0.1.0 build. A shallow clone does not have it; CI fetches the whole history.
const BASELINE = "63d456aac28a8795c0b2a7e34dbd5b881a942fc7"
function baseline() {
  try {
    const source = execFileSync("git", ["show", `${BASELINE}:dist/index.js`],
      { cwd: import.meta.dirname, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], maxBuffer: 2 ** 24 })
    return import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`)
  } catch (error) {
    if (process.env.CI) throw error
    return null
  }
}

/** Mostly valid traffic with loss, reorder, replays, stale revisions, faults and lifecycle calls. */
function randomStream(pick, gaps) {
  const words = ["check", "", "a b", "明天", "再说。", "ok"]
  const calls = []
  let end = 0
  const ranges = Array.from({ length: 1 + pick(8) }, (_, segmentIndex) => {
    const startSample = end
    end += 1 + pick(3)
    return { segmentIndex, startSample, endSample: end }
  })
  let input = 0
  for (let step = 0, at = 0; step < 24; step++) {
    const range = ranges[pick(5) ? Math.min(at, ranges.length - 1) : pick(ranges.length)]
    const tag = { recordingId: pick(40) ? "long" : "other" }
    const kind = pick(20)
    if (kind < 5) calls.push(["push", { type: "input", ...tag, endSample: input = pick(9) ? Math.min(end, input + pick(4)) : pick(end + 2) }])
    else if (kind < 16) {
      const isFinal = pick(3) > 0
      const shift = pick(25) ? 0 : 1
      if (input < range.endSample && pick(6)) calls.push(["push", { type: "input", ...tag, endSample: input = range.endSample }])
      if (gaps && range.segmentIndex % 3 === 1) calls.push(["push", { type: "gap", ...tag, ...range, reason: "overrun" }])
      else calls.push(["push", { type: "transcript", ...tag, ...range, startSample: range.startSample + shift, revision: pick(4), isFinal,
        text: words[pick(words.length)] }])
      if (isFinal) at++
    } else if (kind === 16) calls.push(["push", { type: "error", ...tag, reason: "network", retryHint: "replay", recoverable: pick(6) > 0 }])
    else if (kind === 17) calls.push(["push", [null, "{", { type: "transcript" }, 7][pick(4)]])
    else calls.push([pick(9) ? "resume" : pick(2) ? "finish" : "cancel"])
  }
  calls.push(["finish"])
  return calls
}

test("5,000 random streams: same results as 0.1.0", async (t) => {
  const old = await baseline()
  if (!old) return t.skip("needs the full Git history")
  const pick = lehmer(20261223)
  const seen = { completed: 0, recoverable: 0, failed: 0, cancelled: 0 }
  let commits = 0
  for (let run = 0; run < 5000; run++) {
    const options = { recordingId: "long", maxSegments: 1 + pick(4) }
    const [a, b] = [old.createLongAudioSession(options), createLongAudioSession(options)]
    const finals = []
    for (const [method, event] of randomStream(pick, false)) {
      const [before, after] = [a[method](event), b[method](event)]
      if (method === "push") {
        assert.deepEqual(after, before)
        for (const commit of after.commits ?? []) finals.push(commit.text)
      }
      const { stableText, gapSamples, finalText, ...rest } = b.state()
      const { finalText: spaced, ...expected } = a.state()
      assert.deepEqual(rest, expected)
      assert.equal(stableText, "")
      assert.equal(gapSamples, 0)
      // The only intended change: no space between two CJK characters.
      assert.equal(finalText, rest.state === "cancelled" ? "" : joinTranscript(finals))
      assert.equal(spaced, rest.state === "cancelled" ? "" : finals.filter(Boolean).join(" "))
    }
    seen[b.state().state]++
    commits += finals.length
  }
  assert.ok(commits > 5000 && Object.values(seen).every((count) => count > 50), JSON.stringify({ commits, seen }))
})

test("0.1.0 never calls a recording with a gap complete", async (t) => {
  const old = await baseline()
  if (!old) return t.skip("needs the full Git history")
  const pick = lehmer(99)
  let completed = 0
  for (let run = 0; run < 2000; run++) {
    const [a, b] = [old.createLongAudioSession({ recordingId: "long" }), createLongAudioSession({ recordingId: "long" })]
    let gapSamples = 0
    for (const [method, event] of randomStream(pick, true)) {
      a[method](event)
      b[method](event)
      gapSamples = b.state().gapSamples
      const { startSample, endSample } = b.state().pendingTail
      assert.ok(startSample <= endSample)
    }
    if (b.state().state !== "completed" || !gapSamples) continue
    completed++
    assert.notEqual(a.state().state, "completed")
  }
  assert.ok(completed > 50, String(completed))
})

test("an end waits for the finals that it overtook", () => {
  const end = (state, segments = 3) => ({ type: "end", recordingId: "long", state, endSample: 48000, segments, gaps: 1 })
  const texts = ({ commits }) => commits.map((commit) => commit.text)
  const last = { completed: "check check", cancelled: "", failed: "check check" }
  for (const state of ["completed", "cancelled", "failed"]) {
    for (const order of [[0, 1, 2], [2, 1, 0], [1, 2, 0]]) {
      for (let before = 0; before <= 3; before++) { // How many of them arrive before the end.
        const s = longSession(3)
        const seen = []
        for (const [at, index] of order.entries()) {
          if (at === before) {
            assert.deepEqual(s.push(end(state)), { status: "accepted", commits: [] })
            assert.deepEqual([s.state().state, s.state().error], ["recording", null])
          }
          seen.push(...texts(s.push(index === 1 ? gap(1) : longSegment(index))))
        }
        if (before === 3) s.push(end(state))
        assert.deepEqual(seen, ["check", "", "check"])
        assert.deepEqual([s.state().state, s.state().finalText], [state, last[state]])
        assert.equal(s.push(end(state)).reason, "terminal")
      }
    }
  }

  for (const state of ["completed", "cancelled", "failed"]) { // A final that never comes is named, not hidden.
    const s = longSession(3)
    s.push(longSegment(0))
    s.push(end(state))
    s.push(longSegment(2))
    const { state: now, segmentIndex, retryFromSample, error } = s.finish()
    assert.deepEqual([now, segmentIndex, retryFromSample, error.reason], ["recoverable", 1, 16000, "missing-final"])
    s.resume() // The end still counts after the replay.
    assert.deepEqual([...texts(s.push(gap(1))), ...texts(s.push(longSegment(2)))], ["", "check"])
    assert.equal(s.state().state, state)
  }

  let s = longSession(3) // In a pause the finals are refused, so the end waits for the replay.
  s.push(longSegment(0))
  s.push({ type: "error", recordingId: "long", reason: "network", recoverable: true, retryHint: "replay" })
  assert.equal(s.push(end("cancelled")).status, "accepted")
  assert.equal(s.state().state, "recoverable")
  s.push({ type: "resume", recordingId: "long" })
  s.push(gap(1))
  assert.deepEqual(texts(s.push(longSegment(2))), ["check"])
  assert.equal(s.state().state, "cancelled")

  s = longSession(3)
  s.push(end("completed"))
  assert.equal(s.cancel().state, "cancelled") // The host does not have to wait.

  for (const segments of [undefined, null, -1, 1.5, "3", NaN]) { // No usable count: the end acts at once, as before.
    const states = ["completed", "cancelled", "failed"].map((state) => {
      const s = longSession(3)
      s.push(longSegment(0))
      assert.equal(s.push({ ...end(state), segments }).status, "accepted")
      return s.state().state
    })
    assert.deepEqual(states, ["recoverable", "cancelled", "failed"])
  }
})

test("a session continues at a stored cursor", () => {
  const options = { recordingId: "long", maxSegments: 4 }
  const events = Array.from({ length: 5003 }, (_, i) => i === 5001 ? gap(i) : longSegment(i))
  const end = { type: "end", recordingId: "long", state: "completed", endSample: 5003 * 16000, segments: 5003, gaps: 1 }
  const whole = createLongAudioSession({ ...options, collectText: false })
  const rest = createLongAudioSession({ ...options, startIndex: 5000, startSample: 5000 * 16000 })
  assert.deepEqual(rest.state().confirmedRange, { startSample: 0, endSample: 5000 * 16000 })
  assert.deepEqual([rest.state().segmentIndex, rest.state().retryFromSample, rest.state().elapsedMs], [5000, 5000 * 16000, 5000 * 1000])
  for (const [i, event] of events.entries()) {
    const input = { type: "input", recordingId: "long", endSample: event.endSample }
    whole.push(input)
    const expected = whole.push(event)
    if (i === 10) assert.equal(rest.push(event).reason, "stale-or-duplicate") // A producer that repeats its journal.
    if (i < 5000) continue
    rest.push(input)
    assert.deepEqual(rest.push(event), expected)
  }
  const before = rest.state()
  assert.deepEqual({ ...before, finalText: "" }, whole.state())
  assert.equal(before.finalText, "check check") // Only what came after the cursor.
  rest.push(end)
  assert.equal(rest.state().state, "completed")

  const pruned = createLongAudioSession({ recordingId: "long" }) // Without the cursor it waits for index 0 for ever.
  pruned.push({ type: "input", recordingId: "long", endSample: 5001 * 16000 })
  assert.equal(pruned.push(longSegment(5000)).status, "backpressure")

  assert.equal(createLongAudioSession({ recordingId: "long", startIndex: 2, startSample: 32000 }).finish().state, "completed")
  for (const bad of [{ startIndex: 5 }, { startSample: 5 }, { startIndex: 5, startSample: 4 }, { startIndex: -1, startSample: 5 },
    { startIndex: 1.5, startSample: 5 }, { startIndex: NaN, startSample: 5 }, { startIndex: "1", startSample: 5 },
    { startIndex: 1, startSample: Infinity }, { startIndex: 1, startSample: 2 ** 53 }, { startIndex: null, startSample: 5 }]) {
    assert.throws(() => createLongAudioSession({ recordingId: "long", ...bad }), RangeError, JSON.stringify(bad))
  }
})

test("an event that is not accepted changes nothing", () => {
  const pick = lehmer(20261225)
  const refused = {}
  for (let run = 0; run < 2000; run++) {
    const s = createLongAudioSession({ recordingId: "long", maxSegments: 1 + pick(3) })
    for (const [method, event] of randomStream(pick, true)) {
      const events = [event]
      if (!pick(6)) events.push({ type: "end", recordingId: "long", state: "completed", endSample: pick(30) })
      if (!pick(9)) events.push({ type: "resume", recordingId: pick(3) ? "long" : "other" })
      for (const event of events) {
        const before = s.state()
        const { status, reason = status } = method === "push" ? s.push(event) : (s[method](), { status: "accepted" })
        if (status === "accepted") continue
        refused[reason] = (refused[reason] ?? 0) + 1
        assert.deepEqual(s.state(), before, reason)
      }
    }
  }
  assert.deepEqual(Object.keys(refused).sort(),
    ["backpressure", "invalid", "paused", "recording-mismatch", "stale-or-duplicate", "terminal"])
  assert.ok(Object.values(refused).every((count) => count > 50), JSON.stringify(refused))
})

test("strict hosts written for 0.1.0 and 0.2.0 compile", () => {
  const files = ["fixtures/consumer-0.1.0.mts", "fixtures/consumer-0.2.0.mts"]
  const flags = "--noEmit --strict --exactOptionalPropertyTypes --noUncheckedIndexedAccess --module nodenext --target es2022 --lib es2022"
  execFileSync(process.execPath, ["node_modules/typescript/bin/tsc", ...flags.split(" "), ...files],
    { cwd: import.meta.dirname, encoding: "utf8" })
})

test("negative zero becomes zero, as in the Python parser", () => {
  const event = { type: "transcript", segmentId: "s", text: "a", isFinal: true }
  for (const extra of [{}, { recordingId: "r" }, { timestamps: { startMs: -0, endMs: 1 } }]) {
    assert.ok(Object.is(parseVoiceStreamEvent(JSON.stringify({ ...event, ...extra }).replace("{", '{"revision":-0,')).revision, 0))
  }
  for (const event of [longSegment(0, { segmentIndex: -0, revision: -0, startSample: -0 }), gap(0, { segmentIndex: -0, startSample: -0 })]) {
    const [commit] = longSession(1).push(event).commits
    for (const key of ["segmentIndex", "revision", "startSample"]) assert.ok(Object.is(commit[key], 0), key)
  }
  const s = createLongAudioSession({ recordingId: "long" })
  for (const event of [{ type: "input", endSample: -0 }, { type: "end", state: "completed", endSample: -0 }]) {
    assert.equal(s.push({ recordingId: "long", ...event }).status, "accepted")
    const { inputRange, elapsedMs, pendingTail } = s.state()
    for (const value of [inputRange.endSample, elapsedMs, pendingTail.endSample]) assert.ok(Object.is(value, 0), event.type)
  }
  const [{ levelDbfs, words }] = longSession(1).push(longSegment(0, { levelDbfs: -0,
    words: [{ text: "a", startSample: -0, endSample: -0 }] })).commits
  for (const value of [levelDbfs, words[0].startSample, words[0].endSample]) assert.ok(Object.is(value, 0))
})

test("a descriptor cannot claim more for the default PocketSphinx than Python allows", () => {
  for (const provider of ["pocketsphinx", "pocketsphinx-en-us", "PocketSphinx_en_US", "pocketsphinx_en-us"]) {
    const claims = { provider, languages: ["en", "zh"], hotwords: true, timestamps: { status: "available" } }
    const { languages, ...rest } = probeVoiceProviderCapabilities(claims)
    const { languages: defaults, ...expected } = probeVoiceProviderCapabilities(null)
    assert.deepEqual(rest, expected)
    assert.deepEqual(languages, defaults)
    assert.deepEqual(probeVoiceProviderCapabilities(provider), probeVoiceProviderCapabilities(null))
  }
  assert.equal(probeVoiceProviderCapabilities({ provider: "my-pocketsphinx", hotwords: true }).hotwords.status, "available")
})
