// Personal terms profile and display hints in TypeScript: shared parity fixture + async store + budgets.
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { test } from "node:test"
import {
  MAX_PHRASES,
  MAX_PHRASE_CHARS,
  MAX_PROFILE_TERMS,
  areSimilarSounding,
  createTermProfile,
  openTermProfile,
  soundKey,
} from "./dist/profile.js"
import { glossaryReviewer, validateReview } from "./dist/review.js"

const fixture = JSON.parse(readFileSync(join(import.meta.dirname, "fixtures", "profile-parity.json"), "utf8"))

test("sound gate vectors match Python parity fixture", () => {
  for (const item of fixture.similar) {
    assert.deepEqual([soundKey(item.source), soundKey(item.target)], item.keys, `${item.source} -> ${item.target}`)
    assert.equal(areSimilarSounding(item.source, item.target), item.accepted, `${item.source} -> ${item.target}`)
  }
})

test("shared profile lifecycle cases match Python parity fixture", () => {
  for (const c of fixture.cases) {
    const profile = createTermProfile(c.profileId)
    for (const step of c.steps) {
      if (step.do === "learn") {
        assert.deepEqual(
          profile.learn(step.recordingId, step.recognized, step.edited, { now: step.now }),
          step.returns,
          c.id,
        )
      } else if (step.do === "add") {
        profile.add(step.target, step.source ?? null, { now: step.now })
      } else if (step.do === "remove") {
        profile.remove(step.target, step.source ?? null)
      } else if (step.do === "undo") {
        const res = profile.undo(step.source, step.target)
        assert.ok(res !== null, c.id)
        assert.equal(res.status, step.expectStatus, c.id)
        assert.equal(res.confirmations, step.expectConfirmations, c.id)
        assert.equal(res.undone, step.expectUndone, c.id)
      } else if (step.do === "seen") {
        profile.seen(step.text)
      } else if (step.do === "phrases") {
        assert.deepEqual(profile.phrases({ context: step.context ?? "", now: step.now }), step.returns, c.id)
      } else if (step.do === "observeFormat") {
        profile.observeFormat(step.recordingId, step.key, step.value)
      } else if (step.do === "eraseAll") {
        profile.eraseAll()
      } else {
        assert.fail(`Unknown step: ${step.do}`)
      }
    }

    if (c.export) assert.deepEqual(JSON.parse(profile.export()), c.export, c.id)
    if (c.phrases) {
      assert.deepEqual(
        profile.phrases({ context: c.phrases.context, now: c.phrases.now }),
        c.phrases.returns,
        c.id,
      )
    }
    if (c.reviewTerms) {
      assert.deepEqual(profile.reviewTerms().map((t) => [t.source, t.target]), c.reviewTerms, c.id)
    }
    if (c.evidenceTargets) {
      assert.deepEqual(profile.evidenceTerms().map((t) => t.target), c.evidenceTargets, c.id)
    }
    if (c.displayHints) {
      assert.deepEqual(profile.displayHints(), c.displayHints, c.id)
    }
  }
})

test("phrases cap at 64 items and 1024 code points, skipping oversized entries", () => {
  const p = createTermProfile("ts-budget")
  for (let i = 0; i < 70; i++) p.add(`Term${String(i).padStart(3, "0")}`, null, { now: 100 + i })
  const out = p.phrases({ now: 500 })
  assert.equal(out.length, MAX_PHRASES)
  assert.equal(out[0], "Term069")

  const p2 = createTermProfile("ts-chars")
  p2.add("Tiny", null, { now: 1 })
  for (let i = 0; i < 20; i++) p2.add(`LongTermName${String(i).padStart(2, "0")}${"x".repeat(46)}`, null, { now: 100 + i })
  const out2 = p2.phrases({ now: 500 })
  assert.ok(out2.includes("Tiny"))
  assert.equal(out2.reduce((n, s) => n + [...s].length, 0), MAX_PHRASE_CHARS)
})

test("async ProfileStore saves in order and eraseAll removes stored state", async () => {
  const db = new Map()
  const events = []
  const store = {
    async load(id) {
      await new Promise((r) => setTimeout(r, 5))
      return db.get(id) ?? null
    },
    async save(id, data) {
      await new Promise((r) => setTimeout(r, 5))
      events.push(`save:${id}:${JSON.parse(data).terms.length}`)
      db.set(id, data)
    },
    async erase(id) {
      await new Promise((r) => setTimeout(r, 5))
      events.push(`erase:${id}`)
      db.delete(id)
    },
  }

  const p = await openTermProfile("async-user", store)
  p.add("AlphaBeta", "alpha beta", { now: 100 })
  p.add("DeltaEcho", "delta echo", { now: 200 })
  p.observeFormat("r1", "numberStyle", "digits")
  p.observeFormat("r2", "numberStyle", "digits")
  await p.flush()
  assert.ok(db.has("async-user"))

  // Reload into fresh profile via openTermProfile
  const p2 = await openTermProfile("async-user", store)
  assert.deepEqual(p2.phrases({ now: 300 }), ["DeltaEcho", "AlphaBeta"])
  assert.equal(p2.displayHints().numberStyle, "digits")

  // Profile isolation: another profile ID starts clean and rejects foreign import
  const other = await openTermProfile("other-user", store)
  assert.deepEqual(other.list(), [])
  assert.throws(() => other.import(p2.export()))

  // Erase leaves nothing in memory or store
  p2.eraseAll()
  await p2.flush()
  assert.equal(db.has("async-user"), false)
  const p3 = await openTermProfile("async-user", store)
  assert.deepEqual(p3.list(), [])
  assert.equal(p3.displayHints().numberStyle, null)
  assert.deepEqual(events.slice(-1), ["erase:async-user"])
})

