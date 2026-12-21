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

function utf8ByteLength(value: string): number {
  return utf8Encoder.encode(value).byteLength
}

function isValidOptionalId(value: unknown, maxLength: number): value is string | undefined {
  if (value === undefined) return true
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= maxLength &&
    utf8ByteLength(value) <= maxLength
  )
}

function assertPositiveSafeInteger(value: number, name: string): void {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new RangeError(`${name} must be a positive integer`)
  }
}

function validateVoiceStreamEventObject(raw: unknown): VoiceStreamEvent | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null
  const value = raw as Record<string, unknown>

  if (!isValidOptionalId(value.recordingId, VOICE_STREAM_MAX_RECORDING_ID_LENGTH)) {
    return null
  }
  const recordingIdField =
    value.recordingId !== undefined ? { recordingId: value.recordingId } : {}

  if (value.type === "ready" || value.type === "end") {
    return { type: value.type, ...recordingIdField }
  }

  if (value.type === "error") {
    return typeof value.code === "string" &&
      VOICE_ERROR_CODES.includes(value.code as VoiceErrorCode)
      ? { type: "error", code: value.code as VoiceErrorCode, ...recordingIdField }
      : null
  }

  if (
    value.type !== "transcript" ||
    typeof value.segmentId !== "string" ||
    !value.segmentId ||
    value.segmentId.length > VOICE_STREAM_MAX_SEGMENT_ID_LENGTH ||
    utf8ByteLength(value.segmentId) > VOICE_STREAM_MAX_SEGMENT_ID_LENGTH ||
    !Number.isSafeInteger(value.revision) ||
    (value.revision as number) < 0 ||
    typeof value.text !== "string" ||
    value.text.length > VOICE_STREAM_MAX_TEXT_BYTES ||
    utf8ByteLength(value.text) > VOICE_STREAM_MAX_TEXT_BYTES ||
    typeof value.isFinal !== "boolean"
  ) {
    return null
  }

  if (
    value.detectedLanguage !== undefined &&
    (typeof value.detectedLanguage !== "string" ||
      value.detectedLanguage.length > VOICE_STREAM_MAX_LANGUAGE_LENGTH ||
      utf8ByteLength(value.detectedLanguage) > VOICE_STREAM_MAX_LANGUAGE_LENGTH)
  ) {
    return null
  }

  return {
    type: "transcript",
    segmentId: value.segmentId,
    revision: value.revision as number,
    text: value.text,
    isFinal: value.isFinal,
    ...(typeof value.detectedLanguage === "string"
      ? { detectedLanguage: value.detectedLanguage }
      : {}),
    ...recordingIdField,
  }
}

function buildTranscript(event: VoiceTranscriptEvent): VoiceTranscript {
  return {
    text: event.text,
    isFinal: event.isFinal,
    ...(event.detectedLanguage !== undefined ? { detectedLanguage: event.detectedLanguage } : {}),
    ...(event.recordingId !== undefined ? { recordingId: event.recordingId } : {}),
  }
}

