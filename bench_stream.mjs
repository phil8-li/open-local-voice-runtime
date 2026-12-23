// Run after npm run build. Optionally pass a trusted baseline checkout path,
// or opt-in stress modes: --cold-warm, --lifecycle-cycles, --replay-30m, --stress-suite.
const scriptEntryMs = performance.now()

import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { readdirSync, statSync } from "node:fs"
import { dirname, resolve } from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

const scriptPath = fileURLToPath(import.meta.url)
const scriptDir = dirname(scriptPath)
const args = process.argv.slice(2)

function parseIntArg(prefix, envName, fallback) {
  const inline = args.find(arg => arg.startsWith(`${prefix}=`))
  if (inline) {
    const val = Number(inline.slice(prefix.length + 1))
    assert.ok(Number.isSafeInteger(val) && val >= 0, `Invalid ${prefix} value`)
    return val
  }
  const idx = args.indexOf(prefix)
  if (idx !== -1 && idx + 1 < args.length) {
    const val = Number(args[idx + 1])
    assert.ok(Number.isSafeInteger(val) && val >= 0, `Invalid ${prefix} value`)
    return val
  }
  if (envName && process.env[envName] !== undefined) {
    const val = Number(process.env[envName])
    assert.ok(Number.isSafeInteger(val) && val >= 0, `Invalid ${envName} value`)
    return val
  }
  return fallback
}

function measureConsumerTrial(api, recordingId, simulatedAudioSeconds, coldEntryMs = null) {
  let tTerminal = null
  let terminalEvent = null
  const consumer = api.createHeadlessTranscriptConsumer({
    recordingId,
    onTerminal: term => {
      tTerminal = performance.now()
      terminalEvent = term
    },
  })
  assert.equal(consumer.push({ type: "ready", recordingId }).status, "accepted")

  const tFirstVoiced = performance.now()
  const firstRes = consumer.push({
    type: "transcript",
    recordingId,
    segmentId: "seg-1",
    revision: 0,
    text: "open",
    isFinal: false,
  })
  assert.equal(firstRes.status, "accepted")
  assert.equal(consumer.interimText(), "open")
  const tFirstInterim = performance.now()

  for (let rev = 1; rev < 50; rev++) {
    const res = consumer.push({
      type: "transcript",
      recordingId,
      segmentId: "seg-1",
      revision: rev,
      text: `open local voice rev ${rev}`,
      isFinal: false,
    })
    assert.equal(res.status, "accepted")
  }
  const finalText = "请打开 Open Local Voice v2 测试 16 kHz"
  assert.equal(
    consumer.push({
      type: "transcript",
      recordingId,
      segmentId: "seg-1",
      revision: 50,
      text: finalText,
      isFinal: true,
    }).status,
    "accepted",
  )
  assert.equal(consumer.confirmedSegments().length, 0)

  const tStopCall = performance.now()
  consumer.stop()
  assert.notEqual(tTerminal, null)
  assert.equal(terminalEvent?.status, "end")
  assert.equal(consumer.confirmedSegments().length, 1)
  assert.equal(consumer.confirmedText(), finalText)

  const originMs = coldEntryMs ?? tFirstVoiced
  return {
    firstVoicedToFirstTextMs: Math.max(0, tFirstInterim - originMs),
    stopToFinalMs: Math.max(0, tTerminal - tStopCall),
    rtfProxy: Math.max(0, ((tTerminal - originMs) / 1000) / simulatedAudioSeconds),
    peakHeapUsedBytes: process.memoryUsage().heapUsed,
    eventCallbacksVerified: true,
  }
}

// Handle internal cold-start subprocess probe before importing anything else.
// Measures strictly inside the fresh child process (excluding process exit/teardown).
if (args.includes("--_cold-probe")) {
  const simulatedAudioSeconds = 1.0
  const current = await import("./dist/index.js")
  const metrics = measureConsumerTrial(current, "cold-probe-rec", simulatedAudioSeconds, scriptEntryMs)
  console.log(JSON.stringify(metrics))
  process.exit(0)
}

