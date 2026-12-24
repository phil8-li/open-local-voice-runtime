export const VOICE_STREAM_MAX_WIRE_BYTES = 65_536;
export const VOICE_STREAM_MAX_TEXT_BYTES = 32_768;
export const VOICE_STREAM_MAX_SEGMENT_ID_LENGTH = 128;
export const VOICE_STREAM_MAX_RECORDING_ID_LENGTH = 128;
export const VOICE_STREAM_MAX_LANGUAGE_LENGTH = 64;
export const VOICE_STREAM_MAX_TIMESTAMP_WORDS = 2048;
export const DEFAULT_MAX_SEGMENTS = 4096;
export const DEFAULT_MAX_BUFFERED_EVENTS = 256;
const VOICE_STREAM_MAX_TIMESTAMP_WORD_BYTES = 256;
const VOICE_ERROR_CODES = [
    "permission-denied",
    "unsupported",
    "no-speech",
    "network",
    "aborted",
    "unknown",
];
const utf8Encoder = new TextEncoder();
// No encoded bytes escape this synchronous size check. encodeInto never writes a
// partial code point, so a short read also catches split surrogate-pair limits.
const scratch = new Uint8Array(VOICE_STREAM_MAX_WIRE_BYTES);
function fits(value, limit) {
    if (value.length > limit)
        return false;
    if (value.length * 3 <= limit)
        return true;
    const { read, written } = utf8Encoder.encodeInto(value, scratch);
    return read === value.length && written <= limit;
}
const LONE_SURROGATE = /[\ud800-\udfff]/u;
/** Replace a lone surrogate, which UTF-8 cannot store, by U+FFFD. Both take three bytes in a limit. */
function wellFormed(text) {
    // Not toWellFormed(): browsers before 2023 do not have it.
    return LONE_SURROGATE.test(text) ? text.replace(/[\ud800-\udfff]/gu, "\ufffd") : text;
}
/** The same for each string of a fresh snapshot. */
function repair(snapshot) {
    for (const [key, value] of Object.entries(snapshot)) {
        if (typeof value === "string")
            snapshot[key] = wellFormed(value);
        else if (value && typeof value === "object")
            repair(value);
    }
}
function isId(value) {
    return typeof value === "string" && value.length > 0 && fits(value, VOICE_STREAM_MAX_RECORDING_ID_LENGTH);
}
function assertPositiveSafeInteger(value, name) {
    if (!Number.isSafeInteger(value) || value < 1) {
        throw new RangeError(`${name} must be a positive integer`);
    }
}
// Use only own data properties. Unknown fields needn't even be enumerated.
function field(raw, key) {
    const descriptor = Object.getOwnPropertyDescriptor(raw, key);
    if (!descriptor)
        return undefined;
    if (!Object.hasOwn(descriptor, "value"))
        throw new TypeError("Unexpected accessor");
    return descriptor.value;
}
function isNonNegativeSafeInteger(value) {
    return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}
