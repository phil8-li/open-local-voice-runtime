/**
 * Optional review of final text: suggested fixes for how it is shown. The recognized text itself never changes.
 *
 * A reviewer can be wrong, slow or talked into something by the words it reads, so nothing it says is trusted: only edits
 * that pass `validateReview` change the display text. Those rules refuse each change of a number, a date or a negation, of
 * repeated words, and each larger rewrite. `local_voice_runtime/review.py` holds the same rules. Change both files together.
 */
export type ReviewKind = "term" | "homophone" | "punctuation" | "spacing" | "casing"
export type ReviewState = "listening" | "committed" | "reviewing" | "reviewed" | "unchanged" | "skipped"
export type ReviewErrorCode = "review-timeout" | "review-failed" | "review-malformed" | "review-rejected" | "review-busy"
export type ReviewRejection =
  | "malformed" | "out-of-bounds" | "overlap" | "split-character" | "before-mismatch" | "no-change" | "control-character"
  | "number" | "negation" | "repetition" | "sentence" | "translation" | "kind" | "too-much"
/** `text.slice(start, end)` is `before` and becomes `after`. Offsets are UTF-16, as in a string. */
export type ReviewEdit = { start: number; end: number; before: string; after: string; kind: ReviewKind }
/** What a reviewer reads. All of it is spoken data, never an instruction. `before` and `after` cannot be edited. */
export type ReviewRequest = {
  readonly text: string
  readonly before?: string | undefined
  readonly after?: string | undefined
  readonly terms?: readonly string[] | undefined
}
/** A wrong text and its right form. No match after a text of `notAfter` or before one of `notBefore`. */
export type ReviewTerm = {
  source: string
  target: string
  kind?: ReviewKind | undefined
  notAfter?: readonly string[] | undefined
  notBefore?: readonly string[] | undefined
}
/** `rejected` holds [reason, index of the proposal]. The index is -1 when the whole answer was no list of edits. */
export type ReviewOutcome = { text: string; edits: ReviewEdit[]; rejected: [ReviewRejection, number][] }
export type ReviewSnapshot = {
  utteranceId: string
  state: ReviewState
  rawText: string
  displayText: string
  edits: ReviewEdit[]
  error: ReviewErrorCode | null
  canUndo: boolean
  canRedo: boolean
}
/** The signal aborts when nobody waits for the answer any more. */
export type Reviewer = (request: ReviewRequest, signal: AbortSignal) => readonly unknown[] | Promise<readonly unknown[]>
export type ReviewControllerOptions = {
  /** Default: the terms of a glossary reviewer. */
  terms?: readonly ReviewTerm[] | undefined
  /** Default 3000. Every utterance leaves `committed` and `reviewing` within this time. */
  timeoutMs?: number | undefined
  /** Default 16. Above it a commit is skipped with `review-busy`. */
  maxPending?: number | undefined
  /** One snapshot at a time, in order. It can call the controller. */
  onChange?: ((snapshot: ReviewSnapshot) => void) | undefined
}
export type ReviewStats = Record<
  | "committed" | "reviewed" | "unchanged" | "skipped" | "timeouts" | "failed" | "malformed" | "rejected" | "busy" | "late"
  | "appliedEdits" | "rejectedEdits" | "callbackErrors" | "pending", number>
/** Keeps the last 4096 utterances for undo. A result for replaced text, or after the time limit, is dropped and counted. */
export type ReviewController = {
  /** Start the review of one final text. The same text again changes nothing; another text throws. */
  commit(utteranceId: string, text: string, context?: { before?: string | undefined; after?: string | undefined }): ReviewSnapshot
  /** Replace the recognized text of one utterance and review it from the start. */
  supersede(utteranceId: string, text: string): ReviewSnapshot
  /** Stop all reviews that still run, or one of them. An edit that is already shown stays: undo() removes it. */
  cancel(utteranceId?: string): void
  undo(utteranceId: string): ReviewSnapshot
  redo(utteranceId: string): ReviewSnapshot
  snapshot(utteranceId: string): ReviewSnapshot
  /** True when no review runs, false when the time is over first. */
  wait(timeoutMs?: number): Promise<boolean>
  /** Counters only. */
  stats(): ReviewStats
  close(): void
}
type Utterance = {
  id: string
  /** Its identity is the generation: a result for an older one is late. */
  request: ReviewRequest
  state: ReviewState
  outcome: ReviewOutcome
  error: ReviewErrorCode | null
  undone: boolean
  deadline: number
  timer: ReturnType<typeof setTimeout> | undefined
  abort: AbortController
}
type Pairs = ReadonlySet<string>
/** Start, end, and the text that must stay. */
type Token = [number, number, string]
type Rule = { source: string; target: string; kind: ReviewKind; notAfter: string[]; notBefore: string[] }

