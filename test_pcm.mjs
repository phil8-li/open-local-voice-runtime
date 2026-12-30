import test from "node:test"
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { createHash } from "node:crypto"
import { readFileSync } from "node:fs"
import { setFlagsFromString } from "node:v8"
import { runInNewContext } from "node:vm"

import { createPcmNormalizer, encodePcm16 } from "./dist/pcm.js"

const vectors = JSON.parse(readFileSync(new URL("fixtures/resample-vectors.json", import.meta.url), "utf8"))
const RATES = [...new Set(vectors.map((vector) => vector.rate))]
const digest = (samples) => createHash("sha256").update(encodePcm16(samples)).digest("hex")

function lehmer(seed) {
  return (count) => (seed = seed * 48271 % 2147483647) % count
}

function noise(count, seed = 7) {
  return Int16Array.from({ length: count }, () => (seed = seed * 48271 % 2147483647) % 65536 - 32768)
}

function join(parts) {
  const all = new Int16Array(parts.reduce((total, part) => total + part.length, 0))
  let at = 0
  for (const part of parts) {
    all.set(part, at)
    at += part.length
  }
  return all
}

/** The chunks as one array. Fails when their positions leave a hole or overlap. */
function tiled(chunks, start = 0) {
  let next = start
  for (const chunk of chunks) {
    assert.equal(chunk.startSample, next)
    assert.ok(chunk.samples.length)
    next += chunk.samples.length
  }
  return join(chunks.map((chunk) => chunk.samples))
}

function convert(options, inputs) {
  const pcm = createPcmNormalizer(options)
  const chunks = inputs.flatMap((input) => pcm.push(input))
  return tiled([...chunks, ...pcm.flush()], options.startSample)
}

test("every shared vector matches the Python reference", () => {
  assert.equal(vectors.length, 18)
  for (const { rate, channels, frames, seed, outputs, head, sha256 } of vectors) {
    const samples = convert({ sampleRate: rate, channels }, [noise(frames * channels, seed)])
    assert.equal(samples.length, outputs)
    assert.deepEqual([...samples.subarray(0, 6)], head)
    assert.equal(digest(samples), sha256, `${rate} Hz, ${channels} channels`)
  }
})

test("any split gives the same samples", () => {
  const pick = lehmer(11)
  const channels = 2
  const frames = 1201
  const input = noise(frames * channels)
  for (const rate of RATES) {
    const expected = digest(convert({ sampleRate: rate, channels }, [input]))
    for (let run = 0; run < 300; run++) {
      const most = [3, 200, 1500][run % 3]
      const pcm = createPcmNormalizer({ sampleRate: rate, channels })
      const chunks = []
      for (let frame = 0; frame < frames;) {
        const count = Math.min(frames - frame, pick(most) + (run % 3 === 0 ? 1 : 0))
        const at = pcm.nextSample
        const made = pcm.push(input.slice(frame * channels, (frame + count) * channels), run % 2 ? 128 + frame : undefined)
        if (made.length) assert.equal(made[0].startSample, at)
        chunks.push(...made)
        frame += count
      }
      chunks.push(...pcm.flush())
      assert.equal(digest(tiled(chunks)), expected, `${rate} Hz, split ${run}`)
      assert.deepEqual(pcm.flush(), [])
    }
  }
})

test("planar, interleaved and 16-bit input agree", () => {
  for (const sampleRate of RATES) {
    const raw = noise(3000 * 2)
    const floats = Float32Array.from(raw, (value) => value / 32768)
    const planes = [0, 1].map((channel) => floats.filter((_, i) => i % 2 === channel))
    const expected = digest(convert({ sampleRate, channels: 2 }, [raw]))
    assert.equal(digest(convert({ sampleRate, channels: 2 }, [floats])), expected)
    assert.equal(digest(convert({ sampleRate, channels: 2 }, [planes])), expected)
  }
})

