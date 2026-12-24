// The TypeScript table of docs/PERFORMANCE.md. Run it after npm run build:
//   node bench_web.mjs                          this checkout
//   node bench_web.mjs --baseline ../old-copy   also an older checkout, in turns in one process
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { join, resolve } from "node:path"
import { pathToFileURL } from "node:url"
import { gzipSync } from "node:zlib"

const flag = process.argv.indexOf("--baseline")
if (flag > 0 && !process.argv[flag + 1]) throw new Error("--baseline needs the path of a checkout")
const checkouts = flag > 0 ? { baseline: resolve(process.argv[flag + 1]) } : {}
checkouts.current = import.meta.dirname

/** CPU time in milliseconds. Other work on the machine changes it less than wall time. */
function cpu(run) {
  const start = process.cpuUsage()
  run()
  const { user, system } = process.cpuUsage(start)
  return (user + system) / 1000
}

function summary(samples) {
  const sorted = samples.toSorted((a, b) => a - b)
  const at = (share) => Number(sorted[Math.ceil(share * sorted.length) - 1].toFixed(3))
  return { median: at(0.5), p95: at(0.95), runs: sorted.length }
}

// Eight hours of one-second finals.
function longSession({ createLongAudioSession }) {
  const session = createLongAudioSession({ recordingId: "r" })
  for (let i = 0; i < 28800; i++) {
    session.push({ type: "input", recordingId: "r", endSample: (i + 1) * 16000 })
    session.push({ type: "transcript", recordingId: "r", segmentIndex: i, revision: 0, text: "check", isFinal: true,
      startSample: i * 16000, endSample: (i + 1) * 16000 })
  }
  assert.equal(session.finish().state, "completed")
}

const builds = {}
for (const [name, root] of Object.entries(checkouts)) builds[name] = await import(pathToFileURL(join(root, "dist/index.js")))
const names = Object.keys(builds)
const sessions = Object.fromEntries(names.map((name) => [name, []]))
for (let round = 0; round < 80; round++) {
  for (const name of round % 2 ? names : names.toReversed()) {
    const time = cpu(() => longSession(builds[name]))
    if (round >= 14) sessions[name].push(time) // The first rounds warm up the compiler.
  }
}
const report = { node: process.version }
report.longSession8hCpuMs = Object.fromEntries(names.map((name) => [name, summary(sessions[name])]))

// 10 s of 48 kHz stereo noise in blocks of an audio worklet, reported for one second.
const { createPcmNormalizer } = await import("./dist/pcm.js")
let seed = 7
const plane = () => Float32Array.from({ length: 128 }, () => ((seed = seed * 48271 % 2147483647) % 65536 - 32768) / 65536)
const blocks = Array.from({ length: 64 }, () => [plane(), plane()])
const times = Array.from({ length: 65 }, () => cpu(() => {
  const pcm = createPcmNormalizer({ sampleRate: 48000, channels: 2 })
  for (let i = 0; i < 3750; i++) pcm.push(blocks[i % 64], i * 128)
  pcm.flush()
}) / 10)
report.convertOneSecondCpuMs = summary(times.slice(5))

const rms = (samples) => Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length)
const tone = Float32Array.from({ length: 48000 }, (_, i) => 0.3 * Math.sin(2 * Math.PI * 12000 * i / 48000))
const [{ samples }] = createPcmNormalizer({ sampleRate: 48000 }).push(tone)
report.tone12kHzDb = Number((20 * Math.log10(rms(samples.subarray(200)) / (0.3 * 32768 / Math.SQRT2))).toFixed(1))

const size = (root, name) => gzipSync(readFileSync(join(root, "dist", name)), { level: 9 }).length
report.gzipBytes = { "pcm.js": size(checkouts.current, "pcm.js") }
for (const name of names) report.gzipBytes[`index.js, ${name}`] = size(checkouts[name], "index.js")
console.log(JSON.stringify(report, null, 2))
