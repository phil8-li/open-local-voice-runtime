export type VoiceErrorCode = "permission-denied" | "unsupported" | "no-speech" | "network" | "aborted" | "unknown";
export type VoiceTranscript = {
    text: string;
    isFinal: boolean;
    detectedLanguage?: string;
};
export type VoiceStreamEvent = {
    type: "ready" | "end";
} | {
    type: "error";
    code: VoiceErrorCode;
} | {
    type: "transcript";
    segmentId: string;
    revision: number;
    text: string;
    isFinal: boolean;
    detectedLanguage?: string;
};
export declare function parseVoiceStreamEvent(raw: unknown): VoiceStreamEvent | null;
/** Each server text replaces its segment's provisional text. A final commits once, forever. */
export declare function createVoiceStreamTranscriptReducer(): (event: Extract<VoiceStreamEvent, {
    type: "transcript";
}>) => VoiceTranscript | null;