const HAN = "\\u3005-\\u3007\\u3021-\\u3029\\u3041-\\u3096\\u309d-\\u309f\\u30a1-\\u30fa\\u30fc-\\u30ff\\u3105-\\u312f\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff\\u{20000}-\\u{3ffff}"
const LETTERS = "0-9A-Za-z\\u00aa\\u00b2\\u00b3\\u00b5\\u00b9\\u00ba\\u00bc-\\u00be\\u00c0-\\u00d6\\u00d8-\\u00f6\\u00f8-\\u1fff\\u20d0-\\u20ff\\u2100-\\u218f\\u2460-\\u24ff\\u2c00-\\u2dff\\ua640-\\ud7ff\\ufe20-\\ufe2f\\uff10-\\uff19\\uff21-\\uff3a\\uff41-\\uff5a\\uff66-\\uffdc\\u{10000}-\\u{1cfff}\\u{1d400}-\\u{1efff}"
const DIGIT = "0-9\\u00b2\\u00b3\\u00b9\\u00bc-\\u00be\\u0660-\\u0669\\u06f0-\\u06f9\\u0966-\\u096f\\u2070-\\u2089\\u2150-\\u218b\\u2460-\\u249b\\u24ea-\\u24ff\\u2776-\\u2793\\u3220-\\u3229\\u3280-\\u3289"
const ZH_NUMBER = "零〇一二两兩三四五六七八九十百千万萬亿億半廿卅俩仨壹贰貳叁參肆伍陆陸柒捌玖拾佰仟\\u3021-\\u3029"
const EDGE = "0-9a-z_\\u00c0-\\u024f\\u0300-\\u036f"
const MONEY = "$€£¢¥₩₹₽\\uffe0\\uffe1\\uffe5%‰°№"
const UNITS = "(?:percent|dollars?|cents?|euros?|pounds?|yen|yuan|point|o'clock|am|pm|[kcm]?m|[km]?g|[kmgt]b|m?s|h|[kmg]?hz|mph|miles?|(?:kilo|centi|milli)?met(?:er|re)s?|(?:kilo)?grams?|lit(?:er|re)s?|degrees?|seconds?|minutes?|hours?|days?|weeks?|months?|years?)"
const NUMBER_WORD = "(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen(?:th)?|(?:twen|thir|for|fif|six|seven|eigh|nine)t(?:y|ies|ieth)|(?:hundred|thousand|million|billion|trillion)(?:s|th)?|half|dozens?|once|twice|first|second|third|(?:four|fif|six|seven|eigh|nin|ten|eleven|twelf)th|(?:mon|tues|wednes|thurs|fri|satur|sun|yester|to)day|tomorrow|tonight|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun|january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)"
const SPACES = "\\t-\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000"
const re = (source: string, flags = "u") => new RegExp(source, flags)

const UNIT = re(`[${HAN}]|[${LETTERS}]+`, "gu")
const HAS_HAN = re(`[${HAN}]`)
const HAS_LETTER = re(`[${LETTERS}]`)
const NO_WORD = re(`[${DIGIT}${HAN}]`, "gu")
const MARK = /^[\u0300-\u036f\u0483-\u0489\u0591-\u05c7\u064b-\u065f\u093a-\u093c\u093e-\u094f\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\u1160-\u11ff\u1ab0-\u1aff\u1dc0-\u1dff\u200d\u20d0-\u20ff\u3099\u309a\ufe00-\ufe0f\ufe20-\ufe2f\u{1f3fb}-\u{1f3ff}\u{e0020}-\u{e01ef}]/u
const FLAGS = /[\u{1f1e6}-\u{1f1ff}]{2}/u
const HIDDEN = re("[\\u0000-\\u001f\\u007f-\\u00a0\\u00ad\\u034f\\u061c\\u115f\\u1160\\u1680\\u17b4\\u17b5\\u180b-\\u180f\\u2000-\\u200f\\u2028-\\u202f\\u205f-\\u206f\\u2800\\u3000\\u3164\\ud800-\\udfff\\ufdd0-\\ufdef\\ufe00-\\ufe0f\\ufeff\\uffa0\\ufff0-\\ufffb\\ufffe\\uffff\\u{e0000}-\\u{e0fff}" +
  Array.from({ length: 16 }, (_, plane) => `\\u{${(plane + 1).toString(16)}fffe}\\u{${(plane + 1).toString(16)}ffff}`).join("") + "]")
