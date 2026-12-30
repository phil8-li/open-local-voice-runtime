export type VoiceErrorCode =
  | "permission-denied"
  | "unsupported"
  | "no-speech"
  | "network"
  | "aborted"
  | "unknown"

export type VoiceWordTimestamp = {
  word: string
  startMs: number
  endMs: number
}

export type VoiceTranscriptTimestamps = {
  startMs: number
  endMs: number
  words?: VoiceWordTimestamp[]
}

export type VoiceTranscript = {
  text: string
  isFinal: boolean
  detectedLanguage?: string
  recordingId?: string
  timestamps?: VoiceTranscriptTimestamps
}

export type VoiceStreamEvent =
  | { type: "ready"; recordingId?: string }
  | { type: "end"; recordingId?: string }
  | { type: "error"; code: VoiceErrorCode; recordingId?: string }
  | {
      type: "transcript"
      segmentId: string
      revision: number
      text: string
      isFinal: boolean
      detectedLanguage?: string
      recordingId?: string
      timestamps?: VoiceTranscriptTimestamps
    }

export type VoiceTranscriptEvent = Extract<VoiceStreamEvent, { type: "transcript" }>

export type VoiceStreamTranscriptReducerOptions = {
  recordingId?: string
  maxSegments?: number
  onOverflow?: "drop" | "throw"
}

export type VoiceStreamTranscriptReducer = (
  event: VoiceTranscriptEvent,
) => VoiceTranscript | null

export type VoiceSessionTerminalStatus = "end" | "error" | "cancelled" | "revoked"

export type VoiceSessionTerminalEvent =
  /** droppedSegments: see VoiceTranscriptOptions. Only the headless consumer sets it. */
  | { status: "end"; recordingId?: string; droppedSegments?: number }
  | { status: "error"; code: VoiceErrorCode; recordingId?: string }
  | { status: "cancelled"; reason?: string; recordingId?: string }
  | { status: "revoked"; reason?: string; recordingId?: string }

export type VoiceSessionStatus = "idle" | "ready" | VoiceSessionTerminalStatus

export type VoiceSessionState = {
  readonly recordingId?: string
  readonly status: VoiceSessionStatus
  readonly terminal: VoiceSessionTerminalEvent | null
  readonly deviceReleased: boolean
  readonly bufferedEvents: number
  readonly droppedEvents: number
  readonly transcripts: readonly VoiceTranscript[]
}

export type VoiceSessionPushResult =
  | { status: "accepted"; event: VoiceStreamEvent; transcript?: VoiceTranscript | null }
  | {
      status: "ignored"
      reason: "invalid" | "terminal" | "recording-mismatch" | "stale-or-duplicate" | "segment-limit"
    }
  | { status: "backpressure"; bufferedEvents: number; maxBufferedEvents: number }

export type VoiceSessionOptions = {
  recordingId?: string
  maxSegments?: number
  maxBufferedEvents?: number
  onTerminal?: (event: VoiceSessionTerminalEvent) => void
  onReleaseDevice?: (event: VoiceSessionTerminalEvent) => void
}

export type VoiceSession = {
  push(rawOrEvent: unknown): VoiceSessionPushResult
  drain(maxEvents?: number): VoiceTranscript[]
  cancel(reason?: string): VoiceSessionTerminalEvent
  revoke(reason?: string): VoiceSessionTerminalEvent
  state(): VoiceSessionState
}

/**
 * Internal implementation notes (erased from emitted JS):
 * - scratch buffer checks UTF-8 byte lengths synchronously via encodeInto without leaking bytes.
 * - wellFormed avoids String.prototype.toWellFormed() for pre-2023 browser compatibility.
 * - field() reads own data properties only so proxies/accessors cannot spoof or enumerate extra keys.
 * - segmentLedger unifies ID-keyed and index-keyed admission, dedup, watermark draining, and reconnect reopening.
 */
type SegmentKey = string | number
type LedgerEntry = { revision: number; final: boolean; reopened?: boolean }
type OptionalMeta = { detectedLanguage?: string; recordingId?: string; timestamps?: VoiceTranscriptTimestamps }

export const VOICE_STREAM_MAX_WIRE_BYTES = 65_536
export const VOICE_STREAM_MAX_TEXT_BYTES = 32_768
export const VOICE_STREAM_MAX_SEGMENT_ID_LENGTH = 128
export const VOICE_STREAM_MAX_RECORDING_ID_LENGTH = 128
export const VOICE_STREAM_MAX_LANGUAGE_LENGTH = 64
export const VOICE_STREAM_MAX_TIMESTAMP_WORDS = 2048
export const DEFAULT_MAX_SEGMENTS = 4096
export const DEFAULT_MAX_BUFFERED_EVENTS = 256

const VOICE_STREAM_MAX_TIMESTAMP_WORD_BYTES = 256

const VOICE_ERROR_CODES: readonly VoiceErrorCode[] = [
  "permission-denied",
  "unsupported",
  "no-speech",
  "network",
  "aborted",
  "unknown",
]

const utf8Encoder = new TextEncoder()
const scratch = new Uint8Array(VOICE_STREAM_MAX_WIRE_BYTES)

function fits(value: string, limit: number): boolean {
  if (value.length > limit) return false
  if (value.length * 3 <= limit) return true
  const { read, written } = utf8Encoder.encodeInto(value, scratch)
  return read === value.length && written <= limit
}

function wellFormed(text: string): string {
  return text.replace(/[\ud800-\udfff]/gu, "\ufffd")
}

function repair(snapshot: object): void {
  for (const [key, value] of Object.entries(snapshot)) {
    if (typeof value === "string") (snapshot as Record<string, unknown>)[key] = wellFormed(value)
    else if (value && typeof value === "object") repair(value)
  }
}

function isId(value: unknown, limit = VOICE_STREAM_MAX_RECORDING_ID_LENGTH): value is string {
  return typeof value === "string" && value.length > 0 && fits(value, limit)
}

function assertPositiveSafeInteger(value: number, name: string): void {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new RangeError(`${name} must be a positive integer`)
  }
}

function field(raw: object, key: string): unknown {
  const descriptor = Object.getOwnPropertyDescriptor(raw, key)
  if (!descriptor) return undefined
  if (!Object.hasOwn(descriptor, "value")) throw new TypeError("Unexpected accessor")
  return descriptor.value
}

function isOffset(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
}

function validateTimestamps(raw: unknown): VoiceTranscriptTimestamps | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null
  const startMs = field(raw, "startMs")
  const endMs = field(raw, "endMs")
  const rawWords = field(raw, "words")
  if (!isOffset(startMs) || !isOffset(endMs) || endMs < startMs) return null
  const out: VoiceTranscriptTimestamps = { startMs: startMs + 0, endMs: endMs + 0 }
  if (rawWords === undefined) return out
  if (!Array.isArray(rawWords) || rawWords.length > VOICE_STREAM_MAX_TIMESTAMP_WORDS) return null
  const words = new Array<VoiceWordTimestamp>(rawWords.length)
  for (let i = 0; i < rawWords.length; i++) {
    const item = field(rawWords, String(i))
    if (!item || typeof item !== "object" || Array.isArray(item)) return null
    const word = field(item, "word")
    const wStart = field(item, "startMs")
    const wEnd = field(item, "endMs")
    if (!isId(word, VOICE_STREAM_MAX_TIMESTAMP_WORD_BYTES) ||
        !isOffset(wStart) || !isOffset(wEnd) || wEnd < wStart) return null
    words[i] = { word, startMs: wStart + 0, endMs: wEnd + 0 }
  }
  out.words = words
  return out
}

function cloneTimestamps(t: VoiceTranscriptTimestamps): VoiceTranscriptTimestamps {
  return t.words === undefined
    ? { startMs: t.startMs, endMs: t.endMs }
    : { startMs: t.startMs, endMs: t.endMs, words: t.words.map((w) => ({ word: w.word, startMs: w.startMs, endMs: w.endMs })) }
}

