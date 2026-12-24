// A strict host that uses the overflow and join options of the consumer and the replay.
import {
  createHeadlessTranscriptConsumer,
  replayVoiceStreamEvents,
  type VoiceSessionTerminalEvent,
  type VoiceStreamReplayOptions,
  type VoiceTranscriptOptions,
} from "@phil8-li/open-local-voice-runtime"

const shared: VoiceTranscriptOptions = { onOverflow: "drop", join: "script" }
const options: VoiceStreamReplayOptions = { ...shared, recordingId: "r", maxSegments: 2 }

export function complete(end: VoiceSessionTerminalEvent): boolean {
  return end.status === "end" && end.droppedSegments === undefined
}
const consumer = createHeadlessTranscriptConsumer({ ...shared, recordingId: "r", onTerminal: complete })
export const refusedSoFar: number = consumer.stats().droppedSegments ?? 0
export const done: boolean = complete(consumer.stop())
export const missing: number = replayVoiceStreamEvents([], options).droppedSegments ?? 0
