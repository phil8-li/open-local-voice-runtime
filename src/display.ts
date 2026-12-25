/** Optional view of a transcript. Only separators between segments can change. */
export type DisplayContinuity = "continuous" | "boundary" | "unknown"
export type DisplayLocale = "preserve"
export type DisplayRange = { start: number; end: number }
export type DisplayTimeRange = { startMs: number; endMs: number }
export type DisplaySegment = {
  text: string
  segmentId?: string
  segmentIndex?: number
  recordingId?: string
  kind?: "speech" | "silence" | "gap"
  startSample?: number
  endSample?: number
  startMs?: number
  endMs?: number
  timestamps?: DisplayTimeRange
  /** Evidence for the border BEFORE this segment. */
  continuity?: DisplayContinuity
  /** This segment ended at the length limit rather than a pause. */
  forced?: boolean
}
export type TranscriptDisplayOptions = { locale?: DisplayLocale; maxContinuousGapMs?: number }
export type DisplaySpan = {
  index: number
  sourceSegmentId: string
  raw: DisplayRange
  display: DisplayRange
  timeRange: DisplayTimeRange | null
  locatable: boolean
  continuity: DisplayContinuity | null
}
export type DisplayAmbiguityKind =
  | "decimal-vs-sentence-period" | "id-vs-subtraction" | "leading-zero-id-or-date"
  | "time-gap-boundary" | "missing-continuity" | "numeric-adjacency" | "fullwidth-numeric-punctuation"
export type DisplayAmbiguity = {
  kind: DisplayAmbiguityKind
  rawRange: DisplayRange
  displayRange: DisplayRange
  sourceIndexes: number[]
  sourceSegmentIds: string[]
  rawText: string
  displayText: string
  candidates: string[]
}
export type TranscriptDisplay = {
  rawText: string
  displayText: string
  spans: DisplaySpan[]
  ambiguities: DisplayAmbiguity[]
  timestampStatus: "complete" | "partial" | "missing"
}
export type DisplayMapping = {
  raw: DisplayRange
  display: DisplayRange
  sourceIndexes: number[]
  sourceSegmentIds: string[]
}

// Offsets in the public view are UTF-16. Cursors inside pairs snap left;
// non-empty selections expand to include the whole character.
function insidePair(text: string, at: number): boolean {
  return at > 0 && text.codePointAt(at - 1)! > 0xffff
}

function checkOffset(at: number, length: number): void {
  if (!Number.isSafeInteger(at) || at < 0 || at > length) throw new RangeError("Invalid offset")
}

export function toCodePointOffset(text: string, utf16Offset: number): number {
  checkOffset(utf16Offset, text.length)
  let count = 0
  for (const char of text) {
    utf16Offset -= char.length
    if (utf16Offset < 0) break
    count++
  }
  return count
}

export function toUtf16Offset(text: string, codePointOffset: number): number {
  checkOffset(codePointOffset, text.length)
  let at = 0
  for (const char of text) {
    if (!codePointOffset) break
    at += char.length
    codePointOffset--
  }
  if (codePointOffset) throw new RangeError("Invalid offset")
  return at
}

function map(view: TranscriptDisplay, from: "raw" | "display", start: number, end: number): DisplayMapping {
  const text = from === "raw" ? view.rawText : view.displayText
  checkOffset(end, text.length)
  checkOffset(start, end)
  const empty = start === end
  if (insidePair(text, start)) start--
  if (empty) end = start
  else if (insidePair(text, end)) end++

  const { spans } = view
  // The first segment whose end is strictly after the left edge.
  let lo = 0, hi = spans.length
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2)
    if (spans[mid]![from].end <= start) lo = mid + 1
    else hi = mid
  }
  const first = spans[lo]
  const sourceIndexes: number[] = [], sourceSegmentIds: string[] = []
  const to = from === "raw" ? "display" : "raw"
  const a = first ? first[to].start + Math.max(0, start - first[from].start)
    : from === "raw" ? view.displayText.length : view.rawText.length
  let b = a
  if (!empty && first && first[from].start < end) {
    start = Math.max(start, first[from].start)
    let last = first
    for (let i = lo; i < spans.length; i++) {
      const span = spans[i]!
      if (span[from].start >= end) break
      if (span.raw.start === span.raw.end) continue
      last = span
      sourceIndexes.push(span.index)
      sourceSegmentIds.push(span.sourceSegmentId)
    }
    end = Math.min(end, last[from].end)
    b = last[to].end - (last[from].end - end)
  }
  const input = { start, end }, output = { start: a, end: b }
  return { raw: from === "raw" ? input : output, display: from === "raw" ? output : input, sourceIndexes, sourceSegmentIds }
}

