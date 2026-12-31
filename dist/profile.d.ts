/**
 * Personal terms profile and display format preferences (Goal 5: D1-D8).
 *
 * Zero runtime dependencies (imports only from `./review.js`). Zero network calls, no audio or
 * whole sentences stored, and no user terms in error messages. Matches `local_voice_runtime/profile.py`.
 */
import { type ReviewTerm } from "./review.js";
export declare const PROFILE_VERSION = 1;
export declare const MAX_PROFILE_TERMS = 1000;
export declare const MAX_PHRASES = 64;
export declare const MAX_PHRASE_CHARS = 1024;
export declare const MAX_TERM_CHARS = 64;
export declare const MAX_TERM_UNITS = 8;
export declare const MAX_CONTEXT_WORDS = 8;
export type TermStatus = "candidate" | "active" | "suppressed";
export type TermMode = "always" | "evidence";
export type LearnReason = "learned" | "promoted" | "known" | "not-similar" | "protected" | "too-long" | "rewrite" | "suppressed" | "full" | "no-change";
export type NumberStyle = "digits" | "words";
export type PunctuationStyle = "full" | "light";
export type FormatKey = "numberStyle" | "punctuationStyle" | "pauseParagraphs" | "number_style" | "punctuation_style" | "pause_paragraphs";
export type ProfileTerm = {
    readonly source: string | null;
    readonly target: string;
    readonly status: TermStatus;
    readonly mode: TermMode;
    readonly confirmations: number;
    readonly undone: number;
    readonly lastUsed: number;
    readonly context: readonly string[];
    readonly manual: boolean;
};
export type DisplayHints = {
    readonly numberStyle: NumberStyle | null;
    readonly punctuationStyle: PunctuationStyle | null;
    readonly pauseParagraphs: boolean | null;
};
export type ProfileStore = {
    load(profileId: string): string | null | Promise<string | null>;
    save(profileId: string, data: string): void | Promise<void>;
    erase(profileId: string): void | Promise<void>;
};
export type TermProfileOptions = {
    store?: ProfileStore | undefined;
    trackContext?: boolean | undefined;
};
export type TermProfile = {
    readonly profileId: string;
    learn(recordingId: string, recognized: string, edited: string, options: {
        now: number;
    }): LearnReason[];
    add(target: string, source: string | null, options: {
        now: number;
    }): ProfileTerm;
    remove(target: string, source?: string | null): boolean;
    undo(source: string, target: string): ProfileTerm | null;
    seen(text: string): void;
    list(): ProfileTerm[];
    phrases(options: {
        context?: string | undefined;
        now: number;
    }): string[];
    reviewTerms(): ReviewTerm[];
    evidenceTerms(): ProfileTerm[];
    observeFormat(recordingId: string, key: FormatKey, value: string | boolean): void;
    displayHints(): DisplayHints;
    export(): string;
    import(data: string, options?: {
        replace?: boolean | undefined;
    }): number;
    eraseAll(): void;
    /** Waits for all queued store operations (save/erase) to complete in order. */
    flush(): Promise<void>;
};
export declare function soundKey(text: string): string;
export declare function areSimilarSounding(source: string, target: string): boolean;
export declare function createTermProfile(profileId: string, options?: TermProfileOptions): TermProfile;
export declare function openTermProfile(profileId: string, store?: ProfileStore, options?: Omit<TermProfileOptions, "store">): Promise<TermProfile>;