function validateVoiceStreamEventObject(raw: unknown): VoiceStreamEvent | null {
  try {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null
    const type = field(raw, "type")
    const recordingId = field(raw, "recordingId")
    if (recordingId !== undefined && !isId(recordingId)) return null
    if (type === "ready" || type === "end") return recordingId !== undefined ? { type, recordingId } : { type }
    if (type === "error") {
      const code = field(raw, "code") as VoiceErrorCode
      if (!VOICE_ERROR_CODES.includes(code)) return null
      return recordingId !== undefined ? { type, code, recordingId } : { type, code }
    }
    if (type !== "transcript") return null
    const segmentId = field(raw, "segmentId")
    const revision = field(raw, "revision")
    const text = field(raw, "text")
    const isFinal = field(raw, "isFinal")
    const detectedLanguage = field(raw, "detectedLanguage")
    const rawTimestamps = field(raw, "timestamps")
    if (!isId(segmentId, VOICE_STREAM_MAX_SEGMENT_ID_LENGTH) ||
        !isOffset(revision) || typeof text !== "string" || !fits(text, VOICE_STREAM_MAX_TEXT_BYTES) ||
        typeof isFinal !== "boolean" ||
        (detectedLanguage !== undefined &&
          (typeof detectedLanguage !== "string" || !fits(detectedLanguage, VOICE_STREAM_MAX_LANGUAGE_LENGTH)))) return null
    const timestamps = rawTimestamps === undefined ? undefined : validateTimestamps(rawTimestamps)
    if (rawTimestamps !== undefined && !timestamps) return null
    const event: VoiceTranscriptEvent = { type, segmentId, revision: revision + 0, text, isFinal }
    if (timestamps) event.timestamps = timestamps
    if (detectedLanguage !== undefined) event.detectedLanguage = detectedLanguage
    if (recordingId !== undefined) event.recordingId = recordingId
    return event
  } catch {
    return null
  }
}

function copyMeta<T extends OptionalMeta>(src: OptionalMeta, dst: T): T {
  if (src.detectedLanguage !== undefined && Object.hasOwn(src, "detectedLanguage")) dst.detectedLanguage = src.detectedLanguage
  if (src.recordingId !== undefined && Object.hasOwn(src, "recordingId")) dst.recordingId = src.recordingId
  if (src.timestamps !== undefined && Object.hasOwn(src, "timestamps")) dst.timestamps = cloneTimestamps(src.timestamps)
  return dst
}

function cloneTranscriptEvent(event: VoiceTranscriptEvent): VoiceTranscriptEvent {
  return copyMeta<VoiceTranscriptEvent>(event, {
    type: event.type,
    segmentId: event.segmentId,
    revision: event.revision,
    text: event.text,
    isFinal: event.isFinal,
  })
}

function tagOf(event: VoiceStreamEvent): string | undefined {
  return event.recordingId !== undefined && Object.hasOwn(event, "recordingId") ? event.recordingId : undefined
}

function buildTranscript(event: VoiceTranscriptEvent): VoiceTranscript {
  return copyMeta<VoiceTranscript>(event, { text: event.text, isFinal: event.isFinal })
}

export function parseVoiceStreamEvent(raw: unknown): VoiceStreamEvent | null {
  if (typeof raw !== "string" || !fits(raw, VOICE_STREAM_MAX_WIRE_BYTES)) return null
  try {
    return validateVoiceStreamEventObject(JSON.parse(raw))
  } catch {
    return null
  }
}

function snapshot(raw: unknown): VoiceStreamEvent | null {
  return typeof raw === "string" ? parseVoiceStreamEvent(raw) : validateVoiceStreamEventObject(raw)
}

function segmentLedger<T extends LedgerEntry>(limit: number, start = 0) {
  const entries = new Map<SegmentKey, T>()
  let cursor = start
  const check = (key: SegmentKey, revision: number, replace = false): "stale-or-duplicate" | "segment-limit" | null => {
    const prev = entries.get(key)
    const isNum = typeof key === "number"
    if ((isNum && key < cursor) || prev?.final || (!replace && prev && !prev.reopened && revision <= prev.revision)) return "stale-or-duplicate"
    return (isNum ? key - cursor >= limit : !prev && entries.size >= limit) ? "segment-limit" : null
  }
  return {
    check,
    put: (key: SegmentKey, entry: T) => { entries.set(key, entry) },
    admit(key: SegmentKey, entry: T, full = false, replace = false): "stale-or-duplicate" | "segment-limit" | "backpressure" | null {
      const r = check(key, entry.revision, replace)
      if (r) return r
      if (full) return "backpressure"
      entries.set(key, entry)
      return null
    },
    take(): T | undefined {
      const head = entries.get(cursor)
      if (!head?.final) return undefined
      entries.delete(cursor++)
      return head
    },
    drop: (key: SegmentKey) => { entries.delete(key) },
    get: (key: SegmentKey) => entries.get(key),
    head: () => entries.get(cursor),
    next: () => cursor,
    size: () => entries.size,
    open: () => entries.entries(),
    reopen() { for (const e of entries.values()) if (!e.final) e.reopened = true },
    clear: () => entries.clear(),
  }
}

function revisions(recordingId: string | undefined, limit: number) {
  if (recordingId !== undefined && !isId(recordingId)) {
    throw new RangeError(`recordingId must be a non-empty string up to ${VOICE_STREAM_MAX_RECORDING_ID_LENGTH} UTF-8 bytes`)
  }
  assertPositiveSafeInteger(limit, "maxSegments")
  const ledger = segmentLedger<LedgerEntry>(limit)
  return {
    admit: (event: VoiceTranscriptEvent, full: boolean) =>
      ledger.admit(event.segmentId, { revision: event.revision, final: event.isFinal }, full),
    clear: () => ledger.clear(),
  }
}

export function createVoiceStreamTranscriptReducer(
  options: VoiceStreamTranscriptReducerOptions = {},
): VoiceStreamTranscriptReducer {
  const { recordingId, onOverflow } = options
  const ledger = revisions(recordingId, options.maxSegments ?? DEFAULT_MAX_SEGMENTS)
  return (raw) => {
    const event = validateVoiceStreamEventObject(raw)
    if (event?.type !== "transcript" || (recordingId !== undefined && tagOf(event) !== recordingId)) return null
    const reason = ledger.admit(event, false)
    if (reason === "segment-limit" && onOverflow === "throw") throw new Error("Too many voice transcript segments")
    return reason ? null : buildTranscript(event)
  }
}

function eventQueue(limit: number) {
  let slots: (VoiceTranscriptEvent | undefined)[] = []
  let head = 0
  let size = 0
  return {
    get size() { return size },
    push(event: VoiceTranscriptEvent): void {
      if (size === slots.length) {
        const next = new Array<VoiceTranscriptEvent | undefined>(Math.min(limit, Math.max(8, size * 2)))
        for (let i = 0; i < size; i++) next[i] = slots[(head + i) % slots.length]
        slots = next
        head = 0
      }
      slots[(head + size) % slots.length] = event
      size++
    },
    read<T>(maxEvents: number | undefined, project: (item: VoiceTranscriptEvent) => T, consume = true): T[] {
      if (maxEvents !== undefined) assertPositiveSafeInteger(maxEvents, "maxEvents")
      const count = Math.min(maxEvents ?? size, size)
      const result = new Array<T>(count)
      for (let i = 0; i < count; i++) {
        const pos = (head + i) % slots.length
        result[i] = project(slots[pos]!)
        if (consume) slots[pos] = undefined
      }
      if (consume && count) { head = (head + count) % slots.length; size -= count }
      return result
    },
    clear(): void { slots = []; head = size = 0 },
  }
}

type IgnoredReason = Extract<VoiceSessionPushResult, { status: "ignored" }>["reason"]
function rejectionCounts() {
  return { invalid: 0, terminal: 0, "recording-mismatch": 0, "stale-or-duplicate": 0, "segment-limit": 0, backpressure: 0 }
}

export type VoiceSessionStats = {
  status: VoiceSessionStatus
  acceptedEvents: number
  bufferedEvents: number
  peakBufferedEvents: number
  rejections: Record<IgnoredReason | "backpressure", number>
  releaseStatus: "pending" | "not-configured" | "succeeded" | "failed"
}

export type BufferedVoiceSession = VoiceSession & {
  drainEvents(maxEvents?: number): VoiceTranscriptEvent[]
  stats(): VoiceSessionStats
}

export function createVoiceSession(options: VoiceSessionOptions = {}): BufferedVoiceSession {
  return makeSession(options)
}

