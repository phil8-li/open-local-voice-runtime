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
