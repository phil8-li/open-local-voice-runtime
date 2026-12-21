export function parseVoiceStreamEvent(raw) {
    if (typeof raw !== "string" || raw.length > 65_536)
        return null;
    let value;
    try {
        value = JSON.parse(raw);
    }
    catch {
        return null;
    }
    if (!value || typeof value !== "object")
        return null;
    if (value.type === "ready" || value.type === "end")
        return { type: value.type };
    if (value.type === "error") {
        const codes = [
            "permission-denied",
            "unsupported",
            "no-speech",
            "network",
            "aborted",
            "unknown",
        ];
        return typeof value.code === "string" && codes.includes(value.code)
            ? { type: "error", code: value.code }
            : null;
    }
    if (value.type !== "transcript" ||
        typeof value.segmentId !== "string" ||
        !value.segmentId ||
        value.segmentId.length > 128 ||
        !Number.isSafeInteger(value.revision) ||
        value.revision < 0 ||
        typeof value.text !== "string" ||
        value.text.length > 32_768 ||
        typeof value.isFinal !== "boolean")
        return null;
    if (value.detectedLanguage !== undefined &&
        (typeof value.detectedLanguage !== "string" || value.detectedLanguage.length > 64))
        return null;
    return {
        type: "transcript",
        segmentId: value.segmentId,
        revision: value.revision,
        text: value.text,
        isFinal: value.isFinal,
        ...(typeof value.detectedLanguage === "string"
            ? { detectedLanguage: value.detectedLanguage }
            : {}),
    };
}
/** Each server text replaces its segment's provisional text. A final commits once, forever. */
export function createVoiceStreamTranscriptReducer() {
    const segments = new Map();
    return (event) => {
        const previous = segments.get(event.segmentId);
        if (previous?.final || (previous && event.revision <= previous.revision))
            return null;
        if (!previous && segments.size >= 4096)
            throw new Error("Too many voice transcript segments");
        segments.set(event.segmentId, { revision: event.revision, final: event.isFinal });
        return {
            text: event.text,
            isFinal: event.isFinal,
            ...(event.detectedLanguage ? { detectedLanguage: event.detectedLanguage } : {}),
        };
    };
}