const current = await import("./dist/index.js")

const hasColdWarm = args.includes("--cold-warm")
const hasLifecycleCycles = args.includes("--lifecycle-cycles")
const hasReplay30m = args.includes("--replay-30m")
const hasStressSuite = args.includes("--stress-suite")
const useNewStressMode = hasColdWarm || hasLifecycleCycles || hasReplay30m || hasStressSuite

function summarizeSamples(samples, digits = 4) {
  const sorted = [...samples].sort((a, b) => a - b)
  const n = sorted.length
  const mid = Math.floor(n / 2)
  const median = n % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
  const p95 = sorted[Math.ceil(0.95 * n) - 1]
  const factor = 10 ** digits
  const round = v => Math.round(v * factor) / factor
  return {
    median: round(median),
    p95: round(p95),
    min: round(sorted[0]),
    max: round(sorted[n - 1]),
  }
}

function measureDistArtifactBytes() {
  const distDir = resolve(scriptDir, "dist")
  const files = {}
  let totalBytes = 0
  try {
    for (const name of readdirSync(distDir).sort()) {
      const st = statSync(resolve(distDir, name))
      if (st.isFile()) {
        files[name] = st.size
        totalBytes += st.size
      }
    }
  } catch {
    return { files, totalBytes }
  }
  return { files, totalBytes }
}

function runWarmLatencyTrial(trialId, simulatedAudioSeconds) {
  return measureConsumerTrial(current, `warm-rec-${trialId}`, simulatedAudioSeconds, null)
}

function runColdLatencySubprocess() {
  const stdout = execFileSync(process.execPath, [scriptPath, "--_cold-probe"], {
    cwd: scriptDir,
    encoding: "utf8",
  })
  return JSON.parse(stdout)
}

function runColdWarmLatency() {
  const trials = parseIntArg("--trials", "TRIALS", 20)
  const warmup = parseIntArg("--warmup", "WARMUP", 3)
  assert.ok(trials >= 1, "trials must be >= 1")
  const simulatedAudioSeconds = 1.0

  for (let i = 0; i < warmup; i++) {
    runColdLatencySubprocess()
    runWarmLatencyTrial(`warmup-${i}`, simulatedAudioSeconds)
  }

  const coldFirst = []
  const coldStop = []
  const coldRtf = []
  const warmFirst = []
  const warmStop = []
  const warmRtf = []
  let coldPeakHeapBytes = 0
  let warmPeakHeapBytes = 0
  let callbacksVerified = true

  for (let i = 0; i < trials; i++) {
    let cold
    let warm
    if (i % 2 === 0) {
      cold = runColdLatencySubprocess()
      warm = runWarmLatencyTrial(i, simulatedAudioSeconds)
    } else {
      warm = runWarmLatencyTrial(i, simulatedAudioSeconds)
      cold = runColdLatencySubprocess()
    }
    callbacksVerified = callbacksVerified && !!cold.eventCallbacksVerified && !!warm.eventCallbacksVerified
    coldFirst.push(cold.firstVoicedToFirstTextMs)
    coldStop.push(cold.stopToFinalMs)
    coldRtf.push(cold.rtfProxy)
    coldPeakHeapBytes = Math.max(coldPeakHeapBytes, cold.peakHeapUsedBytes)

    warmFirst.push(warm.firstVoicedToFirstTextMs)
    warmStop.push(warm.stopToFinalMs)
    warmRtf.push(warm.rtfProxy)
    warmPeakHeapBytes = Math.max(warmPeakHeapBytes, warm.peakHeapUsedBytes)
  }

  const warmFirstSummary = summarizeSamples(warmFirst)
  const warmStopSummary = summarizeSamples(warmStop)
  const warmRtfSummary = summarizeSamples(warmRtf, 6)

  const warmBudgets = {
    firstVoicedToFirstTextMs: {
      targetMax: 500,
      warmP95: warmFirstSummary.p95,
      withinBudget: warmFirstSummary.p95 <= 500,
    },
    stopToFinalMs: {
      targetMax: 800,
      warmP95: warmStopSummary.p95,
      withinBudget: warmStopSummary.p95 <= 800,
    },
    rtfProxy: {
      targetMax: 0.7,
      warmP95: warmRtfSummary.p95,
      withinBudget: warmRtfSummary.p95 <= 0.7,
    },
  }

  return {
    sampleOrigin: "synthetic",
    interleaved: true,
    measurementBoundary: "in_process_consumer_callbacks_excluding_subprocess_teardown",
    eventCallbacksVerified: callbacksVerified,
    warmup,
    trials,
    exploratory: trials < 20,
    simulatedAudioSeconds,
    cold: {
      firstVoicedToFirstTextMs: summarizeSamples(coldFirst),
      stopToFinalMs: summarizeSamples(coldStop),
      rtfProxy: summarizeSamples(coldRtf, 6),
      peakHeapUsedBytes: coldPeakHeapBytes,
    },
    warm: {
      firstVoicedToFirstTextMs: warmFirstSummary,
      stopToFinalMs: warmStopSummary,
      rtfProxy: warmRtfSummary,
      peakHeapUsedBytes: warmPeakHeapBytes,
    },
    warmBudgets,
    distArtifactBytes: measureDistArtifactBytes(),
    note: "Measures synthetic Node 24 createHeadlessTranscriptConsumer event-pipeline latency (interleaved cold subprocess vs warm in-process, excluding subprocess exit teardown). Excludes acoustic ASR inference.",
  }
}