function makeSession(
  options: VoiceSessionOptions, unregister?: () => void,
  transcript?: ReturnType<typeof transcriptOptions>,
): BufferedVoiceSession {
  const recordingId = options.recordingId
  const ledger = revisions(recordingId, options.maxSegments ?? DEFAULT_MAX_SEGMENTS)
  const maxBufferedEvents = options.maxBufferedEvents ?? DEFAULT_MAX_BUFFERED_EVENTS
  assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents")
  const queue = eventQueue(maxBufferedEvents)
  let { onTerminal, onReleaseDevice } = options
  let status: VoiceSessionStatus = "idle"
  let terminal: VoiceSessionTerminalEvent | null = null
  let releaseStatus: VoiceSessionStats["releaseStatus"] = onReleaseDevice ? "pending" : "not-configured"
  let acceptedEvents = 0
  let peakBufferedEvents = 0
  const rejections = rejectionCounts()

  function transition(next: VoiceSessionTerminalEvent): VoiceSessionTerminalEvent {
    if (terminal !== null) return { ...terminal }
    terminal = next
    status = next.status
    ledger.clear()
    if (status === "cancelled" || status === "revoked" || !queue.size) queue.clear()
    unregister?.()
    unregister = undefined
    const release = onReleaseDevice
    const notify = onTerminal
    onReleaseDevice = onTerminal = undefined
    let releaseError: unknown
    if (release) {
      try {
        release({ ...next })
        releaseStatus = "succeeded"
      } catch (error) {
        releaseStatus = "failed"
        releaseError = error
      }
    }
    try {
      notify?.({ ...next })
    } finally {
      if (releaseStatus === "failed") throw releaseError
    }
    return { ...next }
  }

  function ignore(reason: IgnoredReason): VoiceSessionPushResult {
    rejections[reason]++
    return { status: "ignored", reason }
  }

  function drain<T>(limit: number | undefined, project: (item: VoiceTranscriptEvent) => T): T[] {
    const items = queue.read(limit, project)
    if (terminal && !queue.size) queue.clear()
    return items
  }

  return {
    push(raw): VoiceSessionPushResult {
      if (terminal) return ignore("terminal")
      const event = snapshot(raw)
      if (terminal) return ignore("terminal")
      if (!event) return ignore("invalid")
      if (transcript) repair(event)
      const id = tagOf(event)
      if (recordingId !== undefined && id !== recordingId) return ignore("recording-mismatch")
      if (event.type === "transcript") {
        const reason = ledger.admit(event, queue.size >= maxBufferedEvents)
        if (reason === "backpressure") {
          rejections.backpressure++
          return { status: "backpressure", bufferedEvents: queue.size, maxBufferedEvents }
        }
        if (reason) {
          const result = ignore(reason)
          if (reason === "segment-limit") transcript?.refuse(event)
          return result
        }
        queue.push(event)
        acceptedEvents++
        peakBufferedEvents = Math.max(peakBufferedEvents, queue.size)
        return { status: "accepted", event: cloneTranscriptEvent(event), transcript: buildTranscript(event) }
      }
      acceptedEvents++
      const tag = id !== undefined ? { recordingId: id } : {}
      if (event.type === "ready") status = "ready"
      else if (event.type === "end") transition({ status: "end", ...tag })
      else transition({ status: "error", code: event.code, ...tag })
      return { status: "accepted", event }
    },
    drain: (limit) => drain(limit, buildTranscript),
    drainEvents: (limit) => drain(limit, (event) => event),
    cancel: (reason) => transition({
      status: "cancelled", ...(reason !== undefined ? { reason } : {}),
      ...(recordingId !== undefined ? { recordingId } : {}),
    }),
    revoke: (reason = "permission-revoked") => transition({
      status: "revoked", reason, ...(recordingId !== undefined ? { recordingId } : {}),
    }),
    stats: () => ({
      status, acceptedEvents, bufferedEvents: queue.size, peakBufferedEvents,
      rejections: { ...rejections }, releaseStatus,
    }),
    state: () => ({
      ...(recordingId !== undefined ? { recordingId } : {}),
      status, terminal: terminal ? { ...terminal } : null,
      deviceReleased: terminal !== null, bufferedEvents: queue.size,
      droppedEvents: rejections.backpressure, transcripts: queue.read(undefined, buildTranscript, false),
    }),
  }
}

export type RecordingRouterOptions = Pick<VoiceSessionOptions, "maxSegments" | "maxBufferedEvents"> & {
  maxRecordings?: number
}

export function createRecordingRouter(options: RecordingRouterOptions = {}) {
  const { maxRecordings = 256, maxSegments = DEFAULT_MAX_SEGMENTS, maxBufferedEvents = DEFAULT_MAX_BUFFERED_EVENTS } = options
  assertPositiveSafeInteger(maxRecordings, "maxRecordings")
  assertPositiveSafeInteger(maxSegments, "maxSegments")
  assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents")
  const sessions = new Map<string, BufferedVoiceSession>()
  const rejections = rejectionCounts()
  let peakActive = 0, routedEvents = 0, terminated = 0, releaseFailures = 0
  return {
    register(recordingId: string, overrides: Omit<VoiceSessionOptions, "recordingId"> = {}): BufferedVoiceSession {
      const { onReleaseDevice, onTerminal, maxSegments: segs, maxBufferedEvents: cap } = overrides
      if (!isId(recordingId)) throw new RangeError("Invalid recordingId")
      if (sessions.has(recordingId)) throw new Error("Recording already active")
      if (sessions.size >= maxRecordings) throw new RangeError("Too many active recordings")
      const session = makeSession({
        recordingId, maxSegments: segs ?? maxSegments, maxBufferedEvents: cap ?? maxBufferedEvents,
        ...(onReleaseDevice ? { onReleaseDevice: (e) => { try { onReleaseDevice(e) } catch (err) { releaseFailures++; throw err } } } : {}),
        ...(onTerminal ? { onTerminal } : {}),
      }, () => { sessions.delete(recordingId); terminated++ })
      sessions.set(recordingId, session)
      peakActive = Math.max(peakActive, sessions.size)
      return session
    },
    push(raw: unknown): VoiceSessionPushResult {
      const event = snapshot(raw)
      const session = event && tagOf(event) && sessions.get(tagOf(event)!)
      if (!session) {
        const reason = event ? "recording-mismatch" : "invalid"
        rejections[reason]++
        return { status: "ignored", reason }
      }
      routedEvents++
      const result = session.push(event)
      if (result.status === "ignored") rejections[result.reason]++
      if (result.status === "backpressure") rejections.backpressure++
      return result
    },
    stats: () => ({ activeRecordings: sessions.size, peakActive, terminated, releaseFailures, routedEvents, rejections: { ...rejections } }),
  }
}

/** Half-open sample offsets in the 16 kHz mono stream, excluding decoder overlap. */
export type LongAudioRange = { startSample: number; endSample: number }
export type LongAudioError = { reason: string; recoverable: boolean; retryHint: string }
export type LongAudioGap = LongAudioRange & LongAudioError
export type LongAudioWord = LongAudioRange & { text: string }
export type LongAudioSegment = LongAudioRange & {
  type: "transcript"
  recordingId: string
  segmentIndex: number
  revision: number
  text: string
  isFinal: boolean
  /** "gap" commits hold no text: `reason` says why the audio was never recognized. */
  kind?: "speech" | "silence" | "gap"
  /** Start of `text` that later partials keep. The final can still differ: see `revised`. */
  stableText?: string
  language?: string
  reason?: string
  /** Cut at the length limit, not at a pause. */
  forced?: boolean
  /** The final does not start with the last stable text. */
  revised?: boolean
  /** Peak level of the range. On a silence commit it shows how loud the skipped audio was. */
  levelDbfs?: number
  words?: LongAudioWord[]
}
/** Audio that was never captured or never recognized. It takes one index, like a final. */
export type LongAudioGapEvent = LongAudioRange & {
  type: "gap"
  recordingId: string
  segmentIndex: number
  reason: string
}
export type LongAudioEndEvent = {
  type: "end"
  recordingId: string
  state: "completed" | "cancelled" | "failed"
  endSample: number
  /** All finals and gaps of the recording. With it, an end that overtook some of them waits for them. */
  segments?: number
}
/** The producer goes on, after an `error` or in a new process, with the first sample that has no final. */
export type LongAudioResumeEvent = { type: "resume"; recordingId: string }
export type LongAudioEvent =
  | { type: "input"; recordingId: string; endSample: number }
  | LongAudioResumeEvent
  | LongAudioSegment
  | LongAudioGapEvent
  | LongAudioEndEvent
  | ({ type: "error"; recordingId: string } & LongAudioError)

