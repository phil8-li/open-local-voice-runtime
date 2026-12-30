/** Optional view of a transcript. Only separators between segments can change. */
export type DisplayContinuity = "continuous" | "boundary" | "unknown"
export type DisplayLocale = "preserve" | "zh" | "en"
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
// Implementation notes (kept above erased types so they do not grow dist/display.js):
// - Offsets in the public view are UTF-16; cursors inside surrogate pairs snap left, non-empty selections expand.
// - Copy only own data properties so invalid optional metadata never costs text.
// - Never repair a key (two distinct invalid IDs could alias).
// - Summarize skipped segments in Context without retaining a list during silence.
// - Match runs on a width-folded BMP copy only; each run is tight everywhere, loose everywhere, or ordinary spacing.
// - A partial cannot retroactively remove a separator from the committed tail.
// - Streaming projector settles everything before the final word-like suffix (capped at 64 segments).
// - One push may release several reordered finals; finish reading host descriptors before inspecting watermarks.
export type DisplayMapping = {
  raw: DisplayRange
  display: DisplayRange
  sourceIndexes: number[]
  sourceSegmentIds: string[]
}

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
  const input = { start: start + 0, end: end + 0 }, output = { start: a, end: b }
  return { raw: from === "raw" ? input : output, display: from === "raw" ? output : input, sourceIndexes, sourceSegmentIds }
}

export function mapRawToDisplay(display: TranscriptDisplay, start: number, end: number): DisplayMapping {
  return map(display, "raw", start, end)
}

export function mapDisplayToRaw(display: TranscriptDisplay, start: number, end: number): DisplayMapping {
  return map(display, "display", start, end)
}

function field(input: unknown, key: string, malformed?: unknown): unknown {
  if (!input || typeof input !== "object") return undefined
  try {
    const descriptor = Object.getOwnPropertyDescriptor(input, key)
    if (!descriptor) return undefined
    return Object.hasOwn(descriptor, "value") && descriptor.value !== undefined ? descriptor.value : malformed
  } catch { return malformed }
}

function time(start: unknown, end: unknown, divisor = 1): DisplayTimeRange | null {
  if (typeof start !== "number" || typeof end !== "number" || !Number.isFinite(start) ||
      !Number.isFinite(end) || start < 0 || start > end) return null
  return { startMs: start / divisor + 0, endMs: end / divisor + 0 }
}

function indexOf(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value + 0 : undefined
}

function id(value: unknown): string | undefined {
  return typeof value === "string" && value && !/[\ud800-\udfff]/u.test(value) ? value : undefined
}

function snapshot(value: unknown) {
  const text = typeof value === "string" ? value : field(value, "text")
  if (typeof text !== "string") throw new TypeError("Expected transcript text")
  const timestamps = field(value, "timestamps")
  const continuity = field(value, "continuity")
  const kind = field(value, "kind")
  const forced = field(value, "forced")
  const recordingId = field(value, "recordingId")
  return {
    text: text.replace(/[\ud800-\udfff]/gu, "�"),
    segmentId: id(field(value, "segmentId")), segmentIndex: indexOf(field(value, "segmentIndex")),
    recordingId: typeof recordingId === "string" ? recordingId : undefined,
    barrier: kind === "gap" || kind === "silence",
    forced: typeof forced === "boolean" ? forced : undefined,
    continuity: continuity === "continuous" || continuity === "boundary" || continuity === "unknown"
      ? continuity as DisplayContinuity : undefined,
    timeRange: time(field(value, "startSample"), field(value, "endSample"), 16) ??
      time(field(value, "startMs"), field(value, "endMs")) ?? time(field(timestamps, "startMs"), field(timestamps, "endMs")),
  }
}
type Part = ReturnType<typeof snapshot>

type Context = {
  last?: Part
  lastIndex?: number | undefined
  barrier?: boolean
  unknown?: boolean
  missingIndex?: boolean
  hardCut?: boolean
  displaySuffix?: string
  rawSuffix?: string
  priorDigit?: boolean
  fixedSeparator?: string | undefined
}

