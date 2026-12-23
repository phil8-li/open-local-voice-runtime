/** `startSample` is the absolute 16 kHz position of samples[0]. */
export type PcmChunk = { startSample: number; samples: Int16Array }

/** One stream of any capture format to exact 16 kHz mono PCM16. Memory stays fixed. */
export type PcmNormalizer = {
  /**
   * Interleaved samples, or one Float32Array per channel. Pass `frameIndex`, the source
   * position of the first frame (`currentFrame` in an audio worklet), to detect lost audio:
   * a jump ahead starts a new chunk at its real position, and a repeated range is dropped.
   * Input that throws does not move the stream.
   */
  push(input: Float32Array | Int16Array | readonly Float32Array[], frameIndex?: number): PcmChunk[]
  /** The last samples that still waited for audio after them. Call it when capture stops. */
  flush(): PcmChunk[]
  /** Position of the next sample to come out. */
  readonly nextSample: number
}

export type PcmNormalizerOptions = {
  /** Whole hertz from 8,000 to 192,000. */
  sampleRate: number
  channels?: number
  /** Where the first frame sits. After a device change pass the old `nextSample`. */
  startSample?: number
}

const RATE = 16000
const BLOCK = 4096

const gcd = (a: number, b: number): number => (b ? gcd(b, a % b) : a)

function bessel(x: number): number {
  let total = 1
  for (let k = 1, term = 1; total + term !== total; k++) total += term *= (x / (2 * k)) ** 2
  return total
}
const PEAK = bessel(8)

// Windowed sinc in Q15 integers: every port computes the same sums.
function tapsOf(phase: number, up: number, half: number, cutoff: number): Int16Array {
  const taps: number[] = []
  for (let n = 1 - half; n <= half; n++) {
    const t = n - phase / up
    const window = bessel(8 * Math.sqrt(Math.max(0, 1 - (t / half) ** 2))) / PEAK
    taps.push(window * (t === 0 ? 2 * cutoff : Math.sin(2 * Math.PI * cutoff * t) / (Math.PI * t)))
  }
  const sum = (values: number[]) => values.reduce((total, value) => total + value, 0)
  const scale = 32768 / sum(taps)
  const quantized = taps.map((tap) => Math.floor(tap * scale + 0.5))
  quantized[quantized.indexOf(Math.max(...quantized))]! += 32768 - sum(quantized)
  return Int16Array.from(quantized)
}

const clamp = (value: number) => Math.min(32767, Math.max(-32768, Math.floor(value)))

function assertWhole(value: number, name: string, low: number, high = Number.MAX_SAFE_INTEGER): void {
  if (!Number.isSafeInteger(value) || value < low || value > high) {
    throw new RangeError(`${name} must be a whole number from ${low} to ${high}`)
  }
}

/** Downmix, filter and resample. Any split of the input gives the same samples. */
export function createPcmNormalizer({
  sampleRate, channels = 1, startSample = 0,
}: PcmNormalizerOptions): PcmNormalizer {
  assertWhole(sampleRate, "sampleRate", 8000, 192000)
  assertWhole(channels, "channels", 1, 32)
  assertWhole(startSample, "startSample", 0)
  const divisor = gcd(sampleRate, RATE)
  const up = RATE / divisor
  const down = sampleRate / divisor
  const cutoff = 0.46875 * Math.min(1, RATE / sampleRate)
  const half = up === down ? 0 : Math.ceil(24 / (2 * cutoff))
  const before = Math.max(0, half - 1)
  const phases: Int16Array[] = []
  const history = new Int16Array(2 * half + BLOCK)
  let origin: number | undefined // Frame index that sits at startSample.
  let frame = 0 // Next input frame, from the origin.
  let next = 0 // Next output, from startSample.
  let base = 0 // Frame of history[0].

  // The first output at or after a frame.
  const outputAt = (position: number) => Math.max(0, Math.ceil((position * up) / down))

  // The first input frame that the next output needs.
  const firstInput = () => Math.floor((next * down) / up) - before

  function restart(): void {
    history.fill(0)
    base = frame - before
    next = outputAt(frame)
  }
  restart()

  // Writes the outputs below `end` and drops used input.
  function filter(output: Int16Array, offset: number, end: number): void {
    for (; next < end; next++) {
      const phase = (next * down) % up
      const from = firstInput() - base
      if (half) {
        const taps = (phases[phase] ??= tapsOf(phase, up, half, cutoff))
        let sum = 16384
        for (let i = 0; i < taps.length; i++) sum += history[from + i]! * taps[i]!
        output[next - offset] = clamp(sum / 32768)
      } else output[next - offset] = history[from]!
    }
    const keep = Math.max(base, Math.min(frame, firstInput()))
    history.copyWithin(0, keep - base)
    base = keep
  }

  function flush(): PcmChunk[] {
    const offset = next
    const end = outputAt(frame)
    const samples = new Int16Array(end - next)
    history.fill(0, frame - base)
    filter(samples, offset, end)
    restart()
    return samples.length ? [{ startSample: startSample + offset, samples }] : []
  }

  return {
    push(input, frameIndex) {
      const planes = Array.isArray(input) ? (input as Float32Array[]) : null
      const flat = input as Float32Array | Int16Array
      const integers = flat instanceof Int16Array
      const frames = planes ? planes[0]?.length : flat.length / channels
      if (planes
        ? planes.length !== channels || planes.some((plane) => !(plane instanceof Float32Array) || plane.length !== frames)
        : !(integers || flat instanceof Float32Array) || frames! % 1) {
        throw new RangeError(`Expected whole frames of ${channels} channels`)
      }
      if (frameIndex !== undefined) assertWhole(frameIndex, "frameIndex", 0)
      if (!frames) return []

      const mono = new Int16Array(frames)
      for (let i = 0; i < frames; i++) {
        let sum = 0
        for (let c = 0; c < channels; c++) {
          const value = planes ? planes[c]![i]! : flat[i * channels + c]!
          if (value !== value) throw new RangeError("Audio samples must not be NaN")
          sum += integers ? value : clamp(value * 32768 + 0.5)
        }
        mono[i] = Math.floor((2 * sum + channels) / (2 * channels)) // Half up.
      }

      const chunks: PcmChunk[] = []
      let read = 0
      if (frameIndex !== undefined) {
        origin ??= frameIndex - frame
        const jump = frameIndex - origin - frame
        if (jump > 0) {
          chunks.push(...flush())
          frame += jump
          restart()
        } else read = Math.min(frames, -jump)
      }
      const offset = next
      const samples = new Int16Array(Math.max(0, outputAt(frame + frames - read - half) - next))
      while (read < frames) {
        const block = mono.subarray(read, read + history.length - frame + base)
        history.set(block, frame - base)
        read += block.length
        frame += block.length
        filter(samples, offset, outputAt(frame - half))
      }
      if (samples.length) chunks.push({ startSample: startSample + offset, samples })
      return chunks
    },
    flush,
    get nextSample() {
      return startSample + next
    },
  }
}

/** Little endian on every machine, as the runtime reads it. */
export function encodePcm16(samples: Int16Array): Uint8Array {
  const bytes = new Uint8Array(samples.length * 2)
  for (let i = 0; i < samples.length; i++) {
    bytes[2 * i] = samples[i]!
    bytes[2 * i + 1] = samples[i]! >> 8
  }
  return bytes
}
