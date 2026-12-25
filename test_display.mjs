import assert from "node:assert/strict"
import test from "node:test"
import { createHeadlessTranscriptConsumer, createLongAudioSession, joinTranscript } from "@phil8-li/open-local-voice-runtime"
import {
  formatTranscriptDisplay as format, mapDisplayToRaw, mapRawToDisplay, toCodePointOffset, toUtf16Offset,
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
