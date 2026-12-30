import assert from "node:assert/strict"
import test from "node:test"
import { createHeadlessTranscriptConsumer, createLongAudioSession, joinTranscript } from "@phil8-li/open-local-voice-runtime"
import {
  createTranscriptDisplaySession as session, formatTranscriptDisplay as format, joinPunctuation, mapDisplayToRaw, mapRawToDisplay, toCodePointOffset, toUtf16Offset,
} from "@phil8-li/open-local-voice-runtime/display"

const continuous = parts => parts.map(text => ({ text, continuity: "continuous" }))
const range = (start, end) => ({ start, end })
const seed = 20261225
function generator() {
  let state = seed
  return limit => (state = state * 48271 % 2147483647) % limit
}

test("the new entry point takes real commits and confirmed segments without changing legacy output", () => {
  const recordingId = "synthetic"
  const long = createLongAudioSession({ recordingId })
  const headless = createHeadlessTranscriptConsumer({ recordingId })
  const parts = ["3", ".", "14"]
  const commits = []
  long.push({ type: "input", recordingId, endSample: 4800 })
  for (const [i, text] of parts.entries()) {
    const final = { type: "transcript", recordingId, revision: 0, text, isFinal: true }
    commits.push(...long.push({ ...final, segmentIndex: i, startSample: i * 1600, endSample: i * 1600 + 1600 }).commits)
    headless.push({ ...final, segmentId: String(i), timestamps: { startMs: i * 100, endMs: i * 100 + 100 } })
  }
  headless.stop()
  assert.deepEqual(format(commits), format(headless.confirmedSegments()))
  assert.equal(format(commits).displayText, "3.14")
  assert.equal(format(parts).displayText, "3 . 14")
  assert.equal(joinTranscript(parts), "3 . 14")
  assert.equal(long.finish().finalText, "3 . 14")
  assert.equal(headless.confirmedText(), "3 . 14")
})

function check(parts, expected, kind, candidates = [], options) {
  const result = format(parts, options)
  assert.equal(result.displayText, expected)
  assert.deepEqual(result.ambiguities.map(a => [a.kind, a.candidates]), kind ? [[kind, candidates]] : [])
  verify(result, parts.map(s => typeof s === "string" ? s : s.text))
}

test("runs merge only as a whole; unresolved arithmetic, punctuation and dates keep both readings", () => {
  check(continuous(["1", ",", "234", ".", "50"]), "1,234.50")
  check(continuous(["12", ":", "05"]), "12:05")
  check(continuous(["A", "-", "007"]), "A-007")
  check(continuous(["03", "-", "04"]), "03-04", "leading-zero-id-or-date", ["03-04", "03/04"])
  check(continuous(["10", "-", "3"]), "10 - 3", "id-vs-subtraction", ["10 - 3", "10-3"])
  check(continuous(["3.", "14"]), "3. 14", "decimal-vs-sentence-period", ["3. 14", "3.14"])
  check(continuous(["3", ".", "1", "4"]), "3 . 1 4", "numeric-adjacency", ["3 . 1 4", "3.14"])
  check(["１２", "３４"], "１２ ３４", "numeric-adjacency", ["１２ ３４", "１２３４"])
  check(["03", "-", "04"], "03 - 04", "missing-continuity", ["03 - 04", "03-04", "03/04"])
  check(["3", "，", "14"], "3 ， 14", "fullwidth-numeric-punctuation", ["3 ， 14", "3，14", "3,14"])
  check(continuous(["３", "．", "１４"]), "３．１４")
  check(continuous(["今天", "，", "继续"]), "今天，继续")
})

test("evidence priority: explicit boundaries, skipped gaps, indices, time gaps, overlap and forced cuts", () => {
  const left = { text: "3", startSample: 0, endSample: 1600, segmentIndex: 0 }
  const right = { text: ".14", startMs: 260, endMs: 400, segmentIndex: 1 }
  const border = (a, b, skipped = [], options) => {
    const result = format([{ ...left, ...a }, ...skipped, { ...right, ...b }], options)
    const evidence = result.spans.at(-1).continuity
    assert.equal(result.displayText, evidence === "continuous" ? "3.14" : "3 .14")
    return evidence
  }
  assert.equal(border({}, {}), "continuous")
  assert.equal(border({}, {}, [], { maxContinuousGapMs: 159 }), "boundary")
  assert.equal(border({ forced: true }, { startMs: 261 }), "boundary")
  assert.equal(border({ forced: false }, {}), "boundary")
  assert.equal(border({ forced: false }, { continuity: "continuous" }), "continuous")
  assert.equal(border({}, { startMs: 97 }), "unknown")
  assert.equal(border({}, { segmentIndex: 2 }), "unknown")
  assert.equal(border({}, { segmentIndex: 2 }, [{ text: "", segmentIndex: 1 }]), "continuous")
  assert.equal(border({}, { continuity: "continuous" }, [{ text: "", continuity: "unknown" }]), "unknown")
  assert.equal(border({}, { continuity: "continuous", recordingId: "other" }), "boundary")
  for (const kind of ["silence", "gap"]) {
    assert.equal(border({}, { continuity: "continuous" }, [{ text: "", kind }]), "boundary")
  }
  assert.equal(border({ forced: true }, { startMs: undefined }), "continuous")
  check([{ text: "12", forced: false }, ":05"], "12 :05", "time-gap-boundary", ["12 :05", "12:05"])
})

