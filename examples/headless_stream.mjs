#!/usr/bin/env node
/**
 * Headless / UI-less Node.js voice stream consumer (zero UI, zero second editor state).
 *
 * Consumes live wire NDJSON events from stdin, --file, or --demo using:
 *   - parseVoiceStreamEvent
 *   - createVoiceStreamTranscriptReducer
 *   - createHeadlessTranscriptConsumer
 *   - createRecordingRouter
 *   - probeVoiceProviderCapabilities
 */
import fs from "node:fs"
import process from "node:process"
import {
  createHeadlessTranscriptConsumer,
  createRecordingRouter,
  createVoiceStreamTranscriptReducer,
  parseVoiceStreamEvent,
  probeVoiceProviderCapabilities,
} from "../dist/index.js"

const DEMO_RECORDING_ID = "rec-headless-ts-1"

function buildDemoNdjson(recordingId = DEMO_RECORDING_ID) {
  const events = [
    { type: "ready", recordingId },
    {
      type: "transcript",
      recordingId,
      segmentId: "seg-0",
      revision: 1,
      text: "打开 open local...",
      isFinal: false,
      detectedLanguage: "zh-en",
    },
    {
      type: "transcript",
      recordingId: "rec-stale-0",
      segmentId: "seg-0",
      revision: 99,
      text: "stale recording final",
      isFinal: true,
    },
    {
      type: "transcript",
      recordingId,
      segmentId: "seg-0",
      revision: 2,
      text: "打开 Open Local Voice Runtime 测试 Kubernetes",
      isFinal: false,
      detectedLanguage: "zh-en",
    },
    {
      type: "transcript",
      recordingId,
      segmentId: "seg-0",
      revision: 1,
      text: "out-of-order lower revision",
      isFinal: false,
    },
    {
      type: "transcript",
      recordingId,
      segmentId: "seg-0",
      revision: 3,
      text: "打开 Open Local Voice Runtime 测试 Kubernetes 部署",
      isFinal: true,
      detectedLanguage: "zh-en",
      timestamps: { startMs: 0, endMs: 1200 },
    },
    {
      type: "transcript",
      recordingId,
      segmentId: "seg-0",
      revision: 4,
      text: "duplicate final overwrite",
      isFinal: true,
    },
  ]
  return [
    ...events.map((ev) => JSON.stringify(ev)),
    // Place a malformed wire line before `end` so live invalid-frame rejection is exercised.
    "{malformed-json",
    JSON.stringify({ type: "end", recordingId }),
  ]
}

function usage() {
  console.error(
    [
      "Usage: node examples/headless_stream.mjs [options]",
      "",
      "Options:",
      "  --demo                 Consume built-in synthetic code-switched NDJSON stream",
      "  --file <path>          Read NDJSON wire events from file (default: stdin)",
      "  --recording-id <id>    Filter and route a specific recordingId",
      "  --abort                Abort mid-stream before final commit (zero committed text)",
      "  --json                 Emit structured JSON summary",
      "  -h, --help             Show this help message",
    ].join("\n"),
  )
}

function parseArgs(argv) {
  const args = {
    demo: false,
    file: null,
    recordingId: undefined,
    abort: false,
    json: false,
    help: false,
  }
  for (let i = 0; i < argv.length; i++) {
    const token = argv[i]
    if (token === "-h" || token === "--help") args.help = true
    else if (token === "--demo") args.demo = true
    else if (token === "--abort") args.abort = true
    else if (token === "--json") args.json = true
    else if (token === "--file") {
      if (i + 1 >= argv.length) throw new Error("--file requires a path")
      args.file = argv[++i]
    } else if (token === "--recording-id") {
      if (i + 1 >= argv.length) throw new Error("--recording-id requires a value")
      args.recordingId = argv[++i]
    } else {
      throw new Error(`Unknown argument: ${token}`)
    }
  }
  return args
}

function splitNdjson(text) {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
}

