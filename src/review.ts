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
  readonly alternatives?: readonly string[] | undefined
  readonly context?: string | undefined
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
  commit(utteranceId: string, text: string, context?: Omit<ReviewRequest, "text" | "terms">): ReviewSnapshot
  /** Replace unlocked text and discard the prior alternatives. A locked display stays unchanged. */
  supersede(utteranceId: string, text: string): ReviewSnapshot
  /** Stop all reviews that still run, or one of them. An edit that is already shown stays: undo() removes it. */
  cancel(utteranceId?: string): void
  /** Keep the displayed text and prevent further review or undo, also before commit. */
  lock(utteranceId: string): ReviewSnapshot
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
  timer?: ReturnType<typeof setTimeout>
  abort: AbortController
}
type Pairs = ReadonlySet<string>
/**
 * How many words stand before it and after it, and the text that must stay. A group in a pattern is a word whose case and
 * apostrophe do not count, as in "dont" and "Don't".
 */
type Token = [number, number, string]
/** Start, end, the pattern, and the text that counts when it is not the one between them. */
type Span = [number, number, RegExp, string?]
/**
 * What the change breaks. Compared are the numbers, then codes as ABC-XYZ, volume II or MMXX, then with `near` each word after a number,
 * then the negations. Numbers, dates and their words side by side are one: 百分之三点五, 百分之 3.5, "April 14", "3 and a half". So a comma
 * inside, or one that goes, makes another number. A space joins only two of another kind: "3 5 7" is a list, 三点 五个人 a pause.
 * Without `moved` no place is counted.
 */
type Loss = (before: string, after: string, moved: boolean, near: boolean) => ReviewRejection | null
/**
 * How often one to eight units come again at once: "very very very" repeats twice. A spelled word, as "h t t p", repeats nothing,
 * so each of its letters gets a sign of its own. "I I think" does repeat.
 */
type Repeats = (text: string) => number
/**
 * More than 40% of the words change, or more words come or go than fixes of words need: together the edits may add two and take away
 * three. Words that come do not pay for words that go. A text below 20 code points has no limit of 40%.
 */
type Excess = (text: string, edits: readonly ReviewEdit[], pairs: Pairs) => ReviewRejection | null
type Rule = { source: string; target: string; kind: ReviewKind; notAfter: string[]; notBefore: string[] }

const one = (source: string) => new RegExp(source, "u")
const all = (source: string) => new RegExp(source, "gu")
const chars: Chars = (list) => list.replace(/ ?(\w+)/g, "\\u{$1}")
const HAN = chars("3005-3007 3021-3029 3041-3096 309d-309f 30a1-30fa 30fc-30ff 3105-312f 3400-9fff f900-faff 20000-3ffff")
const LETTERS = "0-9A-Za-z" + chars("aa b2 b3 b5 b9 ba bc-be c0-d6 d8-f6 f8-1fff 20d0-218f 2460-24ff 2c00-2dff a640-d7ff fe20-fe2f ff10-ff19 ff21-ff3a ff41-ff5a ff66-ffdc 10000-1cfff 1d400-1efff")
const DIGIT = "\\p{Nd}" + chars("11de0-11de9 b2 b3 b9 bc-be 2070-2089 2150-218b 2460-24ff 2776-2793 3220-32cb 3358-33fe")
const ZH_NUMBER = "零〇一二两兩三四五六七八九十百千万萬亿億半廿卅俩仨壹贰貳叁參肆伍陆陸柒捌玖拾佰仟\\u3021-\\u3029"
const EDGE = "0-9a-z_\\u00c0-\\u024f\\u0300-\\u036f"
const MONEY = "$€£¢¥₩₹₽\\uffe0\\uffe1\\uffe5%‰°№"
const UNIT_WORD = "((kilo|centi|milli)?((me|li)t(er|re)|gram)s?|feet|foot|inch(es)?|(mile|yard|ounce|ton|gallon|pint|degree|second|minute|hour|day|night|week|month|quarter|year|decade)s?|centur(y|ies))"
const UNITS = `([${MONEY}]|percent|[ap]m|mph|lbs?|oz|[ckmgt]?([mgbsw]|wh|hz?)|${UNIT_WORD})`
const COUNT = "(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(twen|thir|four?|fif|six|seven|eigh|nine)t(een|y|ie(s|th))|(hundred|thousand|million|billion|trillion)s?|dozens?)"
const NUMBER = `(${COUNT}(ths?)?|first|second|thirds?|(fif|eigh|nin|twelf)ths?|minus|negative|half|once|twice|double|triple|quarters?(?= (of|to|past) )|(?<!th[ia][st] )(point|dot)(?= ([${DIGIT}]|oh|${COUNT}))|(mon|tues?|wed(nes)?|thu(rs?)?|fri|sat(ur)?|sun)(day)?|(yester|to)day|tomorrow|tonight|(jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)(r?uary|ch|il|ust|(em|o)ber)?|morning|(after)?noon|evening|(mid)?night|midday|weekend|(dai|hour|week|month|year)ly|ago|later|before|after|(dollar|cent|euro|pound|rupee|ruble|peso|franc)s?|yen|yuan|(us|hk|tw|nt|sg|au|ca)d|eur|gbp|jpy|cny|rmb|krw|inr|chf)`
const FAR_UNIT = `( [a-z]+){1,2} ${UNIT_WORD}`