test("floats round half up and clamp", () => {
  const floats = [0, 1, -1, 2, -2, Infinity, -Infinity, 0.5 / 32768, -0.5 / 32768, 1.5 / 32768, -1.5 / 32768, 32767 / 32768]
  assert.deepEqual([...convert({ sampleRate: 16000 }, [Float32Array.from(floats)])],
    [0, 32767, -32768, 32767, -32768, 32767, -32768, 1, 0, 2, -1, 32767])
  assert.deepEqual([...convert({ sampleRate: 16000, channels: 2 }, [Int16Array.of(1, 2, -1, -2, 32767, 32767, -32768, -32768)])],
    [2, -1, 32767, -32768])
})

test("bad input throws and does not move the stream", () => {
  for (const options of [{ sampleRate: 7999 }, { sampleRate: 192001 }, { sampleRate: 44100.5 }, { sampleRate: "48000" },
    { sampleRate: 16000, channels: 0 }, { sampleRate: 16000, channels: 33 }, { sampleRate: 16000, startSample: -1 }]) {
    assert.throws(() => createPcmNormalizer(options), RangeError)
  }
  const pcm = createPcmNormalizer({ sampleRate: 16000, channels: 2 })
  pcm.push(Int16Array.of(1, 1, 2, 2), 500)
  for (const [input, frame] of [[Float32Array.of(0, NaN)], [Int16Array.of(1)], [Uint8Array.of(1, 1)], [[Float32Array.of(1)]], [[]],
    [[Float32Array.of(1), Float32Array.of(1, 2)]], [[Int16Array.of(1), Int16Array.of(1)]], [Int16Array.of(1, 1), -1], [Int16Array.of(1, 1), 1.5]]) {
    assert.throws(() => pcm.push(input, frame), RangeError)
    assert.equal(pcm.nextSample, 2)
  }
  assert.deepEqual(pcm.push(Int16Array.of(3, 3), 502), [{ startSample: 2, samples: Int16Array.of(3) }])
  assert.deepEqual(pcm.push(new Int16Array(0), 9000), [])
  assert.equal(pcm.nextSample, 3)
})

test("a jump in frameIndex leaves a hole of the right length", () => {
  const pick = lehmer(5)
  for (const sampleRate of RATES) {
    for (let run = 0; run < 40; run++) {
      const input = noise(6000, 1 + run)
      const first = 1 + pick(3000)
      const lost = 1 + pick(2000)
      const origin = pick(2) ? pick(100000) : 0
      const startSample = pick(1000)
      const pcm = createPcmNormalizer({ sampleRate, startSample })
      const before = [...pcm.push(input.slice(0, first), origin)]
      const cut = pcm.push(input.slice(first + lost), origin + first + lost)
      const position = (frame) => startSample + Math.ceil(frame * 16000 / sampleRate)
      const resumed = cut.findIndex((chunk) => chunk.startSample === position(first + lost))
      const head = tiled([...before, ...cut.slice(0, resumed)], startSample)
      const tail = tiled([...cut.slice(resumed), ...pcm.flush()], position(first + lost))
      assert.equal(startSample + head.length, position(first))
      assert.equal(position(first + lost) + tail.length, position(input.length))
      assert.equal(digest(head), digest(convert({ sampleRate }, [input.slice(0, first)])))
    }
  }
})

test("audio after a jump keeps its place on the timeline", () => {
  // A 1 kHz tone: samples after the hole must equal the same samples of the unbroken stream.
  for (const sampleRate of [8000, 44100, 48000]) {
    const tone = Float32Array.from({ length: sampleRate }, (_, i) => 0.5 * Math.sin(2 * Math.PI * 1000 * i / sampleRate))
    const whole = convert({ sampleRate }, [tone])
    for (const lost of [1, 7, 100, 1001]) {
      const pcm = createPcmNormalizer({ sampleRate })
      pcm.push(tone.slice(0, 5000), 0)
      const after = [...pcm.push(tone.slice(5000 + lost), 5000 + lost), ...pcm.flush()].at(-2)
      for (let i = 200; i < 2000; i++) {
        assert.ok(Math.abs(after.samples[i] - whole[after.startSample + i]) <= 1)
      }
    }
  }
})