export type LongAudioProgress = {
  recordingId: string
  state: "recording" | "recoverable" | "failed" | "cancelled" | "completed"
  inputRange: LongAudioRange
  confirmedRange: LongAudioRange
  pendingTail: LongAudioRange
  /** The first 1,000 committed gaps, then the tail that an error left open. */
  gaps: LongAudioGap[]
  /** Samples in all committed gaps, listed or not. A completed recording can have some. */
  gapSamples: number
  error: LongAudioError | null
  /** Next unconfirmed index, initially startIndex. */
  segmentIndex: number
  elapsedMs: number
  retryFromSample: number
  partialText: string
  /** Start of partialText that will not change before the final. */
  stableText: string
  finalText: string
}

export type LongAudioPushResult =
  | { status: "accepted"; commits: LongAudioSegment[] }
  | { status: "ignored"; reason: "invalid" | "recording-mismatch" | "terminal" | "paused" | "stale-or-duplicate" }
  | { status: "backpressure"; segmentIndex: number; maxSegments: number }

export type LongAudioSession = {
  push(raw: unknown): LongAudioPushResult
  state(): LongAudioProgress
  resume(): LongAudioProgress
  finish(): LongAudioProgress
  cancel(): LongAudioProgress
}

export type LongAudioSessionOptions = {
  recordingId: string
  /** Size of the reorder window, not a lifetime count. */
  maxSegments?: number
  /** Set false and consume push().commits for memory independent of transcript length. */
  collectText?: boolean
  /** Continue after stored commits: the last segmentIndex + 1, and the last endSample as startSample. */
  startIndex?: number
  startSample?: number
}

const MAX_LISTED_GAPS = 1000
const STARTS_CJK = /^[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef\u{20000}-\u{3ffff}]/u

type TextJoiner = { add(part: string): void; text(): string }
function transcriptJoiner(mode: "script" | "space" = "script"): TextJoiner {
  let text = ""
  let last = ""
  return {
    add(part: string): void {
      if (!part) return
      if (text && (mode === "space" || !(part >= "\u3000" && STARTS_CJK.test(part) &&
          STARTS_CJK.test(last.slice(last.codePointAt(last.length - 2)! > 0xffff ? -2 : -1))))) text += " "
      text += part
      last = part
    },
    text: () => text,
  }
}

export function joinTranscript(parts: Iterable<string>): string {
  const joined = transcriptJoiner()
  for (const part of parts) joined.add(part)
  return joined.text()
}

function longAudioWords(raw: unknown): LongAudioWord[] | null {
  if (!Array.isArray(raw)) return null
  const { length } = raw
  if (!length || length > VOICE_STREAM_MAX_TIMESTAMP_WORDS) return null
  const words: LongAudioWord[] = []
  for (let i = 0; i < length; i++) {
    const item = field(raw, String(i))
    const text = safeField(item, "text")
    const startSample = safeField(item, "startSample")
    const endSample = safeField(item, "endSample")
    if (typeof text !== "string" || !text || !fits(text, VOICE_STREAM_MAX_TIMESTAMP_WORD_BYTES) ||
        !isOffset(startSample) || !isOffset(endSample) || endSample < startSample) return null
    words.push({ text: wellFormed(text), startSample: startSample + 0, endSample: endSample + 0 })
  }
  return words
}

function addExtras(raw: object, segment: LongAudioSegment): void {
  if (!("kind" in raw || "stableText" in raw || "language" in raw || "levelDbfs" in raw ||
      "forced" in raw || "revised" in raw || "words" in raw)) return
  const kind = safeField(raw, "kind")
  const reason = safeField(raw, "reason")
  const rawStable = safeField(raw, "stableText")
  const stableText = typeof rawStable === "string" ? wellFormed(rawStable) : undefined
  const language = safeField(raw, "language")
  const levelDbfs = safeField(raw, "levelDbfs")
  if (kind === "speech" || kind === "silence") segment.kind = kind
  else if (kind === "gap" && segment.isFinal && !segment.text && isId(reason)) {
    segment.kind = kind
    segment.reason = wellFormed(reason)
  }
  if (stableText !== undefined && segment.text.startsWith(stableText)) segment.stableText = stableText
  if (isId(language, VOICE_STREAM_MAX_LANGUAGE_LENGTH)) segment.language = wellFormed(language)
  if (typeof levelDbfs === "number" && Number.isFinite(levelDbfs)) segment.levelDbfs = levelDbfs + 0
  for (const key of ["forced", "revised"] as const) {
    const value = safeField(raw, key)
    if (typeof value === "boolean") segment[key] = value
  }
  const words = longAudioWords(safeField(raw, "words"))
  if (words) segment.words = words
}

type LongAudioSnapshot = Exclude<LongAudioEvent, LongAudioGapEvent>
type LongAudioLedgerEntry = LedgerEntry & { segment: LongAudioSegment }

function unwrapRaw(raw: unknown): object | null {
  if (typeof raw === "string") {
    if (!fits(raw, VOICE_STREAM_MAX_WIRE_BYTES)) return null
    raw = JSON.parse(raw)
  }
  return raw && typeof raw === "object" && !Array.isArray(raw) ? raw : null
}

function longAudioSnapshot(raw: unknown, sessionId?: string, optionalSamples = false): LongAudioSnapshot | null {
  try {
    const obj = unwrapRaw(raw)
    if (!obj) return null
    const type = field(obj, "type")
    const rawId = field(obj, "recordingId")
    let recordingId: string
    if (sessionId !== undefined) {
      if (rawId !== sessionId && !isId(rawId)) return null
      recordingId = rawId === sessionId ? sessionId : wellFormed(rawId)
    } else {
      if (rawId !== undefined && !isId(rawId)) return null
      recordingId = rawId !== undefined ? wellFormed(rawId) : ""
    }
    if (type === "error") {
      const reason = field(obj, "reason")
      const retryHint = field(obj, "retryHint")
      const recoverable = field(obj, "recoverable")
      if (!isId(reason) || !isId(retryHint, VOICE_STREAM_MAX_TEXT_BYTES) || typeof recoverable !== "boolean") return null
      return { type, recordingId, reason: wellFormed(reason), retryHint: wellFormed(retryHint), recoverable }
    }
    if (type === "resume") return { type, recordingId }
    const endSample = field(obj, "endSample")
    if (type === "input") return isOffset(endSample) ? { type, recordingId, endSample: endSample + 0 } : null
    if (type === "end") {
      if (!isOffset(endSample)) return null
      const state = field(obj, "state")
      const segments = safeField(obj, "segments")
      return state === "completed" || state === "cancelled" || state === "failed"
        ? { type, recordingId, state, endSample: endSample + 0, segments: isOffset(segments) ? segments + 0 : 0 } : null
    }
    if (type !== "transcript" && type !== "gap") return null
    const startSample = field(obj, "startSample")
    const segmentIndex = field(obj, "segmentIndex")
    if (type === "gap") {
      const reason = field(obj, "reason")
      if (!isOffset(endSample) || !isOffset(startSample) || startSample >= endSample || !isOffset(segmentIndex) || !isId(reason)) return null
      return { type: "transcript", recordingId, segmentIndex: segmentIndex + 0, revision: 0, text: "", isFinal: true,
        startSample: startSample + 0, endSample: endSample + 0, kind: "gap", reason: wellFormed(reason) }
    }
    const revision = field(obj, "revision")
    const text = field(obj, "text")
    const isFinal = field(obj, "isFinal")
    const noSamples = optionalSamples && startSample === undefined && endSample === undefined
    if ((!noSamples && (!isOffset(startSample) || !isOffset(endSample) || startSample >= endSample)) ||
        !isOffset(segmentIndex) || !isOffset(revision) || typeof isFinal !== "boolean" || typeof text !== "string" ||
        !fits(text, VOICE_STREAM_MAX_TEXT_BYTES)) return null
    const segment: LongAudioSegment = { type, recordingId, segmentIndex: segmentIndex + 0, revision: revision + 0,
      text: wellFormed(text), isFinal,
      startSample: noSamples ? -1 : (startSample as number) + 0,
      endSample: noSamples ? -1 : (endSample as number) + 0 }
    try { addExtras(obj, segment) } catch {}
    return segment
  } catch {
    return null
  }
}