test("timestamps are observed, not inferred; malformed metadata never loses text", () => {
  const d = format([{ text: "a", startSample: 16, endSample: 32, startMs: 0, endMs: 0 },
    { text: "b", endMs: 8, startMs: 9, timestamps: { startMs: 7, endMs: 8 } },
    { text: "c", startMs: NaN, endMs: 0, segmentIndex: -1 }, { text: "", endSample: 2 }])
  assert.equal(d.timestampStatus, "partial")
  assert.deepEqual(d.spans.map(s => s.timeRange), [{ startMs: 1, endMs: 2 }, { startMs: 7, endMs: 8 }, null, null])
  assert.deepEqual(d.spans.map(s => s.locatable), [true, true, false, false])
  assert.equal(d.spans[2].sourceSegmentId, "#2")
  assert.equal(format(["", { text: "x", startMs: 0, endMs: 0 }]).timestampStatus, "complete")
  assert.equal(format([]).timestampStatus, "missing")
  assert.equal(format(["\ud800", "\udc00"]).rawText, "��")
  for (const value of [-1, NaN, Infinity, "0"]) assert.throws(() => format([], { maxContinuousGapMs: value }), RangeError)
  assert.throws(() => format([], { locale: "invalid" }), RangeError)
  assert.throws(() => format([{ text: 3 }]), TypeError)
})

function verify(result, chunks) {
  const { rawText, displayText, spans, ambiguities } = result
  assert.equal(rawText, chunks.join(""))
  assert.equal(displayText.replace(/\s/gu, ""), rawText.replace(/\s/gu, ""))
  assert.equal(spans.length, chunks.length)
  let pos = 0
  for (const [i, span] of spans.entries()) {
    assert.equal(span.index, i)
    const { raw, display } = span
    assert.equal(rawText.slice(raw.start, raw.end), chunks[i])
    assert.equal(displayText.slice(display.start, display.end), chunks[i])
    const sep = displayText.slice(pos, display.start)
    assert.ok(sep === "" || sep === " ")
    if (chunks[i] && /[0-9０-９]/u.test(rawText.charAt(raw.start - 1)) && /^[0-9０-９]/u.test(chunks[i])) assert.equal(sep, " ")
    pos = display.end
    if (!chunks[i]) continue
    const expected = { raw, display, sourceIndexes: [i], sourceSegmentIds: [span.sourceSegmentId] }
    assert.deepEqual(mapRawToDisplay(result, raw.start, raw.end), expected)
    assert.deepEqual(mapDisplayToRaw(result, display.start, display.end), expected)
  }
  assert.equal(pos, displayText.length)
  for (const a of ambiguities) {
    assert.equal(a.rawText, rawText.slice(a.rawRange.start, a.rawRange.end))
    assert.equal(a.displayText, displayText.slice(a.displayRange.start, a.displayRange.end))
    assert.equal(a.candidates[0], a.displayText)
    assert.ok(a.candidates.length >= 2)
    assert.equal(new Set(a.candidates).size, a.candidates.length)
    const mapping = mapDisplayToRaw(result, a.displayRange.start, a.displayRange.end)
    assert.deepEqual(mapping, mapRawToDisplay(result, a.rawRange.start, a.rawRange.end))
    assert.deepEqual(mapping.sourceIndexes, a.sourceIndexes)
    assert.deepEqual(mapping.sourceSegmentIds, a.sourceSegmentIds)
  }
}

