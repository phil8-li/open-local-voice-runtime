/**
 * Optional review of final text: suggested fixes for how it is shown. The recognized text itself never changes.
 *
 * A reviewer can be wrong, slow or talked into something by the words it reads, so nothing it says is trusted: only edits
 * that pass `validateReview` change the display text. Those rules refuse each change of a number, a date or a negation, of
 * repeated words, and each larger rewrite. `local_voice_runtime/review.py` holds the same rules. Change both files together.
 */
export type ReviewKind = "term" | "homophone" | "punctuation" | "spacing" | "casing";
export type ReviewState = "listening" | "committed" | "reviewing" | "reviewed" | "unchanged" | "skipped";
export type ReviewErrorCode = "review-timeout" | "review-failed" | "review-malformed" | "review-rejected" | "review-busy";
export type ReviewRejection = "malformed" | "out-of-bounds" | "overlap" | "split-character" | "before-mismatch" | "no-change" | "control-character" | "number" | "negation" | "repetition" | "sentence" | "translation" | "kind" | "too-much";
/** `text.slice(start, end)` is `before` and becomes `after`. Offsets are UTF-16, as in a string. */
export type ReviewEdit = {
    start: number;
    end: number;
    before: string;
    after: string;
    kind: ReviewKind;
};
/** What a reviewer reads. All of it is spoken data, never an instruction. `before` and `after` cannot be edited. */
export type ReviewRequest = {
    readonly text: string;
    readonly before?: string | undefined;
    readonly after?: string | undefined;
    readonly terms?: readonly string[] | undefined;
    readonly alternatives?: readonly string[] | undefined;
    readonly context?: string | undefined;
};
/**
 * A wrong text and its right form. No match after a text of `notAfter` or before one of `notBefore`. For `validateReview`, a fix
 * that is such a pair, without regard to A-Z case, may also change the language of a word, stand after a number, and have any length.
 */
export type ReviewTerm = {
    source: string;
    target: string;
    kind?: ReviewKind | undefined;
    notAfter?: readonly string[] | undefined;
    notBefore?: readonly string[] | undefined;
};
/** `rejected` holds [reason, index of the proposal]. The index is -1 when the whole answer was no list of edits. */
export type ReviewOutcome = {
    text: string;
    edits: ReviewEdit[];
    rejected: [ReviewRejection, number][];
};
export type ReviewSnapshot = {
    utteranceId: string;
    state: ReviewState;
    rawText: string;
    displayText: string;
    edits: ReviewEdit[];
    error: ReviewErrorCode | null;
    canUndo: boolean;
    canRedo: boolean;
};
/** The signal aborts when nobody waits for the answer any more. An error is never shown, because its message could hold the text. */
export type Reviewer = (request: ReviewRequest, signal: AbortSignal) => readonly unknown[] | Promise<readonly unknown[]>;
export type ReviewControllerOptions = {
    /** Default: the terms of a glossary reviewer. */
    terms?: readonly ReviewTerm[] | undefined;
    /** Default 3000. Every utterance leaves `committed` and `reviewing` within this time. */
    timeoutMs?: number | undefined;
    /** Default 16. Above it a commit is skipped with `review-busy`. */
    maxPending?: number | undefined;
    /** One snapshot at a time, in order. It can call the controller. */
    onChange?: ((snapshot: ReviewSnapshot) => void) | undefined;
};
export type ReviewStats = Record<"committed" | "reviewed" | "unchanged" | "skipped" | "timeouts" | "failed" | "malformed" | "rejected" | "busy" | "late" | "appliedEdits" | "rejectedEdits" | "callbackErrors" | "pending", number>;
/** Keeps the last 4096 utterances for undo. A result for replaced text, or after the time limit, is dropped and counted. */
export type ReviewController = {
    /** Start the review of one final text. The same text again changes nothing; another text throws. */
    commit(utteranceId: string, text: string, context?: Omit<ReviewRequest, "text" | "terms">): ReviewSnapshot;
    /** Replace unlocked text and discard the prior alternatives. A locked display stays unchanged. */
    supersede(utteranceId: string, text: string): ReviewSnapshot;
    /** Stop all reviews that still run, or one of them. An edit that is already shown stays: undo() removes it. */
    cancel(utteranceId?: string): void;
    /** Keep the displayed text and prevent further review or undo, also before commit. */
    lock(utteranceId: string): ReviewSnapshot;
    undo(utteranceId: string): ReviewSnapshot;
    redo(utteranceId: string): ReviewSnapshot;
    snapshot(utteranceId: string): ReviewSnapshot;
    /** True when no review runs, false when the time is over first. */
    wait(timeoutMs?: number): Promise<boolean>;
    /** Counters only. */
    stats(): ReviewStats;
    close(): void;
};
/** The text with the edits that pass every rule. */
export declare function validateReview(text: string, proposals: unknown, options?: {
    terms?: readonly ReviewTerm[] | undefined;
}): ReviewOutcome;
/**
 * A reviewer without a model. The longest source wins, then the leftmost. A capital at the start of a sentence stays, but not in a
 * name with its own capitals (gRPC), or when casing is the fix. Throws for a term that the rules can never accept.
 */
export declare function glossaryReviewer(terms: readonly ReviewTerm[]): (request: ReviewRequest) => ReviewEdit[];
/** Edits with the offsets of the Python package. */
export declare function toCodePointEdits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[];
/** Edits of the Python package with the offsets of a JavaScript string. */
export declare function toUtf16Edits(text: string, edits: readonly ReviewEdit[]): ReviewEdit[];
export declare function createReviewController(reviewer: Reviewer, options?: ReviewControllerOptions): ReviewController;