function validateCursor(maxSegments: number, collectText: boolean, startIndex: number, startSample: number): void {
  assertPositiveSafeInteger(maxSegments, "maxSegments")
  if (typeof collectText !== "boolean") throw new TypeError("Invalid collectText")
  if (!isOffset(startIndex) || !isOffset(startSample) || startSample < startIndex || (!startIndex && startSample)) {
    throw new RangeError("Invalid startIndex")
  }
}

function drainContiguous<T extends { startSample?: number; endSample?: number }>(
  ledger: ReturnType<typeof segmentLedger<LedgerEntry & { segment: T }>>,
  confirmed: number,
  onMismatch: (seg: T, confirmed: number) => void,
  onCommit: (seg: T) => void,
): number {
  while (true) {
    const head = ledger.head()
    if (!head) break
    if (head.segment.startSample !== undefined && head.segment.startSample !== confirmed) {
      onMismatch(head.segment, confirmed)
      break
    }
    const taken = ledger.take()
    if (!taken) break
    const seg = taken.segment
    if (seg.endSample !== undefined) confirmed = seg.endSample
    onCommit(seg)
  }
  return confirmed
}

export function createLongAudioSession({
  recordingId, maxSegments = DEFAULT_MAX_SEGMENTS, collectText = true, startIndex = 0, startSample = 0,
}: LongAudioSessionOptions): LongAudioSession {
  if (!isId(recordingId)) throw new RangeError("Invalid recordingId")
  recordingId = wellFormed(recordingId)
  validateCursor(maxSegments, collectText, startIndex, startSample)
  const ledger = segmentLedger<LongAudioLedgerEntry>(maxSegments, startIndex + 0)
  let status: LongAudioProgress["state"] = "recording"
  let error: LongAudioError | null = null
  let ending: LongAudioEndEvent | null = null
  let input = startSample + 0
  let confirmed = input
  let gapSamples = 0
  let finals = transcriptJoiner()
  const gaps: LongAudioGap[] = []
  const terminal = () => status === "completed" || status === "cancelled" || status === "failed"
  const ignore = (reason: Extract<LongAudioPushResult, { status: "ignored" }>["reason"]): LongAudioPushResult => ({ status: "ignored", reason })
  const ok = (commits: LongAudioSegment[] = []): LongAudioPushResult => ({ status: "accepted", commits })

  function state(): LongAudioProgress {
    const pendingTail = { startSample: confirmed, endSample: input }
    const head = ledger.head()?.segment
    const listed = gaps.map((gap) => ({ ...gap }))
    if (error && confirmed < input) listed.push({ ...pendingTail, ...error })
    return {
      recordingId, state: status, segmentIndex: ledger.next(), elapsedMs: input / 16,
      inputRange: { startSample: 0, endSample: input },
      confirmedRange: { startSample: 0, endSample: confirmed },
      pendingTail, retryFromSample: confirmed, error: error && { ...error },
      gaps: listed, gapSamples,
      partialText: head?.text ?? "", stableText: head?.stableText ?? "", finalText: finals.text(),
    }
  }

  function interrupt(reason: string, retryHint: string, recoverable: boolean): void {
    ledger.clear()
    status = recoverable ? "recoverable" : "failed"
    error = { reason, retryHint, recoverable }
  }

  function addGap({ startSample, endSample, reason = "" }: LongAudioSegment): void {
    gapSamples += endSample - startSample
    const last = gaps.at(-1)
    if (last && last.reason === reason && last.endSample === startSample) last.endSample = endSample
    else if (gaps.length < MAX_LISTED_GAPS) {
      gaps.push({ startSample, endSample, reason, recoverable: false, retryHint: "Record this part again if you need it" })
    }
  }

  function complete(ended: boolean): void {
    if (status !== "recording") return
    if ((!input && !ended) || confirmed !== input || ledger.size()) interrupt("missing-final", "Resume and replay from the last confirmed sample", true)
    else status = "completed"
  }

  function cancel(): void {
    if (terminal()) return
    status = "cancelled"
    ledger.clear()
    finals = transcriptJoiner()
    error = null
  }

  function resume(): void {
    if (status === "recoverable") { status = "recording"; error = null }
  }

  function end(event: LongAudioEndEvent): void {
    ending = ledger.next() < event.segments! && confirmed < event.endSample ? event : null
    if (ending) return
    if (event.state === "completed") complete(true)
    else if (event.state === "cancelled") cancel()
    else interrupt("producer-failed", "Replay the audio in a new recording", false)
  }

  function push(raw: unknown): LongAudioPushResult {
    if (terminal()) return ignore("terminal")
    const event = longAudioSnapshot(raw, recordingId)
    if (terminal()) return ignore("terminal")
    if (!event) return ignore("invalid")
    if (event.recordingId !== recordingId) return ignore("recording-mismatch")
    if (event.type === "error") { interrupt(event.reason, event.retryHint, event.recoverable); return ok() }
    if (event.type === "resume") { ledger.clear(); resume(); return ok() }
    if (event.type === "input") {
      if (event.endSample < input) return ignore("stale-or-duplicate")
      input = event.endSample
      return ok()
    }
    if (event.type === "end") {
      if (event.state === "completed" && status !== "recording") return ignore("paused")
      input = Math.max(input, event.endSample)
      end(event)
      return ok()
    }
    if (status !== "recording") return ignore("paused")
    const index = event.segmentIndex
    const next = ledger.next()
    const check = ledger.check(index, event.revision, event.kind === "gap")
    if (check === "stale-or-duplicate") return ignore(check)
    if (check === "segment-limit") return { status: "backpressure", segmentIndex: next, maxSegments }
    if (event.endSample > input || event.startSample - confirmed < index - next ||
        (index === next && event.startSample !== confirmed)) return ignore("invalid")
    const previous = ledger.get(index)
    if (event.kind === "gap" && previous) event.revision = Math.max(event.revision, previous.revision + 1)
    ledger.put(index, { revision: event.revision, final: event.isFinal, segment: event })
    const commits: LongAudioSegment[] = []
    confirmed = drainContiguous(
      ledger, confirmed,
      () => interrupt("range-mismatch", "Replay from the last confirmed sample", true),
      (seg) => {
        if (seg.kind === "gap") addGap(seg)
        else if (collectText) finals.add(seg.text)
        commits.push(seg)
      },
    )
    if (ending) end(ending)
    return ok(commits)
  }

  return {
    push, state,
    resume: () => { resume(); return state() },
    finish: () => { complete(false); return state() },
    cancel: () => { cancel(); return state() },
  }
}

export type VoiceCapabilityStatus = "available" | "unavailable"

export type VoiceCapabilityDetail = {
  readonly status: VoiceCapabilityStatus
  readonly reason?: string
}

export type VoiceProviderCapabilities = {
  readonly provider: string
  readonly languages: Readonly<Record<string, VoiceCapabilityDetail>>
  readonly hotwords: VoiceCapabilityDetail
  readonly timestamps: VoiceCapabilityDetail
}

type VoiceProviderCapabilityInput = boolean | VoiceCapabilityDetail

type VoiceProviderCapabilitySource = {
  provider?: string
  name?: string
  languages?: readonly string[] | Readonly<Record<string, VoiceProviderCapabilityInput>>
  hotwords?: VoiceProviderCapabilityInput
  timestamps?: VoiceProviderCapabilityInput
}

export type VoiceProviderDescriptor = VoiceProviderCapabilitySource & {
  capabilities?: (() => unknown) | VoiceProviderCapabilitySource
}

export const DEFAULT_CAPABILITY_LANGUAGES = Object.freeze([
  "en",
  "en-US",
  "zh",
  "zh-CN",
  "zh-en",
] as const)

const PS_PREFIX = "Default PocketSphinx "
const psUnavailable = (what: string): VoiceCapabilityDetail => Object.freeze({ status: "unavailable" as const, reason: `${PS_PREFIX}${what}` })

