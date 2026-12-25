// A strict host can opt in without translating events from either receiver.
import type { LongAudioSegment, VoiceConfirmedSegment, VoiceTranscriptEvent } from "@phil8-li/open-local-voice-runtime"
import {
  createTranscriptDisplaySession, formatTranscriptDisplay, mapDisplayToRaw, mapRawToDisplay,
  toCodePointOffset, toUtf16Offset,
  type DisplayMapping, type DisplaySegment, type TranscriptDisplay, type TranscriptDisplayPushResult,
  type TranscriptDisplayState,
} from "@phil8-li/open-local-voice-runtime/display"

export function project(commit: LongAudioSegment, confirmed: VoiceConfirmedSegment, event: VoiceTranscriptEvent) {
  const segments: DisplaySegment[] = [commit, confirmed, event]
  const view: TranscriptDisplay = formatTranscriptDisplay(segments, { locale: "zh" })
  const raw: DisplayMapping = mapDisplayToRaw(view, 0, view.displayText.length)
  const end = toCodePointOffset(view.rawText, raw.raw.end)
  const session = createTranscriptDisplaySession({ recordingId: commit.recordingId, collectText: false })
  const result: TranscriptDisplayPushResult = session.push(commit)
  const state: TranscriptDisplayState = session.state()
  return {
    view: mapRawToDisplay(view, 0, toUtf16Offset(view.rawText, end)),
    settled: result.status === "accepted" ? result.settled?.displayText : undefined,
    time: state.committed.spans[0]?.timeRange?.startMs,
  }
}
