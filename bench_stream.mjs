// Run after npm run build. Optionally pass a trusted baseline checkout path.
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { resolve } from "node:path"
import { pathToFileURL } from "node:url"
import * as current from "./dist/index.js"

const revision = "f3bc3ce7e507650ae07c416dfa2cddaecc220c82"
const args = process.argv.slice(2)
const checkout = args.find(arg => arg !== "--scale")
const baseline = checkout
  ? pathToFileURL(resolve(checkout, "dist/index.js")).href
  : `data:text/javascript;base64,${execFileSync("git", ["show", `${revision}:dist/index.js`]).toString("base64")}`
const previous = await import(baseline)
const count = 65536
const texts = Array.from({ length: count }, (_, i) => String(i).padStart(64, "0"))
const trials = Number(process.env.TRIALS ?? 5)
assert.ok(Number.isSafeInteger(trials) && trials > 0)
function trial(api, size, profile = false) {
  if (profile) global.gc?.()
  const initial = process.memoryUsage().heapUsed
  const s = api.createVoiceSession({ maxBufferedEvents: size })
  const pushStart = performance.now()
  for (let i = 0; i < size; i++) {
    const event = { type: "transcript", segmentId: "one", revision: i, text: texts[i], isFinal: false }
    assert.equal(s.push(event).status, "accepted")
  }
  const pushMs = performance.now() - pushStart
  if (profile) global.gc?.()
  const queuedHeapDelta = process.memoryUsage().heapUsed - initial
  const drainStart = performance.now()
  for (let i = 0; i < size; i++) assert.equal(s.drain(1)[0].text, texts[i])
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
function scale() {
  const session = current.createVoiceSession()
  const ids = Array.from({ length: 4096 }, (_, i) => String(i))
  let revision = 0
  function replay(size) {
    const start = performance.now()
    for (let i = 0; i < size; i++, revision++) {
      const event = { type: "transcript", segmentId: ids[revision % ids.length], revision,
        text: texts[revision % count], isFinal: false }
      if (session.push(event).status === "backpressure") {
        assert.equal(session.drainEvents().length, 256)
        assert.equal(session.push(event).status, "accepted")
      }
    }
    session.drainEvents()
    const elapsedMs = performance.now() - start
    assert.equal(session.stats().acceptedEvents, revision)
    global.gc?.()
    return { size, elapsedMs, heapUsed: process.memoryUsage().heapUsed }
  }
  const warm = replay(250000)
  const runs = [1, 2, 4, 8].map(millions => replay(millions * 1e6))
  for (const segmentId of ids) {
    const final = { type: "transcript", segmentId, revision, text: "done", isFinal: true }
    assert.equal(session.push(final).status, "accepted")
    assert.equal(session.push(final).reason, "stale-or-duplicate")
    session.drain()
  }
  return { runs, heapGrowth: runs.at(-1).heapUsed - warm.heapUsed, stats: session.stats() }
}

const before = measure(previous)
const after = measure(current)
console.log(JSON.stringify({ node: process.version, baseline: checkout ?? revision, count, trials,
  forcedGC: !!global.gc, before, after, scale: args.includes("--scale") ? scale() : undefined,
  drainSpeedup: before.medianDrainMs / after.medianDrainMs }, null, 2))
