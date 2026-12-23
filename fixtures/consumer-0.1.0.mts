// A host written for 0.1.0. It must compile unchanged against every later 0.x release.
import {
  createHeadlessTranscriptConsumer,
  createLongAudioSession,
  createRecordingRouter,
  createVoiceSession,
  createVoiceStreamTranscriptReducer,
  parseVoiceStreamEvent,
  probeVoiceProviderCapabilities,
  replayVoiceStreamEvents,
  type LongAudioError,
  type LongAudioEvent,
  type LongAudioGap,
  type LongAudioProgress,
  type LongAudioPushResult,
  type LongAudioSegment,
  type LongAudioSession,
  type LongAudioSessionOptions,
  type VoiceSessionPushResult,
  type VoiceStreamEvent,
  type VoiceTranscript,
} from "@phil8-li/open-local-voice-runtime"

const options: LongAudioSessionOptions = { recordingId: "r", maxSegments: 8, collectText: false }
const session: LongAudioSession = createLongAudioSession(options)
const segment: LongAudioSegment = {
  type: "transcript", recordingId: "r", segmentIndex: 0, revision: 0, text: "hi", isFinal: true, startSample: 0, endSample: 1,
}
const events: LongAudioEvent[] = [
  { type: "input", recordingId: "r", endSample: 1 },
  segment,
  { type: "error", recordingId: "r", reason: "network", recoverable: true, retryHint: "replay" },
]
export const counts = events.map((event) => event.type === "input" ? event.endSample : 0)

export function receive(result: LongAudioPushResult): string {
  if (result.status === "accepted") return result.commits.map((commit) => commit.text).join(" ")
  return result.status === "ignored" ? result.reason : String(result.maxSegments)
}
export const text: string = receive(session.push(segment))

export function report(progress: LongAudioProgress): [LongAudioGap[], LongAudioError | null, string] {
  const state: "recording" | "recoverable" | "failed" | "cancelled" | "completed" = progress.state
  return [progress.gaps, progress.error, state + progress.partialText + progress.finalText + progress.retryFromSample]
}
report(session.finish())

const reduce = createVoiceStreamTranscriptReducer({ recordingId: "r", onOverflow: "throw" })
const event: VoiceStreamEvent | null = parseVoiceStreamEvent("{}")
export const transcript: VoiceTranscript | null = event?.type === "transcript" ? reduce(event) : null
const voice = createVoiceSession({ recordingId: "r", onReleaseDevice: () => {} })
export const pushed: VoiceSessionPushResult = voice.push(event)
export const active: number = createRecordingRouter({ maxRecordings: 2 }).stats().activeRecordings
export const confirmed: string = createHeadlessTranscriptConsumer({ recordingId: "r" }).confirmedText()
export const replayed: string = replayVoiceStreamEvents([], { recordingId: "r" }).confirmedText
export const reason: string | undefined = probeVoiceProviderCapabilities(null).languages["zh"]?.reason
