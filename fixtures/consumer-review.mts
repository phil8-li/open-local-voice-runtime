// Strict consumer type check for the optional review entry point.
import {
  createReviewController,
  glossaryReviewer,
  toCodePointEdits,
  toUtf16Edits,
  validateReview,
  type ReviewController,
  type ReviewEdit,
  type ReviewOutcome,
  type ReviewSnapshot,
  type ReviewTerm,
} from "@phil8-li/open-local-voice-runtime/review"

export async function reviewDemo(terms: readonly ReviewTerm[], raw: string): Promise<ReviewSnapshot> {
  const reviewer = glossaryReviewer(terms)
  const outcome: ReviewOutcome = validateReview(raw, reviewer({ text: raw }), { terms })
  const cp: ReviewEdit[] = toCodePointEdits(raw, outcome.edits)
  const utf16: ReviewEdit[] = toUtf16Edits(raw, cp)
  const controller: ReviewController = createReviewController(() => utf16, { terms })
  controller.commit("u1", raw)
  await controller.wait()
  const undone = controller.undo("u1")
  return undone.canRedo ? controller.redo("u1") : undone
}
