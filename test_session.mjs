import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { setImmediate as turn, setTimeout as delay } from 'node:timers/promises'
import { inspect } from 'node:util'
import { createRecordingSession } from './dist/session.js'

const data = JSON.parse(readFileSync(new URL('./fixtures/session-parity.json', import.meta.url)))
const fix = [{ start: 0, end: 8, before: 'road map', after: 'roadmap', kind: 'spacing' }]
const review = { reviewer: () => fix }
const base = { recordingId: 'r', target: 'doc' }
const input = n => ({ type: 'input', recordingId: 'r', endSample: n * 160 })
const line = (segmentIndex, text = 'road map', isFinal = true) => ({
  type: 'transcript', recordingId: 'r', segmentIndex, startSample: segmentIndex * 160,
  endSample: (segmentIndex + 1) * 160, text, isFinal, revision: Number(isFinal), kind: 'speech',
})
const indexes = deliveries => deliveries.map(d => d.commit.segmentIndex)
const tuple = d => [d.commit.segmentIndex, d.target, d.displayText]

for (const c of data.cases) test(`session parity: ${c.id}`, async () => {
  const delivered = [], revised = [], views = {}, ids = {}, listeners = {}, statuses = []
  let answer = 'accept'
  const session = createRecordingSession({
    recordingId: c.recordingId, target: c.target, deliveredThrough: c.deliveredThrough,
    review: c.review ? review : undefined, deliverWhen: c.deliverWhen,
    onStatus: c.statuses ? s => {
      const pair = [s.state, s.undeliveredCount]
      const prev = statuses.at(-1)
      if (!prev || prev[0] !== pair[0] || prev[1] !== pair[1]) statuses.push(pair)
    } : undefined,
    deliver(d) {
      if (answer === 'throw') throw new Error('refusal')
      if (answer === 'refuse') return false
      delivered.push(tuple(d))
      return true
    },
    revise(d) { revised.push(tuple(d)); return true },
  })
  for (const step of c.steps) {
    const { view, index } = step
    switch (step.do) {
      case 'attach': {
        views[view] ??= []
        listeners[view] ??= u => {
          views[view].push([u.seq, u.kind])
          if (step.throws) throw new Error('closed')
        }
        ids[view] = session.attach(listeners[view]).viewId
        break
      }
      case 'detach': assert.equal(session.detach(ids[view]), step.expect); break
      case 'line': session.push(step.line); break
      case 'sink': answer = step.answer; break
      case 'retry': await session.retryUndelivered(); break
      case 'take': session.takeUndelivered(); break
      case 'lock': session.lock(index, 'edited'); break
      case 'undo': case 'redo': session[step.do](index); break
      case 'suspend': case 'resume': session[step.do](); break
      default: assert.fail('unknown fixture step')
    }
    await turn()
  }
  if (c.views) assert.deepEqual(views, c.views)
  assert.deepEqual(delivered, c.delivered)
  assert.deepEqual(revised, c.revised)
  assert.deepEqual(indexes(session.undelivered()), c.undelivered)
  const { level, target, ...status } = session.status()
  assert.deepEqual(status, c.status)
  assert.equal(target, c.target)
  if (c.statuses) {
    await turn()
    assert.deepEqual(statuses, c.statuses)
  }
  if (c.display) {
    assert.equal(session.attach(() => {}).snapshot.reviews[0].displayText, c.display)
    if (c.undelivered.length) assert.equal(session.undelivered()[0].displayText, c.display)
  }
  session.cancel()
})