test("positions stay exact far above 2 ** 53 / rate", () => {
  // The filter repeats after `down` frames and `up` samples. So a jump by whole periods more gives the same samples, later.
  const pick = lehmer(17)
  const input = noise(3000)
  for (const sampleRate of [...RATES, 47999]) {
    let [divisor, rest] = [sampleRate, 16000]
    while (rest) [divisor, rest] = [rest, divisor % rest]
    const [up, down] = [16000 / divisor, sampleRate / divisor]
    const after = (jump) => {
      const pcm = createPcmNormalizer({ sampleRate, startSample: 5 })
      pcm.push(input.subarray(0, 100), 700)
      const chunks = pcm.push(input.subarray(100, 1500), 700 + jump).slice(-1)
      chunks.push(...pcm.push(input.subarray(1400, 3000), 700 + jump + 1300), ...pcm.flush()) // 100 frames again.
      return { start: chunks[0].startSample, digest: digest(tiled(chunks, chunks[0].startSample)) }
    }
    const most = Math.floor(Number.MAX_SAFE_INTEGER / Math.max(up, down)) - 10000
    for (const periods of [1, 2 ** 20 + pick(1000), Math.floor(most / 1000), most]) {
      const near = 100 + down + pick(2 * down)
      const [low, high] = [after(near), after(near + periods * down)]
      assert.equal(low.start, 5 + Math.ceil(near * up / down))
      assert.equal(high.start, low.start + periods * up, `${sampleRate} Hz, ${periods} periods`)
      assert.equal(high.digest, low.digest, `${sampleRate} Hz, ${periods} periods`)
    }
  }
})

test("a position above the largest safe integer throws and does not move the stream", () => {
  // In a process of its own: a counter that cannot grow would loop for ever.
  execFileSync(process.execPath, ["--input-type=module", "-e", `
    import assert from "node:assert/strict"
    import { createPcmNormalizer } from "./dist/pcm.js"
    const most = Number.MAX_SAFE_INTEGER
    for (const sampleRate of [8000, 11025, 16000, 44100, 192000]) {
      const pcm = createPcmNormalizer({ sampleRate })
      const frames = new Int16Array(40)
      pcm.push(frames, 0)
      const { nextSample } = pcm
      for (const frame of [most, most - 39, ...(sampleRate < 16000 ? [Math.ceil(most * sampleRate / 16000)] : [])]) {
        assert.throws(() => pcm.push(frames, frame), RangeError)
        assert.equal(pcm.nextSample, nextSample)
      }
      pcm.push(frames, 40)
      pcm.flush()
      assert.equal(pcm.nextSample, Math.ceil(80 * 16000 / sampleRate))
      const late = createPcmNormalizer({ sampleRate, startSample: most - 1 })
      assert.throws(() => late.push(frames), RangeError)
      assert.equal(late.nextSample, most - 1)
    }
    const pcm = createPcmNormalizer({ sampleRate: 8000 }) // The last samples that fit.
    pcm.push(new Int16Array(10), 0)
    const jump = Math.floor(most / 2) - 40
    const chunks = [...pcm.push(new Int16Array(40).fill(9), jump), ...pcm.flush()]
    assert.equal(chunks.at(-1).startSample + chunks.at(-1).samples.length, 2 * (jump + 40))
  `], { cwd: import.meta.dirname, timeout: 30000, stdio: "pipe" })
})

test("a list with a hole and input that is no audio throw RangeError", () => {
  const plane = Float32Array.of(0.1, 0.2)
  const pcm = createPcmNormalizer({ sampleRate: 16000, channels: 2 })
  for (const input of [[, plane], [plane, , ], [plane, null], new Array(2), null, undefined, 7, "ab", {}, { length: 2 }]) {
    assert.throws(() => pcm.push(input), RangeError)
    assert.throws(() => pcm.push(input, 0), RangeError)
  }
  assert.equal(pcm.push([plane, plane], 90)[0].startSample, 0) // Nothing above set the origin.
})