export const DEFAULT_POCKETSPHINX_CAPABILITIES: VoiceProviderCapabilities = Object.freeze({
  provider: "pocketsphinx-en-us",
  languages: Object.freeze({
    en: Object.freeze({ status: "available" as const }),
    "en-US": Object.freeze({ status: "available" as const }),
    zh: psUnavailable("en-US model does not support Mandarin (zh)."),
    "zh-CN": psUnavailable("en-US model does not support Mandarin (zh-CN)."),
    "zh-en": psUnavailable("en-US model does not support Chinese-English code-switching (zh-en)."),
  }),
  hotwords: psUnavailable("clip decoder does not support hotword biasing."),
  timestamps: psUnavailable("clip decoder does not emit segment or word timestamps."),
})

function safeField(raw: unknown, key: string): unknown {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined
  try { return field(raw, key) } catch { return undefined }
}

const isDefaultPocketSphinxProvider = (name: string) => /^pocketsphinx([-_]en[-_]us)?$/.test(name.trim().toLowerCase())
const cloneCapabilityDetail = (d: VoiceCapabilityDetail): VoiceCapabilityDetail =>
  d.reason !== undefined ? { status: d.status, reason: d.reason } : { status: d.status }

function normalizeCapabilityDetail(raw: unknown, unavailableReason: string): VoiceCapabilityDetail {
  if (raw === true) return { status: "available" }
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    const status = safeField(raw, "status")
    const reason = safeField(raw, "reason")
    const clean = typeof reason === "string" && reason.trim() ? reason.trim() : undefined
    if (status === "available") return clean ? { status, reason: clean } : { status }
    if (status === "unavailable") return { status, reason: clean ?? unavailableReason }
  }
  return { status: "unavailable", reason: unavailableReason }
}

function defaultPocketSphinxLanguageDetail(language: string): VoiceCapabilityDetail {
  const known = Object.hasOwn(DEFAULT_POCKETSPHINX_CAPABILITIES.languages, language)
    ? DEFAULT_POCKETSPHINX_CAPABILITIES.languages[language] : undefined
  return known ? cloneCapabilityDetail(known) : { status: "unavailable", reason: `${PS_PREFIX}en-US model does not support ${language}.` }
}

function extractRequestedLanguages(options?: readonly string[] | { readonly languages?: readonly string[] }): readonly string[] {
  const list = Array.isArray(options) ? options
    : options && typeof options === "object" && "languages" in options && Array.isArray(options.languages) ? options.languages
      : DEFAULT_CAPABILITY_LANGUAGES
  const seen = new Set<string>()
  for (const item of list) if (typeof item === "string" && item.trim()) seen.add(item.trim())
  return [...seen]
}

function readDeclaredLanguages(rawLanguages: unknown, providerName: string): Map<string, VoiceCapabilityDetail> {
  const declared = new Map<string, VoiceCapabilityDetail>()
  if (Array.isArray(rawLanguages)) {
    for (let i = 0; i < rawLanguages.length; i++) {
      try {
        const entry = field(rawLanguages, String(i))
        if (typeof entry === "string" && entry.trim()) declared.set(entry.trim(), { status: "available" })
      } catch {}
    }
  } else if (rawLanguages && typeof rawLanguages === "object") {
    try {
      for (const key of Object.keys(rawLanguages)) {
        declared.set(key, normalizeCapabilityDetail(field(rawLanguages, key), `Language '${key}' is unavailable for provider '${providerName}'.`))
      }
    } catch {}
  }
  return declared
}

function definePropertySafe<T>(target: Record<string, T>, key: string, value: T): void {
  Object.defineProperty(target, key, { value, enumerable: true, configurable: true, writable: true })
}

function unavailableCapabilities(providerName: string, requestedLanguages: readonly string[]): VoiceProviderCapabilities {
  const languages: Record<string, VoiceCapabilityDetail> = {}
  for (const lang of requestedLanguages) {
    definePropertySafe(languages, lang, { status: "unavailable", reason: `Provider '${providerName}' did not declare support for language '${lang}'.` })
  }
  return {
    provider: providerName,
    languages,
    hotwords: { status: "unavailable", reason: `Provider '${providerName}' did not declare hotwords support.` },
    timestamps: { status: "unavailable", reason: `Provider '${providerName}' did not declare timestamps support.` },
  }
}

export function probeVoiceProviderCapabilities(
  provider?: VoiceProviderDescriptor | string | null,
  options?: readonly string[] | { readonly languages?: readonly string[] },
): VoiceProviderCapabilities {
  const requested = extractRequestedLanguages(options)
  if (provider == null) {
    const languages: Record<string, VoiceCapabilityDetail> = {}
    for (const lang of requested) definePropertySafe(languages, lang, defaultPocketSphinxLanguageDetail(lang))
    return {
      provider: DEFAULT_POCKETSPHINX_CAPABILITIES.provider,
      languages,
      hotwords: cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.hotwords),
      timestamps: cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.timestamps),
    }
  }
  if (typeof provider === "string") {
    const trimmed = provider.trim()
    return isDefaultPocketSphinxProvider(trimmed)
      ? probeVoiceProviderCapabilities(null, requested)
      : unavailableCapabilities(trimmed || "unknown", requested)
  }
  if (typeof provider !== "object" || Array.isArray(provider)) return unavailableCapabilities("unknown", requested)

  const rawCaps = safeField(provider, "capabilities")
  let capSource: unknown = provider
  let failed = false
  if (typeof rawCaps === "function") {
    try {
      const r = rawCaps.call(provider)
      capSource = r && typeof r === "object" && !Array.isArray(r) ? r : {}
    } catch {
      failed = true
      capSource = {}
    }
  } else if (rawCaps && typeof rawCaps === "object" && !Array.isArray(rawCaps)) capSource = rawCaps

  const names = [safeField(capSource, "provider"), safeField(provider, "provider"), safeField(capSource, "name"), safeField(provider, "name")]
    .filter((v): v is string => typeof v === "string" && v.trim().length > 0)
  const isPS = names.some(isDefaultPocketSphinxProvider)
  const providerName = isPS ? DEFAULT_POCKETSPHINX_CAPABILITIES.provider : (names[0]?.trim() ?? "unknown")
  const pick = (k: string) => failed ? undefined : (safeField(capSource, k) ?? (capSource !== provider ? safeField(provider, k) : undefined))
  const declared = readDeclaredLanguages(pick("languages"), providerName)
  const languages: Record<string, VoiceCapabilityDetail> = {}
  for (const lang of requested) {
    const d = declared.get(lang)
    definePropertySafe(languages, lang, isPS
      ? (lang === "en" || lang === "en-US" ? (d?.status === "unavailable" ? d : { status: "available" }) : defaultPocketSphinxLanguageDetail(lang))
      : (d ?? { status: "unavailable", reason: `Provider '${providerName}' did not declare support for language '${lang}'.` }))
  }
  const feat = (k: "hotwords" | "timestamps") => isPS
    ? cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES[k])
    : normalizeCapabilityDetail(pick(k), `Provider '${providerName}' did not declare ${k} support.`)
  return { provider: providerName, languages, hotwords: feat("hotwords"), timestamps: feat("timestamps") }
}

export type VoiceConfirmedSegment = {
  segmentId: string
  revision: number
  text: string
  detectedLanguage?: string
  recordingId?: string
  timestamps?: VoiceTranscriptTimestamps
}

export type VoiceTranscriptOptions = {
  /**
   * What happens to a new segment above maxSegments. "drop" (default) refuses it, and the result has
   * `droppedSegments`, the number of refused finals: the text is then incomplete, also with status "end".
   * "throw" throws an Error.
   */
  onOverflow?: "drop" | "throw"
  /** How finals become one text. "space" (default): one space between all. "script": the rule of joinTranscript. */
  join?: "space" | "script"
}

export type VoiceStreamReplayOptions = VoiceTranscriptOptions & {
  recordingId?: string
  maxSegments?: number
  abortAfterEventIndex?: number
}

export type VoiceStreamReplayResult = {
  recordingId?: string
  status: VoiceSessionStatus
  acceptedEvents: number
  interimHistory: VoiceTranscriptEvent[]
  confirmedSegments: VoiceConfirmedSegment[]
  confirmedText: string
  rejectedCounts: VoiceSessionStats["rejections"]
  /** Finals refused at maxSegments. Present only when there are some, and then the text is incomplete. */
  droppedSegments?: number
}

