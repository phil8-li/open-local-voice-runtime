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
/**
 * A wrong text and its right form. No match after a text of `notAfter` or before one of `notBefore`. For `validateReview`, a fix
 * that is such a pair, without regard to A-Z case, may also change the language of a word, stand after a number, and have any length.
 */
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
/** The signal aborts when nobody waits for the answer any more. An error is never shown, because its message could hold the text. */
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
type Failure = "timeout" | "failed" | "malformed" | "rejected" | "busy"
/** One for each text: a replaced one leaves the open ones, so its result is late. */
type Utterance = {
  id: string
  request: ReviewRequest
  state: ReviewState
  outcome: ReviewOutcome
  error: Failure | null
  undone: boolean
  deadline: number
  timer: ReturnType<typeof setTimeout> | undefined
  abort: AbortController
}
type Shown = Pick<Utterance, "id" | "state" | "request" | "error" | "undone"> & { outcome: Pick<ReviewOutcome, "text" | "edits"> }
type Pairs = ReadonlySet<string>
/**
 * How many words stand before it and after it, and the text that must stay. A group in a pattern is a word whose case and
 * apostrophe do not count, as in "dont" and "Don't".
 */
type Token = [number, number, string]
/** Negations first, then numbers, dates and codes. `near` adds each word after a number. Without `moved` no place is counted. */
type Guard = (text: string, moved: boolean, near: boolean) => Token[][]
/**
 * How often one to eight units come again at once: "very very very" repeats twice. A spelled word, as "h t t p", repeats nothing,
 * so each of its letters gets a sign of its own. "I I think" does repeat.
 */
type Repeats = (text: string) => number
/** One fix of a word may take away three words or add two. More is a sentence. */
type Growth = number
type Rule = { source: string; target: string; kind: ReviewKind; notAfter: string[]; notBefore: string[] }

const one = (source: string) => new RegExp(source, "u")
const all = (source: string) => new RegExp(source, "gu")
const chars: Chars = (list) => list.replace(/(\w+) ?/g, "\\u{$1}")
const HAN = chars("3005-3007 3021-3029 3041-3096 309d-309f 30a1-30fa 30fc-30ff 3105-312f 3400-4dbf 4e00-9fff f900-faff 20000-3ffff")
const LETTERS = "0-9A-Za-z" + chars("aa b2 b3 b5 b9 ba bc-be c0-d6 d8-f6 f8-1fff 20d0-20ff 2100-218f 2460-24ff 2c00-2dff a640-d7ff fe20-fe2f ff10-ff19 ff21-ff3a ff41-ff5a ff66-ffdc 10000-1cfff 1d400-1efff")
const DIGIT = "\\p{Nd}" + chars("11de0-11de9 b2 b3 b9 bc-be 2070-2089 2150-218b 2460-249b 24ea-24ff 2776-2793 3220-3229 3248-325f 3280-3289 32b1-32cb 3358-3370 33e0-33fe")
const ZH_NUMBER = "零〇一二两兩三四五六七八九十百千万萬亿億半廿卅俩仨壹贰貳叁參肆伍陆陸柒捌玖拾佰仟\\u3021-\\u3029"
const EDGE = "0-9a-z_\\u00c0-\\u024f\\u0300-\\u036f"
const MONEY = "$€£¢¥₩₹₽\\uffe0\\uffe1\\uffe5%‰°№"
const UNIT_WORD = "(?:(?:kilo|centi|milli)?(?:(?:me|li)t(?:er|re)|gram)s?|feet|foot|inch(?:es)?|(?:mile|yard|ounce|ton|degree|second|minute|hour|day|night|week|month|quarter|year)s?)"
const UNITS = `(?:percent|[ap]m|mph|lbs?|oz|[ckmgt]?(?:[mgbsw]|wh|hz?)|${UNIT_WORD})`
const CARDINAL = "(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:twen|thir|four?|fif|six|seven|eigh|nine)t(?:een|y|ie(?:s|th))|(?:hundred|thousand|million|billion|trillion)s?|dozens?)"
const NUMBER_WORD = `(?:${CARDINAL}(?:th)?|first|second|third|(?:fif|eigh|nin|twelf)th|minus|half|once|twice|double|triple|quarters?(?= of )|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun|(?:mon|tues|wednes|thurs|fri|satur|sun|yester|to)day|tomorrow|tonight|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|(?:nov|dec)(?:ember)?|morning|(?:after)?noon|evening|(?:mid)?night|midday|weekend|(?:dai|hour|week|month|year)ly|ago|later|(?:dollar|cent|euro|pound|rupee|ruble|peso|franc)s?|yen|yuan|(?:us|hk|tw|nt|sg|au|ca)d|eur|gbp|jpy|cny|rmb|krw|inr|chf)`
const FAR_UNIT = `(?: [a-z]+){1,2} ${UNIT_WORD}`
const SPACES = chars("9-d 20 a0 1680 2000-200a 2028 2029 202f 205f 3000")

