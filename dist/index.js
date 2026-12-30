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
function wellFormed(text) {
    return LONE_SURROGATE.test(text) ? text.replace(/[\ud800-\udfff]/gu, "\ufffd") : text;
}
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
function field(raw, key) {
    const descriptor = Object.getOwnPropertyDescriptor(raw, key);
    if (!descriptor)
        return undefined;
    if (!Object.hasOwn(descriptor, "value"))
        throw new TypeError("Unexpected accessor");
    return descriptor.value;
}
function isOffset(value) {
    return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}
function validateTimestamps(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw))
        return null;
    const startMs = field(raw, "startMs");
    const endMs = field(raw, "endMs");
    const rawWords = field(raw, "words");
    if (!isOffset(startMs) || !isOffset(endMs) || endMs < startMs)
        return null;
    const out = { startMs: startMs + 0, endMs: endMs + 0 };
    if (rawWords === undefined)
        return out;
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
            !isOffset(wStart) || !isOffset(wEnd) || wEnd < wStart)
            return null;
        words[i] = { word, startMs: wStart + 0, endMs: wEnd + 0 };
    }
    out.words = words;
    return out;
}
function cloneTimestamps(t) {
    return t.words === undefined
        ? { startMs: t.startMs, endMs: t.endMs }
        : { startMs: t.startMs, endMs: t.endMs, words: t.words.map((w) => ({ word: w.word, startMs: w.startMs, endMs: w.endMs })) };
}
function validateVoiceStreamEventObject(raw) {
    try {
        if (!raw || typeof raw !== "object" || Array.isArray(raw))
            return null;
        const type = field(raw, "type");
        const recordingId = field(raw, "recordingId");
        if (recordingId !== undefined && !isId(recordingId))
            return null;
        if (type === "ready" || type === "end")
            return recordingId !== undefined ? { type, recordingId } : { type };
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
            !isOffset(revision) || typeof text !== "string" || !fits(text, VOICE_STREAM_MAX_TEXT_BYTES) ||
            typeof isFinal !== "boolean" ||
            (detectedLanguage !== undefined &&
                (typeof detectedLanguage !== "string" || !fits(detectedLanguage, VOICE_STREAM_MAX_LANGUAGE_LENGTH))))
            return null;
        const timestamps = rawTimestamps === undefined ? undefined : validateTimestamps(rawTimestamps);
        if (rawTimestamps !== undefined && !timestamps)
            return null;
        const event = { type, segmentId, revision: revision + 0, text, isFinal };
        if (timestamps)
            event.timestamps = timestamps;
        if (detectedLanguage !== undefined)
            event.detectedLanguage = detectedLanguage;
        if (recordingId !== undefined)
            event.recordingId = recordingId;
        return event;
    }
    catch {
        return null;
    }
}
function copyMeta(src, dst) {
    if (src.detectedLanguage !== undefined && Object.hasOwn(src, "detectedLanguage"))
        dst.detectedLanguage = src.detectedLanguage;
    if (src.recordingId !== undefined && Object.hasOwn(src, "recordingId"))
        dst.recordingId = src.recordingId;
    if (src.timestamps !== undefined && Object.hasOwn(src, "timestamps"))
        dst.timestamps = cloneTimestamps(src.timestamps);
    return dst;
}
function cloneTranscriptEvent(event) {
    return copyMeta(event, {
        type: event.type,
        segmentId: event.segmentId,
        revision: event.revision,
        text: event.text,
        isFinal: event.isFinal,
    });
}
function tagOf(event) {
    return event.recordingId !== undefined && Object.hasOwn(event, "recordingId") ? event.recordingId : undefined;
}
function buildTranscript(event) {
    return copyMeta(event, { text: event.text, isFinal: event.isFinal });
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
function segmentLedger(limit, start = 0) {
    const entries = new Map();
    let cursor = start;
    const check = (key, revision, replace = false) => {
        const prev = entries.get(key);
        const isNum = typeof key === "number";
        if ((isNum && key < cursor) || prev?.final || (!replace && prev && !prev.reopened && revision <= prev.revision))
            return "stale-or-duplicate";
        return (isNum ? key - cursor >= limit : !prev && entries.size >= limit) ? "segment-limit" : null;
    };
    return {
        check,
        put: (key, entry) => { entries.set(key, entry); },
        admit(key, entry, full = false, replace = false) {
            const r = check(key, entry.revision, replace);
            if (r)
                return r;
            if (full)
                return "backpressure";
            entries.set(key, entry);
            return null;
        },
        take() {
            const head = entries.get(cursor);
            if (!head?.final)
                return undefined;
            entries.delete(cursor++);
            return head;
        },
        drop: (key) => { entries.delete(key); },
        get: (key) => entries.get(key),
        head: () => entries.get(cursor),
        next: () => cursor,
        size: () => entries.size,
        open: () => entries.entries(),
        reopen() { for (const e of entries.values())
            if (!e.final)
                e.reopened = true; },
        clear: () => entries.clear(),
    };
}
function revisions(recordingId, limit) {
    if (recordingId !== undefined && !isId(recordingId)) {
        throw new RangeError(`recordingId must be a non-empty string up to ${VOICE_STREAM_MAX_RECORDING_ID_LENGTH} UTF-8 bytes`);
    }
    assertPositiveSafeInteger(limit, "maxSegments");
    const ledger = segmentLedger(limit);
    return {
        admit: (event, full) => ledger.admit(event.segmentId, { revision: event.revision, final: event.isFinal }, full),
        clear: () => ledger.clear(),
    };
}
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
function eventQueue(limit) {
    let slots = [];
    let head = 0;
    let size = 0;
    return {
        get size() { return size; },
        push(event) {
            if (size === slots.length) {
                const next = new Array(Math.min(limit, Math.max(8, size * 2)));
                for (let i = 0; i < size; i++)
                    next[i] = slots[(head + i) % slots.length];
                slots = next;
                head = 0;
            }
            slots[(head + size) % slots.length] = event;
            size++;
        },
        read(maxEvents, project, consume = true) {
            if (maxEvents !== undefined)
                assertPositiveSafeInteger(maxEvents, "maxEvents");
            const count = Math.min(maxEvents ?? size, size);
            const result = new Array(count);
            for (let i = 0; i < count; i++) {
                const pos = (head + i) % slots.length;
                result[i] = project(slots[pos]);
                if (consume)
                    slots[pos] = undefined;
            }
            if (consume && count) {
                head = (head + count) % slots.length;
                size -= count;
            }
            return result;
        },
        clear() { slots = []; head = size = 0; },
    };
}
function rejectionCounts() {
    return { invalid: 0, terminal: 0, "recording-mismatch": 0, "stale-or-duplicate": 0, "segment-limit": 0, backpressure: 0 };
}
export function createVoiceSession(options = {}) {
    return makeSession(options);
}
function makeSession(options, unregister, transcript) {
    const recordingId = options.recordingId;
    const ledger = revisions(recordingId, options.maxSegments ?? DEFAULT_MAX_SEGMENTS);
    const maxBufferedEvents = options.maxBufferedEvents ?? DEFAULT_MAX_BUFFERED_EVENTS;
    assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents");
    const queue = eventQueue(maxBufferedEvents);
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
export function createRecordingRouter(options = {}) {
    const { maxRecordings = 256, maxSegments = DEFAULT_MAX_SEGMENTS, maxBufferedEvents = DEFAULT_MAX_BUFFERED_EVENTS } = options;
    assertPositiveSafeInteger(maxRecordings, "maxRecordings");
    assertPositiveSafeInteger(maxSegments, "maxSegments");
    assertPositiveSafeInteger(maxBufferedEvents, "maxBufferedEvents");
    const sessions = new Map();
    const rejections = rejectionCounts();
    let peakActive = 0, routedEvents = 0, terminated = 0, releaseFailures = 0;
    return {
        register(recordingId, overrides = {}) {
            const { onReleaseDevice, onTerminal, maxSegments: segs, maxBufferedEvents: cap } = overrides;
            if (!isId(recordingId))
                throw new RangeError("Invalid recordingId");
            if (sessions.has(recordingId))
                throw new Error("Recording already active");
            if (sessions.size >= maxRecordings)
                throw new RangeError("Too many active recordings");
            const session = makeSession({
                recordingId, maxSegments: segs ?? maxSegments, maxBufferedEvents: cap ?? maxBufferedEvents,
                ...(onReleaseDevice ? { onReleaseDevice: (e) => { try {
                        onReleaseDevice(e);
                    }
                    catch (err) {
                        releaseFailures++;
                        throw err;
                    } } } : {}),
                ...(onTerminal ? { onTerminal } : {}),
            }, () => { sessions.delete(recordingId); terminated++; });
            sessions.set(recordingId, session);
            peakActive = Math.max(peakActive, sessions.size);
            return session;
        },
        push(raw) {
            const event = snapshot(raw);
            const session = event && tagOf(event) && sessions.get(tagOf(event));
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
        stats: () => ({ activeRecordings: sessions.size, peakActive, terminated, releaseFailures, routedEvents, rejections: { ...rejections } }),
    };
}
const MAX_LISTED_GAPS = 1000;
const STARTS_CJK = /^[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef\u{20000}-\u{3ffff}]/u;
function transcriptJoiner(mode = "script") {
    let text = "";
    let last = "";
    return {
        add(part) {
            if (!part)
                return;
            if (text && (mode === "space" || !(part >= "\u3000" && STARTS_CJK.test(part) &&
                STARTS_CJK.test(last.slice(last.codePointAt(last.length - 2) > 0xffff ? -2 : -1)))))
                text += " ";
            text += part;
            last = part;
        },
        text: () => text,
    };
}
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
function unwrapRaw(raw) {
    if (typeof raw === "string") {
        if (!fits(raw, VOICE_STREAM_MAX_WIRE_BYTES))
            return null;
        raw = JSON.parse(raw);
    }
    return raw && typeof raw === "object" && !Array.isArray(raw) ? raw : null;
}
function longAudioSnapshot(raw, sessionId, optionalSamples = false) {
    try {
        const obj = unwrapRaw(raw);
        if (!obj)
            return null;
        const type = field(obj, "type");
        const rawId = field(obj, "recordingId");
        let recordingId;
        if (sessionId !== undefined) {
            if (rawId !== sessionId && !isId(rawId))
                return null;
            recordingId = rawId === sessionId ? sessionId : wellFormed(rawId);
        }
        else {
            if (rawId !== undefined && !isId(rawId))
                return null;
            recordingId = rawId !== undefined ? wellFormed(rawId) : "";
        }
        if (type === "error") {
            const reason = field(obj, "reason");
            const retryHint = field(obj, "retryHint");
            const recoverable = field(obj, "recoverable");
            if (!isId(reason) || typeof retryHint !== "string" || !retryHint ||
                !fits(retryHint, VOICE_STREAM_MAX_TEXT_BYTES) || typeof recoverable !== "boolean")
                return null;
            return { type, recordingId, reason: wellFormed(reason), retryHint: wellFormed(retryHint), recoverable };
        }
        if (type === "resume")
            return { type, recordingId };
        const endSample = field(obj, "endSample");
        if (type === "input")
            return isOffset(endSample) ? { type, recordingId, endSample: endSample + 0 } : null;
        if (type === "end") {
            if (!isOffset(endSample))
                return null;
            const state = field(obj, "state");
            const segments = safeField(obj, "segments");
            return state === "completed" || state === "cancelled" || state === "failed"
                ? { type, recordingId, state, endSample: endSample + 0, segments: isOffset(segments) ? segments + 0 : 0 } : null;
        }
        if (type !== "transcript" && type !== "gap")
            return null;
        const startSample = field(obj, "startSample");
        const segmentIndex = field(obj, "segmentIndex");
        if (type === "gap") {
            const reason = field(obj, "reason");
            if (!isOffset(endSample) || !isOffset(startSample) || startSample >= endSample || !isOffset(segmentIndex) || !isId(reason))
                return null;
            return { type: "transcript", recordingId, segmentIndex: segmentIndex + 0, revision: 0, text: "", isFinal: true,
                startSample: startSample + 0, endSample: endSample + 0, kind: "gap", reason: wellFormed(reason) };
        }
        const revision = field(obj, "revision");
        const text = field(obj, "text");
        const isFinal = field(obj, "isFinal");
        const noSamples = optionalSamples && startSample === undefined && endSample === undefined;
        if ((!noSamples && (!isOffset(startSample) || !isOffset(endSample) || startSample >= endSample)) ||
            !isOffset(segmentIndex) || !isOffset(revision) || typeof isFinal !== "boolean" || typeof text !== "string" ||
            !fits(text, VOICE_STREAM_MAX_TEXT_BYTES))
            return null;
        const segment = { type, recordingId, segmentIndex: segmentIndex + 0, revision: revision + 0,
            text: wellFormed(text), isFinal,
            startSample: noSamples ? -1 : startSample + 0,
            endSample: noSamples ? -1 : endSample + 0 };
        try {
            addExtras(obj, segment);
        }
        catch { }
        return segment;
    }
    catch {
        return null;
    }
}
function validateCursor(maxSegments, collectText, startIndex, startSample) {
    assertPositiveSafeInteger(maxSegments, "maxSegments");
    if (typeof collectText !== "boolean")
        throw new TypeError("Invalid collectText");
    if (!isOffset(startIndex) || !isOffset(startSample) || startSample < startIndex || (!startIndex && startSample)) {
        throw new RangeError("Invalid startIndex");
    }
}
function drainContiguous(ledger, confirmed, onMismatch, onCommit) {
    while (true) {
        const head = ledger.head();
        if (!head)
            break;
        if (head.segment.startSample !== undefined && head.segment.startSample !== confirmed) {
            onMismatch(head.segment);
            break;
        }
        const taken = ledger.take();
        if (!taken)
            break;
        const seg = taken.segment;
        if (seg.endSample !== undefined)
            confirmed = seg.endSample;
        onCommit(seg);
    }
    return confirmed;
}
export function createLongAudioSession({ recordingId, maxSegments = DEFAULT_MAX_SEGMENTS, collectText = true, startIndex = 0, startSample = 0, }) {
    if (!isId(recordingId))
        throw new RangeError("Invalid recordingId");
    recordingId = wellFormed(recordingId);
    validateCursor(maxSegments, collectText, startIndex, startSample);
    const ledger = segmentLedger(maxSegments, startIndex + 0);
    let status = "recording";
    let error = null;
    let ending = null;
    let input = startSample + 0;
    let confirmed = input;
    let gapSamples = 0;
    let finals = transcriptJoiner();
    const gaps = [];
    const terminal = () => status === "completed" || status === "cancelled" || status === "failed";
    const ignore = (reason) => ({ status: "ignored", reason });
    const ok = (commits = []) => ({ status: "accepted", commits });
    function state() {
        const pendingTail = { startSample: confirmed, endSample: input };
        const head = ledger.head()?.segment;
        const listed = gaps.map((gap) => ({ ...gap }));
        if (error && confirmed < input)
            listed.push({ ...pendingTail, ...error });
        return {
            recordingId, state: status, segmentIndex: ledger.next(), elapsedMs: input / 16,
            inputRange: { startSample: 0, endSample: input },
            confirmedRange: { startSample: 0, endSample: confirmed },
            pendingTail, retryFromSample: confirmed, error: error && { ...error },
            gaps: listed, gapSamples,
            partialText: head?.text ?? "", stableText: head?.stableText ?? "", finalText: finals.text(),
        };
    }
    function interrupt(reason, retryHint, recoverable) {
        ledger.clear();
        status = recoverable ? "recoverable" : "failed";
        error = { reason, retryHint, recoverable };
    }
    function addGap({ startSample, endSample, reason = "" }) {
        gapSamples += endSample - startSample;
        const last = gaps.at(-1);
        if (last && last.reason === reason && last.endSample === startSample)
            last.endSample = endSample;
        else if (gaps.length < MAX_LISTED_GAPS) {
            gaps.push({ startSample, endSample, reason, recoverable: false, retryHint: "Record this part again if you need it" });
        }
    }
    function complete(ended) {
        if (status !== "recording")
            return;
        if ((!input && !ended) || confirmed !== input || ledger.size())
            interrupt("missing-final", "Resume and replay from the last confirmed sample", true);
        else
            status = "completed";
    }
    function cancel() {
        if (terminal())
            return;
        status = "cancelled";
        ledger.clear();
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
        ending = ledger.next() < event.segments && confirmed < event.endSample ? event : null;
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
            return ignore("terminal");
        const event = longAudioSnapshot(raw, recordingId);
        if (terminal())
            return ignore("terminal");
        if (!event)
            return ignore("invalid");
        if (event.recordingId !== recordingId)
            return ignore("recording-mismatch");
        if (event.type === "error") {
            interrupt(event.reason, event.retryHint, event.recoverable);
            return ok();
        }
        if (event.type === "resume") {
            ledger.clear();
            resume();
            return ok();
        }
        if (event.type === "input") {
            if (event.endSample < input)
                return ignore("stale-or-duplicate");
            input = event.endSample;
            return ok();
        }
        if (event.type === "end") {
            if (event.state === "completed" && status !== "recording")
                return ignore("paused");
            input = Math.max(input, event.endSample);
            end(event);
            return ok();
        }
        if (status !== "recording")
            return ignore("paused");
        const index = event.segmentIndex;
        const next = ledger.next();
        const check = ledger.check(index, event.revision, event.kind === "gap");
        if (check === "stale-or-duplicate")
            return ignore(check);
        if (check === "segment-limit")
            return { status: "backpressure", segmentIndex: next, maxSegments };
        if (event.endSample > input || event.startSample - confirmed < index - next ||
            (index === next && event.startSample !== confirmed))
            return ignore("invalid");
        const previous = ledger.get(index);
        if (event.kind === "gap" && previous)
            event.revision = Math.max(event.revision, previous.revision + 1);
        ledger.put(index, { revision: event.revision, final: event.isFinal, segment: event });
        const commits = [];
        confirmed = drainContiguous(ledger, confirmed, () => interrupt("range-mismatch", "Replay from the last confirmed sample", true), (seg) => {
            if (seg.kind === "gap")
                addGap(seg);
            else if (collectText)
                finals.add(seg.text);
            commits.push(seg);
        });
        if (ending)
            end(ending);
        return ok(commits);
    }
    return {
        push, state,
        resume: () => { resume(); return state(); },
        finish: () => { complete(false); return state(); },
        cancel: () => { cancel(); return state(); },
    };
}
export const DEFAULT_CAPABILITY_LANGUAGES = Object.freeze([
    "en",
    "en-US",
    "zh",
    "zh-CN",
    "zh-en",
]);
const PS_PREFIX = "Default PocketSphinx ";
const psUnavailable = (what) => Object.freeze({ status: "unavailable", reason: `${PS_PREFIX}${what}` });
export const DEFAULT_POCKETSPHINX_CAPABILITIES = Object.freeze({
    provider: "pocketsphinx-en-us",
    languages: Object.freeze({
        en: Object.freeze({ status: "available" }),
        "en-US": Object.freeze({ status: "available" }),
        zh: psUnavailable("en-US model does not support Mandarin (zh)."),
        "zh-CN": psUnavailable("en-US model does not support Mandarin (zh-CN)."),
        "zh-en": psUnavailable("en-US model does not support Chinese-English code-switching (zh-en)."),
    }),
    hotwords: psUnavailable("clip decoder does not support hotword biasing."),
    timestamps: psUnavailable("clip decoder does not emit segment or word timestamps."),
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
const isDefaultPocketSphinxProvider = (name) => /^pocketsphinx([-_]en[-_]us)?$/.test(name.trim().toLowerCase());
const cloneCapabilityDetail = (d) => d.reason !== undefined ? { status: d.status, reason: d.reason } : { status: d.status };
function normalizeCapabilityDetail(raw, unavailableReason) {
    if (raw === true)
        return { status: "available" };
    if (raw && typeof raw === "object" && !Array.isArray(raw)) {
        const status = safeField(raw, "status");
        const reason = safeField(raw, "reason");
        const clean = typeof reason === "string" && reason.trim() ? reason.trim() : undefined;
        if (status === "available")
            return clean ? { status, reason: clean } : { status };
        if (status === "unavailable")
            return { status, reason: clean ?? unavailableReason };
    }
    return { status: "unavailable", reason: unavailableReason };
}
function defaultPocketSphinxLanguageDetail(language) {
    const known = Object.hasOwn(DEFAULT_POCKETSPHINX_CAPABILITIES.languages, language)
        ? DEFAULT_POCKETSPHINX_CAPABILITIES.languages[language] : undefined;
    return known ? cloneCapabilityDetail(known) : { status: "unavailable", reason: `${PS_PREFIX}en-US model does not support ${language}.` };
}
function extractRequestedLanguages(options) {
    const list = Array.isArray(options) ? options
        : options && typeof options === "object" && "languages" in options && Array.isArray(options.languages) ? options.languages
            : DEFAULT_CAPABILITY_LANGUAGES;
    const seen = new Set();
    for (const item of list)
        if (typeof item === "string" && item.trim())
            seen.add(item.trim());
    return [...seen];
}
function readDeclaredLanguages(rawLanguages, providerName) {
    const declared = new Map();
    if (Array.isArray(rawLanguages)) {
        for (let i = 0; i < rawLanguages.length; i++) {
            try {
                const entry = field(rawLanguages, String(i));
                if (typeof entry === "string" && entry.trim())
                    declared.set(entry.trim(), { status: "available" });
            }
            catch { }
        }
    }
    else if (rawLanguages && typeof rawLanguages === "object") {
        try {
            for (const key of Object.keys(rawLanguages)) {
                declared.set(key, normalizeCapabilityDetail(field(rawLanguages, key), `Language '${key}' is unavailable for provider '${providerName}'.`));
            }
        }
        catch { }
    }
    return declared;
}
function definePropertySafe(target, key, value) {
    Object.defineProperty(target, key, { value, enumerable: true, configurable: true, writable: true });
}
function unavailableCapabilities(providerName, requestedLanguages) {
    const languages = {};
    for (const lang of requestedLanguages) {
        definePropertySafe(languages, lang, { status: "unavailable", reason: `Provider '${providerName}' did not declare support for language '${lang}'.` });
    }
    return {
        provider: providerName,
        languages,
        hotwords: { status: "unavailable", reason: `Provider '${providerName}' did not declare hotwords support.` },
        timestamps: { status: "unavailable", reason: `Provider '${providerName}' did not declare timestamps support.` },
    };
}
export function probeVoiceProviderCapabilities(provider, options) {
    const requested = extractRequestedLanguages(options);
    if (provider == null) {
        const languages = {};
        for (const lang of requested)
            definePropertySafe(languages, lang, defaultPocketSphinxLanguageDetail(lang));
        return {
            provider: DEFAULT_POCKETSPHINX_CAPABILITIES.provider,
            languages,
            hotwords: cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.hotwords),
            timestamps: cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES.timestamps),
        };
    }
    if (typeof provider === "string") {
        const trimmed = provider.trim();
        return isDefaultPocketSphinxProvider(trimmed)
            ? probeVoiceProviderCapabilities(null, requested)
            : unavailableCapabilities(trimmed || "unknown", requested);
    }
    if (typeof provider !== "object" || Array.isArray(provider))
        return unavailableCapabilities("unknown", requested);
    const rawCaps = safeField(provider, "capabilities");
    let capSource = provider;
    let failed = false;
    if (typeof rawCaps === "function") {
        try {
            const r = rawCaps.call(provider);
            capSource = r && typeof r === "object" && !Array.isArray(r) ? r : {};
        }
        catch {
            failed = true;
            capSource = {};
        }
    }
    else if (rawCaps && typeof rawCaps === "object" && !Array.isArray(rawCaps))
        capSource = rawCaps;
    const names = [safeField(capSource, "provider"), safeField(provider, "provider"), safeField(capSource, "name"), safeField(provider, "name")]
        .filter((v) => typeof v === "string" && v.trim().length > 0);
    const isPS = names.some(isDefaultPocketSphinxProvider);
    const providerName = isPS ? DEFAULT_POCKETSPHINX_CAPABILITIES.provider : (names[0]?.trim() ?? "unknown");
    const pick = (k) => failed ? undefined : (safeField(capSource, k) ?? (capSource !== provider ? safeField(provider, k) : undefined));
    const declared = readDeclaredLanguages(pick("languages"), providerName);
    const languages = {};
    for (const lang of requested) {
        const d = declared.get(lang);
        definePropertySafe(languages, lang, isPS
            ? (lang === "en" || lang === "en-US" ? (d?.status === "unavailable" ? d : { status: "available" }) : defaultPocketSphinxLanguageDetail(lang))
            : (d ?? { status: "unavailable", reason: `Provider '${providerName}' did not declare support for language '${lang}'.` }));
    }
    const feat = (k) => isPS
        ? cloneCapabilityDetail(DEFAULT_POCKETSPHINX_CAPABILITIES[k])
        : normalizeCapabilityDetail(pick(k), `Provider '${providerName}' did not declare ${k} support.`);
    return { provider: providerName, languages, hotwords: feat("hotwords"), timestamps: feat("timestamps") };
}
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
    return copyMeta(event, {
        segmentId: event.segmentId,
        revision: event.revision,
        text: event.text,
    });
}
function collector(keepHistory = false) {
    const interim = new Map();
    const history = [];
    const pending = [];
    const confirmed = [];
    return {
        drain(session) {
            for (const ev of session.drainEvents()) {
                if (ev.isFinal) {
                    interim.delete(ev.segmentId);
                    pending.push(toConfirmedSegment(ev));
                }
                else if (keepHistory) {
                    history.push(ev);
                }
                else {
                    interim.set(ev.segmentId, ev.text);
                }
            }
        },
        settle(commit) {
            if (commit)
                for (const segment of pending)
                    confirmed.push(segment);
            pending.length = 0;
            interim.clear();
        },
        interim, history, confirmed,
    };
}
export function createHeadlessTranscriptConsumer(options = {}) {
    const transcript = transcriptOptions(options);
    const { onReleaseDevice, onTerminal, maxSegments, maxBufferedEvents } = options;
    const recordingId = transcript.id(options.recordingId);
    const col = collector();
    const marked = (e) => e.status === "end" ? { ...e, ...transcript.dropped() } : e;
    const session = makeSession({
        ...(recordingId !== undefined ? { recordingId } : {}),
        ...(maxSegments !== undefined ? { maxSegments } : {}),
        ...(maxBufferedEvents !== undefined ? { maxBufferedEvents } : {}),
        ...(onReleaseDevice ? { onReleaseDevice: (e) => onReleaseDevice(marked(e)) } : {}),
        onTerminal: (e) => { col.settle(e.status === "end"); onTerminal?.(marked(e)); },
    }, undefined, transcript);
    const state = () => {
        const s = session.state();
        return { ...s, terminal: s.terminal && marked(s.terminal) };
    };
    return {
        push(raw) {
            const r = session.push(raw);
            if (r.status === "accepted" && r.event.type === "transcript")
                col.drain(session);
            return r;
        },
        stop() {
            const existing = state().terminal;
            if (existing)
                return existing;
            session.push(recordingId !== undefined ? { type: "end", recordingId } : { type: "end" });
            return state().terminal;
        },
        abort: (reason = "aborted") => marked(session.cancel(reason)),
        revoke: (reason) => marked(session.revoke(reason)),
        interimText: () => transcript.join([...col.interim.values()]),
        confirmedText: () => transcript.join(col.confirmed.map((s) => s.text)),
        confirmedSegments: () => col.confirmed.map(toConfirmedSegment),
        state,
        stats: () => ({ ...session.stats(), ...transcript.dropped() }),
    };
}
export function replayVoiceStreamEvents(events, options = {}) {
    const { maxSegments, abortAfterEventIndex } = options;
    if (abortAfterEventIndex !== undefined && !isOffset(abortAfterEventIndex)) {
        throw new RangeError("abortAfterEventIndex must be a non-negative integer");
    }
    const transcript = transcriptOptions(options);
    const recordingId = transcript.id(options.recordingId);
    const session = makeSession({
        ...(recordingId !== undefined ? { recordingId } : {}),
        ...(maxSegments !== undefined ? { maxSegments } : {}),
    }, undefined, transcript);
    const col = collector(true);
    let index = 0;
    for (const raw of events) {
        const r = session.push(raw);
        if (r.status === "accepted") {
            if (r.event.type === "transcript")
                col.drain(session);
            else if (r.event.type === "end" || r.event.type === "error")
                col.settle(r.event.type === "end");
        }
        if (index++ === abortAfterEventIndex && session.cancel("aborted").status === "cancelled")
            col.settle(false);
    }
    const stats = session.stats();
    return {
        ...(recordingId !== undefined ? { recordingId } : {}),
        status: stats.status, acceptedEvents: stats.acceptedEvents,
        interimHistory: col.history, confirmedSegments: col.confirmed,
        confirmedText: transcript.join(col.confirmed.map((s) => s.text)),
        rejectedCounts: stats.rejections, ...transcript.dropped(),
    };
}
function receiverSnapshot(raw) {
    try {
        const obj = unwrapRaw(raw);
        if (!obj)
            return null;
        const type = field(obj, "type");
        if (type === "ready" || (type === "error" && field(obj, "code") !== undefined) ||
            (type === "end" && field(obj, "state") === undefined && field(obj, "endSample") === undefined) ||
            (type === "transcript" && field(obj, "segmentId") !== undefined)) {
            if (type === "transcript" && field(obj, "segmentIndex") !== undefined)
                return null;
            const ev = validateVoiceStreamEventObject(obj);
            if (ev)
                repair(ev);
            return ev;
        }
        return longAudioSnapshot(obj, undefined, true);
    }
    catch {
        return null;
    }
}
export function createTranscriptReceiver(options = {}) {
    const { maxSegments = DEFAULT_MAX_SEGMENTS, collectText = true, join = "script", startIndex = 0, startSample = 0 } = options;
    if (options.recordingId !== undefined && !isId(options.recordingId))
        throw new RangeError("Invalid recordingId");
    let recId = options.recordingId !== undefined ? wellFormed(options.recordingId) : undefined;
    validateCursor(maxSegments, collectText, startIndex, startSample);
    if (join !== "space" && join !== "script")
        throw new RangeError("join must be space or script");
    const ledger = segmentLedger(maxSegments, startIndex + 0);
    const overflow = new Set();
    let bound = false, family = startIndex > 0 ? "index" : null;
    let status = "recording";
    let error = null;
    let finals = transcriptJoiner(join);
    let input = startSample + 0, confirmed = input, hasSamples = startSample > 0;
    let ending = null;
    const done = () => status === "completed" || status === "failed" || status === "cancelled";
    const ignore = (reason) => ({ status: "ignored", reason });
    const ok = (commits = []) => ({ status: "accepted", commits });
    const setErr = (next, code, detail) => {
        status = next;
        error = detail ? { code, detail: wellFormed(detail) } : { code };
    };
    const openList = () => {
        const out = [];
        for (const [, e] of ledger.open())
            if (family === "index" || !e.final)
                out.push({ ...e.segment });
        if (family === "index")
            out.sort((a, b) => a.key - b.key);
        return out;
    };
    function state() {
        const unconfirmed = openList();
        const p = transcriptJoiner(join);
        if (status === "recording")
            for (const s of unconfirmed)
                if (!s.isFinal)
                    p.add(s.text);
        return {
            ...(recId !== undefined ? { recordingId: recId } : {}),
            status, finalText: finals.text(), partialText: p.text(), unconfirmed,
            retryFrom: !done() && family === "index" ? { segmentIndex: ledger.next(), ...(hasSamples ? { sample: confirmed } : {}) } : null,
            error: error && { ...error },
        };
    }
    function reconnect() {
        if (!done()) {
            ledger.reopen();
            status = "recording";
            error = overflow.size ? { code: "segment-overflow" } : null;
        }
        return state();
    }
    function finish() {
        if (!done()) {
            if (overflow.size)
                setErr("incomplete", "segment-overflow");
            else if (openList().length || confirmed < input)
                setErr("incomplete", "missing-final");
            else {
                status = "completed";
                error = null;
            }
        }
        return state();
    }
    function cancel() {
        if (!done()) {
            status = "cancelled";
            ledger.clear();
            finals = transcriptJoiner(join);
            error = ending = null;
        }
        return state();
    }
    function applyEnd(ev) {
        if (family !== "id" && ev.segments && ledger.next() < ev.segments && confirmed < ev.endSample) {
            ending = ev;
            return;
        }
        ending = null;
        if (ev.state === "completed")
            finish();
        else if (ev.state === "cancelled")
            cancel();
        else
            setErr("failed", "producer-error", "producer-failed");
    }
    function push(raw) {
        if (done())
            return ignore("terminal");
        const ev = receiverSnapshot(raw);
        if (done())
            return ignore("terminal");
        if (!ev)
            return ignore("invalid");
        const tag = ev.recordingId || undefined;
        if (tag !== undefined ? (recId !== undefined && tag !== recId) : bound)
            return ignore("recording-mismatch");
        const bind = () => { if (tag !== undefined) {
            recId = tag;
            bound = true;
        } };
        if (ev.type === "resume") {
            bind();
            reconnect();
            return ok();
        }
        if (ev.type === "ready") {
            if (status !== "recording")
                return ignore("paused");
            bind();
            return ok();
        }
        if (ev.type === "input") {
            if (ev.endSample < input)
                return ignore("stale-or-duplicate");
            bind();
            input = ev.endSample;
            hasSamples = true;
            return ok();
        }
        if (ev.type === "error") {
            bind();
            const rec = "recoverable" in ev ? ev.recoverable : ev.code === "network";
            setErr(rec ? "paused" : "failed", rec ? "disconnected" : "producer-error", "reason" in ev ? ev.reason : ev.code);
            return ok();
        }
        if (ev.type === "end") {
            const endState = "state" in ev ? ev.state : "completed";
            if (endState === "completed" && status !== "recording")
                return ignore("paused");
            bind();
            if ("endSample" in ev) {
                input = Math.max(input, ev.endSample);
                hasSamples = true;
                applyEnd(ev);
            }
            else {
                finish();
            }
            return ok();
        }
        if (status !== "recording")
            return ignore("paused");
        const isIdx = "segmentIndex" in ev;
        const evFamily = isIdx ? "index" : "id";
        if (family !== null && family !== evFamily)
            return ignore("invalid");
        const seg = isIdx
            ? {
                key: ev.segmentIndex, revision: ev.revision, text: ev.text, isFinal: ev.isFinal,
                ...(ev.kind !== undefined ? { kind: ev.kind } : {}),
                ...(ev.reason !== undefined ? { reason: ev.reason } : {}),
                ...(ev.startSample >= 0 ? { startSample: ev.startSample, endSample: ev.endSample } : {}),
                ...(ev.language !== undefined ? { language: ev.language } : {}),
            }
            : {
                key: ev.segmentId, revision: ev.revision, text: ev.text, isFinal: ev.isFinal,
                ...(ev.detectedLanguage !== undefined ? { language: ev.detectedLanguage } : {}),
            };
        const replace = seg.kind === "gap";
        const check = ledger.check(seg.key, seg.revision, replace);
        if (check === "stale-or-duplicate")
            return ignore(check);
        if (check === "segment-limit") {
            bind();
            family ??= evFamily;
            overflow.add(!isIdx || overflow.size >= 256 ? "" : seg.key);
            error = { code: "segment-overflow" };
            return { status: "overflow", code: "segment-overflow", maxSegments };
        }
        if (isIdx && seg.startSample !== undefined && seg.endSample !== undefined) {
            const idx = seg.key, next = ledger.next();
            if (seg.startSample < confirmed || seg.startSample - confirmed < idx - next || (idx === next && seg.startSample !== confirmed))
                return ignore("invalid");
            hasSamples = true;
            input = Math.max(input, seg.endSample);
        }
        bind();
        family ??= evFamily;
        const prev = ledger.get(seg.key);
        if (replace && prev)
            seg.revision = Math.max(seg.revision, prev.revision + 1);
        ledger.put(seg.key, { revision: seg.revision, final: seg.isFinal, segment: seg });
        const commits = [];
        const commit = (s) => {
            if (collectText && s.kind !== "gap")
                finals.add(s.text);
            commits.push({ ...s });
        };
        if (!isIdx) {
            if (seg.isFinal)
                commit(seg);
        }
        else {
            overflow.delete(seg.key);
            confirmed = drainContiguous(ledger, confirmed, (s) => { ledger.drop(s.key); setErr("paused", "producer-error", "range-mismatch"); }, commit);
            if (!overflow.size && error?.code === "segment-overflow")
                error = null;
            if (ending)
                applyEnd(ending);
        }
        return ok(commits);
    }
    return {
        push, reconnect, finish, cancel, state,
        disconnect: (reason) => { if (!done())
            setErr("paused", "disconnected", reason); return state(); },
    };
}
