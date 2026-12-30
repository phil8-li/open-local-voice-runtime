// Strict consumer type check for createTranscriptReceiver, PCM area mode, and joinPunctuation.
import {
  createTranscriptReceiver,
  type ReceivedSegment,
  type TranscriptReceiver,
  type TranscriptReceiverPushResult,
  type TranscriptReceiverState,
} from "@phil8-li/open-local-voice-runtime"
import { createPcmNormalizer } from "@phil8-li/open-local-voice-runtime/pcm"
import { joinPunctuation } from "@phil8-li/open-local-voice-runtime/display"

export function runReceiverAndHelpers(raw: unknown): {
  result: TranscriptReceiverPushResult
  state: TranscriptReceiverState
  first: ReceivedSegment | undefined
  joined: string
  nextSample: number
} {
  const receiver: TranscriptReceiver = createTranscriptReceiver({ maxSegments: 64, join: "script" })
  const result = receiver.push(raw)
  receiver.disconnect("network-drop")
  receiver.reconnect()
  const state = receiver.finish()
  const pcm = createPcmNormalizer({ sampleRate: 48000, channels: 2, mode: "area" })
  pcm.push(new Float32Array([1.5, -0.5, 1.5, -0.5, 1.5, -0.5]), 0)
  return {
    result,
    state,
    first: state.unconfirmed[0],
    joined: joinPunctuation(["增长１０％", "-5%"]),
    nextSample: pcm.nextSample,
  }
}
