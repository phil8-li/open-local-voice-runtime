#!/usr/bin/env node
// End-to-end offline voice runtime example in Node/ESM with zero model and zero network.
//   node examples/full_flow.mjs --demo    # Fast deterministic run
//   node examples/full_flow.mjs           # Real-paced demonstration (~2 s)
//   node examples/full_flow.mjs --json    # Structured JSON summary (zero local paths)
//
// Demonstrates: uninterrupted RecordingSession across view detach/reattach & screen switch,
// 0..1 audio level, fixed target delivery, explicit stop, automatic review + byte-exact undo/redo,
// 2-recording personal term promotion, speaking again with learned phrases, and clean eraseAll().

async function loadRuntime(subpath, distFile) {
  try {
    return await import(`@phil8-li/open-local-voice-runtime${subpath}`)
  } catch {
    return await import(new URL(`../dist/${distFile}`, import.meta.url))
  }
}

const { createRecordingSession } = await loadRuntime("/session", "session.js")
const { createTermProfile } = await loadRuntime("/profile", "profile.js")
const { glossaryReviewer } = await loadRuntime("/review", "review.js")

const TARGET_DOC = "notes-doc-1"
const OTHER_DOC = "notes-doc-2"
const RATE = 16000

const args = new Set(process.argv.slice(2))
for (const arg of args) {
  if (!["--demo", "--json"].includes(arg)) {
    console.error("Usage: full_flow.mjs [--demo] [--json]")
    process.exit(2)
  }
}
const demo = args.has("--demo") || args.has("--json")
const emitJson = args.has("--json")
const log = (stage, msg) => {
  if (!emitJson) console.log(`[${stage.padEnd(8)}] ${msg}`)
}
const pause = (ms) => (demo ? Promise.resolve() : new Promise((r) => setTimeout(r, ms)))

function makeSamples(peak) {
  const arr = new Int16Array(512)
  for (let i = 0; i < arr.length; i++) arr[i] = Math.round(peak * Math.sin((2 * Math.PI * 240 * i) / RATE))
  return arr
}

// Stage 1: Uninterrupted session + view switch + 0..1 level + explicit stop + review/undo
const delivered = []
const revised = []
const statuses = []
const view1Updates = []
const view2Updates = []

const initialTerms = [{ source: "alpha beta", target: "AlphaBeta", kind: "homophone" }]
const session1 = createRecordingSession({
  recordingId: "rec-1",
  target: TARGET_DOC,
  deliver(item) {
    delivered.push({ recordingId: item.recordingId, index: item.commit.segmentIndex, target: item.target, text: item.displayText })
    return true
  },
  deliverWhen: "committed",
  revise(item) {
    revised.push({ recordingId: item.recordingId, index: item.commit.segmentIndex, target: item.target, text: item.displayText })
    return true
  },
  onStatus(status) {
    statuses.push(status)
  },
  review: {
    reviewer: glossaryReviewer(initialTerms),
    timeoutMs: 1500,
    terms: initialTerms,
  },
})

const { snapshot: snap1, viewId: view1Id } = session1.attach((u) => view1Updates.push(u))
session1.level(makeSamples(9000))
session1.push({ type: "input", recordingId: "rec-1", endSample: 8000 })
session1.push({
  type: "transcript",
  recordingId: "rec-1",
  segmentIndex: 0,
  revision: 1,
  startSample: 0,
  endSample: 8000,
  text: "we deployed the alpha",
  isFinal: false,
})
await pause(150)
// Flush microtasks so view-1 observes the live partial before detaching
await new Promise((r) => setTimeout(r, 5))
const peakLevel = Math.max(session1.status().level, ...statuses.map((s) => s.level))
const view1PartialCount = view1Updates.filter((u) => u.kind === "partial").length
log("session", `view-1 attached seq=${snap1.seq} partial_updates=${view1PartialCount} peak_level=${peakLevel.toFixed(2)}`)

// Detach view-1 (0 views attached) & simulate user opening another screen while speech continues
session1.detach(view1Id)
const headlessStatus = session1.status()
log("headless", `switched UI to ${OTHER_DOC}; target=${headlessStatus.target} state=${headlessStatus.state} attached_views=${headlessStatus.attachedViews}`)

// Utterance 0 finishes while headless (0 views)
session1.push({ type: "input", recordingId: "rec-1", endSample: 16000 })
session1.push({
  type: "transcript",
  recordingId: "rec-1",
  segmentIndex: 0,
  revision: 2,
  startSample: 0,
  endSample: 16000,
  text: "we deployed the alpha beta cluster after local checks",
  isFinal: true,
  kind: "speech",
})
await pause(150)

// Utterance 1 starts while headless, then view-2 attaches late
session1.push({ type: "input", recordingId: "rec-1", endSample: 24000 })
session1.push({
  type: "transcript",
  recordingId: "rec-1",
  segmentIndex: 1,
  revision: 1,
  startSample: 16000,
  endSample: 24000,
  text: "check delta echo",
  isFinal: false,
})
const { snapshot: snap2, viewId: view2Id } = session1.attach((u) => view2Updates.push(u))
log("reattach", `view-2 attached late at seq=${snap2.seq} existing_commits=${snap2.commits.length} target=${snap2.target}`)