function remember(ctx: Context, s: Part): void {
  if (s.text) {
    ctx.last = s
    ctx.barrier = ctx.unknown = ctx.missingIndex = ctx.hardCut = false
  } else {
    if (s.barrier || s.continuity === "boundary") ctx.barrier = true
    if (s.continuity === "unknown") ctx.unknown = true
    if (indexJump(ctx, s)) ctx.missingIndex = true
  }
  ctx.lastIndex = s.segmentIndex
}

function indexJump(ctx: Context, s: Part): boolean {
  return ctx.lastIndex !== undefined && s.segmentIndex !== undefined && s.segmentIndex !== ctx.lastIndex + 1
}

function evidence(ctx: Context, s: Part, maxGap: number): DisplayContinuity {
  const p = ctx.last!
  if (ctx.hardCut) return "unknown"
  if (ctx.barrier || p.recordingId !== s.recordingId) return "boundary"
  if (ctx.unknown) return "unknown"
  if (s.continuity) return s.continuity
  if (p.forced === false || (p.timeRange && s.timeRange && s.timeRange.startMs - p.timeRange.endMs > maxGap)) return "boundary"
  if (ctx.missingIndex || indexJump(ctx, s)) return "unknown"
  if (!p.timeRange || !s.timeRange) return p.forced ? "continuous" : "unknown"
  return s.timeRange.startMs < p.timeRange.endMs ? "unknown" : "continuous"
}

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

const counter = /^[个個件页頁张張本条條次章节節名位人只隻台臺辆輛篇层層楼樓岁歲元块塊角度天周週年月日号號时時点點分秒期册份组組家项項倍种種步]/u
const wideNoPct = "。．，、；：！？）】》」』〉〕"
const wideClosing = wideNoPct + "％"
const wideOpening = "（【《「『〈〔"
const suffixChar = /[A-Za-z0-9.,:/。，-]/u

function lastChar(s: string): string {
  return s.slice(insidePair(s, s.length - 1) ? -2 : -1)
}

function continuesDate(before: string, token: string): boolean {
  if (!/^[0-9]{1,2}$/.test(token)) return false
  const prefix = fold(before.slice(-6))
  if (/(?:^|[^0-9])[0-9]{4}年$/u.test(prefix)) return +token >= 1 && +token <= 12
  if (/(?:^|[^0-9])[0-9]{1,2}月$/u.test(prefix)) return +token >= 1 && +token <= 31
  return /(?:^|[^0-9])[0-9]{1,2}[点點时時]$/u.test(prefix) && token.length === 2 && +token <= 59
}

function touches(prev: string, next: string, right: string, extra = ""): boolean {
  return ("([{“‘" + wideOpening + wideNoPct + extra).includes(prev) || wideOpening.includes(next) ||
    (".,!?;:)]}”’…" + wideClosing).includes(next) && !alnum.test(fold(right.charAt(1)))
}

type Neighbors = { starts: Map<number, Run>; ends: Map<number, Run>; borders: Map<number, Border> }
function separator(b: Border, locale: DisplayLocale, raw: string, shown: string, neighbors: Neighbors): string {
  const { left, right, at } = b
  const prev = lastChar(left), next = right.charAt(0)
  const legacy = cjk.test(prev) && cjk.test(right) ? "" : " "
  if (b.continuity !== "continuous") return legacy
  if (/\s/u.test(prev) || /^\s/u.test(right)) return ""
  if (/^[\u0300-\u036f\u200d\u20d0-\u20ff\ufe00-\ufe0f\u{1f3fb}-\u{1f3ff}]/u.test(right) || prev === "\u200d") return ""
  const after = neighbors.starts.get(at), before = neighbors.ends.get(at)
  if (before && (counter.test(right) || /^[%％‰]/u.test(right))) return ""
  if (after) {
    if (prev === "第" || continuesDate(shown, after.token)) return ""
    const following = neighbors.borders.get(after.end)
    if (cjk.test(prev) && counter.test(raw.charAt(after.end)) && (!following || following.continuity === "continuous")) return ""
  }
  if (locale !== "preserve" && touches(prev, next, right, "％")) return ""
  if (locale === "zh") {
    if (after && cjk.test(prev)) return ""
    if (before && cjk.test(right)) {
      const prefix = shown.slice(0, -before.token.length)
      if (!prefix || cjk.test(lastChar(prefix))) return ""
    }
  }
  return legacy
}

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

