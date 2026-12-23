export const VOICE_STREAM_MAX_WIRE_BYTES = 65_536;
export const VOICE_STREAM_MAX_TEXT_BYTES = 32_768;
export const VOICE_STREAM_MAX_SEGMENT_ID_LENGTH = 128;
export const VOICE_STREAM_MAX_RECORDING_ID_LENGTH = 128;
export const VOICE_STREAM_MAX_LANGUAGE_LENGTH = 64;
export const DEFAULT_MAX_SEGMENTS = 4096;
export const DEFAULT_MAX_BUFFERED_EVENTS = 256;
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
function validateVoiceStreamEventObject(raw) {
    try {
        if (!raw || typeof raw !== "object" || Array.isArray(raw))
            return null;
        const type = field(raw, "type");
        const recordingId = field(raw, "recordingId");
        if (recordingId !== undefined && !isId(recordingId))
            return null;
        const tag = recordingId !== undefined ? { recordingId } : {};
        if (type === "ready" || type === "end")
            return { type, ...tag };
        if (type === "error") {
            const code = field(raw, "code");
            return VOICE_ERROR_CODES.includes(code) ? { type, code, ...tag } : null;
        }
        if (type !== "transcript")
            return null;
        const segmentId = field(raw, "segmentId");
        const revision = field(raw, "revision");
        const text = field(raw, "text");
        const isFinal = field(raw, "isFinal");
        const detectedLanguage = field(raw, "detectedLanguage");
        if (typeof segmentId !== "string" || !segmentId || !fits(segmentId, VOICE_STREAM_MAX_SEGMENT_ID_LENGTH) ||
            typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 0 ||
            typeof text !== "string" || !fits(text, VOICE_STREAM_MAX_TEXT_BYTES) ||
            typeof isFinal !== "boolean" ||
            (detectedLanguage !== undefined &&
                (typeof detectedLanguage !== "string" || !fits(detectedLanguage, VOICE_STREAM_MAX_LANGUAGE_LENGTH))))
            return null;
        return {
            type, segmentId, revision, text, isFinal,
            ...(detectedLanguage !== undefined ? { detectedLanguage } : {}), ...tag,
        };
    }
    catch {
        // Revoked proxies and descriptor traps can throw, even from Array.isArray.
        return null;
    }
}
function tagOf(event) {
    return Object.hasOwn(event, "recordingId") ? event.recordingId : undefined;
}
function buildTranscript(event) {
    return {
        text: event.text, isFinal: event.isFinal,
        ...(Object.hasOwn(event, "detectedLanguage") ? { detectedLanguage: event.detectedLanguage } : {}),
        ...(Object.hasOwn(event, "recordingId") ? { recordingId: event.recordingId } : {}),
    };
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
function makeSession(options, unregister) {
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
            const id = tagOf(event);
            if (recordingId !== undefined && id !== recordingId)
                return ignore("recording-mismatch");
            if (event.type === "transcript") {
                const reason = ledger.admit(event, queue.size >= maxBufferedEvents);
                if (reason === "backpressure") {
                    rejections.backpressure++;
                    return { status: "backpressure", bufferedEvents: queue.size, maxBufferedEvents };
                }
                if (reason)
                    return ignore(reason);
                queue.push(event);
                acceptedEvents++;
                peakBufferedEvents = Math.max(peakBufferedEvents, queue.size);
                return { status: "accepted", event: { ...event }, transcript: buildTranscript(event) };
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
            const session = makeSession({
                recordingId, maxSegments: segments ?? maxSegments, maxBufferedEvents: capacity ?? maxBufferedEvents,
                onReleaseDevice: onReleaseDevice && ((event) => {
                    try {
                        onReleaseDevice(event);
                    }
                    catch (error) {
                        releaseFailures++;
                        throw error;
                    }
                }),
                onTerminal,
            }, () => {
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
function longAudioSnapshot(raw) {
    try {
        if (typeof raw === "string") {
            if (!fits(raw, VOICE_STREAM_MAX_WIRE_BYTES))
                return null;
            raw = JSON.parse(raw);
        }
        if (!raw || typeof raw !== "object" || Array.isArray(raw))
            return null;
        const type = field(raw, "type");
        const recordingId = field(raw, "recordingId");
        if (!isId(recordingId))
            return null;
        if (type === "error") {
            const reason = field(raw, "reason");
            const retryHint = field(raw, "retryHint");
            const recoverable = field(raw, "recoverable");
            if (!isId(reason) || typeof retryHint !== "string" || !retryHint ||
                !fits(retryHint, VOICE_STREAM_MAX_TEXT_BYTES) || typeof recoverable !== "boolean")
                return null;
            return { type, recordingId, reason, retryHint, recoverable };
        }
        const endSample = field(raw, "endSample");
        if (!isOffset(endSample))
            return null;
        if (type === "input")
            return { type, recordingId, endSample };
        if (type !== "transcript")
            return null;
        const startSample = field(raw, "startSample");
        const segmentIndex = field(raw, "segmentIndex");
        const revision = field(raw, "revision");
        const text = field(raw, "text");
        const isFinal = field(raw, "isFinal");
        if (!isOffset(startSample) || startSample >= endSample || !isOffset(segmentIndex) ||
            !isOffset(revision) || typeof isFinal !== "boolean" || typeof text !== "string" ||
            !fits(text, VOICE_STREAM_MAX_TEXT_BYTES))
            return null;
        return { type, recordingId, segmentIndex, revision, text, isFinal, startSample, endSample };
    }
    catch {
        return null; // Bad JSON, accessors or revoked proxies.
    }
}
/**
 * Report input before its transcripts. Each (recordingId, segmentIndex) owns one
 * contiguous range; even silence needs an empty final. Only the confirmed prefix
 * is durable. After a recoverable error replay from retryFromSample on resume.
 * The host owns capture, transport, transcript approval and unique recording IDs.
 */
export function createLongAudioSession({ recordingId, maxSegments = DEFAULT_MAX_SEGMENTS, collectText = true, }) {
    if (!isId(recordingId))
        throw new RangeError("Invalid recordingId");
    assertPositiveSafeInteger(maxSegments, "maxSegments");
    if (typeof collectText !== "boolean")
        throw new TypeError("Invalid collectText");
    const pending = new Map();
    let status = "recording";
    let error = null;
    let input = 0;
    let confirmed = 0;
    let next = 0;
    let finalText = "";
    function terminal() {
        return status === "completed" || status === "cancelled" || status === "failed";
    }
    function state() {
        const pendingTail = { startSample: confirmed, endSample: input };
        return {
            recordingId, state: status, segmentIndex: next, elapsedMs: input / 16,
            inputRange: { startSample: 0, endSample: input },
            confirmedRange: { startSample: 0, endSample: confirmed },
            pendingTail, retryFromSample: confirmed, error: error && { ...error },
            gaps: error && confirmed < input ? [{ ...pendingTail, ...error }] : [],
            partialText: pending.get(next)?.text ?? "", finalText,
        };
    }
    function interrupt(reason, retryHint, recoverable) {
        pending.clear();
        status = recoverable ? "recoverable" : "failed";
        error = { reason, retryHint, recoverable };
    }
    function push(raw) {
        if (terminal())
            return { status: "ignored", reason: "terminal" };
        const event = longAudioSnapshot(raw);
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
        if (event.type === "input") {
            // Continue measuring missing audio during a disconnect, without retaining it.
            if (event.endSample < input)
                return { status: "ignored", reason: "stale-or-duplicate" };
            input = event.endSample;
            return { status: "accepted", commits: [] };
        }
        if (status !== "recording")
            return { status: "ignored", reason: "paused" };
        const index = event.segmentIndex;
        const previous = pending.get(index);
        if (index < next || previous?.isFinal || (previous && event.revision <= previous.revision)) {
            return { status: "ignored", reason: "stale-or-duplicate" };
        }
        // Reserve room for the missing head even when all future events arrive first.
        if (index - next >= maxSegments)
            return { status: "backpressure", segmentIndex: next, maxSegments };
        if (event.endSample > input || event.startSample - confirmed < index - next ||
            (index === next && event.startSample !== confirmed))
            return { status: "ignored", reason: "invalid" };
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
            if (collectText && head.text)
                finalText += (finalText ? " " : "") + head.text;
            commits.push(head);
        }
        return { status: "accepted", commits };
    }
    return {
        push, state,
        resume() {
            if (status === "recoverable") {
                status = "recording";
                error = null;
            }
            return state();
        },
        finish() {
            if (status === "recording") {
                if (!input || confirmed !== input || pending.size) {
                    interrupt("missing-final", "Resume and replay from the last confirmed sample", true);
                }
                else {
                    status = "completed";
                }
            }
            return state();
        },
        cancel() {
            if (!terminal()) {
                status = "cancelled";
                pending.clear();
                finalText = "";
                error = null;
            }
            return state();
        },
    };
}
