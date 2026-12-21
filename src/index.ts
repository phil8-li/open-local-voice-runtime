export type VoiceErrorCode =
  "permission-denied" | "unsupported" | "no-speech" | "network" | "aborted" | "unknown"
export type VoiceTranscript = { text: string; isFinal: boolean; detectedLanguage?: string }
export type VoiceStreamEvent =
  | { type: "ready" | "end" }
  | { type: "error"; code: VoiceErrorCode }
  | {
      type: "transcript"
      segmentId: string
      revision: number
      text: string
      isFinal: boolean
      detectedLanguage?: string
    }

export function parseVoiceStreamEvent(raw: unknown): VoiceStreamEvent | null {
  if (typeof raw !== "string" || raw.length > 65_536) return null
  let value: Record<string, unknown>
  try {
    value = JSON.parse(raw)
  } catch {
    return null
  }
  if (!value || typeof value !== "object") return null
  if (value.type === "ready" || value.type === "end") return { type: value.type }
  if (value.type === "error") {
    const codes: readonly VoiceErrorCode[] = [
      "permission-denied",
      "unsupported",
      "no-speech",
      "network",
      "aborted",
      "unknown",
    ]
    return typeof value.code === "string" && codes.includes(value.code as VoiceErrorCode)
      ? { type: "error", code: value.code as VoiceErrorCode }
      : null
  }
  if (
    value.type !== "transcript" ||
    typeof value.segmentId !== "string" ||
    !value.segmentId ||
    value.segmentId.length > 128 ||
    !Number.isSafeInteger(value.revision) ||
    (value.revision as number) < 0 ||
    typeof value.text !== "string" ||
    value.text.length > 32_768 ||
    typeof value.isFinal !== "boolean"
  )
    return null
  if (
    value.detectedLanguage !== undefined &&
    (typeof value.detectedLanguage !== "string" || value.detectedLanguage.length > 64)
  )
    return null
  return {
    type: "transcript",
    segmentId: value.segmentId,
    revision: value.revision as number,
    text: value.text,
    isFinal: value.isFinal,
    ...(typeof value.detectedLanguage === "string"
      ? { detectedLanguage: value.detectedLanguage }
      : {}),
  }
}

/** Each server text replaces its segment's provisional text. A final commits once, forever. */
export function createVoiceStreamTranscriptReducer() {
  const segments = new Map<string, { revision: number; final: boolean }>()
  return (event: Extract<VoiceStreamEvent, { type: "transcript" }>): VoiceTranscript | null => {
    const previous = segments.get(event.segmentId)
    if (previous?.final || (previous && event.revision <= previous.revision)) return null
    if (!previous && segments.size >= 4096) throw new Error("Too many voice transcript segments")
    segments.set(event.segmentId, { revision: event.revision, final: event.isFinal })
    return {
      text: event.text,
      isFinal: event.isFinal,
      ...(event.detectedLanguage ? { detectedLanguage: event.detectedLanguage } : {}),
    }
  }
}