export function parseVoiceStreamEvent(raw: unknown): VoiceStreamEvent | null {
  if (
    typeof raw !== "string" ||
    raw.length > VOICE_STREAM_MAX_WIRE_BYTES ||
    utf8ByteLength(raw) > VOICE_STREAM_MAX_WIRE_BYTES
  ) {
    return null
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  return validateVoiceStreamEventObject(parsed)
}

/**
 * Each server text replaces its segment's provisional text. A final commits once, forever.
 * When `recordingId` is configured, events with a missing or mismatched `recordingId` are ignored
 * so late finals from another recording cannot mutate this reducer.
 */
export function createVoiceStreamTranscriptReducer(
  options: VoiceStreamTranscriptReducerOptions = {},
): VoiceStreamTranscriptReducer {
  const recordingId = options.recordingId
  if (!isValidOptionalId(recordingId, VOICE_STREAM_MAX_RECORDING_ID_LENGTH)) {
    throw new RangeError(
      `recordingId must be a non-empty string up to ${VOICE_STREAM_MAX_RECORDING_ID_LENGTH} UTF-8 bytes`,
    )
  }
  const maxSegments = options.maxSegments ?? DEFAULT_MAX_SEGMENTS
  assertPositiveSafeInteger(maxSegments, "maxSegments")
  const onOverflow = options.onOverflow ?? "drop"

  const segments = new Map<string, { revision: number; final: boolean }>()
  return (event: VoiceTranscriptEvent): VoiceTranscript | null => {
    if (recordingId !== undefined && event.recordingId !== recordingId) return null
    const previous = segments.get(event.segmentId)
    if (previous?.final || (previous && event.revision <= previous.revision)) return null
    if (!previous && segments.size >= maxSegments) {
      if (onOverflow === "throw") {
        throw new Error("Too many voice transcript segments")
      }
      return null
    }
    segments.set(event.segmentId, { revision: event.revision, final: event.isFinal })
    return buildTranscript(event)
  }
}

/**
 * Bounded voice streaming session with recording isolation, backpressure,
 * single terminal notification, and single device-release callback.
 *
 * `onReleaseDevice` is invoked once on any terminal transition (`end`, `error`,
 * `cancelled`, `revoked`) immediately before `onTerminal`.
 */
export function createVoiceSession(options: VoiceSessionOptions = {}): VoiceSession {
  const recordingId = options.recordingId
  if (!isValidOptionalId(recordingId, VOICE_STREAM_MAX_RECORDING_ID_LENGTH)) {
    throw new RangeError(
      `recordingId must be a non-empty string up to ${VOICE_STREAM_MAX_RECORDING_ID_LENGTH} UTF-8 bytes`,
    )
  }
  const maxSegments = options.maxSegments ?? DEFAULT_MAX_SEGMENTS
  assertPositiveSafeInteger(maxSegments, "maxSegments")
  const maxBufferedEvents = options.maxBufferedEvents ?? DEFAULT_MAX_BUFFERED_EVENTS
  assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents")

  const onTerminal = options.onTerminal
  const onReleaseDevice = options.onReleaseDevice

  const segments = new Map<string, { revision: number; final: boolean }>()
  const pendingTranscripts: VoiceTranscript[] = []
  let status: VoiceSessionStatus = "idle"
  let terminal: VoiceSessionTerminalEvent | null = null
  let deviceReleased = false
  let droppedEvents = 0

  function transition(next: VoiceSessionTerminalEvent): VoiceSessionTerminalEvent {
    if (terminal !== null) return { ...terminal }
    terminal = { ...next }
    status = next.status
    deviceReleased = true
    if (next.status === "cancelled" || next.status === "revoked") {
      pendingTranscripts.length = 0
    }

    let releaseError: unknown
    let hasReleaseError = false
    if (onReleaseDevice) {
      try {
        onReleaseDevice({ ...terminal })
      } catch (err) {
        releaseError = err
        hasReleaseError = true
      }
    }

    if (onTerminal) {
      try {
        onTerminal({ ...terminal })
      } catch (err) {
        if (!hasReleaseError) throw err
      }
    }

    if (hasReleaseError) throw releaseError
    return { ...terminal }
  }

  function resolveRecordingField(eventRecordingId?: string): { recordingId?: string } {
    const id = recordingId ?? eventRecordingId
    return id !== undefined ? { recordingId: id } : {}
  }

  return {
    push(rawOrEvent: unknown): VoiceSessionPushResult {
      if (terminal !== null) {
        return { status: "ignored", reason: "terminal" }
      }
      const event =
        typeof rawOrEvent === "string"
          ? parseVoiceStreamEvent(rawOrEvent)
          : validateVoiceStreamEventObject(rawOrEvent)
      if (!event) {
        return { status: "ignored", reason: "invalid" }
      }
      if (recordingId !== undefined && event.recordingId !== recordingId) {
        return { status: "ignored", reason: "recording-mismatch" }
      }

      if (event.type === "ready") {
        if (status === "idle") status = "ready"
        return { status: "accepted", event }
      }

      if (event.type === "end") {
        transition({ status: "end", ...resolveRecordingField(event.recordingId) })
        return { status: "accepted", event }
      }

      if (event.type === "error") {
        transition({
          status: "error",
          code: event.code,
          ...resolveRecordingField(event.recordingId),
        })
        return { status: "accepted", event }
      }

      const previous = segments.get(event.segmentId)
      if (previous?.final || (previous && event.revision <= previous.revision)) {
        return { status: "ignored", reason: "stale-or-duplicate" }
      }
      if (!previous && segments.size >= maxSegments) {
        return { status: "ignored", reason: "segment-limit" }
      }
      if (pendingTranscripts.length >= maxBufferedEvents) {
        droppedEvents += 1
        return {
          status: "backpressure",
          bufferedEvents: pendingTranscripts.length,
          maxBufferedEvents,
        }
      }

      segments.set(event.segmentId, { revision: event.revision, final: event.isFinal })
      const transcript = buildTranscript(event)
      pendingTranscripts.push(transcript)
      return { status: "accepted", event, transcript: { ...transcript } }
    },

    drain(maxEvents?: number): VoiceTranscript[] {
      if (maxEvents !== undefined) {
        assertPositiveSafeInteger(maxEvents, "maxEvents")
        return pendingTranscripts.splice(0, maxEvents).map((item) => ({ ...item }))
      }
      const items = pendingTranscripts.map((item) => ({ ...item }))
      pendingTranscripts.length = 0
      return items
    },

    cancel(reason?: string): VoiceSessionTerminalEvent {
      return transition({
        status: "cancelled",
        ...(reason !== undefined ? { reason } : {}),
        ...(recordingId !== undefined ? { recordingId } : {}),
      })
    },

    revoke(reason = "permission-revoked"): VoiceSessionTerminalEvent {
      return transition({
        status: "revoked",
        reason,
        ...(recordingId !== undefined ? { recordingId } : {}),
      })
    },

    state(): VoiceSessionState {
      return {
        ...(recordingId !== undefined ? { recordingId } : {}),
        status,
        terminal: terminal ? { ...terminal } : null,
        deviceReleased,
        bufferedEvents: pendingTranscripts.length,
        droppedEvents,
        transcripts: pendingTranscripts.map((item) => ({ ...item })),
      }
    },
  }
}
