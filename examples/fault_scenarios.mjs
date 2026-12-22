#!/usr/bin/env node
/**
 * Runnable Node.js / TypeScript fault & recovery examples for open-local-voice-runtime.
 *
 * Scenarios (--scenario disconnect|no-device|permission-denied|all):
 *   1. disconnect: mid-stream transport drop / PCM truncation error -> single
 *      onReleaseDevice before onTerminal, zero partial text committed, fresh session recovers.
 *   2. no-device: host capture probe detects zero input devices -> explicit "unsupported"
 *      error & unavailable capability, zero leaked active sessions, no network fallback.
 *   3. permission-denied: mid-stream OS mic permission revocation (revoke() and wire
 *      error(code="permission-denied")) -> single device release, buffered interim purged,
 *      late racing final rejected, zero committed text.
 */
import process from "node:process"
import {
  createHeadlessTranscriptConsumer,
  createRecordingRouter,
  probeVoiceProviderCapabilities,
  replayVoiceStreamEvents,
} from "../dist/index.js"

function runDisconnectScenario() {
  const recordingId = "rec-ts-fault-disconnect-1"
  const router = createRecordingRouter({ maxRecordings: 8 })
  const callbackOrder = []
  const routed = router.register(recordingId, {
    onReleaseDevice: () => callbackOrder.push("router-release"),
    onTerminal: () => callbackOrder.push("router-terminal"),
  })

  const consumerOrder = []
  const consumer = createHeadlessTranscriptConsumer({
    recordingId,
    onReleaseDevice: () => consumerOrder.push("release"),
    onTerminal: () => consumerOrder.push("terminal"),
  })

  const wire = [
    { type: "ready", recordingId },
    {
      type: "transcript",
      recordingId,
      segmentId: "seg-0",
      revision: 1,
      text: "打开 Open Local...",
      isFinal: false,
      detectedLanguage: "zh-en",
    },
    // Mid-stream transport/PCM disconnect triggers terminal error event.
    { type: "error", code: "unknown", recordingId },
    // Racing late final arriving after disconnect must be rejected.
    {
      type: "transcript",
      recordingId,
      segmentId: "seg-0",
      revision: 2,
      text: "late racing final after disconnect",
      isFinal: true,
    },
  ]

  let interimBeforeDisconnect = ""
  let latePushResult = null
  for (let i = 0; i < wire.length; i++) {
    const ev = wire[i]
    router.push(ev)
    const res = consumer.push(ev)
    if (i === 1) interimBeforeDisconnect = consumer.interimText()
    if (i === 3) latePushResult = res
  }

  const replay = replayVoiceStreamEvents(wire, { recordingId })

  // Recovery: start a fresh recording with a new recordingId.
  const recoveryRecordingId = "rec-ts-fault-disconnect-recovery-2"
  let recoveryReleases = 0
  const recovery = createHeadlessTranscriptConsumer({
    recordingId: recoveryRecordingId,
    onReleaseDevice: () => {
      recoveryReleases++
    },
  })
  recovery.push({ type: "ready", recordingId: recoveryRecordingId })
  recovery.push({
    type: "transcript",
    recordingId: recoveryRecordingId,
    segmentId: "seg-0",
    revision: 1,
    text: "恢复录音成功 Open Local Voice Runtime",
    isFinal: true,
    detectedLanguage: "zh-en",
  })
  recovery.stop()

  const passed =
    interimBeforeDisconnect === "打开 Open Local..." &&
    consumer.state().status === "error" &&
    consumer.interimText() === "" &&
    consumer.confirmedText() === "" &&
    consumer.confirmedSegments().length === 0 &&
    latePushResult?.status === "ignored" &&
    latePushResult?.reason === "terminal" &&
    consumerOrder.length === 2 &&
    consumerOrder[0] === "release" &&
    consumerOrder[1] === "terminal" &&
    callbackOrder.length === 2 &&
    callbackOrder[0] === "router-release" &&
    callbackOrder[1] === "router-terminal" &&
    routed.state().deviceReleased === true &&
    router.stats().activeRecordings === 0 &&
    replay.status === "error" &&
    replay.confirmedText === "" &&
    recovery.state().status === "end" &&
    recoveryReleases === 1 &&
    recovery.confirmedText() === "恢复录音成功 Open Local Voice Runtime"

  return {
    scenario: "disconnect",
    passed,
    interimBeforeDisconnect,
    interimAfterDisconnect: consumer.interimText(),
    confirmedText: consumer.confirmedText(),
    confirmedSegments: consumer.confirmedSegments(),
    callbackOrder: consumerOrder,
    routerActiveRecordings: router.stats().activeRecordings,
    lateFinalRejection: latePushResult,
    wireReplay: replay,
    recovery: {
      recordingId: recoveryRecordingId,
      status: recovery.state().status,
      releaseCalls: recoveryReleases,
      confirmedText: recovery.confirmedText(),
      message: "Close failed transport and open a fresh recording session with a new recordingId.",
    },
  }
}

