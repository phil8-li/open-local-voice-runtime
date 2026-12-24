// The additions of 0.2.0, as a strict host uses them. Needs no DOM types.
import {
  createLongAudioSession,
  joinTranscript,
  type LongAudioEndEvent,
  type LongAudioEvent,
  type LongAudioGapEvent,
  type LongAudioResumeEvent,
  type LongAudioWord,
} from "@phil8-li/open-local-voice-runtime"
import { createPcmNormalizer, encodePcm16, type PcmChunk, type PcmNormalizer } from "@phil8-li/open-local-voice-runtime/pcm"

const session = createLongAudioSession({ recordingId: "r", startIndex: 0, startSample: 0 })
const gap: LongAudioGapEvent = { type: "gap", recordingId: "r", segmentIndex: 0, startSample: 0, endSample: 1, reason: "sleep" }
const end: LongAudioEndEvent = { type: "end", recordingId: "r", state: "completed", endSample: 1, segments: 1 }
export const uncounted: LongAudioEndEvent = { type: "end", recordingId: "r", state: "completed", endSample: 1 }
const resume: LongAudioResumeEvent = { type: "resume", recordingId: "r" }
export const events: LongAudioEvent[] = [gap, resume, end]
const result = session.push(gap)
if (result.status === "accepted") {
  for (const { kind, reason, words = [] } of result.commits) {
    const missing: string | undefined = kind === "gap" ? reason : undefined
    const first: LongAudioWord | undefined = words[0]
    joinTranscript([missing ?? "", first?.text ?? ""])
  }
}
export const missing: number = session.state().gapSamples / 16000 + session.state().stableText.length

const pcm: PcmNormalizer = createPcmNormalizer({ sampleRate: 48000, channels: 2, startSample: session.state().retryFromSample })
const chunks: PcmChunk[] = [...pcm.push([new Float32Array(128), new Float32Array(128)], 0), ...pcm.push(new Int16Array(2)), ...pcm.flush()]
export const bytes: Uint8Array[] = chunks.map((chunk) => encodePcm16(chunk.samples))