export type HeadlessTranscriptConsumer = {
  push(rawOrEvent: unknown): VoiceSessionPushResult
  stop(): VoiceSessionTerminalEvent
  abort(reason?: string): VoiceSessionTerminalEvent
  revoke(reason?: string): VoiceSessionTerminalEvent
  interimText(): string
  confirmedText(): string
  confirmedSegments(): VoiceConfirmedSegment[]
  state(): VoiceSessionState
  /** droppedSegments counts the finals refused so far. */
  stats(): VoiceSessionStats & { droppedSegments?: number }
}

function transcriptOptions({ onOverflow = "drop", join = "space" }: VoiceTranscriptOptions) {
  if (onOverflow !== "drop" && onOverflow !== "throw") throw new RangeError("onOverflow must be drop or throw")
  if (join !== "space" && join !== "script") throw new RangeError("join must be space or script")
  let refused = 0
  return {
    refuse(event: VoiceTranscriptEvent): void {
      if (event.isFinal) refused++
      if (onOverflow === "throw") throw new Error("Too many voice transcript segments")
    },
    id: (recordingId: string | undefined) => (typeof recordingId === "string" ? wellFormed(recordingId) : recordingId),
    dropped: () => (refused ? { droppedSegments: refused } : {}),
    join: (parts: string[]) => (join === "script" ? joinTranscript(parts) : parts.join(" ")),
  }
}

function toConfirmedSegment(event: VoiceTranscriptEvent | VoiceConfirmedSegment): VoiceConfirmedSegment {
  return copyMeta<VoiceConfirmedSegment>(event, {
    segmentId: event.segmentId,
    revision: event.revision,
    text: event.text,
  })
}

function collector(keepHistory = false) {
  const interim = new Map<string, string>()
  const history: VoiceTranscriptEvent[] = []
  const pending: VoiceConfirmedSegment[] = []
  const confirmed: VoiceConfirmedSegment[] = []
  return {
    drain(session: BufferedVoiceSession): void {
      for (const ev of session.drainEvents()) {
        if (ev.isFinal) {
          interim.delete(ev.segmentId)
          pending.push(toConfirmedSegment(ev))
        } else if (keepHistory) {
          history.push(ev)
        } else {
          interim.set(ev.segmentId, ev.text)
        }
      }
    },
    settle(commit: boolean): void {
      if (commit) for (const segment of pending) confirmed.push(segment)
      pending.length = 0
      interim.clear()
    },
    interim, history, confirmed,
  }
}

export function createHeadlessTranscriptConsumer(
  options: VoiceSessionOptions & VoiceTranscriptOptions = {},
): HeadlessTranscriptConsumer {
  const transcript = transcriptOptions(options)
  const { onReleaseDevice, onTerminal, maxSegments, maxBufferedEvents } = options
  const recordingId = transcript.id(options.recordingId)
  const col = collector()
  const marked = (e: VoiceSessionTerminalEvent): VoiceSessionTerminalEvent => e.status === "end" ? { ...e, ...transcript.dropped() } : e
  const session = makeSession({
    ...(recordingId !== undefined ? { recordingId } : {}),
    ...(maxSegments !== undefined ? { maxSegments } : {}),
    ...(maxBufferedEvents !== undefined ? { maxBufferedEvents } : {}),
    ...(onReleaseDevice ? { onReleaseDevice: (e) => onReleaseDevice(marked(e)) } : {}),
    onTerminal: (e) => { col.settle(e.status === "end"); onTerminal?.(marked(e)) },
  }, undefined, transcript)
  const state = (): VoiceSessionState => {
    const s = session.state()
    return { ...s, terminal: s.terminal && marked(s.terminal) }
  }
  return {
    push(raw) {
      const r = session.push(raw)
      if (r.status === "accepted" && r.event.type === "transcript") col.drain(session)
      return r
    },
    stop() {
      const existing = state().terminal
      if (existing) return existing
      session.push(recordingId !== undefined ? { type: "end", recordingId } : { type: "end" })
      return state().terminal!
    },
    abort: (reason = "aborted") => marked(session.cancel(reason)),
    revoke: (reason) => marked(session.revoke(reason)),
    interimText: () => transcript.join([...col.interim.values()]),
    confirmedText: () => transcript.join(col.confirmed.map((s) => s.text)),
    confirmedSegments: () => col.confirmed.map(toConfirmedSegment),
    state,
    stats: () => ({ ...session.stats(), ...transcript.dropped() }),
  }
}

export function replayVoiceStreamEvents(
  events: Iterable<unknown>,
  options: VoiceStreamReplayOptions = {},
): VoiceStreamReplayResult {
  const { maxSegments, abortAfterEventIndex } = options
  if (abortAfterEventIndex !== undefined && !isOffset(abortAfterEventIndex)) {
    throw new RangeError("abortAfterEventIndex must be a non-negative integer")
  }
  const transcript = transcriptOptions(options)
  const recordingId = transcript.id(options.recordingId)
  const session = makeSession({
    ...(recordingId !== undefined ? { recordingId } : {}),
    ...(maxSegments !== undefined ? { maxSegments } : {}),
  }, undefined, transcript)
  const col = collector(true)

  let index = 0
  for (const raw of events) {
    const r = session.push(raw)
    if (r.status === "accepted") {
      if (r.event.type === "transcript") col.drain(session)
      else if (r.event.type === "end" || r.event.type === "error") col.settle(r.event.type === "end")
    }
    if (index++ === abortAfterEventIndex && session.cancel("aborted").status === "cancelled") col.settle(false)
  }

  const stats = session.stats()
  return {
    ...(recordingId !== undefined ? { recordingId } : {}),
    status: stats.status, acceptedEvents: stats.acceptedEvents,
    interimHistory: col.history, confirmedSegments: col.confirmed,
    confirmedText: transcript.join(col.confirmed.map((s) => s.text)),
    rejectedCounts: stats.rejections, ...transcript.dropped(),
  }
}

/**
 * Unified transcript receiver accepting both segmentIndex and segmentId event families.
 * A segment whose range does not fit is `invalid`, but it had text: at least one sample more than the confirmed ones is then missing,
 * and finish() is `incomplete` until a final covers it. A new segment that arrives during a pause is missing audio too. Without sample
 * positions it stays in `unconfirmed` until its key is accepted.
 * An `end` during a pause is ignored, but the samples that it names count as missing until finals cover them.
 * Untagged events are accepted until the first tagged event binds a recordingId; use one receiver per untagged recording.
 */
export type TranscriptReceiverOptions = {
  recordingId?: string
  maxSegments?: number
  collectText?: boolean
  join?: "space" | "script"
  startIndex?: number
  startSample?: number
}

export type ReceivedSegment = {
  key: string | number
  revision: number
  text: string
  isFinal: boolean
  kind?: "speech" | "silence" | "gap"
  reason?: string
  startSample?: number
  endSample?: number
  language?: string
}

export type TranscriptReceiverError = {
  code: "segment-overflow" | "disconnected" | "producer-error" | "missing-final"
  detail?: string
}

export type TranscriptReceiverState = {
  recordingId?: string
  status: "recording" | "paused" | "completed" | "incomplete" | "failed" | "cancelled"
  finalText: string
  partialText: string
  unconfirmed: ReceivedSegment[]
  retryFrom: { segmentIndex?: number; sample?: number } | null
  error: TranscriptReceiverError | null
}

export type TranscriptReceiverPushResult =
  | { status: "accepted"; commits: ReceivedSegment[] }
  | { status: "ignored"; reason: "invalid" | "recording-mismatch" | "terminal" | "paused" | "stale-or-duplicate" }
  | { status: "overflow"; code: "segment-overflow"; maxSegments: number }

export type TranscriptReceiver = {
  push(raw: unknown): TranscriptReceiverPushResult
  disconnect(reason?: string): TranscriptReceiverState
  reconnect(): TranscriptReceiverState
  finish(): TranscriptReceiverState
  cancel(): TranscriptReceiverState
  state(): TranscriptReceiverState
}

type ReceiverEntry = LedgerEntry & { segment: ReceivedSegment }

function receiverSnapshot(raw: unknown): LongAudioSnapshot | VoiceStreamEvent | null {
  try {
    const obj = unwrapRaw(raw)
    if (!obj) return null
    const type = field(obj, "type")
    if (type === "ready" || (type === "error" && field(obj, "code") !== undefined) ||
        (type === "end" && field(obj, "state") === undefined && field(obj, "endSample") === undefined) ||
        (type === "transcript" && field(obj, "segmentId") !== undefined)) {
      if (type === "transcript" && field(obj, "segmentIndex") !== undefined) return null
      const ev = validateVoiceStreamEventObject(obj)
      if (ev) repair(ev)
      return ev
    }
    return longAudioSnapshot(obj, undefined, true)
  } catch {
    return null
  }
}

