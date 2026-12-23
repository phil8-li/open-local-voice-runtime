#!/usr/bin/env node
/**
 * Cross-runtime voice stream replay CLI (Node 24+ / @phil8-li/open-local-voice-runtime).
 *
 * Reads NDJSON wire events from a file, stdin, or --demo and replays them through
 * replayVoiceStreamEvents(), printing canonical JSON to stdout.
 */
import fs from "node:fs"
import process from "node:process"
import { parseArgs } from "node:util"
import { replayVoiceStreamEvents } from "@phil8-li/open-local-voice-runtime"

const DEMO_RECORDING_ID = "rec-parity-demo-1"
const DEMO_STALE_RECORDING_ID = "rec-stale-previous-0"

// Exercises interim updates, proper-noun correction, open-segment stale recordingId and
// out-of-order lower revision before final, duplicate final after lock, and late post-end event.
const DEMO_NDJSON = [
  { type: "ready", recordingId: DEMO_RECORDING_ID },
  {
    type: "transcript",
    segmentId: "seg-0",
    recordingId: DEMO_RECORDING_ID,
    detectedLanguage: "zh-en",
    revision: 1,
    text: "打开 open local...",
    isFinal: false,
    timestamps: {
      startMs: 0,
      endMs: 400,
      words: [
        { word: "打开", startMs: 0, endMs: 140 },
        { word: "open", startMs: 150, endMs: 260 },
        { word: "local", startMs: 270, endMs: 400 },
      ],
    },
  },
  {
    type: "transcript",
    segmentId: "seg-0",
    recordingId: DEMO_RECORDING_ID,
    detectedLanguage: "zh-en",
    revision: 2,
    text: "打开 Open Local Voice Runtime 测试 Kubernetes",
    isFinal: false,
    timestamps: {
      startMs: 0,
      endMs: 900,
      words: [
        { word: "打开", startMs: 0, endMs: 140 },
        { word: "Open", startMs: 150, endMs: 240 },
        { word: "Local", startMs: 240, endMs: 340 },
        { word: "Voice", startMs: 340, endMs: 440 },
        { word: "Runtime", startMs: 440, endMs: 560 },
        { word: "测试", startMs: 580, endMs: 700 },
        { word: "Kubernetes", startMs: 720, endMs: 900 },
      ],
    },
  },
  {
    type: "transcript",
    segmentId: "seg-0",
    recordingId: DEMO_STALE_RECORDING_ID,
    revision: 99,
    text: "stale final from previous recording",
    isFinal: true,
  },
  {
    type: "transcript",
    segmentId: "seg-0",
    recordingId: DEMO_RECORDING_ID,
    revision: 1,
    text: "out-of-order lower revision while segment open",
    isFinal: false,
  },
  {
    type: "transcript",
    segmentId: "seg-0",
    recordingId: DEMO_RECORDING_ID,
    detectedLanguage: "zh-en",
    revision: 3,
    text: "打开 Open Local Voice Runtime 测试 Kubernetes 部署",
    isFinal: true,
    timestamps: {
      startMs: 0,
      endMs: 1200,
      words: [
        { word: "打开", startMs: 0, endMs: 140 },
        { word: "Open", startMs: 150, endMs: 240 },
        { word: "Local", startMs: 240, endMs: 340 },
        { word: "Voice", startMs: 340, endMs: 440 },
        { word: "Runtime", startMs: 440, endMs: 560 },
        { word: "测试", startMs: 580, endMs: 700 },
        { word: "Kubernetes", startMs: 720, endMs: 960 },
        { word: "部署", startMs: 980, endMs: 1200 },
      ],
    },
  },
  {
    type: "transcript",
    segmentId: "seg-0",
    recordingId: DEMO_RECORDING_ID,
    revision: 4,
    text: "duplicate final overwrite attempt",
    isFinal: true,
  },
  { type: "end", recordingId: DEMO_RECORDING_ID },
  {
    type: "transcript",
    segmentId: "seg-late",
    recordingId: DEMO_RECORDING_ID,
    revision: 1,
    text: "late transcript after end",
    isFinal: true,
  },
].map((event) => JSON.stringify(event))

function usage() {
  console.error(
    [
      "Usage: node examples/replay_parity.mjs [options]",
      "",
      "Options:",
      "  --file <path>          Read NDJSON wire events from file (default: stdin)",
      "  --demo                 Replay built-in Chinese-English demo NDJSON stream",
      "  --recording-id <id>    Filter replay to a specific recordingId",
      "  --abort-after <index>  Cancel replay after 0-based event index",
      "  --max-segments <n>     Override maxSegments ledger cap",
      "  --pretty               Pretty-print JSON output",
      "  -h, --help             Show this help message",
    ].join("\n"),
  )
}

function parseNonNegativeInt(raw, flagName) {
  if (!/^\d+$/.test(raw)) {
    throw new RangeError(`${flagName} must be a non-negative integer, got: ${raw}`)
  }
  const value = Number(raw)
  if (!Number.isSafeInteger(value)) {
    throw new RangeError(`${flagName} must be a safe integer, got: ${raw}`)
  }
  return value
}

function parseCliArgs(argv) {
  const { values } = parseArgs({
    args: argv,
    strict: true,
    allowPositionals: false,
    options: {
      file: { type: "string" },
      demo: { type: "boolean", default: false },
      "recording-id": { type: "string" },
      "abort-after": { type: "string" },
      "max-segments": { type: "string" },
      pretty: { type: "boolean", default: false },
      help: { type: "boolean", short: "h", default: false },
    },
  })

  if (values.demo && values.file !== undefined) {
    throw new Error("--demo and --file are mutually exclusive")
  }

  let abortAfterEventIndex
  if (values["abort-after"] !== undefined) {
    abortAfterEventIndex = parseNonNegativeInt(values["abort-after"], "--abort-after")
  }

  let maxSegments
  if (values["max-segments"] !== undefined) {
    maxSegments = parseNonNegativeInt(values["max-segments"], "--max-segments")
    if (maxSegments < 1) throw new RangeError("--max-segments must be >= 1")
  }

  return {
    file: values.file,
    demo: Boolean(values.demo),
    recordingId: values["recording-id"],
    abortAfterEventIndex,
    maxSegments,
    pretty: Boolean(values.pretty),
    help: Boolean(values.help),
  }
}

function splitNdjson(text) {
  const lines = []
  for (const rawLine of text.split(/\r?\n/)) {
    const trimmed = rawLine.trim()
    if (trimmed.length > 0) lines.push(trimmed)
  }
  return lines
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

  let lines
  if (args.demo) {
    lines = DEMO_NDJSON
    if (args.recordingId === undefined) args.recordingId = DEMO_RECORDING_ID
  } else if (args.file !== undefined) {
    lines = splitNdjson(fs.readFileSync(args.file, "utf8"))
  } else {
    lines = splitNdjson(await readStdin())
  }

  const options = {}
  if (args.recordingId !== undefined) options.recordingId = args.recordingId
  if (args.abortAfterEventIndex !== undefined) options.abortAfterEventIndex = args.abortAfterEventIndex
  if (args.maxSegments !== undefined) options.maxSegments = args.maxSegments

  const result = replayVoiceStreamEvents(lines, options)
  const output = args.pretty ? JSON.stringify(result, null, 2) : JSON.stringify(result)
  process.stdout.write(`${output}\n`)
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error))
  process.exit(2)
})