test("repeated frames are dropped once", () => {
  const input = noise(4000)
  const expected = digest(convert({ sampleRate: 48000 }, [input]))
  const pcm = createPcmNormalizer({ sampleRate: 48000 })
  const chunks = [...pcm.push(input.slice(0, 2000), 0), ...pcm.push(input.slice(500, 1500), 500),
    ...pcm.push(input.slice(1000, 3000), 1000), ...pcm.push(input.slice(3000), 3000), ...pcm.flush()]
  assert.equal(digest(tiled(chunks)), expected)
})

test("a new device continues at the next sample", () => {
  const first = createPcmNormalizer({ sampleRate: 48000, channels: 2 })
  const chunks = [...first.push(noise(9600)), ...first.flush()]
  const second = createPcmNormalizer({ sampleRate: 44100, startSample: first.nextSample })
  chunks.push(...second.push(noise(4410), 77), ...second.flush())
  assert.equal(tiled(chunks).length, 1600 + 1600)
})

test("tones above 8 kHz do not fold into speech, speech stays", () => {
  const rms = (samples) => Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length)
  for (const sampleRate of [44100, 48000, 96000]) {
    const gain = (hertz) => {
      const tone = Float32Array.from({ length: sampleRate }, (_, i) => 0.3 * Math.sin(2 * Math.PI * hertz * i / sampleRate))
      return 20 * Math.log10(Math.max(1e-6, rms(convert({ sampleRate }, [tone]).slice(200, -200)) / (0.3 * 32768 / Math.SQRT2)))
    }
    for (const hertz of [8500, 9000, 12000, 15000]) assert.ok(gain(hertz) <= -60, `${hertz} Hz at ${sampleRate}: ${gain(hertz)} dB`)
    for (const hertz of [100, 1000, 3400, 6500]) assert.ok(Math.abs(gain(hertz)) <= 0.5, `${hertz} Hz at ${sampleRate}: ${gain(hertz)} dB`)
  }
})

// npm run test:stress sets one hour.
const SECONDS = Number(process.env.VOICE_STRESS_SECONDS ?? 300)

test(`${SECONDS} s of capture keeps memory flat`, () => {
  setFlagsFromString("--expose-gc")
  const collect = runInNewContext("gc")
  const used = () => {
    for (let i = 0; i < 3; i++) collect() // Buffers of dead arrays go in a later round.
    const { heapUsed, arrayBuffers } = process.memoryUsage()
    return heapUsed + arrayBuffers
  }
  const pcm = createPcmNormalizer({ sampleRate: 48000 })
  const planes = [new Float32Array(4800).fill(0.1)]
  let samples = 0
  let early = 0
  for (let i = 0; i < SECONDS * 10; i++) {
    for (const chunk of pcm.push(planes, i * 4800)) samples += chunk.samples.length
    if (i === 300) early = used()
  }
  const late = used()
  assert.ok(late < early + 1e6, `${early} -> ${late} bytes`)
  for (const chunk of pcm.flush()) samples += chunk.samples.length
  assert.equal(samples, SECONDS * 16000)
})

test("the capture page says how much audio it never received", async () => {
  const element = () => ({ textContent: "", min: -60, focus() {} })
  const page = Object.fromEntries(["record", "stop", "save", "status", "level", "length", "missing", "rate"].map((id) => [id, element()]))
  const track = { stop() {} }
  let port
  const browser = {
    document: { getElementById: (id) => page[id] },
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [track] }) } },
    AudioContext: class {
      sampleRate = 48000
      state = "running"
      audioWorklet = { addModule: async () => {} }
      async resume() {}
      async close() {}
      createMediaStreamSource() { return { connect() {} } }
    },
    AudioWorkletNode: class { port = port = {} },
  }
  for (const [name, value] of Object.entries(browser)) Object.defineProperty(globalThis, name, { value, configurable: true })
  try {
    await import("./examples/browser-capture/capture.js")
    await page.record.onclick()
    const planes = [new Float32Array(4800), new Float32Array(4800)]
    for (const [frame, missing] of [[0, "None"], [9600 + 768, "Less than 0.1 s"], [19200 + 768 + 48000, "1.0 s"]]) {
      port.onmessage({ data: { planes, frame } })
      port.onmessage({ data: { planes, frame: frame + 4800 } })
      assert.equal(page.missing.textContent, missing)
    }
    page.stop.onclick()
    assert.equal(page.status.textContent, "Stopped. Save the WAV, or record again to replace it.")
    assert.equal(page.save.disabled, false)
  } finally {
    for (const name of Object.keys(browser)) delete globalThis[name]
  }
})