function eventSerializedBytes(event) {
  return Buffer.byteLength(JSON.stringify(event), "utf8")
}

function runLifecycleCycles() {
  const cycles = parseIntArg("--cycles", "CYCLES", 1000)
  assert.ok(cycles >= 1, "cycles must be >= 1")
  const modes = ["end", "cancel", "revoke", "error", "release-fault"]
  const modeCounts = Object.fromEntries(modes.map(m => [m, 0]))
  const router = current.createRecordingRouter({
    maxRecordings: 256,
    maxSegments: 4096,
    maxBufferedEvents: 256,
  })

  global.gc?.()
  const heapBeforeBytes = process.memoryUsage().heapUsed
  const t0 = performance.now()

  let peakBufferedEvents = 0
  let peakBufferedBytes = 0
  let peakBufferedTextBytes = 0
  let duplicateFinals = 0
  let duplicateTerminals = 0
  let duplicateReleases = 0

  for (let i = 0; i < cycles; i++) {
    const mode = modes[i % modes.length]
    modeCounts[mode]++
    const recordingId = `lifecycle-rec-${i}`
    let terminalCount = 0
    let releaseCount = 0
    let bufferedBytes = 0
    let bufferedTextBytes = 0

    const session = router.register(recordingId, {
      onReleaseDevice: () => {
        releaseCount++
        if (mode === "release-fault") {
          throw new Error("synthetic device release fault")
        }
      },
      onTerminal: () => {
        terminalCount++
      },
    })

    const trackAccepted = event => {
      bufferedBytes += eventSerializedBytes(event)
      bufferedTextBytes += Buffer.byteLength(event.text, "utf8")
      peakBufferedBytes = Math.max(peakBufferedBytes, bufferedBytes)
      peakBufferedTextBytes = Math.max(peakBufferedTextBytes, bufferedTextBytes)
    }

    const drainAndUntrack = () => {
      const drained = session.drainEvents()
      for (const ev of drained) {
        bufferedBytes = Math.max(0, bufferedBytes - eventSerializedBytes(ev))
        bufferedTextBytes = Math.max(0, bufferedTextBytes - Buffer.byteLength(ev.text, "utf8"))
      }
      return drained
    }

    assert.equal(router.push({ type: "ready", recordingId }).status, "accepted")
    for (let rev = 0; rev < 3; rev++) {
      const ev = {
        type: "transcript",
        recordingId,
        segmentId: "seg-0",
        revision: rev,
        text: `partial ${rev}`,
        isFinal: false,
      }
      assert.equal(router.push(ev).status, "accepted")
      trackAccepted(ev)
    }

    if (mode === "end") {
      const finalEvent = {
        type: "transcript",
        recordingId,
        segmentId: "seg-0",
        revision: 3,
        text: "confirmed final",
        isFinal: true,
      }
      assert.equal(router.push(finalEvent).status, "accepted")
      trackAccepted(finalEvent)
      const dupRes = router.push(finalEvent)
      if (dupRes.status !== "ignored" || dupRes.reason !== "stale-or-duplicate") {
        duplicateFinals++
      }
      assert.equal(router.push({ type: "end", recordingId }).status, "accepted")
      const drained = drainAndUntrack()
      assert.equal(bufferedBytes, 0)
      const finals = drained.filter(e => e.isFinal)
      if (finals.length !== 1) duplicateFinals++
    } else if (mode === "cancel") {
      session.cancel("user-cancelled")
      bufferedBytes = 0
      bufferedTextBytes = 0
      assert.equal(session.drainEvents().length, 0)
    } else if (mode === "revoke") {
      session.revoke("permission-revoked")
      bufferedBytes = 0
      bufferedTextBytes = 0
      assert.equal(session.drainEvents().length, 0)
    } else if (mode === "error") {
      assert.equal(router.push({ type: "error", recordingId, code: "aborted" }).status, "accepted")
      drainAndUntrack()
      assert.equal(bufferedBytes, 0)
    } else if (mode === "release-fault") {
      let threw = false
      try {
        session.cancel("fault-trigger")
      } catch {
        threw = true
      }
      bufferedBytes = 0
      bufferedTextBytes = 0
      assert.equal(threw, true)
      assert.equal(session.stats().releaseStatus, "failed")
    }

    // Late finals after termination must never be accepted via router or direct session.
    const lateRouterRes = router.push({
      type: "transcript",
      recordingId,
      segmentId: "seg-late",
      revision: 99,
      text: "late ghost final",
      isFinal: true,
    })
    assert.equal(lateRouterRes.status, "ignored")
    assert.equal(lateRouterRes.reason, "recording-mismatch")

    const lateDirectRes = session.push({
      type: "transcript",
      recordingId,
      segmentId: "seg-late",
      revision: 99,
      text: "late ghost final",
      isFinal: true,
    })
    assert.equal(lateDirectRes.status, "ignored")
    assert.equal(lateDirectRes.reason, "terminal")

    // Repeat cancel/revoke must not double-fire callbacks.
    session.cancel("repeat")
    if (terminalCount !== 1) duplicateTerminals += Math.abs(terminalCount - 1)
    if (releaseCount !== 1) duplicateReleases += Math.abs(releaseCount - 1)
    peakBufferedEvents = Math.max(peakBufferedEvents, session.stats().peakBufferedEvents)
  }

  const elapsedMs = performance.now() - t0
  global.gc?.()
  const heapAfterBytes = process.memoryUsage().heapUsed
  const stats = router.stats()

  assert.equal(stats.activeRecordings, 0, "Expected zero active recordings after lifecycle stress")
  assert.equal(stats.terminated, cycles)
  assert.equal(duplicateFinals, 0, "Expected zero duplicate finals")
  assert.equal(duplicateTerminals, 0, "Expected zero duplicate terminal callbacks")
  assert.equal(duplicateReleases, 0, "Expected zero duplicate release callbacks")

  return {
    cycles,
    modeCounts,
    activeRecordings: stats.activeRecordings,
    peakActiveRecordings: stats.peakActive,
    terminated: stats.terminated,
    releaseFailures: stats.releaseFailures,
    duplicateFinals,
    duplicateTerminals,
    duplicateReleases,
    peakBufferedEvents,
    peakBufferedBytes,
    peakBufferedTextBytes,
    forcedGC: !!global.gc,
    heapBeforeBytes,
    heapAfterBytes,
    heapDeltaBytes: heapAfterBytes - heapBeforeBytes,
    elapsedMs: Math.round(elapsedMs * 1000) / 1000,
    passed: true,
  }
}