export function mapRawToDisplay(display: TranscriptDisplay, start: number, end: number): DisplayMapping {
  return map(display, "raw", start, end)
}

export function mapDisplayToRaw(display: TranscriptDisplay, start: number, end: number): DisplayMapping {
  return map(display, "display", start, end)
}

// Copy only known data properties. Invalid optional metadata never costs text.
function field(input: unknown, key: string): unknown {
  if (!input || typeof input !== "object") return undefined
  try { return Object.getOwnPropertyDescriptor(input, key)?.value } catch { return undefined }
}

function time(start: unknown, end: unknown, divisor = 1): DisplayTimeRange | null {
  if (typeof start !== "number" || typeof end !== "number" || !Number.isFinite(start) ||
      !Number.isFinite(end) || start < 0 || start > end) return null
  return { startMs: start / divisor, endMs: end / divisor }
}

function indexOf(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : undefined
}

function id(value: unknown): string | undefined {
  return typeof value === "string" && value ? value.replace(/[\ud800-\udfff]/gu, "�") : undefined
}

function snapshot(value: unknown) {
  const text = typeof value === "string" ? value : field(value, "text")
  if (typeof text !== "string") throw new TypeError("Expected transcript text")
  const timestamps = field(value, "timestamps")
  const continuity = field(value, "continuity")
  const kind = field(value, "kind")
  const forced = field(value, "forced")
  return {
    text: text.replace(/[\ud800-\udfff]/gu, "�"),
    segmentId: id(field(value, "segmentId")), segmentIndex: indexOf(field(value, "segmentIndex")),
    recordingId: id(field(value, "recordingId")),
    barrier: kind === "gap" || kind === "silence",
    forced: typeof forced === "boolean" ? forced : undefined,
    continuity: continuity === "continuous" || continuity === "boundary" || continuity === "unknown"
      ? continuity as DisplayContinuity : undefined,
    timeRange: time(field(value, "startSample"), field(value, "endSample"), 16) ??
      time(field(value, "startMs"), field(value, "endMs")) ?? time(field(timestamps, "startMs"), field(timestamps, "endMs")),
  }
}
type Part = ReturnType<typeof snapshot>

function evidence(parts: Part[], left: number, right: number, maxGap: number): DisplayContinuity {
  const p = parts[left]!, s = parts[right]!
  if (p.recordingId !== s.recordingId) return "boundary"
  let unknown = false, missingIndex = false
  for (let i = left + 1; i <= right; i++) {
    const before = parts[i - 1]!.segmentIndex, next = parts[i]!
    if (before !== undefined && next.segmentIndex !== undefined && next.segmentIndex !== before + 1) missingIndex = true
    if (i === right) break
    if (next.barrier || next.continuity === "boundary") return "boundary"
    if (next.continuity === "unknown") unknown = true
  }
  if (unknown) return "unknown"
  if (s.continuity) return s.continuity
  if (p.forced === false || (p.timeRange && s.timeRange && s.timeRange.startMs - p.timeRange.endMs > maxGap)) return "boundary"
  if (missingIndex) return "unknown"
  if (!p.timeRange || !s.timeRange) return p.forced ? "continuous" : "unknown"
  return s.timeRange.startMs < p.timeRange.endMs ? "unknown" : "continuous"
}

// The CJK ranges of joinTranscript. Check the last scalar by itself, as in the legacy entry point.
const cjk = /^[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef\u{20000}-\u{3ffff}]/u
const digit = /[0-9]/
const alnum = /[0-9A-Za-z]/

type Border = {
  at: number
  left: string
  right: string
  continuity: DisplayContinuity
  separator?: string
}

function separator({ left, right, continuity }: Border): string {
  if (continuity === "continuous" && (/\s$/u.test(left) || /^\s/u.test(right))) return ""
  return cjk.test(left.slice(insidePair(left, left.length - 1) ? -2 : -1)) && cjk.test(right) ? "" : " "
}

// Match on a width-folded copy only. Every replacement is one BMP character.
function fold(raw: string): string {
  return raw.replace(/[０-９Ａ-Ｚａ-ｚ．：／－％]/gu, c => String.fromCharCode(c.charCodeAt(0) - 0xfee0))
    .replace(/(?<=[0-9])，(?=[0-9])/gu, ",")
}

