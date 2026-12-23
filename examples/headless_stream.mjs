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
import { parseArgs } from "node:util"
import {
  createHeadlessTranscriptConsumer,
  createRecordingRouter,
  createVoiceStreamTranscriptReducer,
  parseVoiceStreamEvent,
  probeVoiceProviderCapabilities,
} from "@phil8-li/open-local-voice-runtime"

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

function parseCliArgs(argv) {
  const { values } = parseArgs({
    args: argv,
    strict: true,
    allowPositionals: false,
    options: {
      demo: { type: "boolean", default: false },
      file: { type: "string" },
      "recording-id": { type: "string" },
      abort: { type: "boolean", default: false },
      json: { type: "boolean", default: false },
      help: { type: "boolean", short: "h", default: false },
    },
  })

  if (values.demo && values.file !== undefined) {
    throw new Error("--demo and --file are mutually exclusive")
  }

  return {
    demo: Boolean(values.demo),
    file: values.file,
    recordingId: values["recording-id"],
    abort: Boolean(values.abort),
    json: Boolean(values.json),
    help: Boolean(values.help),
  }
}

function splitNdjson(text) {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
}

/**
 * Locate the last accepted pre-final, pre-terminal interim event index for --abort.
 * Mirrors examples/headless_stream.py find_abort_index() exactly.
 */
function findAbortIndex(lines, recordingId) {
  const probeReducer = createVoiceStreamTranscriptReducer(
    recordingId !== undefined ? { recordingId } : {},
  )
  let abortIndex = null
  for (let i = 0; i < lines.length; i++) {
    const parsed = parseVoiceStreamEvent(lines[i])
    if (parsed === null) continue
    if (recordingId !== undefined && parsed.recordingId !== recordingId) continue
    if (parsed.type === "end" || parsed.type === "error") break
    if (parsed.type === "transcript") {
      const accepted = probeReducer(parsed)
      if (accepted === null) continue
      if (accepted.isFinal) break
      abortIndex = i
    }
  }
  if (abortIndex === null && lines.length > 0) return 0
  return abortIndex
}

function consumeNdjsonHeadlessly(lines, { recordingId, abort }) {
  const defaultPocketSphinx = probeVoiceProviderCapabilities(null)
  const customBilingual = probeVoiceProviderCapabilities({
    provider: "synthetic-bilingual-zh-en",
    languages: ["en", "en-US", "zh", "zh-CN", "zh-en"],
    hotwords: true,
    timestamps: true,
  })

  const reducer = createVoiceStreamTranscriptReducer(
    recordingId !== undefined ? { recordingId } : {},
  )
  const router = createRecordingRouter({ maxRecordings: 16 })
  let routerReleaseCount = 0
  const routedSession =
    recordingId !== undefined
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

  const abortIndex = abort ? findAbortIndex(lines, recordingId) : null

  let parsedFrames = 0
  let invalidFrames = 0
  let streamClosed = false
  const reducedTranscripts = []
  const interimSnapshots = []

  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i]
    const parsed = parseVoiceStreamEvent(rawLine)
    if (parsed === null) {
      invalidFrames++
    } else {
      parsedFrames++
      if (!streamClosed) {
        const matchesRecording = recordingId === undefined || parsed.recordingId === recordingId
        if (matchesRecording) {
          if (parsed.type === "end" || parsed.type === "error") {
            streamClosed = true
          } else if (parsed.type === "transcript") {
            const reduced = reducer(parsed)
            if (reduced !== null) reducedTranscripts.push(reduced)
          }
        }
      }
    }

    const pushResult = consumer.push(rawLine)
    if (
      pushResult.status === "accepted" &&
      pushResult.event.type === "transcript" &&
      !pushResult.event.isFinal
    ) {
      interimSnapshots.push({
        revision: pushResult.event.revision,
        text: consumer.interimText(),
      })
    }

    if (routedSession !== null) {
      router.push(rawLine)
    }

    if (abortIndex !== null && i === abortIndex) {
      streamClosed = true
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
    abortIndex,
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
  const args = parseCliArgs(process.argv.slice(2))
  if (args.help) {
    usage()
    process.exit(0)
  }

  let recordingId = args.recordingId
  let lines
  if (args.demo) {
    recordingId = recordingId !== undefined ? recordingId : DEMO_RECORDING_ID
    lines = buildDemoNdjson(recordingId)
  } else if (args.file !== undefined) {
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