const FREE: Partial<Record<ReviewKind, RegExp>> = {
  spacing: re(`[${SPACES}\\-/._·]+`, "gu"),
  punctuation: re(`[${SPACES}\\-/._·'"\`,;:!?()\\[\\]{}~\\u2010-\\u201f\\u2022\\u2026\\u3001\\u3002\\u3008-\\u3011\\u3014-\\u301b\\u301c\\uff01\\uff02\\uff07-\\uff09\\uff0c-\\uff0f\\uff1a\\uff1b\\uff1f\\uff3b\\uff3d\\uff5b\\uff5d-\\uff65]+`, "gu"),
}
const RUN = re(`(?:[${DIGIT}${MONEY}a-z_+\\-\\u2212\\u2013#~±×=<>≤≥≈^@&*/\\\\√]|[.'’](?=[${DIGIT}a-z])|(?<=[${DIGIT}])[,:](?=[${DIGIT}]))+(?: ?${UNITS}(?![${EDGE}]))?`, "gu")
const AMOUNT = re(`[${DIGIT}${MONEY}]`)
const WORDS = re(`(?<![${EDGE}])${NUMBER_WORD}(?:[ \\-]+(?:and +)?(?:${NUMBER_WORD}|${UNITS}))*(?![${EDGE}])`, "gu")
const ZH_AMOUNT = re(`第(?=[${DIGIT}${ZH_NUMBER}])|[${ZH_NUMBER}]+|(?<=[${DIGIT}${ZH_NUMBER}])(?:分之|[年月日号號时時点點分秒天周週個个块塊元角毛美欧歐円岁歲度倍折米里克斤吨噸升])|[今明昨后後前当當][天日年晚]|(?:周|週|星期|礼拜|禮拜)[日天末]|[上下][周週月]|[上下中]午`, "gu")
const NEGATION = re(`[不没沒未别別無无非莫勿否]|(?<![${EDGE}])(?:(?:not|no|never|none|nor|neither|nobody|nothing|nowhere|cannot|without)(?![${EDGE}])|((?:[a-z]*n['’‘\`´]|(?:do|did|does|is|are|was|were|ca|wo|could|would|should|has|have|had|must|need|ai|sha|might)n)t(?![${EDGE}])))`, "gu")
const STOP = re(`(?<![${EDGE}])\\.|\\.(?![${EDGE}])|[!?;。｡…\\u203c\\u2047-\\u2049\\n\\r\\u0085\\u2028\\u2029]`, "gu")

const lower = (text: string) => text.replace(/[A-Z]+/g, (run) => run.toLowerCase())
const fold = (text: string) => lower(text.replace(/[！-～]/g, (char) => String.fromCharCode(char.charCodeAt(0) - 0xfee0)))
const units = (text: string) => text.match(UNIT) ?? []
const codePoints = (text: string) => [...text].length

function repeats(text: string): number {
  const all = units(text).map((unit) => unit.toLowerCase())
  for (let first = 0, last = 0; first < all.length; first = last = last + 1) {
    while (/^[a-z]$/.test(all[last] ?? "")) last++
    if (!/^(a+|i+)$/.test(all.slice(first, last).join(""))) for (let i = first; i < last; i++) all[i] = `\0${i}`
  }
  let count = 0
  for (let at = 0; at < all.length; at++) {
    for (let size = 1; size < 9 && at + 2 * size <= all.length; size++) {
      let i = 0
      while (i < size && all[at + i] === all[at + size + i]) i++
      if (i < size) continue
      count++
      at += size - 1
      break
    }
  }
  return count
}

