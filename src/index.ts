export type VoiceErrorCode =
  | "permission-denied"
  | "unsupported"
  | "no-speech"
  | "network"
  | "aborted"
  | "unknown"

export type VoiceTranscript = {
  text: string
  isFinal: boolean
  detectedLanguage?: string
  recordingId?: string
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
  | { status: "end"; recordingId?: string }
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

export const VOICE_STREAM_MAX_WIRE_BYTES = 65_536
export const VOICE_STREAM_MAX_TEXT_BYTES = 32_768
export const VOICE_STREAM_MAX_SEGMENT_ID_LENGTH = 128
export const VOICE_STREAM_MAX_RECORDING_ID_LENGTH = 128
export const VOICE_STREAM_MAX_LANGUAGE_LENGTH = 64
export const DEFAULT_MAX_SEGMENTS = 4096
export const DEFAULT_MAX_BUFFERED_EVENTS = 256

const VOICE_ERROR_CODES: readonly VoiceErrorCode[] = [
  "permission-denied",
  "unsupported",
  "no-speech",
  "network",
  "aborted",
  "unknown",
]

const utf8Encoder = new TextEncoder()

// No encoded bytes escape this synchronous size check. encodeInto never writes a
// partial code point, so a short read also catches split surrogate-pair limits.
const scratch = new Uint8Array(VOICE_STREAM_MAX_WIRE_BYTES)
function fits(value: string, limit: number): boolean {
  if (value.length > limit) return false
  if (value.length * 3 <= limit) return true
  const { read, written } = utf8Encoder.encodeInto(value, scratch)
  return read === value.length && written <= limit
}

function isId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && fits(value, VOICE_STREAM_MAX_RECORDING_ID_LENGTH)
}

function assertPositiveSafeInteger(value: number, name: string): void {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new RangeError(`${name} must be a positive integer`)
  }
}

// Use only own data properties. Unknown fields needn't even be enumerated.
function field(raw: object, key: string): unknown {
  const descriptor = Object.getOwnPropertyDescriptor(raw, key)
  if (!descriptor) return undefined
  if (!Object.hasOwn(descriptor, "value")) throw new TypeError("Unexpected accessor")
  return descriptor.value
}

function validateVoiceStreamEventObject(raw: unknown): VoiceStreamEvent | null {
  try {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null
    const type = field(raw, "type")
    const recordingId = field(raw, "recordingId")
    if (recordingId !== undefined && !isId(recordingId)) return null
    const tag = recordingId !== undefined ? { recordingId } : {}
    if (type === "ready" || type === "end") return { type, ...tag }
    if (type === "error") {
      const code = field(raw, "code") as VoiceErrorCode
      return VOICE_ERROR_CODES.includes(code) ? { type, code, ...tag } : null
    }
    if (type !== "transcript") return null
    const segmentId = field(raw, "segmentId")
    const revision = field(raw, "revision")
    const text = field(raw, "text")
    const isFinal = field(raw, "isFinal")
    const detectedLanguage = field(raw, "detectedLanguage")
    if (
      typeof segmentId !== "string" || !segmentId || !fits(segmentId, VOICE_STREAM_MAX_SEGMENT_ID_LENGTH) ||
      typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 0 ||
      typeof text !== "string" || !fits(text, VOICE_STREAM_MAX_TEXT_BYTES) ||
      typeof isFinal !== "boolean" ||
      (detectedLanguage !== undefined &&
        (typeof detectedLanguage !== "string" || !fits(detectedLanguage, VOICE_STREAM_MAX_LANGUAGE_LENGTH)))
    ) return null
    return {
      type, segmentId, revision, text, isFinal,
      ...(detectedLanguage !== undefined ? { detectedLanguage } : {}), ...tag,
    }
  } catch {
    // Revoked proxies and descriptor traps can throw, even from Array.isArray.
    return null
  }
}

function tagOf(event: VoiceStreamEvent): string | undefined {
  return Object.hasOwn(event, "recordingId") ? event.recordingId : undefined
}