test("encodePcm16 writes little endian", () => {
  assert.deepEqual([...encodePcm16(Int16Array.of(1, -2, 0x1234, -32768))], [1, 0, 254, 255, 0x34, 0x12, 0, 128])
  assert.equal(encodePcm16(Int16Array.of(1, 2, 3).subarray(1)).length, 4)
})

test("area mode mixes channels before clamping on required vectors", () => {
  for (const sampleRate of [44100, 48000, 16000]) {
    const frames = sampleRate === 44100 ? 882 : sampleRate === 48000 ? 960 : 320
    const stereo = new Float32Array(frames * 2)
    for (let i = 0; i < frames; i++) {
      stereo[2 * i] = 1.5
      stereo[2 * i + 1] = -0.5
    }
    const out = convert({ sampleRate, channels: 2, mode: "area" }, [stereo])
    assert.equal(out.length, Math.ceil(frames * 16000 / sampleRate))
    assert.ok(out.every((sample) => sample === 16384), `${sampleRate} Hz stereo constant`)
    const planar = [new Float32Array(frames).fill(1.5), new Float32Array(frames).fill(-0.5)]
    assert.deepEqual(convert({ sampleRate, channels: 2, mode: "area" }, [planar]), out)
  }
  const edge = convert({ sampleRate: 16000, channels: 1, mode: "area" }, [Float32Array.of(-2, 2, NaN, Infinity, -Infinity)])
  assert.deepEqual([...edge], [-32768, 32767, 0, 0, 0])
  assert.throws(() => createPcmNormalizer({ sampleRate: 16000, mode: "box" }), RangeError)
})

test("area mode is split-invariant and handles jumps and overlaps", () => {
  const pick = lehmer(29)
  for (const sampleRate of [8000, 11025, 16000, 22050, 44100, 48000, 96000]) {
    for (const channels of [1, 2, 3, 6]) {
      const frames = 257
      const input = Float32Array.from({ length: frames * channels }, () => ((pick(40001) - 20000) / 10000))
      const expected = digest(convert({ sampleRate, channels, mode: "area" }, [input]))
      const pcm = createPcmNormalizer({ sampleRate, channels, mode: "area" })
      const chunks = []
      for (let frame = 0; frame < frames;) {
        const count = Math.min(frames - frame, 1 + pick(17))
        chunks.push(...pcm.push(input.subarray(frame * channels, (frame + count) * channels), 50 + frame))
        frame += count
      }
      chunks.push(...pcm.flush())
      assert.equal(digest(tiled(chunks)), expected, `${sampleRate} Hz, ${channels} ch`)
      assert.deepEqual(pcm.flush(), [])
    }
  }
  // Jump and repeated frames in area mode
  const input = Float32Array.from({ length: 1200 }, (_, i) => (i % 7 - 3) * 0.4)
  const pcm = createPcmNormalizer({ sampleRate: 48000, mode: "area" })
  const head = pcm.push(input.subarray(0, 300), 10)
  assert.deepEqual(pcm.push(input.subarray(100, 250), 110), [])
  const after = [...pcm.push(input.subarray(600), 610), ...pcm.flush()]
  assert.equal(head[0].startSample, 0)
  assert.equal(after.at(-1).startSample + after.at(-1).samples.length, 400)
})