test('level vectors, last 50 ms, idle decay and transitions without any view', async () => {
  const states = [], session = createRecordingSession({ ...base, onStatus: s => states.push(s) })
  for (const { peak, level } of data.levels) {
    for (const samples of [Int16Array.of(-peak), Float32Array.of(peak / 32768)]) {
      session.level(samples)
      assert.ok(Math.abs(session.status().level - level) < 1e-3)
    }
  }
  session.level(Int16Array.of(-32768, ...new Array(800).fill(0)))
  assert.equal(session.status().level, 0)
  session.push(input(1))
  session.level(Int16Array.of(-32768))
  session.level(new Int16Array(799))
  assert.equal(session.status().level, 1)
  await delay(300)
  assert.equal(session.status().level, 0)
  assert.ok(states.some(s => s.level === 1 && !s.attachedViews && s.elapsedMs === 10))
  session.suspend()
  session.level(Float32Array.of(1))
  assert.equal(session.status().level, 0)
  session.resume()
  session.level(Float32Array.of(1))
  session.cancel()
  assert.equal(session.status().level, 0)
  assert.equal(session.push(line(0)).reason, 'terminal')
  await turn()
  assert.deepEqual(states.slice(-3).map(s => s.state), ['suspended', 'recording', 'cancelled'])
})

test('snapshot and updates cannot mutate shared state; duplicate subscriptions share a cursor', async () => {
  const options = { ...base, deliver: () => false }, seen = []
  const session = createRecordingSession(options)
  options.target = 'other'
  session.push(input(1))
  session.push(JSON.stringify(line(0, 'word', false)))
  const listener = u => seen.push(u)
  const { snapshot, viewId } = session.attach(listener)
  assert.equal(snapshot.partial.text, 'word')
  const word = { text: 'word', startSample: 0, endSample: 160 }
  const result = session.push({ ...line(0), words: [word] })
  word.text = 'changed'
  const again = session.attach(listener)
  assert.equal(again.viewId, viewId)
  assert.equal(again.snapshot.partial, null)
  assert.equal(again.snapshot.commits.length, 1)
  assert.throws(() => { result.commits[0].words[0].text = 'changed' }, TypeError)
  await turn()
  assert.equal(seen[0].value, snapshot)
  assert.deepEqual(seen.map(u => [u.seq, u.kind]), [[1, 'snapshot'], [2, 'commit'], [3, 'delivery']])
  assert.ok(seen.every(u => u.target === 'doc'))
  assert.equal(session.undelivered()[0].commit.words[0].text, 'word')
  assert.equal(session.detach(viewId), true)
  assert.equal(session.detach(viewId), false)
  session.cancel()
})

test('ledger orders wire lines, honors an early end and skips gaps, silence and empty speech', async () => {
  const delivered = [], session = createRecordingSession({ ...base, deliver: d => { delivered.push(d); return true } })
  assert.equal(session.push({ ...input(4), recordingId: 'other' }).reason, 'recording-mismatch')
  assert.equal(session.push('not a line').reason, 'invalid')
  session.push(input(5))
  session.push({ type: 'end', recordingId: 'r', endSample: 800, state: 'completed', segments: 5 })
  session.push(line(4))
  session.push({ ...line(2), kind: 'silence' })
  session.push(line(3, ''))
  session.push({ ...line(1), type: 'gap', reason: 'lost' })
  assert.equal(session.push(line(0)).commits.length, 5)
  const end = await session.stop()
  assert.deepEqual(indexes(delivered), [0, 4])
  assert.equal(end.end.state, 'completed')
  assert.equal(end.commits.length, 5)
  assert.equal(end.commits[1].kind, 'gap')
  assert.equal(session.status().elapsedMs, 40)
})