const UNIT = all(`[${HAN}]|[${LETTERS}]+`)
const HAS_HAN = one(`[${HAN}]`)
const HAS_OTHER = one(`(?![${DIGIT}${HAN}])[${LETTERS}]`)
const INSIDE = new RegExp("(?<=\\u200d)[^]|(?<=\\r)\\n|(?<=[\\u{1f1e6}-\\u{1f1ff}])[\\u{1f1e6}-\\u{1f1ff}]|[" + chars("300-36f 483-489 591-5c7 64b-65f 93a-94f e31-e3a e47-e4e 1160-11ff 1ab0-1aff 1dc0-1dff 200d 20d0-20ff 3099 309a fe00-fe0f fe20-fe2f 1f3fb-1f3ff e0020-e01ef") + "]", "uy")
const HIDDEN = one("(?! )[\\s\\p{Cc}\\p{Cs}\\p{NChar}\\p{DI}\\u2800\\ufff9-\\ufffb]")
/**
 * Character lists are hexadecimal ranges, the same as in `review.py`. Some Unicode properties replace a long list: Nd (digits; the one
 * script that is newer than Node 24 stands beside it), NChar (noncharacters), DI (characters that nobody can see), Cc, Cs and white space.
 * INSIDE is a border inside a character, read at one position. A `{0,3}` in a pattern keeps a long text of one word fast.
 */