// Explicit stop finalizes utterance 1 and completes the wire
session1.push({ type: "input", recordingId: "rec-1", endSample: 32000 })
session1.push({
  type: "transcript",
  recordingId: "rec-1",
  segmentIndex: 1,
  revision: 2,
  startSample: 16000,
  endSample: 32000,
  text: "check delta echo pipeline logs before shipping",
  isFinal: true,
  kind: "speech",
})
session1.push({ type: "end", recordingId: "rec-1", state: "completed", endSample: 32000, segments: 2, gaps: 0 })
const endSnap1 = await session1.stop(1500)
session1.detach(view2Id)
log("stop", `explicit stop state=${endSnap1.state} commits=${endSnap1.commits.length}`)

// Review + byte-exact one-step undo/redo
const reviewed0 = endSnap1.reviews.find((r) => r.utteranceId === "0")
const undone0 = session1.undo(0)
const redone0 = session1.redo(0)
log("review", `raw=${JSON.stringify(reviewed0?.rawText)} -> reviewed=${JSON.stringify(reviewed0?.displayText)}`)
log("undo", `after undo=${JSON.stringify(undone0.displayText)} (exact_raw=${undone0.displayText === reviewed0?.rawText})`)

const view2Seqs = view2Updates.map((u) => u.seq)
const view2Monotonic = view2Seqs.every((s, idx) => idx === 0 || view2Seqs[idx - 1] < s)
const allTargetsFixed =
  delivered.every((d) => d.target === TARGET_DOC) &&
  [...view1Updates, ...view2Updates].every((u) => u.target === TARGET_DOC)

// Stage 2: Personal term learning across 2 separate recordings (D1-D5)
const profile = createTermProfile("demo-profile")
const now = 1_700_000_000_000
const learn1 = profile.learn(
  "rec-1",
  "check delta echo pipeline logs before shipping",
  "check DeltaEcho pipeline logs before shipping",
  { now },
)
const phrasesAfter1 = profile.phrases({ context: "pipeline", now: now + 100 })
const learn2 = profile.learn(
  "rec-2",
  "restart delta echo worker pool after release",
  "restart DeltaEcho worker pool after release",
  { now: now + 2000 },
)
const phrasesAfter2 = profile.phrases({ context: "pipeline", now: now + 2100 })
const profileReviewTerms = profile.reviewTerms()
log("profile", `rec-1=${JSON.stringify(learn1)} phrases=${JSON.stringify(phrasesAfter1)} -> rec-2=${JSON.stringify(learn2)} phrases=${JSON.stringify(phrasesAfter2)}`)

// Stage 3: Recording 3 with learned phrases + review terms
const deliveredRec3 = []
const session3 = createRecordingSession({
  recordingId: "rec-3",
  target: TARGET_DOC,
  deliver(item) {
    deliveredRec3.push({ index: item.commit.segmentIndex, target: item.target, text: item.displayText })
    return true
  },
  review: {
    reviewer: glossaryReviewer(profileReviewTerms),
    timeoutMs: 1500,
    terms: profileReviewTerms,
  },
})
// Producer receives profile.phrases({ context: "pipeline", now }) -> recognizes DeltaEcho on first try
const rec3Spoken = phrasesAfter2.includes("DeltaEcho")
  ? "verify DeltaEcho pipeline metrics after startup"
  : "verify delta echo pipeline metrics after startup"
session3.push({ type: "input", recordingId: "rec-3", endSample: 16000 })
session3.push({
  type: "transcript",
  recordingId: "rec-3",
  segmentIndex: 0,
  revision: 1,
  startSample: 0,
  endSample: 16000,
  text: rec3Spoken,
  isFinal: true,
  kind: "speech",
})
session3.push({ type: "end", recordingId: "rec-3", state: "completed", endSample: 16000, segments: 1, gaps: 0 })
const endSnap3 = await session3.stop(1500)
const rec3Text = deliveredRec3[0]?.text ?? ""
log("rec-3", `spoken with learned profile -> ${JSON.stringify(rec3Text)} (state=${endSnap3.state})`)

// Stage 4: Plain-data export & eraseAll (D5/D6)
const exportedObj = JSON.parse(profile.export())
profile.eraseAll()
const erasedCount = profile.list().length
log("erase", `exported_terms=${exportedObj.terms.length} after_erase_all=${erasedCount}`)

const summary = {
  session: {
    target: TARGET_DOC,
    switchedScreen: OTHER_DOC,
    allTargetsFixed,
    view1PartialCount,
    peakLevel: Number(peakLevel.toFixed(4)),
    headlessAttachedViews: headlessStatus.attachedViews,
    headlessState: headlessStatus.state,
    view2InitialCommits: snap2.commits.length,
    view2MonotonicSeqs: view2Monotonic,
    rec1SpeechCommits: endSnap1.commits.filter((c) => c.kind === "speech").map((c) => c.text),
    deliveredCount: delivered.length,
    deliveredTexts: delivered.map((d) => d.text),
    revisedTexts: revised.map((r) => r.text),
    stopState: endSnap1.state,
  },
  review: {
    rawText: reviewed0?.rawText ?? "",
    reviewedText: reviewed0?.displayText ?? "",
    undoneText: undone0.displayText,
    redoneText: redone0.displayText,
    undoRestoredExactRaw: undone0.displayText === reviewed0?.rawText,
  },
  profile: {
    learnRec1: learn1,
    phrasesAfterRec1: phrasesAfter1,
    learnRec2: learn2,
    phrasesAfterRec2: phrasesAfter2,
    reviewTermsCount: profileReviewTerms.length,
    rec3RecognizedText: rec3Text,
    rec3ContainsLearnedTerm: rec3Text.includes("DeltaEcho"),
    exportedTermsCount: exportedObj.terms.length,
    termsAfterEraseAll: erasedCount,
  },
}

if (emitJson) console.log(JSON.stringify(summary, null, 2))