function digitBefore(g: string, end: number, limit = 0, priorDigit = false): boolean {
  while (end > limit && /\s/u.test(g.charAt(end - 1))) end--
  return end > limit ? digit.test(g.charAt(end - 1)) : priorDigit
}

function* runs(g: string, borders: Border[], priorDigit = false): Generator<Run> {
  let start = 0, cursor = 0
  for (let i = 0; i <= borders.length; i++) {
    const border = borders[i]
    const end = border?.at ?? g.length
    if (border) {
      const a = g.charAt(end - 1), b = g.charAt(end)
      if (!alnum.test(a) || !alnum.test(b) || (digit.test(a) && digit.test(b))) continue
      if (/[vV]/.test(a) && digit.test(b) && (border.left.length === 1 || !alnum.test(g.charAt(end - 2))) &&
          !digitBefore(g, end - 1, 0, priorDigit)) continue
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
  if (run.token.includes("。")) candidates.add(run.token.replace("。", "."))
  if (run.shape === "date-like") candidates.add(run.token.replace(/[-/]/g, c => c === "-" ? "/" : "-"))
  return { kind, rawRange: raw, displayRange: display, sourceIndexes, sourceSegmentIds, rawText, displayText, candidates: [...candidates] }
}

function settings({ locale = "preserve", maxContinuousGapMs = 160 }: TranscriptDisplayOptions) {
  if (locale !== "preserve" && locale !== "zh" && locale !== "en") throw new RangeError("Invalid display locale")
  if (!Number.isFinite(maxContinuousGapMs) || maxContinuousGapMs < 0) throw new RangeError("Invalid continuous gap")
  return { locale, maxContinuousGapMs }
}

function render(parts: Part[], options: Required<TranscriptDisplayOptions>, context: Context = {}, fixed?: TranscriptDisplay) {
  const ctx = { ...context }
  const rawText = parts.map(s => s.text).join(""), g = fold(rawText)
  const borders: Border[] = []
  const spans: DisplaySpan[] = []
  let offset = 0, texts = 0, timed = 0
  for (const [index, part] of parts.entries()) {
    const { text, timeRange, segmentId, segmentIndex } = part
    const sourceSegmentId = segmentId ?? (segmentIndex === undefined ? `#${index}` : String(segmentIndex))
    const raw = { start: offset, end: offset + text.length }
    const continuity = !text || !ctx.last ? null : evidence(ctx, part, options.maxContinuousGapMs)
    if (continuity) {
      const border: Border = { at: offset, left: ctx.last!.text, right: text, continuity }
      if (offset === 0 && context.fixedSeparator !== undefined) border.separator = context.fixedSeparator
      if (ctx.hardCut && suffixChar.test(fold(lastChar(border.left))) && suffixChar.test(fold(text.charAt(0)))) border.separator = " "
      borders.push(border)
    }
    remember(ctx, part)
    spans.push({ index, sourceSegmentId, raw, display: { ...raw }, timeRange, locatable: !!timeRange, continuity })
    if (text) {
      texts++
      if (timeRange) timed++
    }
    offset = raw.end
  }
  const flags: [Run, DisplayAmbiguityKind][] = []
  const neighbors: Neighbors = { starts: new Map(), ends: new Map(), borders: new Map(borders.map(b => [b.at, b])) }
  const matches: Run[] = []
  const blocked = new Set<number>()
  if (fixed) for (const [i, span] of fixed.spans.entries()) {
    if (span.display.start > (fixed.spans[i - 1]?.display.end ?? 0)) blocked.add(span.raw.start)
  }
  for (const run of runs(g, borders, context.priorDigit)) {
    matches.push(run)
    const kind = decide(run, rawText, g)
    if (kind) flags.push([run, kind])
    if (fixed && run.crossings.some(b => blocked.has(b.at))) {
      const crossing = run.crossings.find(b => b.at === fixed.rawText.length)
      if (crossing) crossing.separator = " "
    }
    if (!/[A-Za-z]/.test(run.token) && !run.crossings.some(b => b.separator === " ")) {
      neighbors.starts.set(run.start, run)
      neighbors.ends.set(run.end, run)
    }
  }
  for (const match of g.matchAll(/[0-9]+(?:。[0-9]+)?/gu)) {
    if (!match[0].includes("。")) continue
    const start = match.index!
    const run: Run = { start, end: start + match[0].length, token: match[0], shape: "none", crossings: [] }
    matches.push(run)
    flags.push([run, "decimal-vs-sentence-period"])
  }
  flags.sort(([a], [b]) => a.start - b.start || a.end - b.end)
  let displayText = "", cursor = 0
  for (const span of spans) {
    if (span.continuity) {
      const border = borders[cursor++]!
      const pinned = fixed?.spans[span.index]
      if (pinned) {
        const lastEnd = fixed!.spans[span.index - 1]?.display.end ?? 0
        displayText += fixed!.displayText.slice(lastEnd, pinned.display.start)
      } else {
        displayText += border.separator ?? separator(border, options.locale, rawText, (context.displaySuffix ?? "") + displayText, neighbors)
      }
    }
    span.display.start = displayText.length
    displayText += parts[span.index]!.text
    span.display.end = displayText.length
  }
  const view: TranscriptDisplay = { rawText, displayText, spans, ambiguities: [],
    timestampStatus: !timed ? "missing" : texts === timed ? "complete" : "partial" }
  view.ambiguities = flags.map(([run, kind]) => ambiguity(view, run, kind))
  return { view, matches, g }
}

/** Project segments in input order. The returned data has no reference to the input. */
export function formatTranscriptDisplay(
  segments: Iterable<string | DisplaySegment>, options: TranscriptDisplayOptions = {},
): TranscriptDisplay {
  const config = settings(options)
  return render(Array.from(segments, snapshot), config).view
}

export type TranscriptDisplaySessionOptions = TranscriptDisplayOptions & {
  recordingId?: string
  maxSegments?: number
  collectText?: boolean
  startIndex?: number
}
/** Append displayText as is: the separator before the first segment belongs to this chunk. */
export type SettledDisplay = TranscriptDisplay & { rawOffset: number; displayOffset: number; firstIndex: number }
export type TranscriptDisplayPushResult =
  | { status: "accepted"; settled: SettledDisplay | null }
  | { status: "ignored"; reason: "invalid" | "recording-mismatch" | "terminal" | "paused" | "stale-or-duplicate" }
  | { status: "backpressure"; segmentIndex: number; maxSegments: number }
export type TranscriptDisplayState = {
  recordingId?: string
  status: "recording" | "paused" | "completed" | "failed" | "cancelled" | "revoked"
  committed: SettledDisplay
  partial: TranscriptDisplay | null
  commits: number
  gaps: number
  droppedPartials: number
}
export type TranscriptDisplaySession = {
  push(raw: unknown): TranscriptDisplayPushResult
  state(): TranscriptDisplayState
  cancel(options?: { discardCommitted?: boolean }): SettledDisplay | null
  revoke(options?: { discardCommitted?: boolean }): SettledDisplay | null
}

function shift(range: DisplayRange, by: number): DisplayRange {
  return { start: range.start + by, end: range.end + by }
}

function combine(views: TranscriptDisplay[], from = 0, until = Infinity): TranscriptDisplay {
  const spans: DisplaySpan[] = [], ambiguities: DisplayAmbiguity[] = []
  let rawText = "", displayText = "", texts = 0, timed = 0
  for (const view of views) {
    const a = view.spans[from - 1], b = view.spans[until - 1]
    const rawStart = a?.raw.end ?? 0, rawEnd = b?.raw.end ?? view.rawText.length
    const displayStart = a?.display.end ?? 0
    const r = rawText.length - rawStart, d = displayText.length - displayStart, i = spans.length - from
    rawText += view.rawText.slice(rawStart, rawEnd)
    displayText += view.displayText.slice(displayStart, b?.display.end)
    for (const s of view.spans.slice(from, until)) {
      spans.push({ ...s, index: s.index + i, raw: shift(s.raw, r), display: shift(s.display, d),
        timeRange: s.timeRange && { ...s.timeRange } })
      if (s.raw.start < s.raw.end) {
        texts++
        if (s.locatable) timed++
      }
    }
    for (const flag of view.ambiguities) {
      if (flag.rawRange.start < rawStart || flag.rawRange.end > rawEnd) continue
      ambiguities.push({ ...flag, rawRange: shift(flag.rawRange, r), displayRange: shift(flag.displayRange, d),
        sourceIndexes: flag.sourceIndexes.map(n => n + i), sourceSegmentIds: [...flag.sourceSegmentIds],
        candidates: [...flag.candidates] })
    }
  }
  return { rawText, displayText, spans, ambiguities, timestampStatus: !timed ? "missing" : texts === timed ? "complete" : "partial" }
}

function settledCount({ view, matches, g }: ReturnType<typeof render>): number {
  let h = g.length
  while (h && suffixChar.test(g.charAt(h - 1))) h--
  if (h === g.length) return view.spans.length
  let count = view.spans.length
  do {
    while (count && view.spans[count - 1]!.raw.end > h) count--
    const at = view.spans[count]!.raw.start
    h = at
    for (const match of matches) if (match.start < at && match.end > at) h = Math.min(h, match.start)
    if (h === at) break
  } while (count)
  return count
}

function suffix(text: string): string {
  return [...text.slice(-64)].slice(-32).join("")
}

function projector(options: Required<TranscriptDisplayOptions>, collect: boolean) {
  const history: TranscriptDisplay[] = [], tail: Part[] = []
  let ctx: Context = {}
  let position = { rawOffset: 0, displayOffset: 0, firstIndex: 0 }

  function settle(done: boolean): SettledDisplay | null {
    if (!tail.length) return null
    const result = render(tail, options, ctx)
    let count = done ? tail.length : settledCount(result)
    const hardCut = tail.length - count >= 64
    if (hardCut) count = tail.length
    if (!count) return null
    const chunk = { ...combine([result.view], 0, count), ...position }
    for (const part of tail.splice(0, count)) remember(ctx, part)
    if (ctx.last) ctx.last = { ...ctx.last, text: suffix(ctx.last.text) }
    ctx.priorDigit = digitBefore(result.g, chunk.rawText.length, 0, ctx.priorDigit)
    ctx.rawSuffix = suffix((ctx.rawSuffix ?? "") + chunk.rawText)
    ctx.displaySuffix = suffix((ctx.displaySuffix ?? "") + chunk.displayText)
    if (hardCut) ctx.hardCut = true
    const first = result.view.spans[count]
    ctx.fixedSeparator = first && suffixChar.test(fold(lastChar(ctx.rawSuffix)))
      ? result.view.displayText.slice(chunk.displayText.length, first.display.start) : undefined
    if (collect) history.push(chunk)
    position = { rawOffset: position.rawOffset + chunk.rawText.length,
      displayOffset: position.displayOffset + chunk.displayText.length, firstIndex: position.firstIndex + count }
    return chunk
  }

  return {
    commit(part: Part): SettledDisplay | null {
      tail.push(part)
      return settle(false)
    },
    finish(discard: boolean): SettledDisplay | null {
      if (!discard) return settle(true)
      history.length = tail.length = 0
      position = { rawOffset: 0, displayOffset: 0, firstIndex: 0 }
      ctx = {}
      return null
    },
    snapshot(open: Part[]) {
      const pending = render(tail, options, ctx).view
      const committed = collect ? { ...combine([...history, pending]), rawOffset: 0, displayOffset: 0, firstIndex: 0 }
        : { ...combine([pending]), ...position }
      const partial = open.length ? combine([render([...tail, ...open], options, ctx, pending).view], tail.length) : null
      return { committed, partial }
    },
  }
}

type Entry = { part: Part; revision: number; final: boolean; gap: boolean }
type Key = number | string

/** By index, collectText: false retains a bounded tail and reorder window.
 * By ID, exact replay rejection additionally retains one ID per commit. */
export function createTranscriptDisplaySession(options: TranscriptDisplaySessionOptions = {}): TranscriptDisplaySession {
  const { maxSegments = 4096, startIndex = 0, collectText = true } = options
  if (!indexOf(maxSegments) || indexOf(startIndex) === undefined) throw new RangeError("Invalid segment limits")
  if (typeof collectText !== "boolean") throw new TypeError("Invalid collectText")
  let recordingId = id(options.recordingId)
  if (options.recordingId !== undefined && !recordingId) throw new RangeError("Invalid recording ID")
  let bound = recordingId !== undefined
  const output = projector(settings(options), collectText)
  const open = new Map<Key, Entry>(), closed = new Set<string>()
  let indexed: boolean | undefined
  let status: TranscriptDisplayState["status"] = "recording"
  let next = startIndex, commits = 0, gaps = 0, droppedPartials = 0
  let ending: number | undefined
  const terminal = () => status !== "recording" && status !== "paused"

  function drop(): void {
    droppedPartials += open.size
    open.clear()
    ending = undefined
  }

  function end(state: "completed" | "failed" | "cancelled" | "revoked", discard = false): SettledDisplay | null {
    if (terminal()) return null
    status = state
    drop()
    return output.finish(discard)
  }

  function accepted(pieces: SettledDisplay[] | SettledDisplay | null = null): Extract<TranscriptDisplayPushResult, { status: "accepted" }> {
    const chunks = Array.isArray(pieces) ? pieces : pieces ? [pieces] : []
    const first = chunks[0]
    if (!first) return { status: "accepted", settled: null }
    const { firstIndex, rawOffset, displayOffset } = first
    return { status: "accepted", settled: { ...combine(chunks), firstIndex, rawOffset, displayOffset } }
  }

  function commit(key: Key): TranscriptDisplayPushResult {
    const chunks: SettledDisplay[] = []
    let current = indexed ? next : key
    while (true) {
      const entry = open.get(current)
      if (!entry?.final) break
      open.delete(current)
      if (typeof current === "string") closed.add(current)
      else next++
      commits++
      if (entry.gap) gaps++
      const piece = output.commit(entry.part)
      if (piece) chunks.push(piece)
      if (ending !== undefined && next >= ending) {
        const last = end("completed")
        if (last) chunks.push(last)
        break
      }
      if (!indexed) break
      current = next
    }
    return accepted(chunks)
  }

  function push(input: unknown): TranscriptDisplayPushResult {
    if (terminal()) return { status: "ignored", reason: "terminal" }
    const raw: Record<string, unknown> = {}
    for (const name of ["type", "recordingId", "segmentIndex", "segmentId", "revision", "text", "kind", "isFinal",
      "state", "segments", "recoverable", "continuity", "forced", "startSample", "endSample", "startMs", "endMs"]) {
      raw[name] = field(input, name, null)
    }
    const ts = field(input, "timestamps")
    raw.timestamps = { startMs: field(ts, "startMs"), endMs: field(ts, "endMs") }
    if (terminal()) return { status: "ignored", reason: "terminal" }
    const incoming = raw.recordingId
    if (bound && incoming !== recordingId) return { status: "ignored", reason: "recording-mismatch" }
    if (incoming !== undefined && !id(incoming)) return { status: "ignored", reason: "invalid" }
    const result = apply(raw)
    if (!bound && result.status === "accepted" && (incoming !== undefined || (raw.type !== "ready" && raw.type !== "input"))) {
      recordingId = id(incoming)
      bound = true
    }
    return result
  }

  function apply(raw: Record<string, unknown>): TranscriptDisplayPushResult {
    const invalid = { status: "ignored", reason: "invalid" } as const
    const type = raw.type
    if (type === "input" || type === "ready") return accepted()
    if (type === "resume" || (type === "error" && raw.recoverable === true)) {
      drop()
      status = type === "resume" ? "recording" : "paused"
      return accepted()
    }
    if (type === "error") return accepted(end("failed"))
    if (type === "end") {
      const state = raw.state
      if (state === "cancelled" || state === "failed") return accepted(end(state))
      if (state !== undefined && state !== "completed") return invalid
      if (status === "paused") return { status: "ignored", reason: "paused" }
      if (ending !== undefined) return { status: "ignored", reason: "stale-or-duplicate" }
      const count = indexOf(raw.segments)
      if (raw.segments !== undefined && count === undefined) return invalid
      if (count !== undefined && count > next && indexed !== false) {
        indexed = true
        ending = count
        return accepted()
      }
      return accepted(end("completed"))
    }
    const gap = type === "gap"
    if (!gap && type !== "transcript") return invalid
    if (status === "paused") return { status: "ignored", reason: "paused" }
    const index = raw.segmentIndex
    const key = index !== undefined ? indexOf(index) : id(raw.segmentId)
    const revision = gap ? 0 : indexOf(raw.revision)
    const final = gap || raw.isFinal
    if (key === undefined || revision === undefined || typeof final !== "boolean" || (gap && index === undefined) ||
        (indexed !== undefined && indexed !== (typeof key === "number"))) return invalid
    const previous = open.get(key)
    if ((typeof key === "number" ? key < next : closed.has(key)) || previous?.final ||
        (previous && !gap && revision <= previous.revision)) return { status: "ignored", reason: "stale-or-duplicate" }
    if (typeof key === "number" ? key - next >= maxSegments : !previous && open.size >= maxSegments) {
      return { status: "backpressure", segmentIndex: next, maxSegments }
    }
    if (!gap && typeof raw.text !== "string") return invalid
    const part = snapshot(gap ? { ...raw, text: "", kind: "gap" } : raw)
    indexed = typeof key === "number"
    open.set(key, { part, revision, final, gap: gap || raw.kind === "gap" })
    return final ? commit(key) : accepted()
  }

  function stop(state: "cancelled" | "revoked", discard = false): SettledDisplay | null {
    return accepted(end(state, discard)).settled
  }
  return {
    push,
    state() {
      const keys = [...open.keys()]
      if (indexed) keys.sort((a, b) => Number(a) - Number(b))
      const projection = output.snapshot(keys.map(key => open.get(key)!.part))
      return { ...(recordingId === undefined ? {} : { recordingId }), status, commits, gaps, droppedPartials, ...projection }
    },
    cancel: options => stop("cancelled", field(options, "discardCommitted") === true),
    revoke: options => stop("revoked", field(options, "discardCommitted") === true),
  }
}

/** Join pieces that one speaker said without a pause. Only the space between two pieces is decided. */
export function joinPunctuation(parts: Iterable<string>): string {
  let text = ""
  for (const raw of parts) {
    if (typeof raw !== "string") throw new TypeError("Expected transcript text")
    const part = raw.replace(/[\ud800-\udfff]/gu, "�")
    if (!part) continue
    if (!text) {
      text = part
      continue
    }
    const prev = lastChar(text), left = fold(text.slice(-2)), right = fold(part.slice(0, 2))
    const num = /^[+\-＋]?[0-9]/.test(right)
    const join = /\s/u.test(prev) || /^\s/u.test(part)
      || (/[0-9][.:]$/.test(left) && digit.test(right[0]!))
      || (digit.test(left.slice(-1)) && /^(?:[.:][0-9]|[%‰])/.test(right))
      || (!(num && left.slice(-1) === "%") && (touches(prev, part.charAt(0), part) || (cjk.test(prev) && cjk.test(part) && !num)))
    text += join ? part : " " + part
  }
  return text
}