function validateTimestamps(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw))
        return null;
    const startMs = field(raw, "startMs");
    const endMs = field(raw, "endMs");
    const rawWords = field(raw, "words");
    if (!isNonNegativeSafeInteger(startMs) || !isNonNegativeSafeInteger(endMs) || endMs < startMs)
        return null;
    const normalizedStart = startMs + 0;
    const normalizedEnd = endMs + 0;
    if (rawWords === undefined)
        return { startMs: normalizedStart, endMs: normalizedEnd };
    if (!Array.isArray(rawWords) || rawWords.length > VOICE_STREAM_MAX_TIMESTAMP_WORDS)
        return null;
    const words = new Array(rawWords.length);
    for (let i = 0; i < rawWords.length; i++) {
        const item = field(rawWords, String(i));
        if (!item || typeof item !== "object" || Array.isArray(item))
            return null;
        const word = field(item, "word");
        const wStart = field(item, "startMs");
        const wEnd = field(item, "endMs");
        if (typeof word !== "string" || !word || !fits(word, VOICE_STREAM_MAX_TIMESTAMP_WORD_BYTES) ||
            !isNonNegativeSafeInteger(wStart) || !isNonNegativeSafeInteger(wEnd) || wEnd < wStart)
            return null;
        words[i] = { word, startMs: wStart + 0, endMs: wEnd + 0 };
    }
    return { startMs: normalizedStart, endMs: normalizedEnd, words };
}
function cloneTimestamps(timestamps) {
    if (timestamps.words === undefined) {
        return { startMs: timestamps.startMs, endMs: timestamps.endMs };
    }
    const words = new Array(timestamps.words.length);
    for (let i = 0; i < timestamps.words.length; i++) {
        const item = timestamps.words[i];
        words[i] = { word: item.word, startMs: item.startMs, endMs: item.endMs };
    }
    return { startMs: timestamps.startMs, endMs: timestamps.endMs, words };
}
function validateVoiceStreamEventObject(raw) {
    try {
        if (!raw || typeof raw !== "object" || Array.isArray(raw))
            return null;
        const type = field(raw, "type");
        const recordingId = field(raw, "recordingId");
        if (recordingId !== undefined && !isId(recordingId))
            return null;
        if (type === "ready" || type === "end") {
            return recordingId !== undefined ? { type, recordingId } : { type };
        }
        if (type === "error") {
            const code = field(raw, "code");
            if (!VOICE_ERROR_CODES.includes(code))
                return null;
            return recordingId !== undefined ? { type, code, recordingId } : { type, code };
        }
        if (type !== "transcript")
            return null;
        const segmentId = field(raw, "segmentId");
        const revision = field(raw, "revision");
        const text = field(raw, "text");
        const isFinal = field(raw, "isFinal");
        const detectedLanguage = field(raw, "detectedLanguage");
        const rawTimestamps = field(raw, "timestamps");
        if (typeof segmentId !== "string" || !segmentId || !fits(segmentId, VOICE_STREAM_MAX_SEGMENT_ID_LENGTH) ||
            typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 0 ||
            typeof text !== "string" || !fits(text, VOICE_STREAM_MAX_TEXT_BYTES) ||
            typeof isFinal !== "boolean" ||
            (detectedLanguage !== undefined &&
                (typeof detectedLanguage !== "string" || !fits(detectedLanguage, VOICE_STREAM_MAX_LANGUAGE_LENGTH))))
            return null;
        if (rawTimestamps === undefined) {
            if (detectedLanguage === undefined && recordingId === undefined) {
                return { type, segmentId, revision: revision + 0, text, isFinal };
            }
            const event = { type, segmentId, revision: revision + 0, text, isFinal };
            if (detectedLanguage !== undefined)
                event.detectedLanguage = detectedLanguage;
            if (recordingId !== undefined)
                event.recordingId = recordingId;
            return event;
        }
        const timestamps = validateTimestamps(rawTimestamps);
        if (!timestamps)
            return null;
        const event = { type, segmentId, revision: revision + 0, text, isFinal, timestamps };
        if (detectedLanguage !== undefined)
            event.detectedLanguage = detectedLanguage;
        if (recordingId !== undefined)
            event.recordingId = recordingId;
        return event;
    }
    catch {
        // Revoked proxies and descriptor traps can throw, even from Array.isArray.
        return null;
    }
}
function cloneTranscriptEvent(event) {
    if (event.detectedLanguage === undefined &&
        event.recordingId === undefined &&
        event.timestamps === undefined) {
        return {
            type: event.type,
            segmentId: event.segmentId,
            revision: event.revision,
            text: event.text,
            isFinal: event.isFinal,
        };
    }
    const copy = {
        type: event.type,
        segmentId: event.segmentId,
        revision: event.revision,
        text: event.text,
        isFinal: event.isFinal,
    };
    if (event.detectedLanguage !== undefined && Object.hasOwn(event, "detectedLanguage")) {
        copy.detectedLanguage = event.detectedLanguage;
    }
    if (event.recordingId !== undefined && Object.hasOwn(event, "recordingId")) {
        copy.recordingId = event.recordingId;
    }
    if (event.timestamps !== undefined && Object.hasOwn(event, "timestamps")) {
        copy.timestamps = cloneTimestamps(event.timestamps);
    }
    return copy;
}
function tagOf(event) {
    return event.recordingId !== undefined && Object.hasOwn(event, "recordingId") ? event.recordingId : undefined;
}
function buildTranscript(event) {
    const transcript = {
        text: event.text,
        isFinal: event.isFinal,
    };
    if (event.detectedLanguage !== undefined && Object.hasOwn(event, "detectedLanguage")) {
        transcript.detectedLanguage = event.detectedLanguage;
    }
    if (event.recordingId !== undefined && Object.hasOwn(event, "recordingId")) {
        transcript.recordingId = event.recordingId;
    }
    if (event.timestamps !== undefined && Object.hasOwn(event, "timestamps")) {
        transcript.timestamps = cloneTimestamps(event.timestamps);
    }
    return transcript;
}
export function parseVoiceStreamEvent(raw) {
    if (typeof raw !== "string" || !fits(raw, VOICE_STREAM_MAX_WIRE_BYTES))
        return null;
    try {
        return validateVoiceStreamEventObject(JSON.parse(raw));
    }
    catch {
        return null;
    }
}
function snapshot(raw) {
    return typeof raw === "string" ? parseVoiceStreamEvent(raw) : validateVoiceStreamEventObject(raw);
}
function revisions(recordingId, limit) {
    if (recordingId !== undefined && !isId(recordingId)) {
        throw new RangeError(`recordingId must be a non-empty string up to ${VOICE_STREAM_MAX_RECORDING_ID_LENGTH} UTF-8 bytes`);
    }
    assertPositiveSafeInteger(limit, "maxSegments");
    const segments = new Map();
    return {
        admit(event, full) {
            const previous = segments.get(event.segmentId);
            if (previous?.final || (previous && event.revision <= previous.revision))
                return "stale-or-duplicate";
            if (!previous && segments.size >= limit)
                return "segment-limit";
            if (full)
                return "backpressure"; // Retrying this revision remains legal.
            segments.set(event.segmentId, { revision: event.revision, final: event.isFinal });
            return null;
        },
        clear: () => segments.clear(),
    };
}
/** A final commits once. Tag shared transports with a fresh ID per recording. */
export function createVoiceStreamTranscriptReducer(options = {}) {
    const { recordingId, onOverflow } = options;
    const ledger = revisions(recordingId, options.maxSegments ?? DEFAULT_MAX_SEGMENTS);
    return (raw) => {
        const event = validateVoiceStreamEventObject(raw);
        if (event?.type !== "transcript" || (recordingId !== undefined && tagOf(event) !== recordingId))
            return null;
        const reason = ledger.admit(event, false);
        if (reason === "segment-limit" && onOverflow === "throw")
            throw new Error("Too many voice transcript segments");
        return reason ? null : buildTranscript(event);
    };
}
class EventQueue {
    limit;
    slots = [];
    head = 0;
    size = 0;
    constructor(limit) {
        this.limit = limit;
    }
    at(index) {
        return this.slots[(this.head + index) % this.slots.length];
    }
    // The ledger checks capacity before committing each revision.
    push(event) {
        if (this.size === this.slots.length) {
            const next = new Array(Math.min(this.limit, Math.max(8, this.size * 2)));
            for (let i = 0; i < this.size; i++)
                next[i] = this.at(i);
            this.slots = next;
            this.head = 0;
        }
        this.slots[(this.head + this.size) % this.slots.length] = event;
        this.size++;
    }
    read(maxEvents, project, consume = true) {
        if (maxEvents !== undefined)
            assertPositiveSafeInteger(maxEvents, "maxEvents");
        const count = Math.min(maxEvents ?? this.size, this.size);
        const result = new Array(count);
        for (let i = 0; i < count; i++) {
            result[i] = project(this.at(i));
            if (consume)
                this.slots[(this.head + i) % this.slots.length] = undefined;
        }
        if (consume && count) {
            this.head = (this.head + count) % this.slots.length;
            this.size -= count;
        }
        return result;
    }
    clear() {
        this.slots = [];
        this.head = this.size = 0;
    }
}
function rejectionCounts() {
    return { invalid: 0, terminal: 0, "recording-mismatch": 0, "stale-or-duplicate": 0, "segment-limit": 0, backpressure: 0 };
}
/** Bounded single-recording session. Device release precedes terminal notification. */
export function createVoiceSession(options = {}) {
    return makeSession(options);
}
function makeSession(options, unregister, 
/** The consumer and the replay repair each event before it is compared, as Python does. */
transcript) {
    const recordingId = options.recordingId;
    const ledger = revisions(recordingId, options.maxSegments ?? DEFAULT_MAX_SEGMENTS);
    const maxBufferedEvents = options.maxBufferedEvents ?? DEFAULT_MAX_BUFFERED_EVENTS;
    assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents");
    const queue = new EventQueue(maxBufferedEvents);
    let { onTerminal, onReleaseDevice } = options;
    let status = "idle";
    let terminal = null;
    let releaseStatus = onReleaseDevice ? "pending" : "not-configured";
    let acceptedEvents = 0;
    let peakBufferedEvents = 0;
    const rejections = rejectionCounts();
    function transition(next) {
        if (terminal !== null)
            return { ...terminal };
        terminal = next;
        status = next.status;
        ledger.clear();
        if (status === "cancelled" || status === "revoked" || !queue.size)
            queue.clear();
        unregister?.();
        unregister = undefined;
        const release = onReleaseDevice;
        const notify = onTerminal;
        onReleaseDevice = onTerminal = undefined;
        let releaseError;
        if (release) {
            try {
                release({ ...next });
                releaseStatus = "succeeded";
            }
            catch (error) {
                releaseStatus = "failed";
                releaseError = error;
            }
        }
        try {
            notify?.({ ...next });
        }
        finally {
            if (releaseStatus === "failed")
                throw releaseError;
        }
        return { ...next };
    }
    function ignore(reason) {
        rejections[reason]++;
        return { status: "ignored", reason };
    }
    function drain(limit, project) {
        const items = queue.read(limit, project);
        if (terminal && !queue.size)
            queue.clear();
        return items;
    }
    return {
        push(raw) {
            if (terminal)
                return ignore("terminal");
            const event = snapshot(raw);
            // A proxy descriptor trap may have synchronously revoked this recording.
            if (terminal)
                return ignore("terminal");
            if (!event)
                return ignore("invalid");
            if (transcript)
                repair(event);
            const id = tagOf(event);
            if (recordingId !== undefined && id !== recordingId)
                return ignore("recording-mismatch");
            if (event.type === "transcript") {
                const reason = ledger.admit(event, queue.size >= maxBufferedEvents);
                if (reason === "backpressure") {
                    rejections.backpressure++;
                    return { status: "backpressure", bufferedEvents: queue.size, maxBufferedEvents };
                }
                if (reason) {
                    const result = ignore(reason);
                    if (reason === "segment-limit")
                        transcript?.refuse(event);
                    return result;
                }
                queue.push(event);
                acceptedEvents++;
                peakBufferedEvents = Math.max(peakBufferedEvents, queue.size);
                return { status: "accepted", event: cloneTranscriptEvent(event), transcript: buildTranscript(event) };
            }
            acceptedEvents++;
            const tag = id !== undefined ? { recordingId: id } : {};
            if (event.type === "ready")
                status = "ready";
            else if (event.type === "end")
                transition({ status: "end", ...tag });
            else
                transition({ status: "error", code: event.code, ...tag });
            return { status: "accepted", event };
        },
        drain: (limit) => drain(limit, buildTranscript),
        drainEvents: (limit) => drain(limit, (event) => event),
        cancel: (reason) => transition({
            status: "cancelled", ...(reason !== undefined ? { reason } : {}),
            ...(recordingId !== undefined ? { recordingId } : {}),
        }),
        revoke: (reason = "permission-revoked") => transition({
            status: "revoked", reason, ...(recordingId !== undefined ? { recordingId } : {}),
        }),
        stats: () => ({
            status, acceptedEvents, bufferedEvents: queue.size, peakBufferedEvents,
            rejections: { ...rejections }, releaseStatus,
        }),
        state: () => ({
            ...(recordingId !== undefined ? { recordingId } : {}),
            status, terminal: terminal ? { ...terminal } : null,
            deviceReleased: terminal !== null, bufferedEvents: queue.size,
            droppedEvents: rejections.backpressure, transcripts: queue.read(undefined, buildTranscript, false),
        }),
    };
}
/** Only active IDs are retained. Hosts must never recycle a recording ID. */
export function createRecordingRouter(options = {}) {
    const { maxRecordings = 256, maxSegments = DEFAULT_MAX_SEGMENTS, maxBufferedEvents = DEFAULT_MAX_BUFFERED_EVENTS } = options;
    assertPositiveSafeInteger(maxRecordings, "maxRecordings");
    assertPositiveSafeInteger(maxSegments, "maxSegments");
    assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents");
    const sessions = new Map();
    const rejections = rejectionCounts();
    let peakActive = 0;
    let routedEvents = 0;
    let terminated = 0;
    let releaseFailures = 0;
    return {
        register(recordingId, overrides = {}) {
            const { onReleaseDevice, onTerminal, maxSegments: segments, maxBufferedEvents: capacity } = overrides;
            if (!isId(recordingId))
                throw new RangeError("Invalid recordingId");
            if (sessions.has(recordingId))
                throw new Error("Recording already active");
            if (sessions.size >= maxRecordings)
                throw new RangeError("Too many active recordings");
            const sessionOptions = {
                recordingId,
                maxSegments: segments ?? maxSegments,
                maxBufferedEvents: capacity ?? maxBufferedEvents,
                ...(onReleaseDevice !== undefined
                    ? {
                        onReleaseDevice: (event) => {
                            try {
                                onReleaseDevice(event);
                            }
                            catch (error) {
                                releaseFailures++;
                                throw error;
                            }
                        },
                    }
                    : {}),
                ...(onTerminal !== undefined ? { onTerminal } : {}),
            };
            const session = makeSession(sessionOptions, () => {
                sessions.delete(recordingId);
                terminated++;
            });
            sessions.set(recordingId, session);
            peakActive = Math.max(peakActive, sessions.size);
            return session;
        },
        push(raw) {
            const event = snapshot(raw);
            const id = event && tagOf(event);
            const session = id && sessions.get(id);
            if (!session) {
                const reason = event ? "recording-mismatch" : "invalid";
                rejections[reason]++;
                return { status: "ignored", reason };
            }
            routedEvents++;
            const result = session.push(event);
            if (result.status === "ignored")
                rejections[result.reason]++;
            if (result.status === "backpressure")
                rejections.backpressure++;
            return result;
        },
        stats: () => ({
            activeRecordings: sessions.size, peakActive, terminated, releaseFailures, routedEvents,
            rejections: { ...rejections },
        }),
    };
}
function isOffset(value) {
    return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}