type Chars = (list: string) => string
/** What an edit of a kind may add or remove. Everything else must stay, in its order. A kind that changes words has null. */
type Free = Record<ReviewKind, RegExp | null>
const FREE: Free = {
  term: null,
  homophone: null,
  casing: /(?!)/g,
  spacing: all(`[\\s\\-/._·]+`),
  punctuation: all(`[\\s\\-/._·'"\`,;:!?()\\[\\]{}~‐-‟•…、。〈-】〔-〜！＂＇-），-／：；？［］｛｝-･]+`),
}
const RUN = all(`([${MONEY}+\\-−–#~±×=<>≤≥≈] +(?=[${DIGIT}]))?([${DIGIT}a-z_${MONEY}+\\-−–#~±×=<>≤≥≈^@&*/\\\\√]|[.'’](?=[${DIGIT}a-z])|(?<=[${DIGIT}])[,:](?=[${DIGIT}]))+(( ?${UNITS}|${FAR_UNIT})(?![${EDGE}]))?`)
const AMOUNT = one(`[${DIGIT}${MONEY}]`)
const WORDS = all(`(?<![${EDGE}])((last|next|this|past|previous|coming|every|each|per|an?|early|late|start|end)[ \\-]+((of|at|in|the|last|next|this) +){0,3}((?=[${DIGIT}])|((few|several|couple( of)?|business|working|other) +)?(${NUMBER}|${UNIT_WORD})(?![${EDGE}]))|(${COUNT}|half|once|twice)${FAR_UNIT}(?![${EDGE}])|${NUMBER}([ \\-]+(and +)?(${NUMBER}|${UNITS}))*(?![${EDGE}]))`)
const ZH_WEEK = "([周週]|星期|[礼禮]拜)"
const ZH_SIDE = "[前后後](?![天日年晚端])"
const ZH_AFTER = `[${DIGIT}${ZH_NUMBER}几幾]`
const ZH_AMOUNT = all(`[几幾]?[${ZH_NUMBER}]+[几幾]?|((?<=${ZH_AFTER} ?)(分之|盎司|品脱|${ZH_SIDE}|[个個公英海毫厘平立方千小星礼禮工作加多来]{0,4}[年月日号號时時点點分秒刻天周週元块塊角毛円岁歲度倍折米里克斤吨噸升方尺寸期拜钟鐘亩畝仑侖磅夜][钟鐘头頭]?)|大?[今明昨后後前当當去次每早晚上下中正清凌深午傍白][天日年晚早晨夜午旬]|[早晚]上|${ZH_WEEK}[日天末]|[上下本这這那每]{1,3}[个個半]?([月季年]度?|${ZH_WEEK}[日天]?)|[年月季]度?)(${ZH_SIDE}|[内內初底末]|(?<!天)中(?![午旬]))?|(?<=${ZH_AFTER} ?)([多来]?[个個]| ?([ckm][gm]|${UNIT_WORD})(?![${EDGE}]))|[第负負前后後上下](?= ?${ZH_AFTER})|[过過]去|[之以][前后後内內外上下]|[^ ]?[币幣镑鎊]|[港台臺日韩韓美欧歐加澳]元|[卢盧][比布]|法郎`)
const NEAR = all(`((?<=[${DIGIT}${ZH_NUMBER}])(?<!(?<![${DIGIT}${ZH_NUMBER}])一)[ ,，、.\\-]{0,2}(?![${ZH_NUMBER}年月日号號时時点點分秒天周週元块塊])|(?<![${EDGE}])${COUNT}([ \\-]+(and +)?${COUNT})*[ ,.\\-]+)(?<w>[${HAN}]{1,3}|[${LETTERS}]+)`)
const NEGATION = all(`[不没沒未别別無无非莫勿否毋甭]|(?<![${EDGE}])((no(t|r|ne|pe|body|thing|where)?|never|neither|cannot|without)(?![${EDGE}])|(?<w>([a-z]*n['’‘\`´ʼ′]|(do(es)?|did|is|are|was|were|ca|wo|(c|w|sh)ould|ha[ds]|have|must|need|ai|sha|might|dare|ought)n ?)t(?![${EDGE}])))`)
const LOOKALIKE = /[a-z][\u0370-\u03bb\u03bd-\u058f]|[\u0370-\u03bb\u03bd-\u058f][a-z]|[\u{1d400}-\u{1d7cb}]/gu
const STOP = all(`(?<![${EDGE}])\\.|\\.(?![${EDGE}])|[!?;。｡…\\u203c\\u2047-\\u2049\\n\\r\\u0085\\u2028\\u2029]`)

const lower = (text: string) => text.replace(/[A-Z]+/g, (run) => run.toLowerCase())
const fold = (text: string) => lower(text.replace(/[！-～]/g, (char) => char.normalize("NFKC")))
const units = (text: string) => text.match(UNIT) ?? []
const codePoints = (text: string) => [...text].length

const repeats: Repeats = (text) => (units(text).join(" ") + " ").toLowerCase()
  .replace(/(?<![^ ])(?:[a-z] )+/g, (run, at) => /^(a |i )\1*$/.test(run) ? run : run.replace(/\w/g, (_, i) => `\0${at + i}`))
  .match(/(?<![^ ])(([^ ]+ ){1,8}?)(?=\1)/g)?.length ?? 0