test('1000+ randomized view changes during speech: exact cursors, samples, destination and retries', async () => {
  const delivered = [], active = new Map(), histories = [], count = 1200
  let seed = 101, offline = false, changes = 0
  const random = n => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed % n }
  const session = createRecordingSession({ ...base, deliver: async d => {
    if (offline) return false
    delivered.push(d)
    return true
  } })
  function attach(slot) {
    const events = []
    const listener = update => events.push(update)
    const sub = session.attach(listener)
    active.set(slot, { ...sub, listener })
    histories.push({ events, snapshot: sub.snapshot })
    changes++
  }
  for (let i = 0; i < count; i++) {
    session.push(input(i + 1))
    session.push(line(i, 'part', false))
    const slot = random(7), old = active.get(slot)
    if (!old) attach(slot)
    else if (random(3) === 0) {
      assert.equal(session.attach(old.listener).viewId, old.viewId)
      changes++
    } else {
      assert.equal(session.detach(old.viewId), true)
      assert.equal(session.detach(old.viewId), false)
      active.delete(slot)
      changes++
      if (random(2)) attach(slot)
    }
    offline = i >= 350 && i < 475
    if (i === 475) assert.equal(await session.retryUndelivered(), 0)
    session.push(line(i))
    assert.equal(session.push(line(i)).reason, 'stale-or-duplicate')
    await turn()
  }
  const snapshot = await session.stop()
  await turn()
  assert.ok(changes >= 1000)
  assert.equal(snapshot.state, 'completed')
  assert.equal(snapshot.commits.length, count)
  assert.deepEqual(indexes(delivered), Array.from({ length: count }, (_, i) => i))
  assert.ok(delivered.every(({ commit, target }, i) => target === 'doc' && commit.startSample === i * 160 && commit.endSample === (i + 1) * 160))
  for (const { events, snapshot } of histories) {
    assert.equal(events[0].value, snapshot)
    let index = snapshot.commits.length
    for (const [offset, event] of events.entries()) {
      assert.equal(event.seq, snapshot.seq + offset)
      assert.equal(event.target, 'doc')
      if (event.kind === 'commit') assert.equal(event.value.segmentIndex, index++)
    }
  }
})

test('a stalled view resynchronizes beyond 4096 updates; a rejected view is detached', async () => {
  const slow = Promise.withResolvers(), seen = [], session = createRecordingSession(base)
  session.attach(async u => { seen.push(u); await slow.promise })
  session.attach(async () => { throw new Error('rejected') })
  session.push(input(1))
  await turn()
  for (let revision = 0; revision < 4100; revision++) session.push({ ...line(0, 'part', false), revision })
  assert.equal(session.status().attachedViews, 1)
  assert.equal(session.stats().viewErrors, 1)
  slow.resolve()
  await turn()
  assert.deepEqual(seen.map(u => [u.seq, u.kind]), [[0, 'snapshot'], [4100, 'snapshot']])
  assert.equal(seen[1].value.partial.revision, 4099)
  session.push({ ...line(0), revision: 4100 })
  await session.stop()
  await turn()
  assert.equal(seen[2].kind, 'commit')
})

test('stop during a partial waits for the late wire final and a review; a hanging view cannot block either', async () => {
  const pending = Promise.withResolvers(), delivered = []
  const session = createRecordingSession({ ...base, review: { reviewer: () => pending.promise },
    deliverWhen: 'reviewed', deliver: d => { delivered.push(d); return true } })
  session.push(input(1))
  session.push(line(0, 'part', false))
  const stopping = session.stop(2000)
  session.attach(() => new Promise(() => {}))
  await turn()
  assert.equal(session.push(line(0)).status, 'accepted')
  await turn()
  assert.deepEqual(delivered, [])
  pending.resolve(fix)
  const snapshot = await stopping
  assert.equal(snapshot.state, 'completed')
  assert.deepEqual(delivered.map(tuple), [[0, 'doc', 'roadmap']])
})

test('stop from a snapshot during a hung delivery preserves every outstanding commit for handoff', async () => {
  const slow = Promise.withResolvers(), calls = [], stopped = Promise.withResolvers()
  const session = createRecordingSession({ ...base, deliver: d => { calls.push(d); return slow.promise } })
  session.push(input(3))
  for (let i = 0; i < 3; i++) session.push(line(i))
  session.attach(u => { if (u.kind === 'snapshot') stopped.resolve(session.stop(20)) })
  const snapshot = await stopped.promise
  assert.deepEqual(indexes(calls), [0])
  assert.deepEqual(snapshot.undelivered, [0, 1, 2])
  assert.deepEqual(indexes(session.takeUndelivered()), [0, 1, 2])
  slow.resolve(false)
  await turn()
  assert.equal(await session.retryUndelivered(), 0)
  assert.deepEqual(indexes(calls), [0])
})