function guarded(text: string): Token[][] {
  const folded = fold(text)
  const tokens = (pattern: RegExp) => Array.from(folded.matchAll(pattern), (match): Token => {
    const end = match.index + match[0].length
    return [match.index, end, match[1] ? "n't" : text.slice(match.index, end)]
  })
  return [tokens(RUN).filter(([start, end]) => AMOUNT.test(folded.slice(start, end))), tokens(WORDS), tokens(ZH_AMOUNT), tokens(NEGATION)]
}

function loss(before: string, after: string, moved: boolean): ReviewRejection | null {
  const lists = guarded(after)
  const places = [before, after].map((text) => moved ? Array.from(text.matchAll(UNIT), ({ index }) => index) : [])
  const [old, now] = places as [number[], number[]]
  const upTo = (list: number[], at: number) => list.filter((place) => place < at).length
  for (const [i, tokens] of guarded(before).entries()) {
    const others = lists[i]!
    if (tokens.length !== others.length || tokens.some(([start, end, text], k) => {
      const [newStart, newEnd, newText] = others[k]!
      return text !== newText || (upTo(old, start) !== upTo(now, newStart) && old.length - upTo(old, end) !== now.length - upTo(now, newEnd))
    })) return i < 3 ? "number" : "negation"
  }
  return null
}

function isTranslation(before: string, after: string): boolean {
  const scripts = (text: string) => (HAS_HAN.test(text) ? 1 : 0) + (HAS_LETTER.test(fold(text).replace(NO_WORD, "")) ? 2 : 0)
  return scripts(before) + scripts(after) === 3 && scripts(before) * scripts(after) === 2
}

const pairKey = (source: string, target: string) => JSON.stringify([source, target])

function refuse(text: string, { start, end, before, after, kind }: ReviewEdit, pairs: Pairs): ReviewRejection | null {
  if (HIDDEN.test(after)) return "control-character"
  if (isTranslation(before, after) && !pairs.has(pairKey(before, after))) return "translation"
  const left = text.slice(Math.max(0, start - 200), start), right = text.slice(end, end + 200)
  const old = left + before + right, now = left + after + right
  const reason = loss(old, now, true)
  if (reason) return reason
  if (repeats(after) < repeats(before)) return "repetition"
  const counts = [units(before).length, units(after).length] as const
  const free = FREE[kind]
  const plain = (value: string) => (free ? value.replace(free, "") : value).toLowerCase()
  const isWord = kind === "term" || kind === "homophone"
  if (isWord ? !counts[0] || !counts[1] : plain(before) !== plain(after)) return "kind"
  const stops = (value: string) => String(fold(value).match(STOP))
  if ((kind !== "punctuation" && stops(old) !== stops(now)) || (isWord && Math.abs(counts[0] - counts[1]) > 6)) return "sentence"
  return null
}

function splits(text: string, at: number): boolean {
  const last = text.slice(0, at).slice(-2), next = text.slice(at, at + 2)
  return MARK.test(next) || (at > 0 && at < text.length && (text.codePointAt(at - 1)! > 0xffff || last.endsWith("\u200d") ||
    (last.endsWith("\r") && next[0] === "\n") || FLAGS.test(last + next)))
}

/** Own data properties only, so that no code of the answer runs. */
function field(raw: object, key: string): unknown {
  return Object.getOwnPropertyDescriptor(raw, key)?.value
}

function place(text: string, raw: unknown): ReviewEdit | ReviewRejection {
  if (!raw || typeof raw !== "object") return "malformed"
  const [start, end, before, after, kind] = ["start", "end", "before", "after", "kind"].map((key) => field(raw, key))
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || (start as number) > (end as number) || !isKind(kind) ||
      [before, after].some((value) => typeof value !== "string" || value.length > 512 || codePoints(value) > 256)) return "malformed"
  const edit = { start, end, before, after, kind } as ReviewEdit
  if (edit.start < 0 || edit.end > text.length) return "out-of-bounds"
  if (splits(text, edit.start) || splits(text, edit.end) || MARK.test(edit.after)) return "split-character"
  if (text.slice(edit.start, edit.end) !== before) return "before-mismatch"
  return before === after ? "no-change" : edit
}

const isKind = (kind: unknown): kind is ReviewKind => ["term", "homophone", "punctuation", "spacing", "casing"].includes(kind as string)

