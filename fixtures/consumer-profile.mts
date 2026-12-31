// Strict TypeScript consumer check for @phil8-li/open-local-voice-runtime/profile.
import {
  areSimilarSounding,
  createTermProfile,
  openTermProfile,
  soundKey,
  type DisplayHints,
  type FormatKey,
  type LearnReason,
  type ProfileStore,
  type ProfileTerm,
  type TermProfile,
  type TermProfileOptions,
} from "@phil8-li/open-local-voice-runtime/profile"

export async function manageProfile(): Promise<readonly string[]> {
  const mem = new Map<string, string>()
  const store: ProfileStore = {
    load: async (id) => mem.get(id) ?? null,
    save: async (id, data) => {
      mem.set(id, data)
    },
    erase: async (id) => {
      mem.delete(id)
    },
  }
  const opts: TermProfileOptions = { trackContext: true }
  const syncProfile: TermProfile = createTermProfile("sync-user")
  const profile = await openTermProfile("async-user", store, opts)
  const reasons: LearnReason[] = profile.learn("rec-1", "alpha beta", "AlphaBeta", { now: 1 })
  profile.learn("rec-2", "alpha beta", "AlphaBeta", { now: 2 })
  const key: FormatKey = "numberStyle"
  profile.observeFormat("rec-1", key, "digits")
  const hints: DisplayHints = profile.displayHints()
  const terms: ProfileTerm[] = profile.list()
  const similar: boolean = areSimilarSounding("alpha beta", "AlphaBeta")
  const sk: string = soundKey("AlphaBeta")
  void syncProfile
  void reasons
  void hints
  void terms
  void similar
  void sk
  return profile.phrases({ context: "deploy", now: 3 })
}
