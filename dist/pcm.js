const RATE = 16000;
const gcd = (a, b) => (b ? gcd(b, a % b) : a);
const sum = (values) => values.reduce((total, value) => total + value, 0);
const clamp = (value) => Math.min(32767, Math.max(-32768, Math.floor(value)));
const scaled = (value, by, over) => ((value - value % over) / over) * by + Math.floor(((value % over) * by) / over);
function bessel(x) {
    let total = 1;
    for (let k = 1, term = 1; total + term !== total; k++)
        total += term *= (x / (2 * k)) ** 2;
    return total;
}
const PEAK = bessel(8);
function tapsOf(phase, up, half, cutoff) {
    const taps = [];
    for (let n = 1 - half; n <= half; n++) {
        const t = n - phase / up;
        const window = bessel(8 * Math.sqrt(Math.max(0, 1 - (t / half) ** 2))) / PEAK;
        taps.push(window * (t === 0 ? 2 * cutoff : Math.sin(2 * Math.PI * cutoff * t) / (Math.PI * t)));
    }
    const scale = 32768 / sum(taps);
    const quantized = taps.map((tap) => Math.floor(tap * scale + 0.5));
    quantized[quantized.indexOf(Math.max(...quantized))] += 32768 - sum(quantized);
    return quantized;
}
function assertWhole(value, name, low, high = Number.MAX_SAFE_INTEGER) {
    if (!Number.isSafeInteger(value) || value < low || value > high) {
        throw new RangeError(`${name} must be a whole number from ${low} to ${high}`);
    }
}
export function createPcmNormalizer({ sampleRate, channels = 1, startSample = 0, mode = "filter", }) {
    assertWhole(sampleRate, "sampleRate", 8000, 192000);
    assertWhole(channels, "channels", 1, 32);
    assertWhole(startSample, "startSample", 0);
    const divisor = gcd(sampleRate, RATE);
    const up = RATE / divisor;
    const down = sampleRate / divisor;
    const cutoff = 0.46875 * Math.min(1, RATE / sampleRate);
    const area = mode === "area";
    if (!area && mode !== "filter")
        throw new RangeError("mode must be filter or area");
    const half = area ? Math.ceil((down - 1) / up) : up === down ? 0 : Math.ceil(24 / (2 * cutoff));
    const before = area ? 0 : Math.max(0, half - 1);
    const scale = area ? down : 32768;
    const phases = [];
    let origin;
    let frame = 0;
    let next = 0;
    let held = new Float64Array(before);
    const outputAt = (position) => Math.max(0, -scaled(-position, up, down));
    function restart(at) {
        held = new Float64Array(before);
        frame = at;
        next = outputAt(at);
    }
    function run(input) {
        let from = scaled(next, down, up) - before - frame + held.length;
        let phase = ((next % up) * down) % up;
        const frames = new Float64Array(held.length + input.length);
        frames.set(held);
        frames.set(input, held.length);
        frame += input.length;
        const offset = next;
        const end = outputAt(frame - half);
        const samples = new Int16Array(Math.max(0, end - next));
        for (; next < end; next++) {
            const taps = (phases[phase] ??= area ? Array.from({ length: half + 1 }, (_, i) => Math.max(0, Math.min((i + 1) * up, phase + down) - Math.max(i * up, phase)))
                : half ? tapsOf(phase, up, half, cutoff) : [scale]);
            let total = scale / 2;
            for (let i = 0; i < taps.length; i++)
                total += frames[from + i] * taps[i];
            samples[next - offset] = clamp(total / scale);
            phase += down;
            from += Math.floor(phase / up);
            phase %= up;
        }
        held = frames.slice(from);
        return samples.length ? [{ startSample: startSample + offset, samples }] : [];
    }
    function flush() {
        const end = frame;
        const chunks = run(new Float64Array(half).fill(area ? held.at(-1) ?? 0 : 0));
        restart(end);
        return chunks;
    }
    return {
        push(input, frameIndex) {
            const planar = Array.isArray(input);
            const planes = planar ? [...input] : [input];
            const integers = input instanceof Int16Array;
            const stride = planar ? 1 : channels;
            const frames = planes[0]?.length / stride;
            if (planes.length * stride !== channels || frames % 1 || planes.some((plane) => !(integers || plane instanceof Float32Array) || plane.length !== frames * stride)) {
                throw new RangeError(`Expected whole frames of ${channels} channels`);
            }
            if (frameIndex !== undefined)
                assertWhole(frameIndex, "frameIndex", 0);
            if (!frames)
                return [];
            const zero = frameIndex === undefined ? origin : origin ?? frameIndex - frame;
            const first = frameIndex === undefined ? frame : frameIndex - zero;
            const last = first + frames;
            assertWhole(Math.max(last + half, startSample + outputAt(last)), "The end position", 0);
            const mono = new Float64Array(frames);
            for (let i = 0; i < frames; i++) {
                let total = 0;
                for (let c = 0; c < channels; c++) {
                    const value = planar ? planes[c][i] : planes[0][i * channels + c];
                    if (value !== value && !area)
                        throw new RangeError("Audio samples must not be NaN");
                    const level = integers ? value : value * 32768;
                    total += !area ? clamp(level + 0.5) : Number.isFinite(value) ? level : 0;
                }
                mono[i] = area ? total / channels : Math.floor(total / channels + 0.5);
            }
            origin = zero;
            const chunks = first > frame ? flush() : [];
            if (first > frame)
                restart(first);
            return [...chunks, ...run(mono.subarray(frame - first))];
        },
        flush,
        get nextSample() {
            return startSample + next;
        },
    };
}
export function encodePcm16(samples) {
    const bytes = new DataView(new ArrayBuffer(samples.length * 2));
    samples.forEach((sample, i) => bytes.setInt16(2 * i, sample, true));
    return new Uint8Array(bytes.buffer);
}