const MAX_LISTED_GAPS = 1000;
// Scripts written without spaces between words. Hangul is excluded.
const STARTS_CJK = /^[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef\u{20000}-\u{3ffff}]/u;
// Reading the text so far would be quadratic.
function transcriptJoiner() {
    let text = "";
    let last = "";
    return {
        add(part) {
            if (!part)
                return;
            // V8 14.6 misses astral characters before `$`.
            if (text && !(part >= "\u3000" && STARTS_CJK.test(part) &&
                STARTS_CJK.test(last.slice(last.codePointAt(last.length - 2) > 0xffff ? -2 : -1))))
                text += " ";
            text += part;
            last = part;
        },
        text: () => text,
    };
}
/** Join finals. No space between two CJK characters; one space at every other border. */
export function joinTranscript(parts) {
    const joined = transcriptJoiner();
    for (const part of parts)
        joined.add(part);
    return joined.text();
}
function longAudioWords(raw) {
    if (!Array.isArray(raw))
        return null;
    const { length } = raw;
    if (!length || length > VOICE_STREAM_MAX_TIMESTAMP_WORDS)
        return null;
    const words = [];
    for (let i = 0; i < length; i++) {
        const item = field(raw, String(i));
        const text = safeField(item, "text");
        const startSample = safeField(item, "startSample");
        const endSample = safeField(item, "endSample");
        if (typeof text !== "string" || !text || !fits(text, VOICE_STREAM_MAX_TIMESTAMP_WORD_BYTES) ||
            !isOffset(startSample) || !isOffset(endSample) || endSample < startSample)
            return null;
        words.push({ text: wellFormed(text), startSample: startSample + 0, endSample: endSample + 0 });
    }
    return words;
}
/** Copy the valid optional fields. A bad one never costs the host a final. */
function addExtras(raw, segment) {
    if (!("kind" in raw || "stableText" in raw || "language" in raw || "levelDbfs" in raw ||
        "forced" in raw || "revised" in raw || "words" in raw))
        return;
    const kind = safeField(raw, "kind");
    const reason = safeField(raw, "reason");
    const rawStable = safeField(raw, "stableText");
    const stableText = typeof rawStable === "string" ? wellFormed(rawStable) : undefined;
    const language = safeField(raw, "language");
    const levelDbfs = safeField(raw, "levelDbfs");
    if (kind === "speech" || kind === "silence")
        segment.kind = kind;
    else if (kind === "gap" && segment.isFinal && !segment.text && isId(reason)) {
        segment.kind = kind;
        segment.reason = wellFormed(reason);
    }
    if (stableText !== undefined && segment.text.startsWith(stableText))
        segment.stableText = stableText;
    if (typeof language === "string" && language && fits(language, VOICE_STREAM_MAX_LANGUAGE_LENGTH))
        segment.language = wellFormed(language);
    if (typeof levelDbfs === "number" && Number.isFinite(levelDbfs))
        segment.levelDbfs = levelDbfs + 0;
    for (const key of ["forced", "revised"]) {
        const value = safeField(raw, key);
        if (typeof value === "boolean")
            segment[key] = value;
    }
    const words = longAudioWords(safeField(raw, "words"));
    if (words)
        segment.words = words;
}
function longAudioSnapshot(raw, sessionId) {
    try {
        if (typeof raw === "string") {
            if (!fits(raw, VOICE_STREAM_MAX_WIRE_BYTES))
                return null;
            raw = JSON.parse(raw);
        }
        if (!raw || typeof raw !== "object" || Array.isArray(raw))
            return null;
        const type = field(raw, "type");
        const rawId = field(raw, "recordingId");
        if (rawId !== sessionId && !isId(rawId))
            return null;
        const recordingId = rawId === sessionId ? sessionId : wellFormed(rawId); // Every event has the ID, so compare first.
        if (type === "error") {
            const reason = field(raw, "reason");
            const retryHint = field(raw, "retryHint");
            const recoverable = field(raw, "recoverable");
            if (!isId(reason) || typeof retryHint !== "string" || !retryHint ||
                !fits(retryHint, VOICE_STREAM_MAX_TEXT_BYTES) || typeof recoverable !== "boolean")
                return null;
            return { type, recordingId, reason: wellFormed(reason), retryHint: wellFormed(retryHint), recoverable };
        }
        if (type === "resume")
            return { type, recordingId };
        const endSample = field(raw, "endSample");
        if (!isOffset(endSample))
            return null;
        if (type === "input")
            return { type, recordingId, endSample: endSample + 0 };
        if (type === "end") {
            const state = field(raw, "state");
            const segments = safeField(raw, "segments");
            return state === "completed" || state === "cancelled" || state === "failed"
                ? { type, recordingId, state, endSample: endSample + 0, segments: isOffset(segments) ? segments : 0 } : null;
        }
        if (type !== "transcript" && type !== "gap")
            return null;
        const startSample = field(raw, "startSample");
        const segmentIndex = field(raw, "segmentIndex");
        if (type === "gap") {
            const reason = field(raw, "reason");
            if (!isOffset(startSample) || startSample >= endSample || !isOffset(segmentIndex) || !isId(reason))
                return null;
            return { type: "transcript", recordingId, segmentIndex: segmentIndex + 0, revision: 0, text: "", isFinal: true,
                startSample: startSample + 0, endSample, kind: "gap", reason: wellFormed(reason) };
        }
        const revision = field(raw, "revision");
        const text = field(raw, "text");
        const isFinal = field(raw, "isFinal");
        if (!isOffset(startSample) || startSample >= endSample || !isOffset(segmentIndex) ||
            !isOffset(revision) || typeof isFinal !== "boolean" || typeof text !== "string" ||
            !fits(text, VOICE_STREAM_MAX_TEXT_BYTES))
            return null;
        const segment = { type, recordingId, segmentIndex: segmentIndex + 0, revision: revision + 0,
            text: wellFormed(text), isFinal, startSample: startSample + 0, endSample };
        try {
            addExtras(raw, segment);
        }
        catch { } // A proxy trap.
        return segment;
    }
    catch {
        return null; // Bad JSON, accessors or revoked proxies.
    }
}
/**
 * Report input before its transcripts. Each (recordingId, segmentIndex) owns one
 * contiguous range; even silence needs an empty final, and audio that was never
 * captured needs a gap. Only the confirmed prefix is durable. After a recoverable
 * error replay from retryFromSample on resume(). A producer that sends again itself
 * says so with a `resume` event. Its `end` finishes the session.
 * The host owns capture, transport, transcript approval and unique recording IDs.
 */