test("UTF-16 ranges snap out of pairs, trim inserted spaces and round-trip every substring", () => {
  const d = format(continuous(["版本", "3", ".", "14", "", "🚀"]))
  assert.equal(d.displayText, "版本 3.14 🚀")
  check(["𠀀", "𠀀"], "𠀀𠀀")
  assert.deepEqual(mapRawToDisplay(d, 7, 7).raw, range(6, 6))
  assert.deepEqual(mapRawToDisplay(d, 7, 8).display, range(8, 10))
  assert.deepEqual(mapDisplayToRaw(d, 9, 9).display, range(8, 8))
  assert.deepEqual(mapDisplayToRaw(d, 7, 8), { raw: range(6, 6), display: range(7, 8), sourceIndexes: [], sourceSegmentIds: [] })
  assert.deepEqual(mapDisplayToRaw(d, 2, 8).display, range(3, 7))
  assert.equal(toCodePointOffset(d.rawText, 7), 6)
  assert.equal(toUtf16Offset(d.rawText, 7), 8)
  for (let i = 0; i <= 7; i++) {
    const start = toUtf16Offset(d.rawText, i)
    assert.equal(toCodePointOffset(d.rawText, start), i)
    for (let j = i + 1; j <= 7; j++) {
      const end = toUtf16Offset(d.rawText, j)
      const mapped = mapRawToDisplay(d, start, end)
      assert.deepEqual(mapDisplayToRaw(d, mapped.display.start, mapped.display.end).raw, range(start, end))
    }
  }
  for (const bad of [-1, 1.1, NaN, 11]) {
    assert.throws(() => mapRawToDisplay(d, 0, bad), RangeError)
    assert.throws(() => mapDisplayToRaw(d, bad, bad), RangeError)
    assert.throws(() => toCodePointOffset(d.rawText, bad), RangeError)
    assert.throws(() => toUtf16Offset(d.rawText, bad), RangeError)
  }
  assert.throws(() => mapDisplayToRaw(d, 2, 1), RangeError)
})

const alphabet = ["", " ", "1", "02", "3", "10.", ",", ".", ":", "/", "-", "A", "v", "第", "月", "件", "。", "，", "𠀀", "🚀", "１２", "４", "Ａ", "．", "％", "－"]
test(`seed=${seed}: lossless borders, digit safety, legacy differential, distinct candidates and bidirectional maps`, () => {
  const pick = generator()
  for (let i = 0; i < 5000; i++) {
    const parts = Array.from({ length: pick(10) }, () => alphabet[pick(alphabet.length)])
    const plain = format(parts)
    if (!/[０-９Ａ-Ｚａ-ｚ]/u.test(plain.rawText)) assert.equal(plain.displayText, joinTranscript(parts))
    verify(plain, parts)
    verify(format(continuous(parts)), parts)
  }
})