function runReplay30m() {
  const totalSeconds = 1800
  const segmentSeconds = 300
  const segments = totalSeconds / segmentSeconds // 6 x 300s
  const utterancesPerRecording = 150 // 1 segment every 2s (within maxSegments=4096)
  const revisionsPerUtterance = 20 // 10 Hz provisional revisions + 1 final
  const maxBufferedEvents = 256
  const router = current.createRecordingRouter({
    maxRecordings: 16,
    maxSegments: 4096,
    maxBufferedEvents,
  })

  global.gc?.()
  const heapBeforeBytes = process.memoryUsage().heapUsed
  const cpuBefore = process.cpuUsage()
  const t0 = performance.now()

  let peakBufferedEvents = 0
  let peakBufferedBytes = 0
  let peakBufferedTextBytes = 0
  let peakHeapUsedBytes = heapBeforeBytes
  let backpressureEvents = 0
  let acceptedTranscriptEvents = 0
  let committedFinals = 0
  let duplicateCommits = 0
  let duplicateFinalsRejected = 0
  let lateCrossRecordingRejected = 0

  for (let segIdx = 0; segIdx < segments; segIdx++) {
    const recordingId = `replay-30m-seg-${segIdx}`
    let terminalCount = 0
    let bufferedBytes = 0
    let bufferedTextBytes = 0
    const committedSegmentIds = new Set()
    const session = router.register(recordingId, {
      maxSegments: 4096,
      maxBufferedEvents,
      onTerminal: () => {
        terminalCount++
      },
    })
    assert.equal(router.push({ type: "ready", recordingId }).status, "accepted")

    const consumeDrained = () => {
      for (const ev of session.drainEvents()) {
        bufferedBytes = Math.max(0, bufferedBytes - eventSerializedBytes(ev))
        bufferedTextBytes = Math.max(0, bufferedTextBytes - Buffer.byteLength(ev.text, "utf8"))
        if (ev.isFinal) {
          if (committedSegmentIds.has(ev.segmentId)) {
            duplicateCommits++
          } else {
            committedSegmentIds.add(ev.segmentId)
            committedFinals++
          }
        }
      }
    }

    const pushWithBackpressure = event => {
      let res = router.push(event)
      if (res.status === "backpressure") {
        backpressureEvents++
        peakBufferedEvents = Math.max(peakBufferedEvents, session.stats().peakBufferedEvents)
        consumeDrained()
        assert.equal(bufferedBytes, 0)
        res = router.push(event)
      }
      assert.equal(res.status, "accepted")
      bufferedBytes += eventSerializedBytes(event)
      bufferedTextBytes += Buffer.byteLength(event.text, "utf8")
      peakBufferedBytes = Math.max(peakBufferedBytes, bufferedBytes)
      peakBufferedTextBytes = Math.max(peakBufferedTextBytes, bufferedTextBytes)
      acceptedTranscriptEvents++
    }

    for (let u = 0; u < utterancesPerRecording; u++) {
      const segmentId = `utt-${u}`
      for (let rev = 0; rev < revisionsPerUtterance; rev++) {
        pushWithBackpressure({
          type: "transcript",
          recordingId,
          segmentId,
          revision: rev,
          text: `seg ${segIdx} utt ${u} rev ${rev}`,
          isFinal: false,
        })
      }
      const finalEvent = {
        type: "transcript",
        recordingId,
        segmentId,
        revision: revisionsPerUtterance,
        text: `seg ${segIdx} utt ${u} final`,
        isFinal: true,
      }
      pushWithBackpressure(finalEvent)
      // Duplicate final must be rejected cleanly.
      const dupRes = router.push(finalEvent)
      assert.equal(dupRes.status, "ignored")
      assert.equal(dupRes.reason, "stale-or-duplicate")
      duplicateFinalsRejected++
    }

    assert.equal(router.push({ type: "end", recordingId }).status, "accepted")
    peakBufferedEvents = Math.max(peakBufferedEvents, session.stats().peakBufferedEvents)
    consumeDrained()
    assert.equal(bufferedBytes, 0)
    assert.equal(session.stats().bufferedEvents, 0)
    assert.equal(terminalCount, 1)
    assert.equal(committedSegmentIds.size, utterancesPerRecording)
    assert.equal(router.stats().activeRecordings, 0)

    // Cross-recording late final from finished segment must be rejected.
    const lateRes = router.push({
      type: "transcript",
      recordingId,
      segmentId: "utt-late",
      revision: 999,
      text: "stale late final",
      isFinal: true,
    })
    assert.equal(lateRes.status, "ignored")
    assert.equal(lateRes.reason, "recording-mismatch")
    lateCrossRecordingRejected++

    peakHeapUsedBytes = Math.max(peakHeapUsedBytes, process.memoryUsage().heapUsed)
  }

  const elapsedMs = performance.now() - t0
  const cpuDelta = process.cpuUsage(cpuBefore)
  global.gc?.()
  const memAfter = process.memoryUsage()
  const stats = router.stats()

  assert.equal(stats.activeRecordings, 0)
  assert.equal(stats.terminated, segments)
  assert.equal(duplicateCommits, 0)
  assert.ok(peakBufferedEvents <= maxBufferedEvents)

  return {
    totalSeconds,
    segmentSeconds,
    segments,
    simulatedPcmBytes: totalSeconds * 16000 * 2,
    maxBufferedEventsCap: maxBufferedEvents,
    maxSegmentsPerRecordingCap: 4096,
    acceptedTranscriptEvents,
    committedFinals,
    duplicateCommits,
    duplicateFinalsRejected,
    lateCrossRecordingRejected,
    backpressureEvents,
    peakBufferedEvents,
    peakBufferedBytes,
    peakBufferedTextBytes,
    activeRecordingsAfter: stats.activeRecordings,
    cpuUserMs: Math.round((cpuDelta.user / 1000) * 1000) / 1000,
    cpuSysMs: Math.round((cpuDelta.system / 1000) * 1000) / 1000,
    forcedGC: !!global.gc,
    heapBeforeBytes,
    heapAfterBytes: memAfter.heapUsed,
    heapDeltaBytes: memAfter.heapUsed - heapBeforeBytes,
    peakHeapUsedBytes,
    rssBytes: memAfter.rss,
    elapsedMs: Math.round(elapsedMs * 1000) / 1000,
    passed: true,
  }
}