function runNoDeviceScenario() {
  const recordingId = "rec-ts-fault-no-device-1"
  const availableInputDevices = []
  const networkFallback = false

  const deviceCapability =
    availableInputDevices.length > 0
      ? { status: "available" }
      : { status: "unavailable", reason: "No audio input device detected on host" }
  const defaultProviderCapabilities = probeVoiceProviderCapabilities(null)

  const router = createRecordingRouter({ maxRecordings: 8 })
  const consumerOrder = []
  const consumer = createHeadlessTranscriptConsumer({
    recordingId,
    onReleaseDevice: () => consumerOrder.push("release"),
    onTerminal: () => consumerOrder.push("terminal"),
  })
  router.register(recordingId, { onReleaseDevice: () => {} })

  const wire = []
  if (deviceCapability.status !== "available") {
    const unsupportedError = { type: "error", code: "unsupported", recordingId }
    wire.push(unsupportedError)
    router.push(unsupportedError)
    consumer.push(unsupportedError)
  }

  const replay = replayVoiceStreamEvents(wire, { recordingId })

  // Recovery: once a local microphone is attached, re-probe and open a fresh recording.
  availableInputDevices.push("local-usb-mic-0")
  const recoveryRecordingId = "rec-ts-fault-no-device-recovery-2"
  const recovery = createHeadlessTranscriptConsumer({ recordingId: recoveryRecordingId })
  recovery.push({ type: "ready", recordingId: recoveryRecordingId })
  recovery.push({
    type: "transcript",
    recordingId: recoveryRecordingId,
    segmentId: "seg-0",
    revision: 1,
    text: "麦克风已就绪 local capture active",
    isFinal: true,
  })
  recovery.stop()

  const terminal = consumer.state().terminal
  const passed =
    deviceCapability.status === "unavailable" &&
    networkFallback === false &&
    terminal?.status === "error" &&
    terminal?.code === "unsupported" &&
    consumerOrder.length === 2 &&
    consumerOrder[0] === "release" &&
    consumerOrder[1] === "terminal" &&
    router.stats().activeRecordings === 0 &&
    consumer.confirmedText() === "" &&
    consumer.confirmedSegments().length === 0 &&
    replay.status === "error" &&
    replay.confirmedText === "" &&
    recovery.state().status === "end" &&
    recovery.confirmedText() === "麦克风已就绪 local capture active"

  return {
    scenario: "no-device",
    passed,
    deviceCapability,
    defaultProviderCapabilities,
    networkFallback,
    errorCode: terminal?.status === "error" ? terminal.code : null,
    callbackOrder: consumerOrder,
    routerActiveRecordings: router.stats().activeRecordings,
    confirmedText: consumer.confirmedText(),
    confirmedSegments: consumer.confirmedSegments(),
    wireReplay: replay,
    recovery: {
      recordingId: recoveryRecordingId,
      detectedDevices: availableInputDevices,
      status: recovery.state().status,
      confirmedText: recovery.confirmedText(),
      message: "Connect or enable a local audio input device and re-probe; never fall back to network ASR.",
    },
  }
}