// Each | is a segment border. The second column is evidence, or a locale with continuous evidence.
const golden = [
  ["3|.|14", "continuous", "3.14"],
  ["3|.14", "continuous", "3.14"],
  ["3.|14", "continuous", "3. 14", "decimal-vs-sentence-period", ["3. 14", "3.14"]],
  ["0|.|005", "continuous", "0.005"],
  ["1|,|234|.|50", "continuous", "1,234.50"],
  ["1|,|234", "continuous", "1,234"],
  ["3|,|14", "continuous", "3 , 14", "numeric-adjacency", ["3 , 14", "3,14"]],
  ["1,|23", "continuous", "1, 23"],
  ["2|.|50|%", "continuous", "2.50%"],
  ["A|-|007", "continuous", "A-007"],
  ["RX|-|0042", "continuous", "RX-0042"],
  ["B|-|102", "continuous", "B - 102", "id-vs-subtraction", ["B - 102", "B-102"]],
  ["x|-|1", "continuous", "x - 1", "id-vs-subtraction", ["x - 1", "x-1"]],
  ["03|-|04", "continuous", "03-04", "leading-zero-id-or-date", ["03-04", "03/04"]],
  ["03-04", "continuous", "03-04", "leading-zero-id-or-date", ["03-04", "03/04"]],
  ["001|-|002", "continuous", "001-002"],
  ["10|-|3", "continuous", "10 - 3", "id-vs-subtraction", ["10 - 3", "10-3"]],
  ["10-3", "continuous", "10-3", "id-vs-subtraction", ["10-3", "10 - 3"]],
  ["-|42.75", "continuous", "- 42.75", "id-vs-subtraction", ["- 42.75", "-42.75"]],
  ["-42.75", "continuous", "-42.75"],
  ["12|:|05", "continuous", "12:05"],
  ["12:|05", "continuous", "12: 05", "numeric-adjacency", ["12: 05", "12:05"]],
  ["08|:|30|:|15", "continuous", "08:30:15"],
  ["2026|-|12|-|25", "continuous", "2026-12-25"],
  ["2026|/|12|/|25", "continuous", "2026/12/25"],
  ["2026|年|12|月|25|日", "continuous", "2026年12月25日"],
  ["12|34", "continuous", "12 34", "numeric-adjacency", ["12 34", "1234"]],
  ["3|.|1|4", "continuous", "3 . 1 4", "numeric-adjacency", ["3 . 1 4", "3.14"]],
  ["１２|３４", "continuous", "１２ ３４", "numeric-adjacency", ["１２ ３４", "１２３４"]],
  ["3|。|14", "continuous", "3 。 14", "decimal-vs-sentence-period", ["3 。 14", "3。14", "3.14"]],
  ["3|。|14", "zh", "3。14", "decimal-vs-sentence-period", ["3。14", "3.14"]],
  ["3|。|14", "en", "3。14", "decimal-vs-sentence-period", ["3。14", "3.14"]],
  ["第3。14条", "continuous", "第3。14条", "decimal-vs-sentence-period", ["3。14", "3.14"]],
  ["第|1|2|章", "continuous", "第 1 2 章", "numeric-adjacency", ["1 2", "12"]],
  ["第|12|页", "continuous", "第12页"],
  ["一共|12|件", "continuous", "一共12件"],
  ["温度|25|左右", "continuous", "温度 25 左右"],
  ["温度|25|左右", "zh", "温度25左右"],
  ["16|kHz", "continuous", "16 kHz"],
  ["20|°C", "continuous", "20 °C"],
  ["v|2", "continuous", "v2"],
  ["5|v|2", "continuous", "5 v 2"],
  ["v|2|.|1", "continuous", "v2.1"],
  ["３|．|１４", "continuous", "３．１４"],
  ["3|．|14", "continuous", "3．14"],
  ["１２|：|０５", "continuous", "１２：０５"],
  ["Ａ|－|００７", "continuous", "Ａ－００７"],
  ["２|．|５０|％", "continuous", "２．５０％"],
  ["１|，|２３４|．|５０", "continuous", "１，２３４．５０"],
  ["１，２", "continuous", "１，２", "fullwidth-numeric-punctuation", ["１，２", "１,２"]],
  ["3|，|14", "continuous", "3 ， 14", "fullwidth-numeric-punctuation", ["3 ， 14", "3，14", "3,14"]],
  ["Step|3|.|Next", "continuous", "Step 3 . Next"],
  ["Step|3|.|Next", "zh", "Step 3. Next"],
  ["Step|3|.|Next", "en", "Step 3. Next"],
  ["今天|，|继续", "continuous", "今天，继续"],
  ["今天|，|Hello|,|world", "continuous", "今天， Hello , world"],
  ["今天|，|Hello|,|world", "zh", "今天，Hello, world"],
  ["今天|，|Hello|,|world", "en", "今天，Hello, world"],
  ["costs|.5", "continuous", "costs .5"],
  ["版本|3|.|14|🚀", "continuous", "版本 3.14 🚀"],
  ["版本|3|.|14|🚀", "zh", "版本3.14 🚀"],
  ["运行|Node|24|测试", "continuous", "运行 Node 24 测试"],
  ["well|-|known", "continuous", "well - known"],
  ["3|.|14", "unknown", "3 . 14", "missing-continuity", ["3 . 14", "3.14"]],
  ["3|.|14", "boundary", "3 . 14", "time-gap-boundary", ["3 . 14", "3.14"]],
  ["12|:05", "unknown", "12 :05", "missing-continuity", ["12 :05", "12:05"]],
  ["12|:05", "boundary", "12 :05", "time-gap-boundary", ["12 :05", "12:05"]],
  ["3.|14", "unknown", "3. 14", "decimal-vs-sentence-period", ["3. 14", "3.14"]],
  ["3.|14", "boundary", "3. 14", "decimal-vs-sentence-period", ["3. 14", "3.14"]],
  ["12|34", "unknown", "12 34", "numeric-adjacency", ["12 34", "1234"]],
  ["12|34", "boundary", "12 34", "numeric-adjacency", ["12 34", "1234"]],
  ["１２|３４", "unknown", "１２ ３４", "numeric-adjacency", ["１２ ３４", "１２３４"]],
  ["１２|３４", "boundary", "１２ ３４", "numeric-adjacency", ["１２ ３４", "１２３４"]],
  ["３|．|１４", "unknown", "３ ． １４", "missing-continuity", ["３ ． １４", "３．１４"]],
  ["３|．|１４", "boundary", "３ ． １４", "time-gap-boundary", ["３ ． １４", "３．１４"]],
  ["03|-|04", "unknown", "03 - 04", "missing-continuity", ["03 - 04", "03-04", "03/04"]],
  ["03|-|04", "boundary", "03 - 04", "time-gap-boundary", ["03 - 04", "03-04", "03/04"]],
  ["第|12|页", "unknown", "第 12 页"],
  ["第|12|页", "boundary", "第 12 页"],
  ["今天|，|继续", "unknown", "今天，继续"],
  ["今天|，|继续", "boundary", "今天，继续"],
]

test("golden cases: preserve, zh, en, unknown and boundary", () => {
  for (const [input, mode, expected, kind, candidates] of golden) {
    const locale = mode === "zh" || mode === "en" ? mode : "preserve"
    const continuity = locale === "preserve" ? mode : "continuous"
    check(input.split("|").map(text => ({ text, continuity })), expected, kind, candidates, { locale })
  }
  for (const locale of ["preserve", "zh", "en"]) {
    check(continuous(["👨", "‍", "👩", "‍👧", "‍👦"]), "👨‍👩‍👧‍👦", undefined, [], { locale })
    check(continuous(["e", "\u0301", "👍", "🏽"]), "é 👍🏽", undefined, [], { locale })
    check(continuous(["15", "点", "05", "分"]), "15点05分", undefined, [], { locale })
  }
})

