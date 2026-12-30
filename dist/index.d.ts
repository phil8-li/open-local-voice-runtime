export type VoiceErrorCode = "permission-denied" | "unsupported" | "no-speech" | "network" | "aborted" | "unknown";
export type VoiceWordTimestamp = {
    word: string;
    startMs: number;
    endMs: number;
};
export type VoiceTranscriptTimestamps = {
    startMs: number;
    endMs: number;
    words?: VoiceWordTimestamp[];
};
export type VoiceTranscript = {
    text: string;
    isFinal: boolean;
    detectedLanguage?: string;
    recordingId?: string;
    timestamps?: VoiceTranscriptTimestamps;
};
export type VoiceStreamEvent = {
    type: "ready";
    recordingId?: string;
} | {
    type: "end";
    recordingId?: string;
} | {
    type: "error";
    code: VoiceErrorCode;
    recordingId?: string;
} | {
    type: "transcript";
    segmentId: string;
    revision: number;
    text: string;
    isFinal: boolean;
    detectedLanguage?: string;
    recordingId?: string;
    timestamps?: VoiceTranscriptTimestamps;
};
export type VoiceTranscriptEvent = Extract<VoiceStreamEvent, {
    type: "transcript";
}>;
export type VoiceStreamTranscriptReducerOptions = {
    recordingId?: string;
    maxSegments?: number;
    onOverflow?: "drop" | "throw";
};
export type VoiceStreamTranscriptReducer = (event: VoiceTranscriptEvent) => VoiceTranscript | null;
export type VoiceSessionTerminalStatus = "end" | "error" | "cancelled" | "revoked";
export type VoiceSessionTerminalEvent = 
/** droppedSegments: see VoiceTranscriptOptions. Only the headless consumer sets it. */
{
    status: "end";
    recordingId?: string;
    droppedSegments?: number;
} | {
    status: "error";
    code: VoiceErrorCode;
    recordingId?: string;
} | {
    status: "cancelled";
    reason?: string;
    recordingId?: string;
} | {
    status: "revoked";
    reason?: string;
    recordingId?: string;
};
export type VoiceSessionStatus = "idle" | "ready" | VoiceSessionTerminalStatus;
export type VoiceSessionState = {
    readonly recordingId?: string;
    readonly status: VoiceSessionStatus;
    readonly terminal: VoiceSessionTerminalEvent | null;
    readonly deviceReleased: boolean;
    readonly bufferedEvents: number;
    readonly droppedEvents: number;
    readonly transcripts: readonly VoiceTranscript[];
};
export type VoiceSessionPushResult = {
    status: "accepted";
    event: VoiceStreamEvent;
    transcript?: VoiceTranscript | null;
} | {
    status: "ignored";
    reason: "invalid" | "terminal" | "recording-mismatch" | "stale-or-duplicate" | "segment-limit";
} | {
    status: "backpressure";
    bufferedEvents: number;
    maxBufferedEvents: number;
};
export type VoiceSessionOptions = {
    recordingId?: string;
    maxSegments?: number;
    maxBufferedEvents?: number;
    onTerminal?: (event: VoiceSessionTerminalEvent) => void;
    onReleaseDevice?: (event: VoiceSessionTerminalEvent) => void;
};
export type VoiceSession = {
    push(rawOrEvent: unknown): VoiceSessionPushResult;
    drain(maxEvents?: number): VoiceTranscript[];
    cancel(reason?: string): VoiceSessionTerminalEvent;
    revoke(reason?: string): VoiceSessionTerminalEvent;
    state(): VoiceSessionState;
};
export declare const VOICE_STREAM_MAX_WIRE_BYTES = 65536;
export declare const VOICE_STREAM_MAX_TEXT_BYTES = 32768;
export declare const VOICE_STREAM_MAX_SEGMENT_ID_LENGTH = 128;
export declare const VOICE_STREAM_MAX_RECORDING_ID_LENGTH = 128;
export declare const VOICE_STREAM_MAX_LANGUAGE_LENGTH = 64;
export declare const VOICE_STREAM_MAX_TIMESTAMP_WORDS = 2048;
export declare const DEFAULT_MAX_SEGMENTS = 4096;
export declare const DEFAULT_MAX_BUFFERED_EVENTS = 256;
export declare function parseVoiceStreamEvent(raw: unknown): VoiceStreamEvent | null;
export declare function createVoiceStreamTranscriptReducer(options?: VoiceStreamTranscriptReducerOptions): VoiceStreamTranscriptReducer;
type IgnoredReason = Extract<VoiceSessionPushResult, {
    status: "ignored";
}>["reason"];
export type VoiceSessionStats = {
    status: VoiceSessionStatus;
    acceptedEvents: number;
    bufferedEvents: number;
    peakBufferedEvents: number;
    rejections: Record<IgnoredReason | "backpressure", number>;
    releaseStatus: "pending" | "not-configured" | "succeeded" | "failed";
};
export type BufferedVoiceSession = VoiceSession & {
    drainEvents(maxEvents?: number): VoiceTranscriptEvent[];
    stats(): VoiceSessionStats;
};
export declare function createVoiceSession(options?: VoiceSessionOptions): BufferedVoiceSession;
export type RecordingRouterOptions = Pick<VoiceSessionOptions, "maxSegments" | "maxBufferedEvents"> & {
    maxRecordings?: number;
};
export declare function createRecordingRouter(options?: RecordingRouterOptions): {
    register(recordingId: string, overrides?: Omit<VoiceSessionOptions, "recordingId">): BufferedVoiceSession;
    push(raw: unknown): VoiceSessionPushResult;
    stats: () => {
        activeRecordings: number;
        peakActive: number;
        terminated: number;
        releaseFailures: number;
        routedEvents: number;
        rejections: {
            invalid: number;
            terminal: number;
            "recording-mismatch": number;
            "stale-or-duplicate": number;
            "segment-limit": number;
            backpressure: number;
        };
    };
};
/** Half-open sample offsets in the 16 kHz mono stream, excluding decoder overlap. */
export type LongAudioRange = {
    startSample: number;
    endSample: number;
};
export type LongAudioError = {
    reason: string;
    recoverable: boolean;
    retryHint: string;
};
export type LongAudioGap = LongAudioRange & LongAudioError;
export type LongAudioWord = LongAudioRange & {
    text: string;
};
export type LongAudioSegment = LongAudioRange & {
    type: "transcript";
    recordingId: string;
    segmentIndex: number;
    revision: number;
    text: string;
    isFinal: boolean;
    /** "gap" commits hold no text: `reason` says why the audio was never recognized. */
    kind?: "speech" | "silence" | "gap";
    /** Start of `text` that later partials keep. The final can still differ: see `revised`. */
    stableText?: string;
    language?: string;
    reason?: string;
    /** Cut at the length limit, not at a pause. */
    forced?: boolean;
    /** The final does not start with the last stable text. */
    revised?: boolean;
    /** Peak level of the range. On a silence commit it shows how loud the skipped audio was. */
    levelDbfs?: number;
    words?: LongAudioWord[];
};
/** Audio that was never captured or never recognized. It takes one index, like a final. */
export type LongAudioGapEvent = LongAudioRange & {
    type: "gap";
    recordingId: string;
    segmentIndex: number;
    reason: string;
};
export type LongAudioEndEvent = {
    type: "end";
    recordingId: string;
    state: "completed" | "cancelled" | "failed";
    endSample: number;
    /** All finals and gaps of the recording. With it, an end that overtook some of them waits for them. */
    segments?: number;
};
/** The producer goes on, after an `error` or in a new process, with the first sample that has no final. */
export type LongAudioResumeEvent = {
    type: "resume";
    recordingId: string;
};
export type LongAudioEvent = {
    type: "input";
    recordingId: string;
    endSample: number;
} | LongAudioResumeEvent | LongAudioSegment | LongAudioGapEvent | LongAudioEndEvent | ({
    type: "error";
    recordingId: string;
} & LongAudioError);
export type LongAudioProgress = {
    recordingId: string;
    state: "recording" | "recoverable" | "failed" | "cancelled" | "completed";
    inputRange: LongAudioRange;
    confirmedRange: LongAudioRange;
    pendingTail: LongAudioRange;
    /** The first 1,000 committed gaps, then the tail that an error left open. */
    gaps: LongAudioGap[];
    /** Samples in all committed gaps, listed or not. A completed recording can have some. */
    gapSamples: number;
    error: LongAudioError | null;
    /** Next unconfirmed index, initially startIndex. */
    segmentIndex: number;
    elapsedMs: number;
    retryFromSample: number;
    partialText: string;
    /** Start of partialText that will not change before the final. */
    stableText: string;
    finalText: string;
};
export type LongAudioPushResult = {
    status: "accepted";
    commits: LongAudioSegment[];
} | {
    status: "ignored";
    reason: "invalid" | "recording-mismatch" | "terminal" | "paused" | "stale-or-duplicate";
} | {
    status: "backpressure";
    segmentIndex: number;
    maxSegments: number;
};
export type LongAudioSession = {
    push(raw: unknown): LongAudioPushResult;
    state(): LongAudioProgress;
    resume(): LongAudioProgress;
    finish(): LongAudioProgress;
    cancel(): LongAudioProgress;
};
export type LongAudioSessionOptions = {
    recordingId: string;
    /** Size of the reorder window, not a lifetime count. */
    maxSegments?: number;
    /** Set false and consume push().commits for memory independent of transcript length. */
    collectText?: boolean;
    /** Continue after stored commits: the last segmentIndex + 1, and the last endSample as startSample. */
    startIndex?: number;
    startSample?: number;
};
export declare function joinTranscript(parts: Iterable<string>): string;
export declare function createLongAudioSession({ recordingId, maxSegments, collectText, startIndex, startSample, }: LongAudioSessionOptions): LongAudioSession;
export type VoiceCapabilityStatus = "available" | "unavailable";
export type VoiceCapabilityDetail = {
    readonly status: VoiceCapabilityStatus;
    readonly reason?: string;
};
export type VoiceProviderCapabilities = {
    readonly provider: string;
    readonly languages: Readonly<Record<string, VoiceCapabilityDetail>>;
    readonly hotwords: VoiceCapabilityDetail;
    readonly timestamps: VoiceCapabilityDetail;
};
type VoiceProviderCapabilityInput = boolean | VoiceCapabilityDetail;
type VoiceProviderCapabilitySource = {
    provider?: string;
    name?: string;
    languages?: readonly string[] | Readonly<Record<string, VoiceProviderCapabilityInput>>;
    hotwords?: VoiceProviderCapabilityInput;
    timestamps?: VoiceProviderCapabilityInput;
};
export type VoiceProviderDescriptor = VoiceProviderCapabilitySource & {
    capabilities?: (() => unknown) | VoiceProviderCapabilitySource;
};
export declare const DEFAULT_CAPABILITY_LANGUAGES: readonly ["en", "en-US", "zh", "zh-CN", "zh-en"];
export declare const DEFAULT_POCKETSPHINX_CAPABILITIES: VoiceProviderCapabilities;
export declare function probeVoiceProviderCapabilities(provider?: VoiceProviderDescriptor | string | null, options?: readonly string[] | {
    readonly languages?: readonly string[];
}): VoiceProviderCapabilities;
export type VoiceConfirmedSegment = {
    segmentId: string;
    revision: number;
    text: string;
    detectedLanguage?: string;
    recordingId?: string;
    timestamps?: VoiceTranscriptTimestamps;
};
export type VoiceTranscriptOptions = {
    /**
     * What happens to a new segment above maxSegments. "drop" (default) refuses it, and the result has
     * `droppedSegments`, the number of refused finals: the text is then incomplete, also with status "end".
     * "throw" throws an Error.
     */
    onOverflow?: "drop" | "throw";
    /** How finals become one text. "space" (default): one space between all. "script": the rule of joinTranscript. */
    join?: "space" | "script";
};
export type VoiceStreamReplayOptions = VoiceTranscriptOptions & {
    recordingId?: string;
    maxSegments?: number;
    abortAfterEventIndex?: number;
};
export type VoiceStreamReplayResult = {
    recordingId?: string;
    status: VoiceSessionStatus;
    acceptedEvents: number;
    interimHistory: VoiceTranscriptEvent[];
    confirmedSegments: VoiceConfirmedSegment[];
    confirmedText: string;
    rejectedCounts: VoiceSessionStats["rejections"];
    /** Finals refused at maxSegments. Present only when there are some, and then the text is incomplete. */
    droppedSegments?: number;
};
export type HeadlessTranscriptConsumer = {
    push(rawOrEvent: unknown): VoiceSessionPushResult;
    stop(): VoiceSessionTerminalEvent;
    abort(reason?: string): VoiceSessionTerminalEvent;
    revoke(reason?: string): VoiceSessionTerminalEvent;
    interimText(): string;
    confirmedText(): string;
    confirmedSegments(): VoiceConfirmedSegment[];
    state(): VoiceSessionState;
    /** droppedSegments counts the finals refused so far. */
    stats(): VoiceSessionStats & {
        droppedSegments?: number;
    };
};
export declare function createHeadlessTranscriptConsumer(options?: VoiceSessionOptions & VoiceTranscriptOptions): HeadlessTranscriptConsumer;
export declare function replayVoiceStreamEvents(events: Iterable<unknown>, options?: VoiceStreamReplayOptions): VoiceStreamReplayResult;
/**
 * Unified transcript receiver accepting both segmentIndex and segmentId event families.
 * A segment whose range does not fit is `invalid`, but it had text: at least one sample more than the confirmed ones is then missing,
 * and finish() is `incomplete` until a final covers it. A new segment that arrives during a pause is missing audio too. Without sample
 * positions it stays in `unconfirmed` until its key is accepted.
 * An `end` during a pause is ignored, but the samples that it names count as missing until finals cover them.
 * Untagged events are accepted until the first tagged event binds a recordingId; use one receiver per untagged recording.
 */