function runPermissionDeniedScenario() {
  // Sub-case A: Host revokes microphone permission mid-stream via revoke().
  const recordingId = "rec-ts-fault-perm-1"
  const router = createRecordingRouter({ maxRecordings: 8 })
  const routed = router.register(recordingId, { onReleaseDevice: () => {} })

  const callbackOrder = []
  const consumer = createHeadlessTranscriptConsumer({
    recordingId,
    onReleaseDevice: () => callbackOrder.push("release"),
    onTerminal: () => callbackOrder.push("terminal"),
  })

  const readyEv = { type: "ready", recordingId }
  const interim1 = {
    type: "transcript",
    recordingId,
    segmentId: "seg-0",
    revision: 1,
    text: "打开 open local...",
    isFinal: false,
    detectedLanguage: "zh-en",
  }
  const interim2 = {
    type: "transcript",
    recordingId,
    segmentId: "seg-0",
    revision: 2,
    text: "打开 Open Local Voice Runtime",
    isFinal: false,
    detectedLanguage: "zh-en",
  }
  for (const ev of [readyEv, interim1, interim2]) {
    router.push(ev)
    consumer.push(ev)
  }

  const interimBeforeRevoke = consumer.interimText()
  const revokeTerminal = consumer.revoke("os-microphone-permission-denied")
  consumer.revoke("duplicate-revoke")
  routed.revoke("os-microphone-permission-denied")

  const lateFinal = {
    type: "transcript",
    recordingId,
    segmentId: "seg-0",
    revision: 3,
    text: "late racing final after revoke",
    isFinal: true,
  }
  const lateFinalResult = consumer.push(lateFinal)

  // Sub-case B: Wire error(code="permission-denied") also releases once and blocks late finals.
  const wireRecordingId = "rec-ts-fault-perm-wire-2"
  const wireOrder = []
  const wireConsumer = createHeadlessTranscriptConsumer({
    recordingId: wireRecordingId,
    onReleaseDevice: () => wireOrder.push("release"),
    onTerminal: () => wireOrder.push("terminal"),
  })
  const wireEvents = [
    { type: "ready", recordingId: wireRecordingId },
    {
      type: "transcript",
      recordingId: wireRecordingId,
      segmentId: "seg-0",
      revision: 1,
      text: "partial before wire permission-denied",
      isFinal: false,
    },
    { type: "error", code: "permission-denied", recordingId: wireRecordingId },
    {
      type: "transcript",
      recordingId: wireRecordingId,
      segmentId: "seg-0",
      revision: 2,
      text: "late racing final after wire permission-denied",
      isFinal: true,
    },
  ]
  for (const ev of wireEvents) wireConsumer.push(ev)
  const wireReplay = replayVoiceStreamEvents(wireEvents, { recordingId: wireRecordingId })

  // Recovery: user re-grants OS mic permission -> fresh session succeeds.
  const recoveryRecordingId = "rec-ts-fault-perm-recovery-3"
  const recovery = createHeadlessTranscriptConsumer({ recordingId: recoveryRecordingId })
  recovery.push({ type: "ready", recordingId: recoveryRecordingId })
  recovery.push({
    type: "transcript",
    recordingId: recoveryRecordingId,
    segmentId: "seg-0",
    revision: 1,
    text: "权限已恢复 local dictation resumed",
    isFinal: true,
  })
  recovery.stop()

  const passed =
    interimBeforeRevoke === "打开 Open Local Voice Runtime" &&
    revokeTerminal.status === "revoked" &&
    consumer.interimText() === "" &&
    consumer.confirmedText() === "" &&
    consumer.confirmedSegments().length === 0 &&
    lateFinalResult.status === "ignored" &&
    lateFinalResult.reason === "terminal" &&
    callbackOrder.length === 2 &&
    callbackOrder[0] === "release" &&
    callbackOrder[1] === "terminal" &&
    router.stats().activeRecordings === 0 &&
    wireConsumer.state().status === "error" &&
    wireConsumer.interimText() === "" &&
    wireConsumer.confirmedText() === "" &&
    wireOrder.length === 2 &&
    wireOrder[0] === "release" &&
    wireOrder[1] === "terminal" &&
    wireReplay.status === "error" &&
    wireReplay.confirmedText === "" &&
    wireReplay.rejectedCounts.terminal === 1 &&
    recovery.state().status === "end" &&
    recovery.confirmedText() === "权限已恢复 local dictation resumed"

  return {
    scenario: "permission-denied",
    passed,
    interimBeforeRevoke,
    interimAfterRevoke: consumer.interimText(),
    revokeStatus: revokeTerminal.status,
    callbackOrder,
    lateFinalRejection: lateFinalResult,
    routerActiveRecordings: router.stats().activeRecordings,
    confirmedText: consumer.confirmedText(),
    confirmedSegments: consumer.confirmedSegments(),
    wirePermissionDenied: {
      status: wireConsumer.state().status,
      callbackOrder: wireOrder,
      confirmedText: wireConsumer.confirmedText(),
      replay: wireReplay,
    },
    recovery: {
      recordingId: recoveryRecordingId,
      status: recovery.state().status,
      confirmedText: recovery.confirmedText(),
      message: "Ask user to re-grant OS microphone permission, then open a new session with a fresh recordingId.",
    },
  }
}