type Shape = "number" | "date-like" | "hyphen" | "none"
function shape(token: string): Shape {
  if (/^(?:[vV]?[0-9]+(?:\.[0-9]+)*|[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?)$/.test(token)) return "number"
  if (/^[0-9]{1,2}:[0-5][0-9](?::[0-5][0-9])?$/.test(token) && parseInt(token, 10) <= 24) return "number"
  const date = /^[0-9]{4}([-\/])([0-9]{1,2})\1([0-9]{1,2})$/.exec(token)
  if (date && +date[2]! >= 1 && +date[2]! <= 12 && +date[3]! >= 1 && +date[3]! <= 31) return "number"
  if (/^[A-Z]{1,4}[0-9]{0,4}(?:-[A-Z0-9]+)+$/.test(token) && /-0[0-9]/.test(token)) return "number"
  if (/^[0-9]{2}[-/][0-9]{2}$/.test(token) && (token[0] === "0" || token[3] === "0")) {
    const a = +token.slice(0, 2), b = +token.slice(3)
    if (Math.min(a, b) >= 1 && Math.min(a, b) <= 12 && Math.max(a, b) <= 31) return "date-like"
  }
  if (/^[0-9]+(?:-[0-9]+)+$/.test(token) && /(?:^|-)0[0-9]/.test(token)) return "number"
  return token.includes("-") ? "hyphen" : "none"
}

type Run = {
  start: number
  end: number
  token: string
  shape: Shape
  crossings: Border[]
}

function digitBefore(g: string, end: number, limit = 0): boolean {
  while (end > limit && /\s/u.test(g.charAt(end - 1))) end--
  return end > limit && digit.test(g.charAt(end - 1))
}

// Do not let a neighboring word become part of a number. Keep digit|digit
// together in the scan so one ambiguous cut prevents a partial merge.
function* runs(g: string, borders: Border[]): Generator<Run> {
  let start = 0, cursor = 0
  for (let i = 0; i <= borders.length; i++) {
    const border = borders[i]
    const end = border?.at ?? g.length
    if (border) {
      const a = g.charAt(end - 1), b = g.charAt(end)
      if (!alnum.test(a) || !alnum.test(b) || (digit.test(a) && digit.test(b))) continue
      if (/[vV]/.test(a) && digit.test(b) && (border.left.length === 1 || !alnum.test(g.charAt(end - 2))) &&
          !digitBefore(g, end - 1)) continue
    }
    const piece = g.slice(start, end)
    for (const match of piece.matchAll(/(?:(?<![0-9A-Za-z])-)?[0-9A-Za-z]+(?:[.,:/-][0-9A-Za-z]+)*/g)) {
      let token = match[0], at = start + match.index!
      if (!digit.test(token)) continue
      while (cursor < borders.length && borders[cursor]!.at <= at) cursor++
      if (token.startsWith("-") && /\s/u.test(g.charAt(at - 1)) && digitBefore(g, at, borders[cursor - 1]?.at)) {
        token = token.slice(1)
        at++
      }
      const crossings = []
      while (cursor < borders.length && borders[cursor]!.at < at + token.length) {
        const crossing = borders[cursor++]!
        if (crossing.at > at) crossings.push(crossing)
      }
      yield { start: at, end: at + token.length, token, crossings, shape: shape(token.replace(/^-/, "")) }
    }
    start = end
  }
}

// A run is tight everywhere, loose everywhere, or left to ordinary spacing.
function decide(run: Run, raw: string, g: string): DisplayAmbiguityKind | undefined {
  const { crossings, token, shape, start, end } = run
  const trailing = ({ at, left }: Border) => left.length >= 2 && digit.test(g.charAt(at - 2)) &&
    /[.,:]/.test(g.charAt(at - 1)) && digit.test(g.charAt(at))
  const continuous = crossings.every(b => b.continuity === "continuous")
  const reason = crossings.some(b => b.continuity === "boundary") ? "time-gap-boundary" : "missing-continuity"
  const date = shape === "date-like" ? "leading-zero-id-or-date" : undefined
  function loose(kind: DisplayAmbiguityKind): DisplayAmbiguityKind {
    for (const b of crossings) b.separator = " "
    return kind
  }
  if (crossings.some(({ at }) => digit.test(g.charAt(at - 1)) && digit.test(g.charAt(at)))) return loose("numeric-adjacency")
  if (shape !== "none" && crossings.some(b => trailing(b) && g[b.at - 1] === ".")) return loose("decimal-vs-sentence-period")
  const text = raw.slice(start, end)
  if (text.includes("，") && !(shape === "number" && /^[！-～]+$/u.test(text) && /,.*[,.]/.test(token))) {
    return loose("fullwidth-numeric-punctuation")
  }
  if (shape !== "none" && crossings.some(trailing)) return loose(continuous ? "numeric-adjacency" : reason)
  if (!crossings.length) {
    if (token.startsWith("-")) return undefined
    return shape === "hyphen" && /^(?:[0-9]+|[a-z])-[0-9]+$/.test(token) ? "id-vs-subtraction" : date
  }
  if (token.startsWith("-") && crossings[0]!.at === start + 1) return loose("id-vs-subtraction")
  if (shape === "hyphen") {
    if (crossings.some(({ at }) => g[at - 1] === "-" || g[at] === "-")) return loose("id-vs-subtraction")
    return undefined
  }
  if (shape === "none") {
    const connector = (at: number) => /[.,:/]/.test(g.charAt(at)) && digit.test(g.charAt(at - 1)) && digit.test(g.charAt(at + 1))
    if (crossings.some(b => !trailing(b) && (connector(b.at) || connector(b.at - 1)))) return loose("numeric-adjacency")
    return undefined
  }
  if (!continuous) return loose(reason)
  for (const b of crossings) b.separator = ""
  return date
}

function ambiguity(view: TranscriptDisplay, run: Run, kind: DisplayAmbiguityKind): DisplayAmbiguity {
  const { raw, display, sourceIndexes, sourceSegmentIds } = mapRawToDisplay(view, run.start, run.end)
  const rawText = view.rawText.slice(raw.start, raw.end), displayText = view.displayText.slice(display.start, display.end)
  const candidates = new Set([displayText, rawText])
  if (kind === "id-vs-subtraction" && !run.token.startsWith("-")) candidates.add(rawText.replace(/[-－]/gu, " $& "))
  if (kind === "fullwidth-numeric-punctuation") candidates.add(rawText.replace(/，/gu, ","))
  if (run.shape === "date-like") candidates.add(run.token.replace(/[-/]/g, c => c === "-" ? "/" : "-"))
  return { kind, rawRange: raw, displayRange: display, sourceIndexes, sourceSegmentIds, rawText, displayText, candidates: [...candidates] }
}

function settings({ locale = "preserve", maxContinuousGapMs = 160 }: TranscriptDisplayOptions) {
  if (locale !== "preserve") throw new RangeError("Invalid display locale")
  if (!Number.isFinite(maxContinuousGapMs) || maxContinuousGapMs < 0) throw new RangeError("Invalid continuous gap")
  return { locale, maxContinuousGapMs }
}

function render(parts: Part[], options: Required<TranscriptDisplayOptions>): TranscriptDisplay {
  const rawText = parts.map(s => s.text).join(""), g = fold(rawText)
  const borders: Border[] = []
  const spans: DisplaySpan[] = []
  let previous = -1, offset = 0, texts = 0, timed = 0
  for (const [index, part] of parts.entries()) {
    const { text, timeRange, segmentId, segmentIndex } = part
    const sourceSegmentId = segmentId ?? (segmentIndex === undefined ? `#${index}` : String(segmentIndex))
    const raw = { start: offset, end: offset + text.length }
    const continuity = !text || previous < 0 ? null : evidence(parts, previous, index, options.maxContinuousGapMs)
    if (continuity) borders.push({ at: offset, left: parts[previous]!.text, right: text, continuity })
    spans.push({ index, sourceSegmentId, raw, display: { ...raw }, timeRange, locatable: !!timeRange, continuity })
    if (text) {
      previous = index
      texts++
      if (timeRange) timed++
    }
    offset = raw.end
  }
  const flags: [Run, DisplayAmbiguityKind][] = []
  for (const run of runs(g, borders)) {
    const kind = decide(run, rawText, g)
    if (kind) flags.push([run, kind])
  }
  let displayText = "", cursor = 0
  for (const span of spans) {
    if (span.continuity) {
      const border = borders[cursor++]!
      displayText += border.separator ?? separator(border)
    }
    span.display.start = displayText.length
    displayText += parts[span.index]!.text
    span.display.end = displayText.length
  }
  const view: TranscriptDisplay = { rawText, displayText, spans, ambiguities: [],
    timestampStatus: !timed ? "missing" : texts === timed ? "complete" : "partial" }
  view.ambiguities = flags.map(([run, kind]) => ambiguity(view, run, kind))
  return view
}

/** Project segments in input order. The returned data has no reference to the input. */
export function formatTranscriptDisplay(
  segments: Iterable<string | DisplaySegment>, options: TranscriptDisplayOptions = {},
): TranscriptDisplay {
  const config = settings(options)
  return render(Array.from(segments, snapshot), config)
}
