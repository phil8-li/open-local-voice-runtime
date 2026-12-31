/** A host-owned recording. Views can come and go without owning the producer or destination. */
import { type LongAudioEndEvent, type LongAudioError, type LongAudioProgress, type LongAudioPushResult, type LongAudioSegment } from './index.js';
import { type Reviewer, type ReviewSnapshot, type ReviewTerm } from './review.js';
export type LockReason = 'edited' | 'sent' | 'left' | 'cancelled';
export type SessionState = LongAudioProgress['state'] | 'loading' | 'suspended' | 'finishing';
export type SessionStatus = {
    state: SessionState;
    target: string;
    level: number;
    elapsedMs: number;
    undeliveredCount: number;
    attachedViews: number;
};
export type SessionSnapshot = {
    seq: number;
    recordingId: string;
    target: string;
    state: SessionState;
    commits: readonly LongAudioSegment[];
    reviews: readonly ReviewSnapshot[];
    partial: LongAudioSegment | null;
    problem: LongAudioError | null;
    undelivered: readonly number[];
    end: LongAudioEndEvent | null;
};
type Values = {
    snapshot: SessionSnapshot;
    partial: LongAudioSegment;
    commit: LongAudioSegment;
    review: ReviewSnapshot;
    problem: LongAudioError;
    delivery: readonly number[];
    state: SessionState;
    end: LongAudioEndEvent;
};
export type SessionUpdate = {
    [K in keyof Values]: {
        seq: number;
        target: string;
        kind: K;
        value: Values[K];
    };
}[keyof Values];
/** (recordingId, commit.segmentIndex) is the insertion key, also on retries and revisions. */
export type Delivery = {
    recordingId: string;
    target: string;
    commit: LongAudioSegment;
    displayText: string;
};
type Destination = (delivery: Delivery) => boolean | Promise<boolean>;
type Listener = (update: SessionUpdate) => void;
export type RecordingSessionOptions = {
    recordingId: string;
    target: string;
    deliver?: Destination | undefined;
    /** Default: send recognized text immediately. Use reviewed for an append-only destination. */
    deliverWhen?: 'committed' | 'reviewed' | undefined;
    /** In-place replacement, never a second insertion. Only used in committed mode. */
    revise?: Destination | undefined;
    /** First index not yet inserted, for journal replay. */
    deliveredThrough?: number | undefined;
    onStatus?: ((status: SessionStatus) => void) | undefined;
    review?: {
        reviewer: Reviewer;
        timeoutMs?: number | undefined;
        terms?: readonly ReviewTerm[] | undefined;
    } | undefined;
};
export type RecordingSession = {
    push(line: unknown): LongAudioPushResult;
    /** Optional mono 16 kHz samples. Elapsed time comes from the wire, not this meter. */
    level(samples: Int16Array | Float32Array): void;
    attach(listener: Listener): {
        snapshot: SessionSnapshot;
        viewId: string;
    };
    detach(viewId: string): boolean;
    status(): SessionStatus;
    undelivered(): Delivery[];
    retryUndelivered(): Promise<number>;
    takeUndelivered(): Delivery[];
    /** null locks all current and future reviews, not the destination. */
    lock(index: number | null, reason: LockReason): void;
    undo(index: number): ReviewSnapshot;
    redo(index: number): ReviewSnapshot;
    /** The host must also suspend the producer. Late finals are still accepted. */
    suspend(): void;
    resume(): void;
    /** A timeout also allows that long for outstanding wire finals. Without one, finish the wire now. */
    stop(timeoutMs?: number): Promise<SessionSnapshot>;
    cancel(): void;
    stats(): Record<string, number>;
};
export declare function createRecordingSession({ recordingId, target, deliver, deliverWhen, revise, deliveredThrough, onStatus, review }: RecordingSessionOptions): RecordingSession;
export {};