const SCENARIOS = {
  disconnect: runDisconnectScenario,
  "no-device": runNoDeviceScenario,
  "permission-denied": runPermissionDeniedScenario,
}

function usage() {
  console.error(
    [
      "Usage: node examples/fault_scenarios.mjs [options]",
      "",
      "Options:",
      "  --scenario <disconnect|no-device|permission-denied|all>  Scenario to run (default: all)",
      "  --json                                                   Emit structured JSON report",
      "  -h, --help                                               Show this help message",
    ].join("\n"),
  )
}

function parseArgs(argv) {
  const args = { scenario: "all", json: false, help: false }
  for (let i = 0; i < argv.length; i++) {
    const token = argv[i]
    if (token === "-h" || token === "--help") args.help = true
    else if (token === "--json") args.json = true
    else if (token === "--scenario") {
      if (i + 1 >= argv.length) throw new Error("--scenario requires a value")
      const value = argv[++i]
      if (value !== "all" && !(value in SCENARIOS)) {
        throw new Error(`Invalid --scenario: ${value}`)
      }
      args.scenario = value
    } else {
      throw new Error(`Unknown argument: ${token}`)
    }
  }
  return args
}

function main() {
  const args = parseArgs(process.argv.slice(2))
  if (args.help) {
    usage()
    process.exit(0)
  }

  const selected = args.scenario === "all" ? Object.keys(SCENARIOS) : [args.scenario]
  const results = {}
  for (const name of selected) {
    results[name] = SCENARIOS[name]()
  }
  const allPassed = Object.values(results).every((item) => item.passed)
  const report = {
    runtime: "typescript",
    scenario: args.scenario,
    allPassed,
    results,
  }

  if (args.json) {
    process.stdout.write(`${JSON.stringify(report, null, 2)}\n`)
  } else {
    for (const [name, item] of Object.entries(results)) {
      const label = item.passed ? "PASS" : "FAIL"
      console.log(
        `[${label}] ${name}: confirmed=${JSON.stringify(item.confirmedText)}, recovery=${item.recovery.status} (${JSON.stringify(item.recovery.confirmedText)})`,
      )
    }
  }
  process.exit(allPassed ? 0 : 1)
}

try {
  main()
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error))
  process.exit(2)
}