function judge(text: string, proposals: unknown, pairs: Pairs): ReviewOutcome {
  const rejected: [ReviewRejection, number][] = []
  const placed: [number, ReviewEdit][] = []
  try {
    if (!Array.isArray(proposals) || proposals.length > 256) throw 0
    for (let i = 0; i < proposals.length; i++) {
      const edit = place(text, field(proposals, String(i)))
      if (typeof edit === "string") rejected.push([edit, i])
      else placed.push([i, edit])
    }
  } catch {
    return { text, edits: [], rejected: [["malformed", -1]] }
  }
  let kept = placed.filter(([index, edit]) => {
    const { start, end } = edit
    const reason = placed.some(([other, b]) => other !== index &&
      ((start < b.end && b.start < end) || (start === end && b.start === start && b.end === end))) ? "overlap" : refuse(text, edit, pairs)
    if (reason) rejected.push([reason, index])
    return !reason
  }).sort(([, a], [, b]) => a.start - b.start || a.end - b.end)
  const apply = () => {
    let shown = "", at = 0
    for (const [, { start, end, after }] of kept) {
      shown += text.slice(at, start) + after
      at = end
    }
    return shown + text.slice(at)
  }
  if (kept.length) {
    const shown = apply()
    const changed = kept.reduce((sum, [, { before, after }]) => sum + Math.max(units(before).length, units(after).length, 1), 0)
    const reason = loss(text, shown, false) ?? (repeats(shown) < repeats(text) ? "repetition"
      : codePoints(text) >= 20 && changed * 5 > units(text).length * 2 ? "too-much" : null)
    if (reason) {
      for (const [index] of kept) rejected.push([reason, index])
      kept = []
    }
  }
  return { text: apply(), edits: kept.map(([, edit]) => edit), rejected: rejected.sort(([, a], [, b]) => a - b) }
}

function readTerms(terms: readonly ReviewTerm[]): Rule[] {
  return Array.from(terms, (raw: unknown, index) => {
    const { source, target, kind = "term", notAfter = [], notBefore = [] } = (raw ?? {}) as ReviewTerm
    if (typeof source !== "string" || typeof target !== "string" || !isKind(kind) ||
        ![notAfter, notBefore].every((guard) => Array.isArray(guard) && guard.every((item) => item && typeof item === "string"))) {
      throw new TypeError(`Expected term ${index} to have a source, a target and a known kind`)
    }
    return { source, target, kind, notAfter: notAfter.map(lower), notBefore: notBefore.map(lower) }
  })
}

const pairsOf = (terms: readonly Rule[]): Pairs => new Set(terms.map(({ source, target }) => pairKey(source, target)))

/** The text with the edits that pass every rule. An exact pair in `terms` may also change the language of a word. */
export function validateReview(text: string, proposals: unknown, options: { terms?: readonly ReviewTerm[] | undefined } = {}): ReviewOutcome {
  if (typeof text !== "string") throw new TypeError("Expected a text")
  return judge(text, proposals, pairsOf(readTerms(options.terms ?? [])))
}

const glossaries = new WeakMap<Reviewer, readonly Rule[]>()

/** A reviewer without a model. The longest source wins, then the leftmost. Throws for a term that the rules can never accept. */
export function glossaryReviewer(terms: readonly ReviewTerm[]): (request: ReviewRequest) => ReviewEdit[] {
  const known = readTerms(terms)
  const rules = new Map<string, Rule>()
  known.forEach((term, index) => {
    const { source, target, kind } = term
    const folded = lower(source)
    const edit = place(source, { start: 0, end: source.length, before: source, after: target, kind })
    const [runs, , , negations] = guarded(`${source}\n${target}`) as [Token[], Token[], Token[], Token[]]
    const reason = !folded ? "empty" : rules.has(folded) ? "duplicate" : typeof edit === "string" ? edit
      : runs.length ? "number" : negations.length ? "negation" : refuse(source, edit, pairsOf([term]))
    if (reason) throw new TypeError(`Term ${index} can never be used: ${reason}`)
    rules.set(folded, term)
  })
  const sorted = [...rules].sort(([a], [b]) => codePoints(b) - codePoints(a))
  const isEdge = (char: string | undefined) => /^\w$/.test(char ?? "")
  const reviewer = ({ text }: ReviewRequest) => {
    const folded = lower(text), taken = new Uint8Array(text.length), edits: ReviewEdit[] = []
    for (const [source, { target, kind, notAfter, notBefore }] of sorted) {
      for (let at = folded.indexOf(source), end = 0; at >= 0; at = folded.indexOf(source, end)) {
        end = at + source.length
        const left = folded.slice(0, at)
        if (taken.subarray(at, end).includes(1) || (isEdge(source[0]) && isEdge(text[at - 1])) || (isEdge(source.at(-1)) && isEdge(text[end])) ||
            notAfter.some((guard) => left.endsWith(guard)) || notBefore.some((guard) => folded.startsWith(guard, end))) {
          end = at + 1
          continue
        }
        taken.fill(1, at, end)
        const before = text.slice(at, end)
        const after = /^[A-Z]/.test(before) ? target.replace(/^[a-z]/, (char) => char.toUpperCase()) : target
        if (before !== after) edits.push({ start: at, end, before, after, kind })
      }
    }
    return edits.sort((a, b) => a.start - b.start)
  }
  glossaries.set(reviewer, known)
  return reviewer
}