function buildTranscript(event: VoiceTranscriptEvent): VoiceTranscript {
  return {
    text: event.text, isFinal: event.isFinal,
    ...(Object.hasOwn(event, "detectedLanguage") ? { detectedLanguage: event.detectedLanguage } : {}),
    ...(Object.hasOwn(event, "recordingId") ? { recordingId: event.recordingId } : {}),
  }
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

function revisions(recordingId: string | undefined, limit: number) {
  if (recordingId !== undefined && !isId(recordingId)) {
    throw new RangeError(`recordingId must be a non-empty string up to ${VOICE_STREAM_MAX_RECORDING_ID_LENGTH} UTF-8 bytes`)
  }
  assertPositiveSafeInteger(limit, "maxSegments")
  const segments = new Map<string, { revision: number; final: boolean }>()
  return {
    admit(event: VoiceTranscriptEvent, full: boolean) {
      const previous = segments.get(event.segmentId)
      if (previous?.final || (previous && event.revision <= previous.revision)) return "stale-or-duplicate"
      if (!previous && segments.size >= limit) return "segment-limit"
      if (full) return "backpressure" // Retrying this revision remains legal.
      segments.set(event.segmentId, { revision: event.revision, final: event.isFinal })
      return null
    },
    clear: () => segments.clear(),
  }
}

/** A final commits once. Tag shared transports with a fresh ID per recording. */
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

class EventQueue {
  private slots: (VoiceTranscriptEvent | undefined)[] = []
  private head = 0
  size = 0

  constructor(private readonly limit: number) {}

  private at(index: number): VoiceTranscriptEvent {
    return this.slots[(this.head + index) % this.slots.length]!
  }

  // The ledger checks capacity before committing each revision.
  push(event: VoiceTranscriptEvent): void {
    if (this.size === this.slots.length) {
      const next = new Array(Math.min(this.limit, Math.max(8, this.size * 2)))
      for (let i = 0; i < this.size; i++) next[i] = this.at(i)
      this.slots = next
      this.head = 0
    }
    this.slots[(this.head + this.size) % this.slots.length] = event
    this.size++
  }

  read<T>(maxEvents: number | undefined, project: (item: VoiceTranscriptEvent) => T, consume = true): T[] {
    if (maxEvents !== undefined) assertPositiveSafeInteger(maxEvents, "maxEvents")
    const count = Math.min(maxEvents ?? this.size, this.size)
    const result = new Array<T>(count)
    for (let i = 0; i < count; i++) {
      result[i] = project(this.at(i))
      if (consume) this.slots[(this.head + i) % this.slots.length] = undefined
    }
    if (consume && count) {
      this.head = (this.head + count) % this.slots.length
      this.size -= count
    }
    return result
  }

  clear(): void {
    this.slots = []
    this.head = this.size = 0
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

// Keep the legacy structural type usable by existing host implementations.
export type BufferedVoiceSession = VoiceSession & {
  drainEvents(maxEvents?: number): VoiceTranscriptEvent[]
  stats(): VoiceSessionStats
}

/** Bounded single-recording session. Device release precedes terminal notification. */
export function createVoiceSession(options: VoiceSessionOptions = {}): BufferedVoiceSession {
  return makeSession(options)
}

function makeSession(options: VoiceSessionOptions, unregister?: () => void): BufferedVoiceSession {
  const recordingId = options.recordingId
  const ledger = revisions(recordingId, options.maxSegments ?? DEFAULT_MAX_SEGMENTS)
  const maxBufferedEvents = options.maxBufferedEvents ?? DEFAULT_MAX_BUFFERED_EVENTS
  assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents")
  const queue = new EventQueue(maxBufferedEvents)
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
      // A proxy descriptor trap may have synchronously revoked this recording.
      if (terminal) return ignore("terminal")
      if (!event) return ignore("invalid")
      const id = tagOf(event)
      if (recordingId !== undefined && id !== recordingId) return ignore("recording-mismatch")
      if (event.type === "transcript") {
        const reason = ledger.admit(event, queue.size >= maxBufferedEvents)
        if (reason === "backpressure") {
          rejections.backpressure++
          return { status: "backpressure", bufferedEvents: queue.size, maxBufferedEvents }
        }
        if (reason) return ignore(reason)
        queue.push(event)
        acceptedEvents++
        peakBufferedEvents = Math.max(peakBufferedEvents, queue.size)
        return { status: "accepted", event: { ...event }, transcript: buildTranscript(event) }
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

/** Only active IDs are retained. Hosts must never recycle a recording ID. */
export function createRecordingRouter(options: RecordingRouterOptions = {}) {
  const { maxRecordings = 256, maxSegments = DEFAULT_MAX_SEGMENTS, maxBufferedEvents = DEFAULT_MAX_BUFFERED_EVENTS } = options
  assertPositiveSafeInteger(maxRecordings, "maxRecordings")
  assertPositiveSafeInteger(maxSegments, "maxSegments")
  assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents")
  const sessions = new Map<string, BufferedVoiceSession>()
  const rejections = rejectionCounts()
  let peakActive = 0
  let routedEvents = 0
  let terminated = 0
  let releaseFailures = 0
  return {
    register(recordingId: string, overrides: Omit<VoiceSessionOptions, "recordingId"> = {}): BufferedVoiceSession {
      const { onReleaseDevice, onTerminal, maxSegments: segments, maxBufferedEvents: capacity } = overrides
      if (!isId(recordingId)) throw new RangeError("Invalid recordingId")
      if (sessions.has(recordingId)) throw new Error("Recording already active")
      if (sessions.size >= maxRecordings) throw new RangeError("Too many active recordings")
      const session = makeSession({
        recordingId, maxSegments: segments ?? maxSegments, maxBufferedEvents: capacity ?? maxBufferedEvents,
        onReleaseDevice: onReleaseDevice && ((event) => {
          try {
            onReleaseDevice(event)
          } catch (error) {
            releaseFailures++
            throw error
          }
        }),
        onTerminal,
      }, () => {
        sessions.delete(recordingId)
        terminated++
      })
      sessions.set(recordingId, session)
      peakActive = Math.max(peakActive, sessions.size)
      return session
    },
    push(raw: unknown): VoiceSessionPushResult {
      const event = snapshot(raw)
      const id = event && tagOf(event)
      const session = id && sessions.get(id)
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
    stats: () => ({
      activeRecordings: sessions.size, peakActive, terminated, releaseFailures, routedEvents,
      rejections: { ...rejections },
    }),
  }
}

/** Half-open sample offsets in the 16 kHz mono stream, excluding decoder overlap. */
export type LongAudioRange = { startSample: number; endSample: number }
export type LongAudioError = { reason: string; recoverable: boolean; retryHint: string }
export type LongAudioGap = LongAudioRange & LongAudioError
export type LongAudioSegment = LongAudioRange & {
  type: "transcript"
  recordingId: string
  segmentIndex: number
  revision: number
  text: string
  isFinal: boolean
}
export type LongAudioEvent =
  | { type: "input"; recordingId: string; endSample: number }
  | LongAudioSegment
  | ({ type: "error"; recordingId: string } & LongAudioError)

export type LongAudioProgress = {
  recordingId: string
  state: "recording" | "recoverable" | "failed" | "cancelled" | "completed"
  inputRange: LongAudioRange
  confirmedRange: LongAudioRange
  pendingTail: LongAudioRange
  gaps: LongAudioGap[]
  error: LongAudioError | null
  /** Next unconfirmed index, initially zero. */
  segmentIndex: number
  elapsedMs: number
  retryFromSample: number
  partialText: string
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
}

function isOffset(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
}

function longAudioSnapshot(raw: unknown): LongAudioEvent | null {
  try {
    if (typeof raw === "string") {
      if (!fits(raw, VOICE_STREAM_MAX_WIRE_BYTES)) return null
      raw = JSON.parse(raw)
    }
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null
    const type = field(raw, "type")
    const recordingId = field(raw, "recordingId")
    if (!isId(recordingId)) return null
    if (type === "error") {
      const reason = field(raw, "reason")
      const retryHint = field(raw, "retryHint")
      const recoverable = field(raw, "recoverable")
      if (!isId(reason) || typeof retryHint !== "string" || !retryHint ||
          !fits(retryHint, VOICE_STREAM_MAX_TEXT_BYTES) || typeof recoverable !== "boolean") return null
      return { type, recordingId, reason, retryHint, recoverable }
    }
    const endSample = field(raw, "endSample")
    if (!isOffset(endSample)) return null
    if (type === "input") return { type, recordingId, endSample }
    if (type !== "transcript") return null
    const startSample = field(raw, "startSample")
    const segmentIndex = field(raw, "segmentIndex")
    const revision = field(raw, "revision")
    const text = field(raw, "text")
    const isFinal = field(raw, "isFinal")
    if (!isOffset(startSample) || startSample >= endSample || !isOffset(segmentIndex) ||
        !isOffset(revision) || typeof isFinal !== "boolean" || typeof text !== "string" ||
        !fits(text, VOICE_STREAM_MAX_TEXT_BYTES)) return null
    return { type, recordingId, segmentIndex, revision, text, isFinal, startSample, endSample }
  } catch {
    return null // Bad JSON, accessors or revoked proxies.
  }
}

/**
 * Report input before its transcripts. Each (recordingId, segmentIndex) owns one
 * contiguous range; even silence needs an empty final. Only the confirmed prefix
 * is durable. After a recoverable error replay from retryFromSample on resume.
 * The host owns capture, transport, transcript approval and unique recording IDs.
 */
export function createLongAudioSession({
  recordingId, maxSegments = DEFAULT_MAX_SEGMENTS, collectText = true,
}: LongAudioSessionOptions): LongAudioSession {
  if (!isId(recordingId)) throw new RangeError("Invalid recordingId")
  assertPositiveSafeInteger(maxSegments, "maxSegments")
  if (typeof collectText !== "boolean") throw new TypeError("Invalid collectText")
  const pending = new Map<number, LongAudioSegment>()
  let status: LongAudioProgress["state"] = "recording"
  let error: LongAudioError | null = null
  let input = 0
  let confirmed = 0
  let next = 0
  let finalText = ""

  function terminal(): boolean {
    return status === "completed" || status === "cancelled" || status === "failed"
  }

  function state(): LongAudioProgress {
    const pendingTail = { startSample: confirmed, endSample: input }
    return {
      recordingId, state: status, segmentIndex: next, elapsedMs: input / 16,
      inputRange: { startSample: 0, endSample: input },
      confirmedRange: { startSample: 0, endSample: confirmed },
      pendingTail, retryFromSample: confirmed, error: error && { ...error },
      gaps: error && confirmed < input ? [{ ...pendingTail, ...error }] : [],
      partialText: pending.get(next)?.text ?? "", finalText,
    }
  }

  function interrupt(reason: string, retryHint: string, recoverable: boolean): void {
    pending.clear()
    status = recoverable ? "recoverable" : "failed"
    error = { reason, retryHint, recoverable }
  }

  function push(raw: unknown): LongAudioPushResult {
    if (terminal()) return { status: "ignored", reason: "terminal" }
    const event = longAudioSnapshot(raw)
    if (terminal()) return { status: "ignored", reason: "terminal" } // Reentrant cancellation.
    if (!event) return { status: "ignored", reason: "invalid" }
    if (event.recordingId !== recordingId) return { status: "ignored", reason: "recording-mismatch" }
    if (event.type === "error") {
      interrupt(event.reason, event.retryHint, event.recoverable)
      return { status: "accepted", commits: [] }
    }
    if (event.type === "input") {
      // Continue measuring missing audio during a disconnect, without retaining it.
      if (event.endSample < input) return { status: "ignored", reason: "stale-or-duplicate" }
      input = event.endSample
      return { status: "accepted", commits: [] }
    }
    if (status !== "recording") return { status: "ignored", reason: "paused" }
    const index = event.segmentIndex
    const previous = pending.get(index)
    if (index < next || previous?.isFinal || (previous && event.revision <= previous.revision)) {
      return { status: "ignored", reason: "stale-or-duplicate" }
    }
    // Reserve room for the missing head even when all future events arrive first.
    if (index - next >= maxSegments) return { status: "backpressure", segmentIndex: next, maxSegments }
    if (event.endSample > input || event.startSample - confirmed < index - next ||
        (index === next && event.startSample !== confirmed)) return { status: "ignored", reason: "invalid" }
    pending.set(index, event)
    const commits: LongAudioSegment[] = []
    // The contiguous index watermark is an exact replay filter, even after eviction.
    while (true) {
      const head = pending.get(next)
      if (!head) break
      if (head.startSample !== confirmed) {
        interrupt("range-mismatch", "Replay from the last confirmed sample", true)
        break
      }
      if (!head.isFinal) break
      pending.delete(next++)
      confirmed = head.endSample
      if (collectText && head.text) finalText += (finalText ? " " : "") + head.text
      commits.push(head)
    }
    return { status: "accepted", commits }
  }

  return {
    push, state,
    resume() {
      if (status === "recoverable") {
        status = "recording"
        error = null
      }
      return state()
    },
    finish() {
      if (status === "recording") {
        if (!input || confirmed !== input || pending.size) {
          interrupt("missing-final", "Resume and replay from the last confirmed sample", true)
        } else {
          status = "completed"
        }
      }
      return state()
    },
    cancel() {
      if (!terminal()) {
        status = "cancelled"
        pending.clear()
        finalText = ""
        error = null
      }
      return state()
    },
  }
}
