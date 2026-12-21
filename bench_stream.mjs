// Run after npm run build. Optionally pass a trusted baseline checkout path.
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { resolve } from "node:path"
import { pathToFileURL } from "node:url"
import * as current from "./dist/index.js"

const revision = "f3bc3ce7e507650ae07c416dfa2cddaecc220c82"
const baseline = process.argv[2]
  ? pathToFileURL(resolve(process.argv[2], "dist/index.js")).href
  : `data:text/javascript;base64,${execFileSync("git", ["show", `${revision}:dist/index.js`]).toString("base64")}`
const previous = await import(baseline)
const count = 65536
const trials = Number(process.env.TRIALS ?? 5)
assert.ok(Number.isSafeInteger(trials) && trials > 0)
function trial(api, size, profile = false) {
  if (profile) global.gc?.()
  const initial = process.memoryUsage().heapUsed
  const s = api.createVoiceSession({ maxBufferedEvents: size })
  const pushStart = performance.now()
  for (let i = 0; i < size; i++) {
    const event = { type: "transcript", segmentId: "one", revision: i, text: String(i).padStart(64, "0"), isFinal: false }
    assert.equal(s.push(event).status, "accepted")
  }
  const pushMs = performance.now() - pushStart
  if (profile) global.gc?.()
  const queuedHeapDelta = process.memoryUsage().heapUsed - initial
  const drainStart = performance.now()
  for (let i = 0; i < size; i++) assert.equal(Number(s.drain(1)[0].text), i)
  const drainMs = performance.now() - drainStart
  assert.equal(s.drain().length, 0)
  return { pushMs, drainMs, queuedHeapDelta }
}
function measure(api) {
  for (let i = 0; i < 3; i++) trial(api, 4096)
  const runs = Array.from({ length: trials }, () => trial(api, count))
  const quantile = (field, q) => runs.map(x => x[field]).sort((a, b) => a - b)[Math.ceil(q * trials) - 1]
  const drainMs = quantile("drainMs", 0.5)
  return {
    medianPushMs: quantile("pushMs", 0.5), medianDrainMs: drainMs, p95DrainMs: quantile("drainMs", 0.95),
    drainedPerSecond: Math.round(count * 1000 / drainMs),
    queuedHeapDelta: trial(api, count, true).queuedHeapDelta,
  }
}
const before = measure(previous)
const after = measure(current)
console.log(JSON.stringify({ node: process.version, baseline: process.argv[2] ?? revision, count, trials,
  forcedGC: !!global.gc, before, after, drainSpeedup: before.medianDrainMs / after.medianDrainMs }, null, 2))