test("the checks catch a changed digit, hidden merge, bad mapping, and missing alternatives", () => {
  const parts = ["3", "14", "🚀"]
  for (const corrupt of [
    d => { d.displayText = "3 15 🚀" },
    d => { d.displayText = "314 🚀"; d.spans[1].display = range(1, 3) },
    d => { d.spans[2].raw.start++ },
    d => { d.ambiguities[0].sourceIndexes = [0] },
    d => { d.ambiguities[0].candidates.pop() },
  ]) {
    const d = format(parts)
    corrupt(d)
    assert.throws(() => verify(d, parts), assert.AssertionError)
  }
})

const event = (segmentIndex, text, extra = {}) => ({ type: "transcript", segmentIndex, text, revision: 0, isFinal: true, ...extra })
const interim = (segmentIndex, text, revision = 0) => event(segmentIndex, text, { isFinal: false, revision })

test("partials do not edit committed separators; stale revisions and repeated finals never commit twice", () => {
  const s = session()
  s.push(event(0, "3"))
  s.push(event(1, ".", { continuity: "continuous" }))
  const before = s.state().committed
  assert.equal(before.displayText, "3 .")
  s.push({ ...interim(2, "1"), continuity: "continuous" })
  assert.deepEqual(s.state().committed, before)
  assert.equal(s.state().partial.displayText, " 1")
  s.push(interim(3, "x"))
  s.push(interim(2, "14", 1))
  assert.equal(s.push(interim(2, "old", 1)).reason, "stale-or-duplicate")
  assert.equal(s.state().partial.rawText, "14x")
  const final = event(2, "14", { revision: 2, continuity: "continuous" })
  s.push(final)
  assert.equal(s.state().partial.rawText, "x")
  assert.equal(s.state().committed.displayText, "3.14")
  for (const replay of [final, interim(2, "old", 4), event(2, "5", { revision: 90 })]) {
    assert.equal(s.push(replay).reason, "stale-or-duplicate")
  }
  assert.equal(s.state().commits, 3)
  assert.equal(s.push({ type: "end" }).settled.displayText, "3.14")
  assert.equal(s.state().droppedPartials, 1)
  assert.equal(s.push(event(3, "x")).reason, "terminal")
})

test("index window, earlier end, replay after pause and explicit gap", () => {
  const s = session({ maxSegments: 2, startIndex: 4 })
  const initial = s.state()
  assert.deepEqual(s.push(event(6, "late")), { status: "backpressure", segmentIndex: 4, maxSegments: 2 })
  assert.deepEqual(s.state(), initial)
  s.push(event(5, "early"))
  assert.equal(s.push(interim(5, "late", 3)).reason, "stale-or-duplicate")
  s.push(interim(4, "3", 8))
  s.push({ type: "error", recoverable: true })
  assert.equal(s.state().droppedPartials, 2)
  assert.equal(s.push(event(4, "3")).reason, "paused")
  assert.equal(s.push({ type: "end" }).reason, "paused")
  s.push({ type: "resume" })
  s.push(event(4, "3"))
  s.push(interim(5, "old", 10))
  s.push({ type: "end", state: "completed", segments: 7 })
  s.push(event(6, ".14", { continuity: "continuous" }))
  assert.equal(s.state().status, "recording")
  const final = s.push({ type: "gap", segmentIndex: 5 })
  assert.equal(final.settled.displayText, "3 .14")
  assert.equal(final.settled.ambiguities[0].kind, "time-gap-boundary")
  const state = s.state()
  assert.equal(state.commits, 3)
  assert.equal(state.gaps, 1)
  assert.equal(state.status, "completed")
  assert.equal(state.committed.timestampStatus, "missing")
})

test("recording binding and ID keys isolate streams; cancel/revoke do not erase unless requested", () => {
  for (const stop of ["cancel", "revoke"]) {
    const s = session({ maxSegments: 1 })
    const final = { type: "transcript", recordingId: "new", segmentId: "a", text: "hi", revision: 1, isFinal: true }
    const partial = { ...final, revision: 0, isFinal: false }
    s.push(partial)
    assert.equal(s.push({ ...partial, segmentId: "b" }).status, "backpressure")
    assert.equal(s.push(final).status, "accepted")
    assert.equal(s.push({ ...final, revision: 10 }).reason, "stale-or-duplicate")
    s.push({ ...partial, segmentId: "b" })
    const before = s.state()
    assert.equal(before.recordingId, "new")
    for (const e of [{ ...final, recordingId: "old" }, { type: "end" }, { type: "error", recordingId: "old" }]) {
      assert.equal(s.push(e).reason, "recording-mismatch")
      assert.deepEqual(s.state(), before)
    }
    assert.equal(s.push(event(1, "wrong key", { recordingId: "new" })).reason, "invalid")
    assert.equal(s[stop]().rawText, "hi")
    assert.equal(s.state().partial, null)
    assert.equal(s.state().committed.rawText, "hi")
    assert.equal(s[stop](), null)
    const other = session({ recordingId: "new" })
    other.push(final)
    assert.equal(other[stop]({ discardCommitted: true }), null)
    assert.equal(other.state().committed.rawText, "")
  }
})