export function createLongAudioSession({ recordingId, maxSegments = DEFAULT_MAX_SEGMENTS, collectText = true, startIndex = 0, startSample = 0, }) {
    if (!isId(recordingId))
        throw new RangeError("Invalid recordingId");
    recordingId = wellFormed(recordingId);
    assertPositiveSafeInteger(maxSegments, "maxSegments");
    if (typeof collectText !== "boolean")
        throw new TypeError("Invalid collectText");
    // Each index has a sample, so one without the other is a mistake.
    if (!isOffset(startIndex) || !isOffset(startSample) || startSample < startIndex || (!startIndex && startSample)) {
        throw new RangeError("Invalid startIndex");
    }
    const pending = new Map();
    let status = "recording";
    let error = null;
    let ending = null;
    let input = startSample + 0;
    let confirmed = input;
    let next = startIndex + 0;
    let gapSamples = 0;
    let finals = transcriptJoiner();
    const gaps = [];
    function terminal() {
        return status === "completed" || status === "cancelled" || status === "failed";
    }
    function state() {
        const pendingTail = { startSample: confirmed, endSample: input };
        const head = pending.get(next);
        const listed = gaps.map((gap) => ({ ...gap }));
        if (error && confirmed < input)
            listed.push({ ...pendingTail, ...error });
        return {
            recordingId, state: status, segmentIndex: next, elapsedMs: input / 16,
            inputRange: { startSample: 0, endSample: input },
            confirmedRange: { startSample: 0, endSample: confirmed },
            pendingTail, retryFromSample: confirmed, error: error && { ...error },
            gaps: listed, gapSamples,
            partialText: head?.text ?? "", stableText: head?.stableText ?? "", finalText: finals.text(),
        };
    }
    function interrupt(reason, retryHint, recoverable) {
        pending.clear();
        status = recoverable ? "recoverable" : "failed";
        error = { reason, retryHint, recoverable };
    }
    function addGap({ startSample, endSample, reason = "" }) {
        gapSamples += endSample - startSample;
        const last = gaps.at(-1);
        if (last && last.reason === reason && last.endSample === startSample)
            last.endSample = endSample;
        else if (gaps.length < MAX_LISTED_GAPS) {
            gaps.push({ startSample, endSample, reason, recoverable: false,
                retryHint: "Record this part again if you need it" });
        }
    }
    function complete(ended) {
        if (status !== "recording")
            return;
        if ((!input && !ended) || confirmed !== input || pending.size) {
            interrupt("missing-final", "Resume and replay from the last confirmed sample", true);
        }
        else {
            status = "completed";
        }
    }
    function cancel() {
        if (terminal())
            return;
        status = "cancelled";
        pending.clear();
        finals = transcriptJoiner();
        error = null;
    }
    function resume() {
        if (status === "recoverable") {
            status = "recording";
            error = null;
        }
    }
    function end(event) {
        // It overtook finals.
        ending = next < event.segments && confirmed < event.endSample ? event : null;
        if (ending)
            return;
        if (event.state === "completed")
            complete(true);
        else if (event.state === "cancelled")
            cancel();
        else
            interrupt("producer-failed", "Replay the audio in a new recording", false);
    }
    function push(raw) {
        if (terminal())
            return { status: "ignored", reason: "terminal" };
        const event = longAudioSnapshot(raw, recordingId);
        if (terminal())
            return { status: "ignored", reason: "terminal" }; // Reentrant cancellation.
        if (!event)
            return { status: "ignored", reason: "invalid" };
        if (event.recordingId !== recordingId)
            return { status: "ignored", reason: "recording-mismatch" };
        if (event.type === "error") {
            interrupt(event.reason, event.retryHint, event.recoverable);
            return { status: "accepted", commits: [] };
        }
        if (event.type === "resume") {
            pending.clear(); // Partials of a producer that is gone would refuse the lower revisions of the new one.
            resume();
            return { status: "accepted", commits: [] };
        }
        if (event.type === "input") {
            // Continue measuring missing audio during a disconnect, without retaining it.
            if (event.endSample < input)
                return { status: "ignored", reason: "stale-or-duplicate" };
            input = event.endSample;
            return { status: "accepted", commits: [] };
        }
        if (event.type === "end") {
            if (event.state === "completed" && status !== "recording")
                return { status: "ignored", reason: "paused" };
            input = Math.max(input, event.endSample);
            end(event);
            return { status: "accepted", commits: [] };
        }
        if (status !== "recording")
            return { status: "ignored", reason: "paused" };
        const index = event.segmentIndex;
        const previous = pending.get(index);
        if (index < next || previous?.isFinal || (previous && event.kind !== "gap" && event.revision <= previous.revision)) {
            return { status: "ignored", reason: "stale-or-duplicate" };
        }
        // Reserve room for the missing head even when all future events arrive first.
        if (index - next >= maxSegments)
            return { status: "backpressure", segmentIndex: next, maxSegments };
        if (event.endSample > input || event.startSample - confirmed < index - next ||
            (index === next && event.startSample !== confirmed))
            return { status: "ignored", reason: "invalid" };
        // A gap has no revision on the wire.
        if (event.kind === "gap" && previous)
            event.revision = Math.max(event.revision, previous.revision + 1);
        pending.set(index, event);
        const commits = [];
        // The contiguous index watermark is an exact replay filter, even after eviction.
        while (true) {
            const head = pending.get(next);
            if (!head)
                break;
            if (head.startSample !== confirmed) {
                interrupt("range-mismatch", "Replay from the last confirmed sample", true);
                break;
            }
            if (!head.isFinal)
                break;
            pending.delete(next++);
            confirmed = head.endSample;
            if (head.kind === "gap")
                addGap(head);
            else if (collectText)
                finals.add(head.text);
            commits.push(head);
        }
        if (ending)
            end(ending);
        return { status: "accepted", commits };
    }
    return {
        push, state,
        resume() {
            resume();
            return state();
        },
        finish() {
            complete(false);
            return state();
        },
        cancel() {
            cancel();
            return state();
        },
    };
}
export const DEFAULT_CAPABILITY_LANGUAGES = Object.freeze([
    "en",
    "en-US",
    "zh",
    "zh-CN",
    "zh-en",
]);
export const DEFAULT_POCKETSPHINX_CAPABILITIES = Object.freeze({
    provider: "pocketsphinx-en-us",
    languages: Object.freeze({
        en: Object.freeze({ status: "available" }),
        "en-US": Object.freeze({ status: "available" }),
        zh: Object.freeze({
            status: "unavailable",
            reason: "Default PocketSphinx en-US model does not support Mandarin (zh).",
        }),
        "zh-CN": Object.freeze({
            status: "unavailable",
            reason: "Default PocketSphinx en-US model does not support Mandarin (zh-CN).",
        }),
        "zh-en": Object.freeze({
            status: "unavailable",
            reason: "Default PocketSphinx en-US model does not support Chinese-English code-switching (zh-en).",
        }),
    }),
    hotwords: Object.freeze({
        status: "unavailable",
        reason: "Default PocketSphinx clip decoder does not support hotword biasing.",
    }),
    timestamps: Object.freeze({
        status: "unavailable",
        reason: "Default PocketSphinx clip decoder does not emit segment or word timestamps.",
    }),
});
function safeField(raw, key) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw))
        return undefined;
    try {
        return field(raw, key);
    }
    catch {
        return undefined;
    }
}
function isDefaultPocketSphinxProvider(name) {
    const lower = name.trim().toLowerCase();
    return /^pocketsphinx([-_]en[-_]us)?$/.test(lower);
}
function isChineseLanguageTag(language) {
    const lower = language.trim().toLowerCase();
    return (lower === "zh" ||
        lower.startsWith("zh-") ||
        lower.startsWith("zh_") ||
        lower.includes("-zh") ||
        lower.includes("_zh"));
}
function cloneCapabilityDetail(detail) {
    return detail.reason !== undefined
        ? { status: detail.status, reason: detail.reason }
        : { status: detail.status };
}
function normalizeCapabilityDetail(raw, unavailableReason) {
    if (raw === true)
        return { status: "available" };
    if (raw === false)
        return { status: "unavailable", reason: unavailableReason };
    if (raw && typeof raw === "object" && !Array.isArray(raw)) {
        const status = safeField(raw, "status");
        const reason = safeField(raw, "reason");
        const cleanReason = typeof reason === "string" && reason.trim().length > 0 ? reason.trim() : undefined;
        if (status === "available") {
            return cleanReason !== undefined ? { status: "available", reason: cleanReason } : { status: "available" };
        }
        if (status === "unavailable") {
            return { status: "unavailable", reason: cleanReason ?? unavailableReason };
        }
    }
    return { status: "unavailable", reason: unavailableReason };
}
function defaultPocketSphinxLanguageDetail(language) {
    if (language === "en" || language === "en-US")
        return { status: "available" };
    if (language === "zh")
        return cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.languages["zh"]);
    if (language === "zh-CN")
        return cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.languages["zh-CN"]);
    if (language === "zh-en")
        return cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.languages["zh-en"]);
    return {
        status: "unavailable",
        reason: `Default PocketSphinx en-US model does not support ${language}.`,
    };
}
function extractRequestedLanguages(options) {
    const list = Array.isArray(options)
        ? options
        : options && typeof options === "object" && "languages" in options && Array.isArray(options.languages)
            ? options.languages
            : DEFAULT_CAPABILITY_LANGUAGES;
    const unique = [];
    const seen = new Set();
    for (const item of list) {
        if (typeof item !== "string")
            continue;
        const trimmed = item.trim();
        if (!trimmed || seen.has(trimmed))
            continue;
        seen.add(trimmed);
        unique.push(trimmed);
    }
    return unique;
}
function readDeclaredLanguages(rawLanguages, providerName) {
    const declared = new Map();
    if (Array.isArray(rawLanguages)) {
        for (let i = 0; i < rawLanguages.length; i++) {
            try {
                const entry = field(rawLanguages, String(i));
                if (typeof entry === "string" && entry.trim().length > 0) {
                    declared.set(entry.trim(), { status: "available" });
                }
            }
            catch {
                // Ignore accessor/proxy traps on array elements.
            }
        }
        return declared;
    }
    if (rawLanguages && typeof rawLanguages === "object") {
        try {
            for (const key of Object.keys(rawLanguages)) {
                const val = field(rawLanguages, key);
                declared.set(key, normalizeCapabilityDetail(val, `Language '${key}' is unavailable for provider '${providerName}'.`));
            }
        }
        catch {
            // Ignore accessor/proxy traps and fall back to explicit unavailable details.
        }
    }
    return declared;
}
function definePropertySafe(target, key, value) {
    Object.defineProperty(target, key, {
        value,
        enumerable: true,
        configurable: true,
        writable: true,
    });
}
export function probeVoiceProviderCapabilities(provider, options) {
    const requestedLanguages = extractRequestedLanguages(options);
    if (provider === null || provider === undefined) {
        const languages = {};
        for (const lang of requestedLanguages) {
            definePropertySafe(languages, lang, defaultPocketSphinxLanguageDetail(lang));
        }
        return {
            provider: DEFAULT_POCKETSPHINX_CAPABILITIES.provider,
            languages,
            hotwords: cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.hotwords),
            timestamps: cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.timestamps),
        };
    }
    if (typeof provider === "string") {
        const trimmed = provider.trim();
        if (isDefaultPocketSphinxProvider(trimmed)) {
            return probeVoiceProviderCapabilities(null, requestedLanguages);
        }
        const providerName = trimmed || "unknown";
        const languages = {};
        for (const lang of requestedLanguages) {
            definePropertySafe(languages, lang, {
                status: "unavailable",
                reason: `Provider '${providerName}' did not declare support for language '${lang}'.`,
            });
        }
        return {
            provider: providerName,
            languages,
            hotwords: { status: "unavailable", reason: `Provider '${providerName}' did not declare hotwords support.` },
            timestamps: { status: "unavailable", reason: `Provider '${providerName}' did not declare timestamps support.` },
        };
    }
    if (typeof provider !== "object" || Array.isArray(provider)) {
        const languages = {};
        for (const lang of requestedLanguages) {
            definePropertySafe(languages, lang, {
                status: "unavailable",
                reason: `Provider 'unknown' did not declare support for language '${lang}'.`,
            });
        }
        return {
            provider: "unknown",
            languages,
            hotwords: { status: "unavailable", reason: "Provider 'unknown' did not declare hotwords support." },
            timestamps: { status: "unavailable", reason: "Provider 'unknown' did not declare timestamps support." },
        };
    }
    const rawCapabilities = safeField(provider, "capabilities");
    let capSource = provider;
    let capabilitiesFailed = false;
    if (typeof rawCapabilities === "function") {
        try {
            const result = rawCapabilities.call(provider);
            if (result && typeof result === "object" && !Array.isArray(result)) {
                capSource = result;
            }
            else {
                capSource = {};
            }
        }
        catch {
            capabilitiesFailed = true;
            capSource = {};
        }
    }
    else if (rawCapabilities && typeof rawCapabilities === "object" && !Array.isArray(rawCapabilities)) {
        capSource = rawCapabilities;
    }
    const candidateNames = [
        safeField(capSource, "provider"),
        safeField(provider, "provider"),
        safeField(capSource, "name"),
        safeField(provider, "name"),
    ].filter((v) => typeof v === "string" && v.trim().length > 0);
    const isPocketSphinx = candidateNames.some(isDefaultPocketSphinxProvider);
    const providerName = isPocketSphinx
        ? DEFAULT_POCKETSPHINX_CAPABILITIES.provider
        : (candidateNames[0]?.trim() ?? "unknown");
    const rawLanguages = capabilitiesFailed
        ? undefined
        : (safeField(capSource, "languages") ?? (capSource !== provider ? safeField(provider, "languages") : undefined));
    const declaredLanguages = readDeclaredLanguages(rawLanguages, providerName);
    const languages = {};
    for (const lang of requestedLanguages) {
        if (isPocketSphinx) {
            if (isChineseLanguageTag(lang)) {
                definePropertySafe(languages, lang, defaultPocketSphinxLanguageDetail(lang));
            }
            else if (lang === "en" || lang === "en-US") {
                const declared = declaredLanguages.get(lang);
                definePropertySafe(languages, lang, declared && declared.status === "unavailable" ? declared : { status: "available" });
            }
            else {
                definePropertySafe(languages, lang, defaultPocketSphinxLanguageDetail(lang));
            }
        }
        else {
            const declared = declaredLanguages.get(lang);
            definePropertySafe(languages, lang, declared ?? {
                status: "unavailable",
                reason: `Provider '${providerName}' did not declare support for language '${lang}'.`,
            });
        }
    }
    const rawHotwords = capabilitiesFailed
        ? undefined
        : (safeField(capSource, "hotwords") ?? (capSource !== provider ? safeField(provider, "hotwords") : undefined));
    const rawTimestamps = capabilitiesFailed
        ? undefined
        : (safeField(capSource, "timestamps") ?? (capSource !== provider ? safeField(provider, "timestamps") : undefined));
    const hotwords = isPocketSphinx
        ? cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.hotwords)
        : normalizeCapabilityDetail(rawHotwords, `Provider '${providerName}' did not declare hotwords support.`);
    const timestamps = isPocketSphinx
        ? cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.timestamps)
        : normalizeCapabilityDetail(rawTimestamps, `Provider '${providerName}' did not declare timestamps support.`);
    return { provider: providerName, languages, hotwords, timestamps };
}
/** The options that the consumer and the replay share. */
function transcriptOptions({ onOverflow = "drop", join = "space" }) {
    if (onOverflow !== "drop" && onOverflow !== "throw")
        throw new RangeError("onOverflow must be drop or throw");
    if (join !== "space" && join !== "script")
        throw new RangeError("join must be space or script");
    let refused = 0;
    return {
        refuse(event) {
            if (event.isFinal)
                refused++;
            if (onOverflow === "throw")
                throw new Error("Too many voice transcript segments");
        },
        id: (recordingId) => (typeof recordingId === "string" ? wellFormed(recordingId) : recordingId),
        dropped: () => (refused ? { droppedSegments: refused } : {}),
        join: (parts) => (join === "script" ? joinTranscript(parts) : parts.join(" ")),
    };
}
function toConfirmedSegment(event) {
    const segment = {
        segmentId: event.segmentId,
        revision: event.revision,
        text: event.text,
    };
    if (event.detectedLanguage !== undefined && Object.hasOwn(event, "detectedLanguage")) {
        segment.detectedLanguage = event.detectedLanguage;
    }
    if (event.recordingId !== undefined && Object.hasOwn(event, "recordingId")) {
        segment.recordingId = event.recordingId;
    }
    if (event.timestamps !== undefined && Object.hasOwn(event, "timestamps")) {
        segment.timestamps = cloneTimestamps(event.timestamps);
    }
    return segment;
}
function cloneConfirmedSegment(segment) {
    const copy = {
        segmentId: segment.segmentId,
        revision: segment.revision,
        text: segment.text,
    };
    if (segment.detectedLanguage !== undefined)
        copy.detectedLanguage = segment.detectedLanguage;
    if (segment.recordingId !== undefined)
        copy.recordingId = segment.recordingId;
    if (segment.timestamps !== undefined)
        copy.timestamps = cloneTimestamps(segment.timestamps);
    return copy;
}
export function createHeadlessTranscriptConsumer(options = {}) {
    const transcript = transcriptOptions(options);
    const { onReleaseDevice } = options;
    const recordingId = transcript.id(options.recordingId);
    const userOnTerminal = options.onTerminal;
    const interimBySegment = new Map();
    const pendingFinals = [];
    const confirmed = [];
    let finalized = false;
    function finalize(terminalStatus) {
        if (finalized)
            return;
        finalized = true;
        if (terminalStatus === "end") {
            for (const segment of pendingFinals)
                confirmed.push(segment);
        }
        pendingFinals.length = 0;
        interimBySegment.clear();
    }
    const sessionOptions = {
        ...(recordingId !== undefined ? { recordingId } : {}),
        ...(options.maxSegments !== undefined ? { maxSegments: options.maxSegments } : {}),
        ...(options.maxBufferedEvents !== undefined ? { maxBufferedEvents: options.maxBufferedEvents } : {}),
        ...(onReleaseDevice !== undefined ? { onReleaseDevice: (event) => onReleaseDevice(marked(event)) } : {}),
        onTerminal: (event) => {
            finalize(event.status);
            userOnTerminal?.(marked(event));
        },
    };
    const session = makeSession(sessionOptions, undefined, transcript);
    function marked(event) {
        return event.status === "end" ? { ...event, ...transcript.dropped() } : event;
    }
    function state() {
        const current = session.state();
        return { ...current, terminal: current.terminal && marked(current.terminal) };
    }
    return {
        push(rawOrEvent) {
            const result = session.push(rawOrEvent);
            if (result.status === "accepted" && result.event.type === "transcript") {
                const drained = session.drainEvents();
                for (const ev of drained) {
                    if (ev.isFinal) {
                        interimBySegment.delete(ev.segmentId);
                        pendingFinals.push(toConfirmedSegment(ev));
                    }
                    else {
                        interimBySegment.set(ev.segmentId, ev.text);
                    }
                }
            }
            return result;
        },
        stop() {
            const existing = state().terminal;
            if (existing !== null)
                return existing;
            const endEvent = recordingId !== undefined ? { type: "end", recordingId } : { type: "end" };
            session.push(endEvent);
            return state().terminal;
        },
        abort(reason = "aborted") {
            return marked(session.cancel(reason));
        },
        revoke(reason) {
            return marked(session.revoke(reason));
        },
        interimText() {
            if (interimBySegment.size === 0)
                return "";
            return transcript.join(Array.from(interimBySegment.values()));
        },
        confirmedText() {
            if (confirmed.length === 0)
                return "";
            return transcript.join(confirmed.map((segment) => segment.text));
        },
        confirmedSegments() {
            return confirmed.map(cloneConfirmedSegment);
        },
        state,
        stats: () => ({ ...session.stats(), ...transcript.dropped() }),
    };
}
export function replayVoiceStreamEvents(events, options = {}) {
    const { maxSegments, abortAfterEventIndex } = options;
    if (abortAfterEventIndex !== undefined && (!Number.isSafeInteger(abortAfterEventIndex) || abortAfterEventIndex < 0)) {
        throw new RangeError("abortAfterEventIndex must be a non-negative integer");
    }
    const transcript = transcriptOptions(options);
    const recordingId = transcript.id(options.recordingId);
    const sessionOptions = {
        ...(recordingId !== undefined ? { recordingId } : {}),
        ...(maxSegments !== undefined ? { maxSegments } : {}),
    };
    const session = makeSession(sessionOptions, undefined, transcript);
    const interimHistory = [];
    const pendingFinals = [];
    const confirmedSegments = [];
    let index = 0;
    for (const raw of events) {
        const result = session.push(raw);
        if (result.status === "accepted") {
            if (result.event.type === "transcript") {
                const drained = session.drainEvents();
                for (const ev of drained) {
                    if (ev.isFinal)
                        pendingFinals.push(toConfirmedSegment(ev));
                    else
                        interimHistory.push(ev);
                }
            }
            else if (result.event.type === "end") {
                for (const segment of pendingFinals)
                    confirmedSegments.push(segment);
                pendingFinals.length = 0;
            }
            else if (result.event.type === "error") {
                pendingFinals.length = 0;
            }
        }
        if (abortAfterEventIndex !== undefined && index === abortAfterEventIndex) {
            const terminal = session.cancel("aborted");
            if (terminal.status === "cancelled") {
                pendingFinals.length = 0;
            }
        }
        index++;
    }
    const stats = session.stats();
    return {
        ...(recordingId !== undefined ? { recordingId } : {}),
        status: stats.status,
        acceptedEvents: stats.acceptedEvents,
        interimHistory,
        confirmedSegments,
        confirmedText: transcript.join(confirmedSegments.map((segment) => segment.text)),
        rejectedCounts: stats.rejections,
        ...transcript.dropped(),
    };
}