if (useNewStressMode) {
  let output
  if (hasStressSuite) {
    output = {
      node: process.version,
      forcedGC: !!global.gc,
      coldWarm: runColdWarmLatency(),
      lifecycleCycles: runLifecycleCycles(),
      replay30m: runReplay30m(),
    }
  } else {
    output = {
      node: process.version,
      forcedGC: !!global.gc,
      ...(hasColdWarm ? { coldWarm: runColdWarmLatency() } : {}),
      ...(hasLifecycleCycles ? { lifecycleCycles: runLifecycleCycles() } : {}),
      ...(hasReplay30m ? { replay30m: runReplay30m() } : {}),
    }
  }
  console.log(JSON.stringify(output, null, 2))
  process.exit(0)
}

// ---------------------------------------------------------------------------
// Default / legacy comparative benchmark mode (100% backward-compatible)
// ---------------------------------------------------------------------------

const revision = "f3bc3ce7e507650ae07c416dfa2cddaecc220c82"
const checkout = args.find(arg => !arg.startsWith("--"))
const baseline = checkout
  ? pathToFileURL(resolve(checkout, "dist/index.js")).href
  : `data:text/javascript;base64,${execFileSync("git", ["show", `${revision}:dist/index.js`], { cwd: scriptDir }).toString("base64")}`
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