test("malformed events cannot poison later commits; snapshots and returned chunks are isolated", () => {
  const s = session()
  const initial = s.state()
  for (const e of [null, {}, event(-1, "x"), event(0, "x", { revision: -1 }), event(0, 1),
    event(0, "x", { isFinal: 1 }), { type: "end", state: "other" }, { type: "gap" }]) {
    assert.equal(s.push(e).reason, "invalid")
    assert.deepEqual(s.state(), initial)
  }
  const result = s.push(event(0, "好", { startMs: 0, endMs: 9 }))
  result.settled.spans[0].timeRange.startMs = 42
  s.state().committed.spans[0].raw.end = 99
  assert.equal(s.state().committed.spans[0].timeRange.startMs, 0)
  assert.equal(s.state().committed.spans[0].raw.end, 1)
  assert.equal(s.push(event(1, "y", { recordingId: "late" })).reason, "recording-mismatch")
  s.push({ type: "error" })
  assert.equal(s.state().status, "failed")
  assert.equal(s.state().committed.rawText, "好")
})

test("stream timestamps use real evidence and malformed times never erase text", () => {
  const s = session()
  s.push(event(0, "12", { timestamps: { startMs: 0, endMs: 100 } }))
  s.push(event(1, ":05", { timestamps: { startMs: 500, endMs: 600 } }))
  s.push(event(2, "abc", { timestamps: { startMs: 700, endMs: 650 } }))
  const { committed } = s.state()
  assert.equal(committed.displayText, "12 :05 abc")
  assert.equal(committed.ambiguities[0].kind, "time-gap-boundary")
  assert.equal(committed.timestampStatus, "partial")
  assert.equal(committed.spans[2].locatable, false)
  assert.equal(committed.spans[2].timeRange, null)
  assert.equal("confidence" in committed.spans[2], false)
})

test("invalid wire IDs cannot alias one another or the replacement character", () => {
  assert.throws(() => session({ recordingId: "\ud800" }), RangeError)
  const s = session({ recordingId: "�" })
  assert.equal(s.push(event(0, "3", { recordingId: "\ud801" })).reason, "recording-mismatch")
  const ids = session()
  assert.equal(ids.push(event(0, "3", { recordingId: "\ud800" })).reason, "invalid")
  for (const segmentId of ["\ud800", "\ud801"]) {
    const final = { type: "transcript", segmentId, text: "x", revision: 0, isFinal: true }
    assert.equal(ids.push(final).reason, "invalid")
    assert.equal(format([final]).spans[0].sourceSegmentId, "#0")
  }
  for (const segmentId of ["�", "🚀", "__proto__"]) {
    const final = { type: "transcript", segmentId, text: "x", revision: 0, isFinal: true }
    assert.equal(ids.push(final).status, "accepted")
    assert.equal(ids.push(final).reason, "stale-or-duplicate")
  }
  assert.deepEqual(ids.state().committed.spans.map(s => s.sourceSegmentId), ["�", "🚀", "__proto__"])
  const cross = format([{ recordingId: "\ud800", text: "3" }, { recordingId: "\ud801", text: ".14", continuity: "continuous" }])
  assert.equal(cross.displayText, "3 .14")
  assert.equal(cross.spans[1].continuity, "boundary")
})

test("an early end binds one recording and repeated ends cannot change the expected count", () => {
  const s = session()
  s.push({ type: "ready" })
  s.push({ type: "input" })
  const end = { type: "end", recordingId: "new" }
  s.push({ ...end, segments: 3 })
  assert.equal(s.state().recordingId, "new")
  const byId = { type: "transcript", recordingId: "new", segmentId: "a", text: "early", revision: 0, isFinal: true }
  assert.equal(s.push(byId).reason, "invalid")
  assert.equal(s.state().commits, 0)
  assert.equal(s.push(event(0, "a", { recordingId: "old" })).reason, "recording-mismatch")
  s.push(event(0, "a", { recordingId: "new" }))
  s.push(event(2, "c", { recordingId: "new" }))
  for (const repeated of [end, { ...end, segments: 2 }, { ...end, state: "completed", segments: 4 }]) {
    assert.equal(s.push(repeated).reason, "stale-or-duplicate")
  }
  assert.equal(s.state().status, "recording")
  s.push(event(1, "b", { recordingId: "new" }))
  assert.equal(s.state().status, "completed")
  assert.equal(s.state().committed.rawText, "abc")
  assert.equal(s.state().droppedPartials, 0)
})

