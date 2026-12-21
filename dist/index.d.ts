export type VoiceErrorCode = "permission-denied" | "unsupported" | "no-speech" | "network" | "aborted" | "unknown";
export type VoiceTranscript = {
    text: string;
    isFinal: boolean;
    detectedLanguage?: string;
    recordingId?: string;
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
export type VoiceSessionTerminalEvent = {
    status: "end";
    recordingId?: string;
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
export declare const DEFAULT_MAX_SEGMENTS = 4096;
export declare const DEFAULT_MAX_BUFFERED_EVENTS = 256;
export declare function parseVoiceStreamEvent(raw: unknown): VoiceStreamEvent | null;
/** A final commits once. Tag shared transports with a fresh ID per recording. */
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
/** Bounded single-recording session. Device release precedes terminal notification. */
export declare function createVoiceSession(options?: VoiceSessionOptions): BufferedVoiceSession;
export type RecordingRouterOptions = Pick<VoiceSessionOptions, "maxSegments" | "maxBufferedEvents"> & {
    maxRecordings?: number;
};
/** Only active IDs are retained. Hosts must never recycle a recording ID. */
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
export {};