function consumeNdjsonHeadlessly(lines, { recordingId, abort }) {
  const defaultPocketSphinx = probeVoiceProviderCapabilities(null)
  const customBilingual = probeVoiceProviderCapabilities({
    provider: "synthetic-bilingual-zh-en",
    languages: ["en", "en-US", "zh", "zh-CN", "zh-en"],
    hotwords: true,
    timestamps: true,
  })

  const reducer = createVoiceStreamTranscriptReducer(recordingId ? { recordingId } : {})
  const router = createRecordingRouter({ maxRecordings: 16 })
  let routerReleaseCount = 0
  const routedSession = recordingId
    ? router.register(recordingId, {
        onReleaseDevice: () => {
          routerReleaseCount++
        },
      })
    : null

  let consumerReleaseCount = 0
  const terminalEvents = []
  const consumer = createHeadlessTranscriptConsumer({
    ...(recordingId !== undefined ? { recordingId } : {}),
    onReleaseDevice: () => {
      consumerReleaseCount++
    },
    onTerminal: (event) => {
      terminalEvents.push(event)
    },
  })

  let parsedFrames = 0
  let invalidFrames = 0
  const reducedTranscripts = []
  const interimSnapshots = []

  // Determine the last interim index for deterministic mid-stream abort demonstration.
  let abortIndex = -1
  if (abort) {
    for (let i = 0; i < lines.length; i++) {
      const parsed = parseVoiceStreamEvent(lines[i])
      if (
        parsed &&
        parsed.type === "transcript" &&
        !parsed.isFinal &&
        (recordingId === undefined || parsed.recordingId === recordingId)
      ) {
        abortIndex = i
      }
    }
    if (abortIndex < 0 && lines.length > 0) abortIndex = 0
  }

  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i]
    const parsed = parseVoiceStreamEvent(rawLine)
    if (parsed === null) {
      invalidFrames++
    } else {
      parsedFrames++
      if (parsed.type === "transcript") {
        const reduced = reducer(parsed)
        if (reduced !== null) reducedTranscripts.push(reduced)
      }
    }

    const pushResult = consumer.push(rawLine)
    if (pushResult.status === "accepted" && pushResult.event.type === "transcript" && !pushResult.event.isFinal) {
      interimSnapshots.push({
        revision: pushResult.event.revision,
        text: consumer.interimText(),
      })
    }

    if (routedSession !== null) {
      router.push(rawLine)
    }

    if (abort && i === abortIndex) {
      consumer.abort("user-aborted")
      if (routedSession !== null) routedSession.cancel("user-aborted")
    }
  }

  if (!abort && consumer.state().terminal === null) {
    consumer.stop()
  }
  if (routedSession !== null && routedSession.state().terminal === null) {
    router.push({ type: "end", recordingId })
  }

  return {
    runtime: "typescript",
    mode: abort ? "abort" : "stop",
    ...(recordingId !== undefined ? { recordingId } : {}),
    parsedFrames,
    invalidFrames,
    interimSnapshots,
    finalInterimText: consumer.interimText(),
    confirmedText: consumer.confirmedText(),
    confirmedSegments: consumer.confirmedSegments(),
    reducedTranscripts,
    consumerReleaseCount,
    terminalEvents,
    consumerState: consumer.state(),
    consumerStats: consumer.stats(),
    router: {
      enabled: routedSession !== null,
      releaseCount: routerReleaseCount,
      stats: router.stats(),
    },
    capabilities: {
      defaultPocketSphinx,
      customBilingual,
    },
  }
}

async function readStdin() {
  const chunks = []
  for await (const chunk of process.stdin) {
    chunks.push(typeof chunk === "string" ? Buffer.from(chunk, "utf8") : chunk)
  }
  return Buffer.concat(chunks).toString("utf8")
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  if (args.help) {
    usage()
    process.exit(0)
  }

  let recordingId = args.recordingId
  let lines
  if (args.demo) {
    recordingId = recordingId ?? DEMO_RECORDING_ID
    lines = buildDemoNdjson(recordingId)
  } else if (args.file !== null) {
    lines = splitNdjson(fs.readFileSync(args.file, "utf8"))
  } else {
    lines = splitNdjson(await readStdin())
  }

  const report = consumeNdjsonHeadlessly(lines, { recordingId, abort: args.abort })
  if (args.json) {
    process.stdout.write(`${JSON.stringify(report, null, 2)}\n`)
  } else {
    console.log(
      `Headless Node consumer (${report.mode}): parsed=${report.parsedFrames}, invalid=${report.invalidFrames}, status=${report.consumerState.status}`,
    )
    for (const snap of report.interimSnapshots) {
      console.log(`  [interim rev=${snap.revision}] ${snap.text}`)
    }
    console.log(
      `  [confirmed] ${JSON.stringify(report.confirmedText)} (releases=${report.consumerReleaseCount}, activeRouted=${report.router.stats.activeRecordings})`,
    )
  }
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error))
  process.exit(2)
})