test("controls bind only on acceptance; an early end stops a drain at the promised index", () => {
  for (const type of ["input", "ready", "resume", "error"]) {
    const s = session()
    assert.equal(s.push(event(0, null, { recordingId: "old" })).reason, "invalid")
    assert.equal(s.push({ type, recordingId: "new", recoverable: true }).status, "accepted")
    assert.equal(s.push(event(0, "x", { recordingId: "old" })).reason, "recording-mismatch")
  }
  const s = session()
  s.push(event(1, "b"))
  s.push({ type: "end", segments: 1 })
  s.push(event(0, "a"))
  assert.equal(s.state().commits, 1)
  assert.equal(s.state().droppedPartials, 1)
})

test("malformed control metadata cannot bind, cross recordings, or end early", () => {
  const s = session()
  assert.equal(s.push(event(0, "a", { recordingId: null })).reason, "invalid")
  s.push(event(0, "a", { startMs: -0, endMs: -0 }))
  assert.equal(s.push(event(1, "x", { recordingId: "" })).reason, "recording-mismatch")
  assert.equal(s.push({ type: "end", segments: -1 }).reason, "invalid")
  assert.equal(s.push({ type: "end", get segments() { throw new Error() } }).reason, "invalid")
  const d = s.state().committed
  assert.deepEqual(d.spans[0].timeRange, { startMs: 0, endMs: 0 })
  assert.deepEqual(mapRawToDisplay(d, -0, -0).raw, range(0, 0))
  assert.equal(s.state().status, "recording")
})

test("discarding commits requires an explicit, own true value", () => {
  for (const stop of ["cancel", "revoke"]) {
    for (const options of [{ discardCommitted: "false" }, { discardCommitted: 1 },
      Object.create({ discardCommitted: true }), { get discardCommitted() { throw new Error() } }]) {
      const s = session()
      s.push(event(0, "kept"))
      s[stop](options)
      assert.equal(s.state().committed.rawText, "kept")
    }
  }
})

test("a reentrant revoke wins over a late event", () => {
  const s = session()
  const input = new Proxy(event(0, "late"), {
    getOwnPropertyDescriptor(target, key) {
      if (key === "text") s.revoke()
      return Object.getOwnPropertyDescriptor(target, key)
    },
  })
  assert.equal(s.push(input).reason, "terminal")
  assert.equal(s.state().commits, 0)
  assert.equal(s.state().status, "revoked")
})

// Reassemble chunk-local ranges independently of the streaming implementation.
function compareChunks(chunks, events, locale) {
  const expected = format(events, { locale })
  let raw = "", display = ""
  const spans = [], flags = []
  const shift = (r, n) => range(r.start + n, r.end + n)
  for (const chunk of chunks) {
    assert.equal(chunk.firstIndex, spans.length)
    assert.equal(chunk.rawOffset, raw.length)
    assert.equal(chunk.displayOffset, display.length)
    for (const s of chunk.spans) spans.push({ ...s, index: s.index + chunk.firstIndex,
      raw: shift(s.raw, raw.length), display: shift(s.display, display.length) })
    for (const a of chunk.ambiguities) flags.push({ ...a, sourceIndexes: a.sourceIndexes.map(i => i + chunk.firstIndex),
      rawRange: shift(a.rawRange, raw.length), displayRange: shift(a.displayRange, display.length) })
    raw += chunk.rawText
    display += chunk.displayText
  }
  assert.equal(raw, expected.rawText)
  assert.equal(display, expected.displayText)
  assert.deepEqual(spans, expected.spans)
  assert.deepEqual(flags, expected.ambiguities)
}

function stream(parts, locale, pick) {
  const events = parts.map((text, i) => event(i, text, { continuity: pick && !pick(4) ? "unknown" : "continuous" }))
  const chunks = [], order = [...events]
  const s = session({ collectText: false, locale })
  while (order.length) {
    const [e] = order.splice(pick ? pick(Math.min(order.length, 4)) : 0, 1)
    const result = s.push(e)
    assert.equal(result.status, "accepted")
    if (result.settled) chunks.push(result.settled)
    assert.equal(s.push(e).reason, "stale-or-duplicate")
    const state = s.state()
    compareChunks([...chunks, state.committed], events.slice(0, state.commits), locale)
  }
  const { settled } = s.push({ type: "end" })
  if (settled) chunks.push(settled)
  compareChunks(chunks, events, locale)
  assert.equal(s.state().committed.rawText, "")
}

test(`seed=${seed}: every settled prefix plus its tail equals batch, including spans and flags`, () => {
  const pick = generator()
  for (const locale of ["preserve", "zh", "en"]) {
    for (const parts of [["1", ".5 3", ".14 next"], ["１", "，", "２", "件"], ["3", "。", "14", "🚀"],
      ["第", "12", "页"], ["2026", "年", "12", "月", "25", "日"], ["5", " ", "v", "2"],
      ["5" + " ".repeat(32), "v", "2"], ["５", " ".repeat(33), " ".repeat(33), "v", "2"]]) stream(parts, locale)
    for (let i = 0; i < 100; i++) {
      const parts = Array.from({ length: 14 }, () => alphabet[pick(alphabet.length)])
      stream(parts, locale)
      stream(parts, locale, pick)
    }
  }
})