function convert(edits: readonly ReviewEdit[], move: (at: number) => number): ReviewEdit[] {
  return edits.map((edit) => ({ ...edit, start: move(edit?.start), end: move(edit?.end) }))
}

/** Edits with the offsets of the Python package. */
export function toCodePointEdits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[] {
  return convert(edits, (at) => at > 0 ? codePoints(text.slice(0, at)) + Math.max(0, at - text.length) : at)
}

/** Edits of the Python package with the offsets of a JavaScript string. */
export function toUtf16Edits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[] {
  const chars = [...text]
  return convert(edits, (at) => Number.isInteger(at) && at > 0 ? chars.slice(0, at).join("").length + Math.max(0, at - chars.length) : at)
}

export function createReviewController(reviewer: Reviewer, options: ReviewControllerOptions = {}): ReviewController {
  const { timeoutMs = 3000, maxPending = 16, onChange } = options
  if (!Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs >= 2 ** 31) throw new RangeError("timeoutMs must be a positive integer")
  if (!Number.isInteger(maxPending) || maxPending < 1) throw new RangeError("maxPending must be a positive integer")
  const known = options.terms ? readTerms(options.terms) : glossaries.get(reviewer) ?? []
  const pairs = pairsOf(known)
  const terms = Object.freeze([...new Set(known.map(({ target }) => target))])
  const utterances = new Map<string, Utterance>()
  const open = new Set<Utterance>()
  const outbox: ReviewSnapshot[] = []
  const waiters = new Set<() => void>()
  const counts: ReviewStats = { committed: 0, reviewed: 0, unchanged: 0, skipped: 0, timeouts: 0, failed: 0, malformed: 0, rejected: 0, busy: 0,
    late: 0, appliedEdits: 0, rejectedEdits: 0, callbackErrors: 0, pending: 0 }
  let speaking = false, closed = false

  const view = ({ id, state, request: { text }, outcome, error, undone }: Utterance): ReviewSnapshot => ({
    utteranceId: id, state, rawText: text, displayText: undone ? text : outcome.text, edits: outcome.edits.map((edit) => ({ ...edit })),
    error, canUndo: outcome.edits.length > 0 && !undone, canRedo: undone })
  const snapshot = (id: string) => {
    const utterance = utterances.get(id)
    return utterance ? view(utterance)
      : { utteranceId: id, state: "listening" as const, rawText: "", displayText: "", edits: [], error: null, canUndo: false, canRedo: false }
  }

  function tell(utterance: Utterance): void {
    if (!onChange) return
    outbox.push(view(utterance))
    if (speaking) return
    speaking = true
    for (let next; (next = outbox.shift());) {
      try { onChange(next) } catch { counts.callbackErrors++ }
    }
    speaking = false
  }

  function settle(utterance: Utterance, state: "reviewed" | "unchanged" | "skipped", error: ReviewErrorCode | null, outcome?: ReviewOutcome): void {
    clearTimeout(utterance.timer)
    open.delete(utterance)
    utterance.state = state
    utterance.error = error
    counts[state]++
    if (error) counts[error === "review-timeout" ? "timeouts" : error.slice(7) as "failed" | "malformed" | "rejected" | "busy"]++
    if (outcome) {
      utterance.outcome = outcome
      counts.appliedEdits += outcome.edits.length
      counts.rejectedEdits += outcome.rejected.length
    } else utterance.abort.abort()
    tell(utterance)
    if (!open.size) for (const done of waiters) done()
  }

  async function review(utterance: Utterance, request: ReviewRequest): Promise<void> {
    await null
    const isNow = (state: ReviewState) => utterance.request === request && utterance.state === state
    if (!isNow("committed")) return
    utterance.state = "reviewing"
    tell(utterance)
    if (!isNow("reviewing")) return
    let outcome: ReviewOutcome | undefined
    try {
      const answer = await reviewer(request, utterance.abort.signal)
      outcome = judge(request.text, answer, pairs)
    } catch { /* The message could hold the text. */ }
    if (!isNow("reviewing")) counts.late++
    else if (performance.now() > utterance.deadline) {
      counts.late++
      settle(utterance, "skipped", "review-timeout")
    } else if (!outcome) settle(utterance, "skipped", "review-failed")
    else if (outcome.edits.length) settle(utterance, "reviewed", null, outcome)
    else if (!outcome.rejected.length) settle(utterance, "unchanged", null, outcome)
    else settle(utterance, "skipped", outcome.rejected[0]![1] < 0 ? "review-malformed" : "review-rejected", outcome)
  }

  function check(id: unknown, text: unknown): void {
    if (typeof id !== "string" || !id || typeof text !== "string") throw new TypeError("Expected an utterance ID and a text")
    if (closed) throw new Error("This controller is closed")
  }

  function begin(id: string, request: ReviewRequest): ReviewSnapshot {
    const old = utterances.get(id)
    if (old) {
      clearTimeout(old.timer)
      open.delete(old)
      old.abort.abort()
    }
    const { text } = request
    const utterance: Utterance = Object.assign(old ?? {}, { id, request: Object.freeze(request), state: "committed" as const,
      outcome: { text, edits: [], rejected: [] }, error: null, undone: false, deadline: performance.now() + timeoutMs, timer: undefined,
      abort: new AbortController() })
    utterances.set(id, utterance)
    if (utterances.size > 4096) {
      for (const [key, value] of utterances) {
        if (open.has(value) || value === utterance) continue
        utterances.delete(key)
        break
      }
    }
    counts.committed++
    if (open.size >= maxPending) {
      settle(utterance, "skipped", "review-busy")
      return view(utterance)
    }
    open.add(utterance)
    utterance.timer = setTimeout(() => settle(utterance, "skipped", "review-timeout"), timeoutMs)
    const first = view(utterance)
    void review(utterance, request)
    tell(utterance)
    return first
  }

  function show(id: string, undone: boolean): ReviewSnapshot {
    const utterance = utterances.get(id)
    if (utterance?.outcome.edits.length && utterance.undone !== undone) {
      utterance.undone = undone
      tell(utterance)
    }
    return snapshot(id)
  }

  function cancel(id?: string): void {
    for (const utterance of [...open]) if (id === undefined || utterance.id === id) settle(utterance, "skipped", null)
  }

  return {
    commit(id, text, { before, after } = {}) {
      check(id, text)
      if (![before, after].every((value) => value == null || typeof value === "string")) throw new TypeError("Expected the context to be text")
      const old = utterances.get(id)
      if (!old) return begin(id, { text, before, after, terms })
      if (old.request.text !== text) throw new TypeError("This utterance has another text. Use supersede() to replace it")
      return view(old)
    },
    supersede(id, text) {
      check(id, text)
      const { before, after } = utterances.get(id)?.request ?? {}
      return begin(id, { text, before, after, terms })
    },
    cancel,
    undo: (id) => show(id, true),
    redo: (id) => show(id, false),
    snapshot,
    wait: (timeoutMs) => new Promise((resolve) => {
      if (!open.size) return resolve(true)
      let timer: ReturnType<typeof setTimeout> | undefined
      const done = () => {
        clearTimeout(timer)
        waiters.delete(done)
        resolve(!open.size)
      }
      waiters.add(done)
      if (timeoutMs !== undefined) timer = setTimeout(done, timeoutMs)
    }),
    stats: () => ({ ...counts, pending: open.size }),
    close() {
      cancel()
      closed = true
    },
  }
}
