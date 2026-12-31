// Strict TypeScript consumer check for @phil8-li/open-local-voice-runtime/session.
import {
  createRecordingSession,
  type Delivery,
  type LockReason,
  type RecordingSession,
  type RecordingSessionOptions,
  type SessionSnapshot,
  type SessionState,
  type SessionStatus,
  type SessionUpdate,
} from "@phil8-li/open-local-voice-runtime/session"
import { glossaryReviewer } from "@phil8-li/open-local-voice-runtime/review"

export async function driveSession(target: string): Promise<SessionSnapshot> {
  const seen: SessionUpdate[] = []
  const delivered: Delivery[] = []
  const opts: RecordingSessionOptions = {
    recordingId: "strict-rec",
    target,
    deliver: (item) => {
      delivered.push(item)
      return true
    },
    review: {
      reviewer: glossaryReviewer([{ source: "road map", target: "roadmap", kind: "spacing" }]),
      timeoutMs: 1500,
    },
  }
  const session: RecordingSession = createRecordingSession(opts)
  const { snapshot, viewId } = session.attach((update) => {
    seen.push(update)
  })
  const state: SessionState = snapshot.state
  const status: SessionStatus = session.status()
  session.level(new Int16Array([0, 4096, -4096]))
  const reason: LockReason = "edited"
  session.lock(0, reason)
  session.detach(viewId)
  void state
  void status
  void seen
  void delivered
  return session.stop(100)
}
