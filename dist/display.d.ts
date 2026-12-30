/** Optional view of a transcript. Only separators between segments can change. */
export type DisplayContinuity = "continuous" | "boundary" | "unknown";
export type DisplayLocale = "preserve" | "zh" | "en";
export type DisplayRange = {
    start: number;
    end: number;
};
export type DisplayTimeRange = {
    startMs: number;
    endMs: number;
};
export type DisplaySegment = {
    text: string;
    segmentId?: string;
    segmentIndex?: number;
    recordingId?: string;
    kind?: "speech" | "silence" | "gap";
    startSample?: number;
    endSample?: number;
    startMs?: number;
    endMs?: number;
    timestamps?: DisplayTimeRange;
    /** Evidence for the border BEFORE this segment. */
    continuity?: DisplayContinuity;
    /** This segment ended at the length limit rather than a pause. */
    forced?: boolean;
};
export type TranscriptDisplayOptions = {
    locale?: DisplayLocale;
    maxContinuousGapMs?: number;
};
export type DisplaySpan = {
    index: number;
    sourceSegmentId: string;
    raw: DisplayRange;
    display: DisplayRange;
    timeRange: DisplayTimeRange | null;
    locatable: boolean;
    continuity: DisplayContinuity | null;
};
export type DisplayAmbiguityKind = "decimal-vs-sentence-period" | "id-vs-subtraction" | "leading-zero-id-or-date" | "time-gap-boundary" | "missing-continuity" | "numeric-adjacency" | "fullwidth-numeric-punctuation";
export type DisplayAmbiguity = {
    kind: DisplayAmbiguityKind;
    rawRange: DisplayRange;
    displayRange: DisplayRange;
    sourceIndexes: number[];
    sourceSegmentIds: string[];
    rawText: string;
    displayText: string;
    candidates: string[];
};
export type TranscriptDisplay = {
    rawText: string;
    displayText: string;
    spans: DisplaySpan[];
    ambiguities: DisplayAmbiguity[];
    timestampStatus: "complete" | "partial" | "missing";
};
export type DisplayMapping = {
    raw: DisplayRange;
    display: DisplayRange;
    sourceIndexes: number[];
    sourceSegmentIds: string[];
};
export declare function toCodePointOffset(text: string, utf16Offset: number): number;
export declare function toUtf16Offset(text: string, codePointOffset: number): number;
export declare function mapRawToDisplay(display: TranscriptDisplay, start: number, end: number): DisplayMapping;
export declare function mapDisplayToRaw(display: TranscriptDisplay, start: number, end: number): DisplayMapping;
/** Project segments in input order. The returned data has no reference to the input. */
export declare function formatTranscriptDisplay(segments: Iterable<string | DisplaySegment>, options?: TranscriptDisplayOptions): TranscriptDisplay;
export type TranscriptDisplaySessionOptions = TranscriptDisplayOptions & {
    recordingId?: string;
    maxSegments?: number;
    collectText?: boolean;
    startIndex?: number;
};
/** Append displayText as is: the separator before the first segment belongs to this chunk. */
export type SettledDisplay = TranscriptDisplay & {
    rawOffset: number;
    displayOffset: number;
    firstIndex: number;
};
export type TranscriptDisplayPushResult = {
    status: "accepted";
    settled: SettledDisplay | null;
} | {
    status: "ignored";
    reason: "invalid" | "recording-mismatch" | "terminal" | "paused" | "stale-or-duplicate";
} | {
    status: "backpressure";
    segmentIndex: number;
    maxSegments: number;
};
export type TranscriptDisplayState = {
    recordingId?: string;
    status: "recording" | "paused" | "completed" | "failed" | "cancelled" | "revoked";
    committed: SettledDisplay;
    partial: TranscriptDisplay | null;
    commits: number;
    gaps: number;
    droppedPartials: number;
};
export type TranscriptDisplaySession = {
    push(raw: unknown): TranscriptDisplayPushResult;
    state(): TranscriptDisplayState;
    cancel(options?: {
        discardCommitted?: boolean;
    }): SettledDisplay | null;
    revoke(options?: {
        discardCommitted?: boolean;
    }): SettledDisplay | null;
};
/** By index, collectText: false retains a bounded tail and reorder window.
 * By ID, exact replay rejection additionally retains one ID per commit. */
export declare function createTranscriptDisplaySession(options?: TranscriptDisplaySessionOptions): TranscriptDisplaySession;
/** Join pieces that one speaker said without a pause. Only the space between two pieces is decided. */
export declare function joinPunctuation(parts: Iterable<string>): string;