test("reviewTerms integrates cleanly with glossaryReviewer without damaging ordinary words", () => {
  const p = createTermProfile("rev-ts")
  p.learn("r1", "deploy alpha beta cluster", "deploy AlphaBeta cluster", { now: 10 })
  p.learn("r2", "check alpha beta node", "check AlphaBeta node", { now: 20 })
  p.learn("r1", "open the fail carefully", "open the file carefully", { now: 30 })
  p.learn("r2", "save the fail carefully", "save the file carefully", { now: 40 })

  const reviewer = glossaryReviewer(p.reviewTerms())
  const text = "the build will fail on alpha beta"
  const out = validateReview(text, reviewer({ text }, new AbortController().signal))
  assert.equal(out.text, "the build will fail on AlphaBeta")
})

test("max 1000 terms cap never evicts active terms and trackContext=false scrubs context on reload/import", async () => {
  const db = new Map()
  const store = {
    async load(id) { return db.get(id) ?? null },
    async save(id, data) { db.set(id, data) },
    async erase(id) { db.delete(id) },
  }
  const pOn = await openTermProfile("cap-ts", store, { trackContext: true })
  pOn.learn("r1", "deploy alpha beta cluster", "deploy AlphaBeta cluster", { now: 10 })
  pOn.learn("r2", "check alpha beta logs", "check AlphaBeta logs", { now: 20 })
  await pOn.flush()
  assert.ok(pOn.list()[0].context.length > 0)

  // Reload with trackContext=false scrubs context in memory AND on store
  const p = await openTermProfile("cap-ts", store, { trackContext: false })
  await p.flush()
  assert.deepEqual(p.list()[0].context, [])
  assert.deepEqual(JSON.parse(db.get("cap-ts")).terms[0].context, [])

  // Multi-word sentence as context item rejected on import
  const bad = JSON.parse(pOn.export())
  bad.terms[0].context = ["a whole sentence"]
  assert.throws(() => p.import(JSON.stringify(bad), { replace: true }))

  // Stale 'always' import after seen() stays 'evidence'
  const pSeen = createTermProfile("seen-reimport")
  pSeen.add("RoadMap", "road map", { now: 100 })
  const stale = pSeen.export()
  pSeen.seen("we discussed the road map today")
  assert.equal(pSeen.list()[0].mode, "evidence")
  pSeen.import(stale, { replace: true })
  assert.equal(pSeen.list()[0].mode, "evidence")
  assert.deepEqual(pSeen.reviewTerms(), [])

  // Hidden / surrogate characters rejected identically to Python
  for (const badTarget of ["RoadMap\u200b", "RoadMap\ufeff", "RoadMap\ud800"]) {
    assert.equal(areSimilarSounding("road map", badTarget), false)
    assert.deepEqual(pSeen.learn("r1", "road map", badTarget, { now: 200 }), ["protected"])
    assert.throws(() => pSeen.add(badTarget, null, { now: 200 }))
  }

  for (let i = 0; i < MAX_PROFILE_TERMS - 1; i++) p.add(`Item${i}`, null, { now: 100 + i })
  assert.deepEqual(p.learn("r1", "run delta echo now", "run DeltaEcho now", { now: 5000 }), ["full"])
  assert.equal(p.list().length, MAX_PROFILE_TERMS)
})

test("failed async store.save does not poison queue and eraseAll still calls store.erase", async () => {
  let erased = false
  let saveCalls = 0
  const store = {
    async load() { return null },
    async save() {
      saveCalls++
      throw new Error("/secret/local/path/disk-full")
    },
    async erase() { erased = true },
  }
  const p = await openTermProfile("err-recovery", store)
  p.add("AlphaBeta", "alpha beta", { now: 100 })
  await assert.rejects(() => p.flush(), (err) => {
    assert.ok(err instanceof Error)
    assert.ok(!err.message.includes("/secret/local/path"))
    return true
  })
  assert.equal(saveCalls, 1)

  // Synchronous createTermProfile rejects async store.load so mutations cannot race initialization
  assert.throws(() => createTermProfile("async-race", { store }), /openTermProfile/)

  // Queue must recover cleanly so eraseAll ALWAYS runs store.erase!
  p.eraseAll()
  await p.flush()
  assert.equal(erased, true)
})