test('wire end drains in order and a later explicit stop still imposes its deadline', async () => {
  const events = [], pending = Promise.withResolvers()
  const session = createRecordingSession({ ...base, deliver: () => pending.promise })
  session.attach(u => events.push(u.kind))
  session.push(input(1))
  session.push(line(0))
  session.push({ type: 'end', recordingId: 'r', state: 'completed', endSample: 160, segments: 1 })
  assert.equal(session.status().state, 'finishing')
  await turn()
  const snapshot = await session.stop(20)
  pending.resolve(true)
  await turn()
  assert.equal(snapshot.state, 'completed')
  assert.deepEqual(indexes(session.undelivered()), [0])
  assert.deepEqual(events, ['snapshot', 'commit', 'state', 'delivery', 'end'])
})

test('cancellation drops partials and aborts pending reviews without losing their stored commits', async () => {
  const events = [], pending = Promise.withResolvers(), calls = []
  const session = createRecordingSession({ ...base, review: { reviewer: () => pending.promise }, deliverWhen: 'reviewed',
    deliver: d => { calls.push(d); return true } })
  session.attach(u => events.push(u.kind))
  session.push(input(2))
  session.push(line(0))
  session.push(line(1, 'part', false))
  await turn()
  const stopping = session.stop(1000)
  session.cancel()
  pending.resolve(fix)
  const snapshot = await stopping
  await turn()
  assert.equal(snapshot.partial, null)
  assert.equal(snapshot.state, 'cancelled')
  assert.deepEqual(snapshot.undelivered, [0])
  assert.deepEqual(calls, [])
  assert.equal(events.at(-1), 'end')
})

test('reviewed mode delivers in index order, including timed out or locked reviews', async () => {
  const delivered = [], calls = []
  const session = createRecordingSession({ ...base, deliverWhen: 'reviewed',
    review: { timeoutMs: 30, reviewer: ({ text }) => { calls.push(text); return text === 'late' ? new Promise(() => {}) : fix } },
    deliver: d => { delivered.push(tuple(d)); return true } })
  session.push(input(3))
  session.push(line(0, 'late'))
  session.push(line(1))
  await turn()
  assert.deepEqual(delivered, [])
  session.lock(2, 'sent')
  session.push(line(2))
  const snapshot = await session.stop()
  assert.equal(snapshot.reviews[0].error, 'review-timeout')
  assert.deepEqual(calls, ['late', 'road map'])
  assert.deepEqual(delivered, [[0, 'doc', 'late'], [1, 'doc', 'roadmap'], [2, 'doc', 'road map']])
})

test('a global lock covers both pending and future reviews, never cancels delivery', async () => {
  let asked = 0
  const received = [], session = createRecordingSession({ ...base, deliverWhen: 'reviewed',
    review: { reviewer: () => { asked++; return new Promise(() => {}) } },
    deliver: d => { received.push(d); return true } })
  session.push(input(2))
  session.push(line(0))
  await turn()
  session.lock(null, 'left')
  session.push(line(1))
  const snapshot = await session.stop()
  assert.equal(asked, 1)
  assert.equal(session.stats().lockLeft, 1)
  assert.equal(snapshot.reviews.every(r => r.state === 'skipped'), true)
  assert.deepEqual(indexes(received), [0, 1])
})

test('refused replacements are counted, not reinserted or retried; edits during delivery are serialized', async () => {
  const pending = Promise.withResolvers(), events = []
  const session = createRecordingSession({ ...base, review,
    deliver: d => { events.push(tuple(d)); return pending.promise },
    revise: async d => { events.push(tuple(d)); throw new Error('declined') } })
  session.push(input(1))
  session.push(line(0))
  await turn()
  assert.deepEqual(events, [[0, 'doc', 'road map']])
  pending.resolve(true)
  await session.stop()
  assert.deepEqual(events, [[0, 'doc', 'road map'], [0, 'doc', 'roadmap']])
  assert.equal(session.stats().reviseErrors, 1)
  assert.equal(await session.retryUndelivered(), 0)
})