test("64 pending segments settle once; a hard cut cannot join full-width numbers", () => {
  const s = session({ collectText: false })
  for (let i = 0; i < 63; i++) assert.equal(s.push(event(i, "３")).settled, null)
  assert.equal(s.push(event(63, "３")).settled.spans.length, 64)
  assert.equal(s.state().committed.spans.length, 0)
  s.push(event(64, "．１４", { continuity: "continuous" }))
  const tail = s.state().committed
  assert.equal(tail.displayText, " ．１４")
  assert.equal(tail.spans[0].continuity, "unknown")
  assert.equal(tail.firstIndex, 64)
})

test("joinPunctuation handles punctuation and spacing boundaries without mutating characters", () => {
  const cases = [
    [["增长１０％", "-5%"], "增长１０％ -5%"],
    [["12:", "05"], "12:05"],
    [["3．", "14"], "3．14"],
    [["12", ":05"], "12:05"],
    [["12", ":", "05"], "12:05"],
    [["１２：", "０５"], "１２：０５"],
    [["3.", "14"], "3.14"],
    [["3", ".14"], "3.14"],
    [["3", "．", "14"], "3．14"],
    [["Step 3.", "14 items"], "Step 3.14 items"],
    [["10", "20"], "10 20"],
    [["１０", "２０"], "１０ ２０"],
    [["1,", "200"], "1, 200"],
    [["use", ".NET"], "use .NET"],
    [["costs", ".5"], "costs .5"],
    [["10", "%"], "10%"],
    [["１０", "％"], "１０％"],
    [["10", "‰"], "10‰"],
    [["10%", "-5%"], "10% -5%"],
    [["10%", "+5%"], "10% +5%"],
    [["10%", "5%"], "10% 5%"],
    [["增长１０％", "－５％"], "增长１０％ －５％"],
    [["增长１０％", "＋５％"], "增长１０％ ＋５％"],
    [["增长１０％", "5%"], "增长１０％ 5%"],
    [["增长１０％", "左右"], "增长１０％左右"],
    [["增长１０％", "hello"], "增长１０％ hello"],
    [["增长１０％", ")"], "增长１０％)"],
    [["增长１０％", "，"], "增长１０％，"],
    [["hello", "(", "world", ")"], "hello (world)"],
    [["hello", "（", "世界", "）"], "hello（世界）"],
    [["“", "ok", "”"], "“ok”"],
    [["‘", "a", "’"], "‘a’"],
    [["[", "1", "]"], "[1]"],
    [["你好，", "3个"], "你好，3个"],
    [["你好", "，", "世界"], "你好，世界"],
    [["你好", "世界"], "你好世界"],
    [["你好", "𠀀"], "你好𠀀"],
    [["𠀀", "好"], "𠀀好"],
    [["你好", "３个"], "你好 ３个"],
    [["hello", ",", "world"], "hello, world"],
    [["hello", "!", "next"], "hello! next"],
    [["costs", "$100", "."], "costs $100."],
    [["(", "$12.", "50", ")"], "($12.50)"],
    [["总计：", "￥100"], "总计：￥100"],
    [["temp", "-5", "C"], "temp -5 C"],
    [["10", "-5"], "10 -5"],
    [["我们在", "第3章"], "我们在第3章"],
    [["完成了", "约5分钟"], "完成了约5分钟"],
    [["他说", "在5点"], "他说在5点"],
    [["增长１０％", "约5倍"], "增长１０％约5倍"],
    [["我们在", "A5纸"], "我们在 A5纸"],
    [["你好", "-5"], "你好 -5"],
    [["hello  ", "  world"], "hello    world"],
    [["", "12:", "", "05", ""], "12:05"],
    [[], ""],
    [["a\ud800", "b"], "a� b"],
  ]
  for (const [parts, expected] of cases) {
    assert.equal(joinPunctuation(parts), expected, JSON.stringify(parts))
  }
  assert.throws(() => joinPunctuation([123]), TypeError)

  const pick = generator()
  const tokens = ["增长１０％", "-5%", "12:", "05", "3．", "14", "你好", "，", "(", ")", "（", "）", "“", "”", "$10", " ", "", "𠀀", "ok", "."]
  for (let i = 0; i < 5000; i++) {
    const parts = Array.from({ length: 1 + pick(6) }, () => tokens[pick(tokens.length)])
    const joined = joinPunctuation(parts)
    assert.equal(joined.replace(/\s+/gu, ""), parts.join("").replace(/\s+/gu, ""))
  }
})
