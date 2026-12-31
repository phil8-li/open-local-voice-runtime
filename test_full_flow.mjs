// Tests for examples/full_flow.mjs: full-flow invariants, target immutability, review/undo, and 2-recording profile.
import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { join } from "node:path"
import { test } from "node:test"

const root = import.meta.dirname
const example = join(root, "examples", "full_flow.mjs")

test("examples/full_flow.mjs --demo prints every stage cleanly", () => {
  const out = execFileSync(process.execPath, [example, "--demo"], { cwd: root, encoding: "utf8" })
  for (const stage of ["[session ]", "[headless]", "[reattach]", "[stop    ]", "[review  ]", "[undo    ]", "[profile ]", "[rec-3   ]", "[erase   ]"]) {
    assert.ok(out.includes(stage), `missing stage ${stage}`)
  }
  assert.ok(out.includes("AlphaBeta"))
  assert.ok(out.includes("DeltaEcho"))
  assert.ok(out.includes("exact_raw=true"))
})

test("examples/full_flow.mjs --json satisfies all full-flow invariants with zero local paths", () => {
  const raw = execFileSync(process.execPath, [example, "--json"], { cwd: root, encoding: "utf8" })
  assert.ok(!raw.includes(root))
  const data = JSON.parse(raw)

  assert.equal(data.session.target, "notes-doc-1")
  assert.equal(data.session.switchedScreen, "notes-doc-2")
  assert.equal(data.session.allTargetsFixed, true)
  assert.ok(data.session.view1PartialCount >= 1)
  assert.ok(data.session.peakLevel > 0 && data.session.peakLevel <= 1)
  assert.equal(data.session.headlessAttachedViews, 0)
  assert.equal(data.session.headlessState, "recording")
  assert.equal(data.session.view2InitialCommits, 1)
  assert.equal(data.session.view2MonotonicSeqs, true)
  assert.equal(data.session.deliveredCount, 2)
  assert.deepEqual(data.session.rec1SpeechCommits, [
    "we deployed the alpha beta cluster after local checks",
    "check delta echo pipeline logs before shipping",
  ])
  assert.equal(data.session.stopState, "completed")

  assert.equal(data.review.rawText, "we deployed the alpha beta cluster after local checks")
  assert.equal(data.review.reviewedText, "we deployed the AlphaBeta cluster after local checks")
  assert.equal(data.review.undoneText, "we deployed the alpha beta cluster after local checks")
  assert.equal(data.review.redoneText, "we deployed the AlphaBeta cluster after local checks")
  assert.equal(data.review.undoRestoredExactRaw, true)

  assert.deepEqual(data.profile.learnRec1, ["learned"])
  assert.deepEqual(data.profile.phrasesAfterRec1, [])
  assert.deepEqual(data.profile.learnRec2, ["promoted"])
  assert.ok(data.profile.phrasesAfterRec2.includes("DeltaEcho"))
  assert.ok(data.profile.reviewTermsCount >= 1)
  assert.equal(data.profile.rec3RecognizedText, "verify DeltaEcho pipeline metrics after startup")
  assert.equal(data.profile.rec3ContainsLearnedTerm, true)
  assert.equal(data.profile.exportedTermsCount, 1)
  assert.equal(data.profile.termsAfterEraseAll, 0)
})