export type TranscriptReceiverOptions = {
    recordingId?: string;
    maxSegments?: number;
    collectText?: boolean;
    join?: "space" | "script";
    startIndex?: number;
    startSample?: number;
};
export type ReceivedSegment = {
    key: string | number;
    revision: number;
    text: string;
    isFinal: boolean;
    kind?: "speech" | "silence" | "gap";
    reason?: string;
    startSample?: number;
    endSample?: number;
    language?: string;
};
export type TranscriptReceiverError = {
    code: "segment-overflow" | "disconnected" | "producer-error" | "missing-final";
    detail?: string;
};
export type TranscriptReceiverState = {
    recordingId?: string;
    status: "recording" | "paused" | "completed" | "incomplete" | "failed" | "cancelled";
    finalText: string;
    partialText: string;
    unconfirmed: ReceivedSegment[];
    retryFrom: {
        segmentIndex?: number;
        sample?: number;
    } | null;
    error: TranscriptReceiverError | null;
};
export type TranscriptReceiverPushResult = {
    status: "accepted";
    commits: ReceivedSegment[];
} | {
    status: "ignored";
    reason: "invalid" | "recording-mismatch" | "terminal" | "paused" | "stale-or-duplicate";
} | {
    status: "overflow";
    code: "segment-overflow";
    maxSegments: number;
};
export type TranscriptReceiver = {
    push(raw: unknown): TranscriptReceiverPushResult;
    disconnect(reason?: string): TranscriptReceiverState;
    reconnect(): TranscriptReceiverState;
    finish(): TranscriptReceiverState;
    cancel(): TranscriptReceiverState;
    state(): TranscriptReceiverState;
};
export declare function createTranscriptReceiver(options?: TranscriptReceiverOptions): TranscriptReceiver;
export {};
