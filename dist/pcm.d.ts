/** `startSample` is the absolute 16 kHz position of samples[0]. */
export type PcmChunk = {
    startSample: number;
    samples: Int16Array;
};
/** One stream of any capture format to exact 16 kHz mono PCM16. Memory stays fixed. */
export type PcmNormalizer = {
    /**
     * Interleaved samples, or one Float32Array per channel. Pass `frameIndex`, the source
     * position of the first frame (`currentFrame` in an audio worklet), to detect lost audio:
     * a jump ahead starts a new chunk at its real position, and a repeated range is dropped.
     * Throws RangeError for a wrong shape, NaN, or a position above Number.MAX_SAFE_INTEGER.
     * Input that throws does not move the stream.
     */
    push(input: Float32Array | Int16Array | readonly Float32Array[], frameIndex?: number): PcmChunk[];
    /** The last samples that still waited for audio after them. Call it when capture stops. */
    flush(): PcmChunk[];
    /** Position of the next sample to come out. */
    readonly nextSample: number;
};
export type PcmNormalizerOptions = {
    /** "filter" (default, windowed sinc) or "area" (mix channels before clamping, box average). */
    mode?: "filter" | "area";
    /** Whole hertz from 8,000 to 192,000. */
    sampleRate: number;
    channels?: number;
    /** Where the first frame sits. After a device change pass the old `nextSample`. */
    startSample?: number;
};
export declare function createPcmNormalizer({ sampleRate, channels, startSample, mode, }: PcmNormalizerOptions): PcmNormalizer;
export declare function encodePcm16(samples: Int16Array): Uint8Array;