const UNIT = all(`[${HAN}]|[${LETTERS}]+`)
const HAS_HAN = one(`[${HAN}]`)
const HAS_OTHER = one(`(?![${DIGIT}${HAN}])[${LETTERS}]`)
const MARK = one("^[" + chars("300-36f 483-489 591-5c7 64b-65f 93a-93c 93e-94f e31 e34-e3a e47-e4e 1160-11ff 1ab0-1aff 1dc0-1dff 200d 20d0-20ff 3099 309a fe00-fe0f fe20-fe2f 1f3fb-1f3ff e0020-e01ef") + "]")
const FLAGS = /[\u{1f1e6}-\u{1f1ff}]{2}/u
const HIDDEN = one("[\\p{NChar}\\p{DI}" + chars("0-1f 7f-a0 1680 2000-200f 2028-202f 205f-206f 2800 3000 d800-dfff fff0-fffb") + "]")
/**
 * Character lists are hexadecimal ranges, the same as in `review.py`. Three Unicode properties replace a long list: Nd (digits; the one
 * script that is newer than Node 24 stands beside it), NChar (noncharacters) and DI (characters that nobody can see).
 */
type Chars = (list: string) => string
/** What an edit of a kind may add or remove. Everything else must stay, in its order. A kind that changes words has null. */
type Free = Record<ReviewKind, RegExp | null>
const FREE: Free = {
  term: null,
  homophone: null,
  casing: /(?!)/g,
  spacing: all(`[${SPACES}\\-/._·]+`),
  punctuation: all(`[${SPACES}\\-/._·'"\`,;:!?()\\[\\]{}~${chars("2010-201f 2022 2026 3001 3002 3008-3011 3014-301b 301c ff01 ff02 ff07-ff09 ff0c-ff0f ff1a ff1b ff1f ff3b ff3d ff5b ff5d-ff65")}]+`),
}
const RUN = all(`(?:[${DIGIT}${MONEY}a-z_+\\-\\u2212\\u2013#~±×=<>≤≥≈^@&*/\\\\√]|[.'’](?=[${DIGIT}a-z])|(?<=[${DIGIT}])[,:](?=[${DIGIT}]))+(?:(?: ?${UNITS}|${FAR_UNIT})(?![${EDGE}]))?`)
const AMOUNT = one(`[${DIGIT}${MONEY}]`)
const WORDS = all(`(?<![${EDGE}])(?:(?:last|next|this|past|previous|coming|every|each|per|an?) +(?:(?=[${DIGIT}])|(?:${NUMBER_WORD}|${UNIT_WORD})(?![${EDGE}]))|(?:${CARDINAL}|half|once|twice)${FAR_UNIT}(?![${EDGE}])|${NUMBER_WORD}(?:[ \\-]+(?:and +)?(?:${NUMBER_WORD}|${UNITS}))*(?![${EDGE}]))`)
const ZH_AMOUNT = all(`[第负負](?=[${DIGIT}${ZH_NUMBER}])|[${ZH_NUMBER}]+|(?<=[${DIGIT}${ZH_NUMBER}])(?:分之|[个個]?[公英海毫厘平立千小星礼禮]?[年月日号號时時点點分秒天周週元块塊角毛円岁歲度倍折米里克斤吨噸升方尺寸期拜]|[个個])[前后後内內初底末]?|[年月][初底末]|大?[今明昨后後前当當去][天日年晚早]|(?:[周週]|星期|[礼禮]拜)[日天末]|[上下本这這]+[个個半]?(?:[月季年]|(?:[周週]|星期|[礼禮]拜))|[早晚]上|[清凌早]晨|傍晚|[深半午]夜|白天|[上下中正]午|[港台臺日韩韓美欧歐民][币幣元]|英[镑鎊]|[卢盧][比布]|法郎`)
const NEAR = all(`(?:(?<=[${DIGIT}${ZH_NUMBER}])(?<!(?<![${DIGIT}${ZH_NUMBER}])一)[ ,，、.\\-]{0,2}(?![${ZH_NUMBER}年月日号號时時点點分秒天周週元块塊])|(?<![${EDGE}])${CARDINAL}(?:[ \\-]+(?:and +)?${CARDINAL})*[ ,.\\-]+)([${HAN}]{1,3}|[${LETTERS}]+)`)
const CODE = /(?<![A-Za-z])(?:[A-Z]{2,}(?:-[A-Z]{2,})+|[IVX]{2,})(?![A-Za-z])/g
const NEGATION = all(`[不没沒未别別無无非莫勿否毋甭]|(?<![${EDGE}])(?:(?:no(?:t|r|ne|pe|body|thing|where)?|never|neither|cannot|without)(?![${EDGE}])|((?:[a-z]*n['’‘\`´]|(?:do(?:es)?|did|is|are|was|were|ca|wo|(?:c|w|sh)ould|ha[ds]|have|must|need|ai|sha|might)n ?)t(?![${EDGE}])))`)
const LOOKALIKE = /[a-z][\u0370-\u03bb\u03bd-\u058f]|[\u0370-\u03bb\u03bd-\u058f][a-z]|[\u{1d400}-\u{1d7cb}]/gu
const APOSTROPHE = /(?<=[a-z])['’](?=[a-z])/g
const STOP = all(`(?<![${EDGE}])\\.|\\.(?![${EDGE}])|[!?;。｡…\\u203c\\u2047-\\u2049\\n\\r\\u0085\\u2028\\u2029]`)

const lower = (text: string) => text.replace(/[A-Z]+/g, (run) => run.toLowerCase())
const fold = (text: string) => lower(text.replace(/[！-～]/g, (char) => String.fromCharCode(char.charCodeAt(0) - 0xfee0)))
const units = (text: string) => text.match(UNIT) ?? []
const codePoints = (text: string) => [...text].length

const repeats: Repeats = (text) => units(text).map((unit) => unit.toLowerCase() + " ").join("")
  .replace(/(?<![^ ])(?:[a-z] )+/g, (run, at) => /^(?:(?:a )+|(?:i )+)$/.test(run) ? run : run.replace(/\w/g, (_, i) => `\0${at + i}`))
  .match(/(?<![^ ])((?:[^ ]+ ){1,8}?)(?=\1)/g)?.length ?? 0

const guarded: Guard = (text, moved, near) => {
  const folded = fold(text), places = moved ? [...text.matchAll(UNIT)].map(({ index }) => index) : []
  const upTo = (at: number) => places.filter((place) => place < at).length
  const tokens = (pattern: RegExp, source = folded, only = /^/) =>
    [...source.matchAll(pattern)].filter(([all]) => only.test(all)).map(({ 0: all, 1: word, index }): Token => {
      const end = index + all.length, start = end - (word ?? all).length
      return [upTo(start), places.length - upTo(end), word?.replace(/['’‘`´ ]/g, "") ?? text.slice(start, end)]
    })
  return [tokens(NEGATION), tokens(RUN, folded, AMOUNT), tokens(WORDS), tokens(ZH_AMOUNT), tokens(CODE, text), near ? tokens(NEAR) : []]
}

function loss(before: string, after: string, moved: boolean, near: boolean): ReviewRejection | null {
  const lists = guarded(after, moved, near)
  const [negations, ...numbers] = guarded(before, moved, near).map((tokens, i) => {
    const others = lists[i]!
    return tokens.length !== others.length || tokens.some(([left, right, word], k) =>
      word !== others[k]![2] || (left !== others[k]![0] && right !== others[k]![1]))
  })
  return numbers.includes(true) ? "number" : negations ? "negation" : null
}

/** 1: Chinese or Japanese. 2: another script. 3: both. */
type Script = number
const script = (text: string): Script => +HAS_HAN.test(text) + 2 * +HAS_OTHER.test(fold(text))

const pairKey = (source: string, target: string) => JSON.stringify([lower(source), lower(target)])
const isLong = (growth: Growth) => growth < -3 || growth > 2
const isTooMuch = (text: string, changed: number) => codePoints(text) >= 20 && changed * 5 > units(text).length * 2
const size = ({ before, after }: ReviewEdit) => Math.max(units(before).length, units(after).length, 1)
const isListed = ({ before, after }: ReviewEdit, pairs: Pairs) => pairs.has(pairKey(before, after))
const growth = (edit: ReviewEdit, pairs: Pairs): Growth =>
  !FREE[edit.kind] && !isListed(edit, pairs) ? units(edit.after).length - units(edit.before).length : 0

function refuse(text: string, edit: ReviewEdit, pairs: Pairs): ReviewRejection | null {
  const { start, end, before, after, kind } = edit
  const listed = isListed(edit, pairs), free = FREE[kind]
  if (HIDDEN.test(after)) return "control-character"
  if (script(before) * script(after) === 2 && !listed) return "translation"
  const contexts = [before, after].map((value) => text.slice(Math.max(0, start - 200), start) + value + text.slice(end, end + 200))
  const reason = loss(contexts[0]!, contexts[1]!, true, !listed)
  if (reason) return reason
  const [had, has] = contexts.map((value) => [LOOKALIKE, APOSTROPHE, STOP].map((pattern) => fold(value).match(pattern) ?? [])) as string[][][]
  const grown = (i: number) => has![i]!.length - had![i]!.length
  if (grown(0) > 0) return "control-character"
  if (repeats(after) < repeats(before)) return "repetition"
  const plain = (value: string) => free ? value.replace(free, "").toLowerCase() : units(value).length > 0
  if (plain(before) !== plain(after) || !plain(before) && !free || (kind === "punctuation" && grown(1) < 0)) return "kind"
  if (kind !== "punctuation" && String(had![2]) !== String(has![2])) return "sentence"
  return isLong(growth(edit, pairs)) ? isTooMuch(text, size(edit)) ? "too-much" : "sentence" : null
}

function splits(text: string, at: number): boolean {
  const last = text.slice(0, at).slice(-2), next = text.slice(at, at + 2)
  return MARK.test(next) || (next !== "" && (text.codePointAt(at - 1)! > 0xffff || last.endsWith("\u200d") || (last + next[0]).endsWith("\r\n") ||
    FLAGS.test(last + next)))
}

/** Own data properties only, so that no code of the answer runs. */
type Field = (raw: object, key: string) => unknown
const field: Field = (raw, key) => Object.getOwnPropertyDescriptor(raw, key)?.value

function place(text: string, raw: unknown): ReviewEdit | ReviewRejection {
  if (!raw || typeof raw !== "object") return "malformed"
  const [start, end, before, after, kind] = ["start", "end", "before", "after", "kind"].map((key) => field(raw, key)) as
    [number, number, string, string, ReviewKind]
  if (![start, end].every(Number.isSafeInteger) || start > end || !isKind(kind) ||
      [before, after].some((value) => typeof value !== "string" || value.length > 512 || codePoints(value) > 256)) return "malformed"
  if (start < 0 || end > text.length) return "out-of-bounds"
  if (splits(text, start) || splits(text, end) || MARK.test(after)) return "split-character"
  if (text.slice(start, end) !== before) return "before-mismatch"
  return before === after ? "no-change" : { start, end, before, after, kind }
}

const isKind = (kind: unknown): kind is ReviewKind => typeof kind === "string" && Object.hasOwn(FREE, kind)

function judge(text: string, proposals: unknown, pairs: Pairs): ReviewOutcome {
  let items: (ReviewEdit | ReviewRejection)[]
  try {
    if (!Array.isArray(proposals) || proposals.length > 256) throw 0
    items = Array.from({ length: proposals.length }, (_, i) => place(text, field(proposals, String(i))))
  } catch {
    return { text, edits: [], rejected: [["malformed", -1]] }
  }
  let reasons = items.map((a, i) => typeof a === "string" ? a : items.some((b, k) => k !== i && typeof b !== "string" &&
    ((a.start < b.end && b.start < a.end) || (a.start === a.end && b.start === a.start && b.end === a.end))) ? "overlap" : refuse(text, a, pairs))
  let edits = items.filter((item, i): item is ReviewEdit => !reasons[i]).sort((a, b) => a.start - b.start || a.end - b.end)
  const sum = (count: typeof growth) => edits.reduce((total, edit) => total + count(edit, pairs), 0)
  let shown = "", at = 0
  for (const { start, end, after } of edits) {
    shown += text.slice(at, start) + after
    at = end
  }
  shown += text.slice(at)
  const reason = !edits.length ? null : loss(text, shown, false, false) ?? (repeats(shown) < repeats(text) ? "repetition"
    : isTooMuch(text, sum(size)) ? "too-much" : codePoints(text) < 20 && isLong(sum(growth)) ? "sentence" : null)
  if (reason) {
    reasons = reasons.map((known) => known ?? reason)
    edits = []
    shown = text
  }
  return { text: shown, edits, rejected: reasons.flatMap((known, i): [ReviewRejection, number][] => known ? [[known, i]] : []) }
}

function readTerms(terms: readonly ReviewTerm[]): Rule[] {
  return Array.from(terms, (raw: unknown, index) => {
    const { source, target, kind = "term", notAfter = [], notBefore = [] } = (raw ?? {}) as ReviewTerm
    if (typeof source !== "string" || typeof target !== "string" || !isKind(kind) ||
        ![notAfter, notBefore].every(Array.isArray) || ![...notAfter, ...notBefore].every((item) => item && typeof item === "string")) {
      throw new TypeError(`Term ${index} needs a source, a target and a known kind`)
    }
    return { source, target, kind, notAfter: notAfter.map(lower), notBefore: notBefore.map(lower) }
  })
}

const pairsOf = (terms: readonly Rule[]): Pairs => new Set(terms.map(({ source, target }) => pairKey(source, target)))

/** The text with the edits that pass every rule. */
export function validateReview(text: string, proposals: unknown, options?: { terms?: readonly ReviewTerm[] | undefined }): ReviewOutcome
export function validateReview(text: string, proposals: unknown, options: { terms?: readonly ReviewTerm[] | undefined } = {}): ReviewOutcome {
  if (typeof text !== "string") throw new TypeError("Expected a text")
  return judge(text, proposals, pairsOf(readTerms(options.terms ?? [])))
}

const glossaries = new WeakMap<Reviewer, readonly Rule[]>()

/**
 * A reviewer without a model. The longest source wins, then the leftmost. A capital at the start of a sentence stays, but not in a
 * name with its own capitals (gRPC), or when casing is the fix. Throws for a term that the rules can never accept.
 */
export function glossaryReviewer(terms: readonly ReviewTerm[]): (request: ReviewRequest) => ReviewEdit[]
export function glossaryReviewer(terms: readonly ReviewTerm[]): (request: ReviewRequest) => ReviewEdit[] {
  const known = readTerms(terms)
  const rules = new Map<string, Rule>()
  known.forEach((term, index) => {
    const { source, target, kind } = term
    const folded = lower(source)
    const edit = place(source, { start: 0, end: source.length, before: source, after: target, kind })
    const [negations, runs] = guarded(`${source}\n${target}`, false, false) as [Token[], Token[]]
    const reason = !folded ? "empty" : rules.has(folded) ? "duplicate" : typeof edit === "string" ? edit
      : runs.length ? "number" : negations.length ? "negation" : refuse(source, edit, pairsOf([term]))
    if (reason) throw new TypeError(`Term ${index} can never be used: ${reason}`)
    rules.set(folded, term)
  })
  const sorted = [...rules].sort(([a], [b]) => codePoints(b) - codePoints(a))
  const reviewer = ({ text }: ReviewRequest) => {
    const folded = lower(text), taken = new Uint8Array(text.length), edits: ReviewEdit[] = []
    const isInWord = (at: number) => /^\w\w$/.test(text.slice(at - 1, at + 1))
    for (const [source, { target, kind, notAfter, notBefore }] of sorted) {
      for (let at = folded.indexOf(source), end = 0; at >= 0; at = folded.indexOf(source, end)) {
        end = at + source.length
        if (taken.subarray(at, end).includes(1) || isInWord(at) || isInWord(end) ||
            notAfter.some((guard) => folded.endsWith(guard, at)) || notBefore.some((guard) => folded.startsWith(guard, end))) {
          end = at + 1
          continue
        }
        taken.fill(1, at, end)
        const before = text.slice(at, end)
        const after = kind !== "casing" && /^[A-Z]/.test(before) && !/[A-Z]/.test(target) ? target.replace(/^[a-z]/, (char) => char.toUpperCase()) : target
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
export function toCodePointEdits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[]
export function toCodePointEdits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[] {
  return convert(edits, (at) => at > 0 ? codePoints(text.slice(0, at)) + Math.max(0, at - text.length) : at)
}

/** Edits of the Python package with the offsets of a JavaScript string. */
export function toUtf16Edits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[]
export function toUtf16Edits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[] {
  const chars = [...text]
  return convert(edits, (at) => Number.isInteger(at) && at > 0 ? chars.slice(0, at).join("").length + Math.max(0, at - chars.length) : at)
}

export function createReviewController(reviewer: Reviewer, options: ReviewControllerOptions = {}): ReviewController {
  const { timeoutMs = 3000, maxPending = 16, onChange } = options
  for (const [name, value] of Object.entries({ timeoutMs, maxPending })) {
    if (!Number.isInteger(value) || value < 1 || value >= 2 ** 31) throw new RangeError(`${name} must be a positive integer`)
  }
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

  const view = ({ id, state, request: { text }, outcome, error, undone }: Shown): ReviewSnapshot => ({
    utteranceId: id, state, rawText: text, displayText: undone ? text : outcome.text, edits: outcome.edits.map((edit) => ({ ...edit })),
    error: error && `review-${error}`, canUndo: outcome.edits.length > 0 && !undone, canRedo: undone })
  const snapshot = (id: string) => view(utterances.get(id) ??
    { id, state: "listening", request: { text: "" }, outcome: { text: "", edits: [] }, error: null, undone: false })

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

  function settle(utterance: Utterance, error: Failure | null, outcome?: ReviewOutcome): void {
    const state = error || !outcome ? "skipped" : outcome.edits.length ? "reviewed" : "unchanged"
    clearTimeout(utterance.timer)
    open.delete(utterance)
    utterance.state = state
    utterance.error = error
    counts[state]++
    if (error) counts[error === "timeout" ? "timeouts" : error]++
    if (outcome) {
      utterance.outcome = outcome
      counts.appliedEdits += outcome.edits.length
      counts.rejectedEdits += outcome.rejected.length
    } else utterance.abort.abort()
    tell(utterance)
    if (!open.size) waiters.forEach((done) => done())
  }

  async function review(utterance: Utterance): Promise<void> {
    await null
    const { request } = utterance, isNow = (state: ReviewState) => open.has(utterance) && utterance.state === state
    if (!isNow("committed")) return
    utterance.state = "reviewing"
    tell(utterance)
    if (!isNow("reviewing")) return
    let outcome: ReviewOutcome | undefined
    try {
      const answer = await reviewer(request, utterance.abort.signal)
      outcome = judge(request.text, answer, pairs)
    } catch {}
    if (!isNow("reviewing")) counts.late++
    else if (performance.now() > utterance.deadline) {
      counts.late++
      settle(utterance, "timeout")
    } else if (!outcome) settle(utterance, "failed")
    else settle(utterance, outcome.edits.length || !outcome.rejected.length ? null : outcome.rejected[0]![1] < 0 ? "malformed" : "rejected", outcome)
  }

  function begin(id: string, request: ReviewRequest): ReviewSnapshot {
    const { text } = request
    if (typeof id !== "string" || !id || typeof text !== "string") throw new TypeError("Expected an utterance ID and a text")
    if (closed) throw new Error("This controller is closed")
    const old = utterances.get(id)
    if (old) {
      clearTimeout(old.timer)
      open.delete(old)
      old.abort.abort()
    }
    const utterance: Utterance = { id, request: Object.freeze(request), state: "committed", outcome: { text, edits: [], rejected: [] },
      error: null, undone: false, deadline: performance.now() + timeoutMs, timer: undefined, abort: new AbortController() }
    utterances.set(id, utterance)
    if (utterances.size > 4096) utterances.delete([...utterances.values()].find((known) => known !== utterance && !open.has(known))?.id ?? "")
    counts.committed++
    if (open.size >= maxPending) {
      settle(utterance, "busy")
      return view(utterance)
    }
    open.add(utterance)
    utterance.timer = setTimeout(() => settle(utterance, "timeout"), timeoutMs)
    const first = view(utterance)
    void review(utterance)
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
    for (const utterance of [...open]) if (id === undefined || utterance.id === id) settle(utterance, null)
  }

  return {
    commit(id, text, { before, after } = {}) {
      if (![before, after].every((value) => value == null || typeof value === "string")) throw new TypeError("Expected the context to be text")
      const old = utterances.get(id)
      if (!old) return begin(id, { text, before, after, terms })
      if (old.request.text !== text) throw new TypeError("This utterance has another text. Use supersede()")
      return view(old)
    },
    supersede(id, text) {
      return begin(id, { terms, ...utterances.get(id)?.request, text })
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