test('a locked review settling synchronously cannot split a batch of late finals during stop', async () => {
  const session = createRecordingSession({ ...base, review })
  session.lock(0, 'edited')
  session.push(input(2))
  session.push(line(1))
  const stopping = session.stop(1000)
  session.push(line(0))
  const snapshot = await stopping
  assert.equal(snapshot.commits.length, 2)
  assert.deepEqual(snapshot.reviews.map(r => r.state), ['skipped', 'reviewed'])
  assert.equal(session.status().state, 'completed')
})

test('undo and redo in a single turn never coalesce or insert twice', async () => {
  const events = [], session = createRecordingSession({ ...base, review,
    deliver: d => { events.push(d.displayText); return true },
    revise: d => { events.push(d.displayText); return true } })
  session.push(input(1))
  session.push(line(0))
  await turn()
  session.undo(0)
  session.redo(0)
  await session.stop()
  assert.deepEqual(events, ['road map', 'roadmap', 'road map', 'roadmap'])
  assert.equal(session.stats().delivered, 1)
  assert.equal(session.stats().revised, 3)
})

test('an in-flight retry stays undelivered until acknowledged; new commits cannot pass it', async () => {
  const pending = Promise.withResolvers(), calls = []
  const session = createRecordingSession({ ...base, deliver(d) {
    calls.push(d.commit.segmentIndex)
    return calls.length === 1 ? false : pending.promise
  } })
  session.push(input(2))
  session.push(line(0))
  await turn()
  const retry = session.retryUndelivered()
  await turn()
  session.push(line(1))
  assert.deepEqual(indexes(session.undelivered()), [0, 1])
  pending.resolve(true)
  assert.equal(await retry, 0)
  assert.deepEqual(calls, [0, 0, 1])
  await session.stop()
})

test('stats, wire problems, thrown errors and inspected session expose no private strings', async () => {
  const secret = 'private/path/word', throws = () => { throw new Error(secret) }
  for (const target of ['', secret.repeat(50), '界'.repeat(171), '\ud800']) {
    assert.throws(() => createRecordingSession({ ...base, target }), e => !e.message.includes(secret))
  }
  const session = createRecordingSession({ ...base, target: secret, deliver: throws, onStatus: throws, review: { reviewer: throws } })
  session.attach(throws)
  session.push(input(1))
  session.push({ type: 'error', recordingId: 'r', reason: secret, retryHint: secret, recoverable: true })
  const { snapshot } = session.attach(() => {})
  assert.equal(snapshot.state, 'recoverable')
  assert.ok(snapshot.problem)
  assert.equal(JSON.stringify(snapshot.problem).includes(secret), false)
  session.resume()
  session.push(line(0, secret))
  await session.stop()
  assert.equal(inspect([session, snapshot, session.status(), ...session.undelivered()]).includes(secret), false)
  assert.equal(JSON.stringify(session.stats()).includes(secret), false)
  assert.equal(Object.values(session.stats()).every(Number.isFinite), true)
  assert.equal(session.stats().viewErrors, 1)
})

test('long outage with an attached view keeps delivery updates bounded and reports onStatus', async () => {
  const seen = [], statuses = []
  const session = createRecordingSession({
    ...base,
    deliver: () => false,
    onStatus: s => statuses.push([s.state, s.undeliveredCount]),
  })
  session.attach(u => seen.push(u))
  session.push(input(5000))
  for (let i = 0; i < 5000; i++) session.push(line(i, 'x'))
  await turn()
  assert.equal(session.status().undeliveredCount, 5000)
  assert.equal(statuses.at(-1)[1], 5000)
  assert.equal(seen.at(-1).kind, 'delivery')
  assert.equal(seen.at(-1).value.length, 5000)
  assert.equal(session.takeUndelivered().length, 5000)
  await turn()
  assert.equal(statuses.at(-1)[1], 0)
  session.cancel()
})