const loss: Loss = (before, after, moved, near) => {
  const [old, now] = [before, after].map((text) => {
    const folded = fold(text), joined: Span[] = [], count = (part: string) => moved ? units(part).length : 0
    const spans = (pattern: RegExp, source = folded) => [...source.matchAll(pattern)].map(({ 0: all, groups, index }): Span =>
      [index + all.length - (groups?.w ?? all).length, index + all.length, pattern, groups?.w?.replace(/['’‘`´ʼ′ ]/g, "")])
    for (const span of [...spans(RUN), ...spans(WORDS), ...spans(ZH_AMOUNT)].sort(([a], [b]) => a - b)) {
      const [start, end, kind] = span, last = joined.at(-1), gap = folded.slice(last?.[1], start)
      if (kind === RUN && !AMOUNT.test(folded.slice(start, end))) continue
      if (!last || !/^(( +(and|to|past|of|an?|the))+ +)?$/.test(gap) && (kind === last[2] || /[^ ]/.test(gap))) joined.push(span)
      else if (end > last[1]) [, last[1], last[2]] = span
    }
    return [joined, spans(/(?<![A-Za-z])([A-Z]{2,}(-[A-Z]{2,})+|(MM)?[IVX]{2,})(?![A-Za-z])/g, text), near ? spans(NEAR) : [], spans(NEGATION)]
      .map((list) => list.map(([start, end, , word]): Token => [count(text.slice(0, start)), count(text.slice(end)), word ?? text.slice(start, end)]))
  }) as [Token[][], Token[][]]
  const broken = old.findIndex((tokens, i) => tokens.length !== now[i]!.length || tokens.some(([left, right, word], k) =>
    word !== now[i]![k]![2] || left !== now[i]![k]![0] && right !== now[i]![k]![1]))
  return broken < 0 ? null : broken < 3 ? "number" : "negation"
}

/** 1: Chinese or Japanese. 2: another script. 3: both. */
type Script = number
const script = (text: string): Script => +HAS_HAN.test(text) + 2 * +HAS_OTHER.test(fold(text))

const pairKey = (source: string, target: string) => lower(`${source}\0${target}`)
const isListed = ({ before, after }: ReviewEdit, pairs: Pairs) => pairs.has(pairKey(before, after))
const excess: Excess = (text, edits, pairs) => {
  let changed = 0, added = 0, removed = 0
  for (const edit of edits) {
    const [before, after] = [edit.before, edit.after].map((part) => units(part).length) as [number, number]
    changed += Math.max(before, after, 1)
    if (FREE[edit.kind] || isListed(edit, pairs)) continue
    added += Math.max(0, after - before)
    removed += Math.max(0, before - after)
  }
  return codePoints(text) >= 20 && changed * 5 > units(text).length * 2 ? "too-much" : added > 2 || removed > 3 ? "sentence" : null
}
const marks = (text: string, pattern: RegExp) => fold(text).match(pattern) ?? []
const hasMore = (pattern: RegExp, text: string, other: string) => marks(text, pattern).length > marks(other, pattern).length

function refuse(text: string, edit: ReviewEdit, pairs: Pairs): ReviewRejection | null {
  const { start, end, before, after, kind } = edit
  const listed = isListed(edit, pairs), free = FREE[kind]
  const [old, now] = [before, after].map((value) => text.slice(0, start).slice(-200) + value + text.slice(end).slice(0, 200)) as
    [string, string]
  const plain = (value: string) => free ? value.replace(free, "").toLowerCase() : units(value).length > 0
  return HIDDEN.test(after) ? "control-character"
    : script(before) * script(after) === 2 && !listed ? "translation"
    : loss(old, now, true, !listed) ?? (hasMore(LOOKALIKE, now, old) ? "control-character"
    : repeats(after) < repeats(before) ? "repetition"
    : plain(before) !== plain(after) || !plain(before) && !free || kind === "punctuation" && hasMore(/(?<=[a-z])['’ʼ′](?=[a-z])/g, old, now) ? "kind"
    : kind !== "punctuation" && String(marks(old, STOP)) !== String(marks(now, STOP)) ? "sentence"
    : excess("", [edit], pairs) && excess(text, [edit], pairs))
}

function splits(text: string, at: number): boolean {
  INSIDE.lastIndex = at
  return text.codePointAt(at - 1)! > 0xffff || INSIDE.test(text)
}

/** Own data properties only, so that no code of the answer runs. */
type Field = (raw: unknown, key: string | number) => unknown
const field: Field = (raw, key) => Object.getOwnPropertyDescriptor(raw ?? 0, key)?.value

function place(text: string, raw: unknown): ReviewEdit | ReviewRejection {
  const [start, end, before, after, kind] = ["start", "end", "before", "after", "kind"].map((key) => field(raw, key)) as
    [number, number, string, string, ReviewKind]
  return ![start, end].every(Number.isInteger) || start > end || !isKind(kind) ||
      [before, after].some((value) => typeof value !== "string" || value.length > 512 || codePoints(value) > 256) ? "malformed"
    : start < 0 || end > text.length ? "out-of-bounds"
    : splits(text, start) || splits(text, end) || splits(after, 0) ? "split-character"
    : text.slice(start, end) !== before ? "before-mismatch"
    : before === after ? "no-change" : { start, end, before, after, kind }
}

const isKind = (kind: unknown): kind is ReviewKind => typeof kind === "string" && Object.hasOwn(FREE, kind)

function judge(text: string, proposals: unknown, pairs: Pairs): ReviewOutcome {
  let items: (ReviewEdit | ReviewRejection)[] | null | undefined
  try {
    items = Array.isArray(proposals) && proposals.length <= 256 ? Array.from(Array(proposals.length), (_, i) => place(text, field(proposals, i))) : null
  } catch {}
  if (!items) return { text, edits: [], rejected: [["malformed", -1]] }
  const reasons = items.map((a, i) => typeof a === "string" ? a : items.some((b, k) => k !== i && typeof b !== "string" &&
    (a.start === b.start && a.end === b.end || a.start < b.end && b.start < a.end)) ? "overlap" : refuse(text, a, pairs))
  const edits = items.filter((item, i): item is ReviewEdit => !reasons[i]).sort((a, b) => a.start - b.start || a.end - b.end)
  const shown = edits.reduceRight((shown, { start, end, after }) => shown.slice(0, start) + after + shown.slice(end), text)
  const reason = loss(text, shown, false, false) ?? (repeats(shown) < repeats(text) ? "repetition"
    : hasMore(LOOKALIKE, shown, text) ? "control-character" : excess(text, edits, pairs))
  return { text: reason ? text : shown, edits: reason ? [] : edits,
    rejected: reasons.map((known, i) => [known ?? reason, i] as [ReviewRejection, number]).filter(([known]) => known) }
}

function readTerms(terms: readonly ReviewTerm[]): Rule[] {
  return Array.from(terms, (raw: unknown, index) => {
    const { source, target, kind = "term", notAfter = [], notBefore = [] } = (raw ?? {}) as ReviewTerm
    if (!isKind(kind) || ![notAfter, notBefore].every(Array.isArray) ||
        [source, target, ...notAfter, ...notBefore].some((item, i) => typeof item !== "string" || i > 1 && !item)) {
      throw new TypeError(`Term ${index} can never be used: malformed`)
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
  const known = readTerms(terms), rules = new Map<string, Rule>()
  known.forEach((term, index) => {
    const { source, target, kind } = term, folded = lower(source)
    const edit = place(source, { start: 0, end: source.length, before: source, after: target, kind })
    const both = `${source}\n${target}`
    const reason = !folded ? "empty" : rules.has(folded) ? "duplicate" : typeof edit === "string" ? edit
      : marks(both, AMOUNT)[0] ? "number" : marks(both, NEGATION)[0] ? "negation" : refuse(source, edit, pairsOf([term]))
    if (reason) throw new TypeError(`Term ${index} can never be used: ${reason}`)
    rules.set(folded, term)
  })
  const sorted = [...rules].sort(([a], [b]) => codePoints(b) - codePoints(a))
  const reviewer = ({ text }: ReviewRequest) => {
    const folded = lower(text), taken = new Uint8Array(text.length), edits: ReviewEdit[] = []
    const isIn = (at: number) => /^\w\w$/.test(text.slice(at - 1, at + 1))
    for (const [source, { target, kind, notAfter, notBefore }] of sorted) {
      for (let at = -1; (at = folded.indexOf(source, at + 1)) >= 0;) {
        const end = at + source.length
        if (taken.subarray(at, end).includes(1) || isIn(at) || isIn(end) ||
            notAfter.some((item) => folded.endsWith(item, at)) || notBefore.some((item) => folded.startsWith(item, end))) continue
        taken.fill(1, at, end)
        const before = text.slice(at, end)
        const after = kind !== "casing" && /^[A-Z]/.test(before) && /^[a-z][^A-Z]*$/.test(target) ? target[0]!.toUpperCase() + target.slice(1) : target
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
  if ([timeoutMs, maxPending].some((value) => !Number.isInteger(value) || value < 1 || value >= 2 ** 31)) {
    throw new RangeError("Expected positive integers")
  }
  const known = options.terms ? readTerms(options.terms) : glossaries.get(reviewer) ?? []
  const pairs = pairsOf(known)
  const terms = Object.freeze([...new Set(known.map(({ target }) => target))])
  const utterances = new Map<string, Utterance>(), open = new Set<Utterance>(), locked = new Set<string>(), waiters = new Set<() => void>(), told: ReviewSnapshot[] = []
  const counts: ReviewStats = { committed: 0, reviewed: 0, unchanged: 0, skipped: 0, timeouts: 0, failed: 0, malformed: 0, rejected: 0, busy: 0,
    late: 0, appliedEdits: 0, rejectedEdits: 0, callbackErrors: 0, pending: 0 }
  let telling = false, closed = false

  const view = ({ id, state, request: { text }, outcome, error, undone }: Utterance): ReviewSnapshot => ({
    utteranceId: id, state, rawText: text, displayText: undone ? text : outcome.text, edits: outcome.edits.map((edit) => ({ ...edit })),
    error: error && `review-${error}`, canUndo: outcome.edits.length > 0 && !undone && !locked.has(id), canRedo: undone && !locked.has(id) })
  const create = (id: string, state: ReviewState, request: ReviewRequest): Utterance => ({ id, state, request, undone: false, error: null,
    outcome: { text: request.text, edits: [], rejected: [] }, deadline: performance.now() + timeoutMs, abort: new AbortController() })
  const snapshot = (id: string) => view(utterances.get(id) ?? create(id, "listening", { text: "" }))

  function tell(utterance: Utterance): void {
    if (!onChange) return
    told.push(view(utterance))
    if (telling) return
    telling = true
    while (told.length) try { onChange(told.shift()!) } catch { counts.callbackErrors++ }
    telling = false
  }

  function settle(utterance: Utterance, error: Failure | null, outcome?: ReviewOutcome): void {
    clearTimeout(utterance.timer)
    open.delete(utterance)
    utterance.error = error
    counts[utterance.state = error || !outcome ? "skipped" : outcome.edits.length ? "reviewed" : "unchanged"]++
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
      outcome = judge(request.text, await reviewer(request, utterance.abort.signal), pairs)
    } catch {}
    if (!isNow("reviewing")) counts.late++
    else if (performance.now() > utterance.deadline) {
      counts.late++
      settle(utterance, "timeout")
    } else if (!outcome) settle(utterance, "failed")
    else settle(utterance, outcome.edits.length || !outcome.rejected.length ? null : outcome.rejected[0]![1] < 0 ? "malformed" : "rejected", outcome)
  }

  function begin(id: string, request: ReviewRequest): ReviewSnapshot {
    if (typeof id !== "string" || !id || typeof request.text !== "string") throw new TypeError("Expected a text")
    const old = utterances.get(id)
    if (old && locked.has(id)) return view(old)
    if (closed) throw new Error("The controller is closed")
    clearTimeout(old?.timer)
    open.delete(old!)
    old?.abort.abort()
    const utterance = create(id, "committed", Object.freeze(request))
    utterances.set(id, utterance)
    if (utterances.size > 4096) utterances.delete([...utterances.values()].find((item) => item !== utterance && !open.has(item))?.id!)
    counts.committed++
    if (locked.has(id) || open.size >= maxPending) {
      settle(utterance, locked.has(id) ? null : "busy")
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
    if (utterance?.outcome.edits.length && utterance.undone !== undone && !locked.has(id)) {
      utterance.undone = undone
      tell(utterance)
    }
    return snapshot(id)
  }

  function cancel(id?: string): void {
    for (const utterance of [...open]) if (id === undefined || utterance.id === id) settle(utterance, null)
  }

  return {
    commit(id, text, { before, after, context, alternatives = [] } = {}) {
      if (![before, after, context].every((value) => value == null || typeof value === "string") ||
          !Array.isArray(alternatives) || alternatives.some((value) => typeof value !== "string")) throw new TypeError("Expected a text")
      const old = utterances.get(id)
      if (!old) return begin(id, { text, before, after, terms, context, alternatives: Object.freeze([...alternatives]) })
      if (old.request.text !== text) throw new TypeError("Expected the same text")
      return view(old)
    },
    supersede(id, text) {
      return begin(id, { terms, ...utterances.get(id)?.request, text, alternatives: Object.freeze([]) })
    },
    cancel,
    lock(id) {
      if (typeof id !== "string" || !id) throw new TypeError("Expected a text")
      locked.add(id)
      if (locked.size > 4096) locked.delete(locked.values().next().value!)
      cancel(id)
      return snapshot(id)
    },
    undo: (id) => show(id, true),
    redo: (id) => show(id, false),
    snapshot,
    wait: (timeoutMs) => new Promise((resolve) => {
      const done = () => {
        clearTimeout(timer)
        waiters.delete(done)
        resolve(!open.size)
      }
      const timer = timeoutMs === undefined ? timeoutMs : setTimeout(done, timeoutMs)
      waiters.add(done)
      if (!open.size) done()
    }),
    stats: () => ({ ...counts, pending: open.size }),
    close() {
      cancel()
      closed = true
    },
  }
}