export function createTranscriptReceiver(options: TranscriptReceiverOptions = {}): TranscriptReceiver {
  const { maxSegments = DEFAULT_MAX_SEGMENTS, collectText = true, join = "script", startIndex = 0, startSample = 0 } = options
  if (options.recordingId !== undefined && !isId(options.recordingId)) throw new RangeError("Invalid recordingId")
  let recId: string | undefined = options.recordingId !== undefined ? wellFormed(options.recordingId) : undefined
  validateCursor(maxSegments, collectText, startIndex, startSample)
  if (join !== "space" && join !== "script") throw new RangeError("join must be space or script")

  const ledger = segmentLedger<ReceiverEntry>(maxSegments, startIndex + 0)
  const overflow = new Set<SegmentKey>()
  let bound = false, family: "id" | "index" | null = startIndex > 0 ? "index" : null
  let status: TranscriptReceiverState["status"] = "recording"
  let error: TranscriptReceiverError | null = null
  let finals = transcriptJoiner(join)
  let input = startSample + 0, confirmed = input, hasSamples = startSample > 0
  let ending: LongAudioEndEvent | null = null

  const done = () => status === "completed" || status === "failed" || status === "cancelled"
  const ignore = (reason: Extract<TranscriptReceiverPushResult, { status: "ignored" }>["reason"]): TranscriptReceiverPushResult => ({ status: "ignored", reason })
  const ok = (commits: ReceivedSegment[] = []): TranscriptReceiverPushResult => ({ status: "accepted", commits })
  const setErr = (next: TranscriptReceiverState["status"], code: TranscriptReceiverError["code"], detail?: string) => {
    status = next
    error = detail ? { code, detail: wellFormed(detail) } : { code }
  }
  const openList = (): ReceivedSegment[] => [...ledger.open()].filter(([, e]) => family === "index" || !e.final)
    .map(([, e]) => ({ ...e.segment })).sort((a, b) => family === "index" ? (a.key as number) - (b.key as number) : 0)

  function state(): TranscriptReceiverState {
    const unconfirmed = openList()
    const p = transcriptJoiner(join)
    if (status === "recording") for (const s of unconfirmed) if (!s.isFinal) p.add(s.text)
    return {
      ...(recId !== undefined ? { recordingId: recId } : {}),
      status, finalText: finals.text(), partialText: p.text(), unconfirmed,
      retryFrom: !done() && family === "index" ? { segmentIndex: ledger.next(), ...(hasSamples ? { sample: confirmed } : {}) } : null,
      error: error && { ...error },
    }
  }

  function reconnect(): TranscriptReceiverState {
    if (!done()) {
      ledger.reopen()
      status = "recording"
      error = overflow.size ? { code: "segment-overflow" } : null
    }
    return state()
  }

  function finish(): TranscriptReceiverState {
    if (!done()) {
      if (overflow.size) setErr("incomplete", "segment-overflow")
      else if (openList().length || confirmed < input) setErr("incomplete", "missing-final")
      else { status = "completed"; error = null }
    }
    return state()
  }

  function cancel(): TranscriptReceiverState {
    if (!done()) { status = "cancelled"; ledger.clear(); finals = transcriptJoiner(join); error = ending = null }
    return state()
  }

  function applyEnd(ev: LongAudioEndEvent): void {
    if (family !== "id" && ev.segments && ledger.next() < ev.segments && confirmed < ev.endSample) {
      ending = ev
      return
    }
    ending = null
    if (ev.state === "completed") finish()
    else if (ev.state === "cancelled") cancel()
    else setErr("failed", "producer-error", "producer-failed")
  }

  function push(raw: unknown): TranscriptReceiverPushResult {
    if (done()) return ignore("terminal")
    const ev = receiverSnapshot(raw)
    if (done()) return ignore("terminal")
    if (!ev) return ignore("invalid")
    const tag = ev.recordingId || undefined
    if (tag !== undefined ? (recId !== undefined && tag !== recId) : bound) return ignore("recording-mismatch")
    const bind = () => { if (tag !== undefined) { recId = tag; bound = true } }

    if (ev.type === "resume") { bind(); reconnect(); return ok() }
    if (ev.type === "ready") { if (status !== "recording") return ignore("paused"); bind(); return ok() }
    if (ev.type === "input") {
      if (ev.endSample < input) return ignore("stale-or-duplicate")
      bind(); input = ev.endSample; hasSamples = true; return ok()
    }
    if (ev.type === "error") {
      bind()
      const rec = "recoverable" in ev ? ev.recoverable : ev.code === "network"
      setErr(rec ? "paused" : "failed", rec ? "disconnected" : "producer-error", "reason" in ev ? ev.reason : ev.code)
      return ok()
    }
    if (ev.type === "end") {
      const endState = "state" in ev ? ev.state : "completed"
      bind()
      if ("endSample" in ev) {
        input = Math.max(input, ev.endSample)
        hasSamples = true
      }
      if (endState === "completed" && status !== "recording") return ignore("paused")
      if ("endSample" in ev) applyEnd(ev)
      else finish()
      return ok()
    }
    const paused = status !== "recording", refuse: typeof ignore = (reason) => ignore(paused ? "paused" : reason)
    const isIdx = "segmentIndex" in ev, evFamily = isIdx ? "index" : "id"
    if (family !== null && family !== evFamily) return refuse("invalid")

    const language = isIdx ? ev.language : ev.detectedLanguage
    const seg: ReceivedSegment = {
      key: isIdx ? ev.segmentIndex : ev.segmentId, revision: ev.revision, text: ev.text, isFinal: ev.isFinal,
      ...(isIdx && ev.kind !== undefined ? { kind: ev.kind } : {}),
      ...(isIdx && ev.reason !== undefined ? { reason: ev.reason } : {}),
      ...(isIdx && ev.startSample >= 0 ? { startSample: ev.startSample, endSample: ev.endSample } : {}),
      ...(language !== undefined ? { language } : {}),
    }
    const replace = seg.kind === "gap"
    const check = ledger.check(seg.key, seg.revision, replace)
    if (check === "stale-or-duplicate") return refuse(check)
    bind()
    family ??= evFamily
    if (check === "segment-limit") {
      overflow.add(!isIdx || overflow.size >= 256 ? "" : seg.key)
      if (paused) return ignore("paused")
      error = { code: "segment-overflow" }
      return { status: "overflow", code: "segment-overflow", maxSegments }
    }
    if (seg.startSample !== undefined) {
      const gap = seg.startSample - confirmed, ahead = (seg.key as number) - ledger.next()
      const wrong = paused || gap < ahead || (!ahead && gap)
      hasSamples = true
      input = Math.max(input, seg.endSample!, wrong ? confirmed + 1 : 0)
      if (wrong) return refuse("invalid")
    }

    const prev = ledger.get(seg.key)
    if (paused) {
      if (!prev) ledger.put(seg.key, { revision: 0, final: false, segment: { ...seg, isFinal: false } })
      return ignore("paused")
    }
    if (replace && prev) seg.revision = Math.max(seg.revision, prev.revision + 1)
    ledger.put(seg.key, { revision: seg.revision, final: seg.isFinal, segment: seg })

    const commits: ReceivedSegment[] = []
    const commit = (s: ReceivedSegment) => {
      if (collectText && s.kind !== "gap") finals.add(s.text)
      commits.push({ ...s })
    }
    if (!isIdx) {
      if (seg.isFinal) commit(seg)
    } else {
      overflow.delete(seg.key)
      confirmed = drainContiguous(
        ledger, confirmed,
        (s, at) => { ledger.drop(s.key); input = Math.max(input, at + 1); setErr("paused", "producer-error", "range-mismatch") },
        commit,
      )
      if (!overflow.size && error?.code === "segment-overflow") error = null
      if (ending) applyEnd(ending)
    }
    return ok(commits)
  }

  return {
    push, reconnect, finish, cancel, state,
    disconnect: (reason) => { if (!done()) setErr("paused", "disconnected", reason); return state() },
  }
}
