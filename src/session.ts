/** A host-owned recording. Views can come and go without owning the producer or destination. */
import {
  createLongAudioSession, VOICE_STREAM_MAX_LANGUAGE_LENGTH, VOICE_STREAM_MAX_WIRE_BYTES,
  type LongAudioEndEvent, type LongAudioError, type LongAudioProgress, type LongAudioPushResult, type LongAudioSegment,
} from './index.js'
import { createReviewController, type Reviewer, type ReviewSnapshot, type ReviewTerm } from './review.js'

export type LockReason = 'edited' | 'sent' | 'left' | 'cancelled'
export type SessionState = LongAudioProgress['state'] | 'loading' | 'suspended' | 'finishing'
export type SessionStatus = {
  state: SessionState
  target: string
  level: number
  elapsedMs: number
  undeliveredCount: number
  attachedViews: number
}
export type SessionSnapshot = {
  seq: number
  recordingId: string
  target: string
  state: SessionState
  commits: readonly LongAudioSegment[]
  reviews: readonly ReviewSnapshot[]
  partial: LongAudioSegment | null
  problem: LongAudioError | null
  undelivered: readonly number[]
  end: LongAudioEndEvent | null
}

type Values = {
  snapshot: SessionSnapshot
  partial: LongAudioSegment
  commit: LongAudioSegment
  review: ReviewSnapshot
  problem: LongAudioError
  delivery: readonly number[]
  state: SessionState
  end: LongAudioEndEvent
}
export type SessionUpdate = {
  [K in keyof Values]: { seq: number; target: string; kind: K; value: Values[K] }
}[keyof Values]

/** (recordingId, commit.segmentIndex) is the insertion key, also on retries and revisions. */
export type Delivery = {
  recordingId: string
  target: string
  commit: LongAudioSegment
  displayText: string
}
type Destination = (delivery: Delivery) => boolean | Promise<boolean>
type Listener = (update: SessionUpdate) => void
export type RecordingSessionOptions = {
  recordingId: string
  target: string
  deliver?: Destination | undefined
  /** Default: send recognized text immediately. Use reviewed for an append-only destination. */
  deliverWhen?: 'committed' | 'reviewed' | undefined
  /** In-place replacement, never a second insertion. Only used in committed mode. */
  revise?: Destination | undefined
  /** First index not yet inserted, for journal replay. */
  deliveredThrough?: number | undefined
  onStatus?: ((status: SessionStatus) => void) | undefined
  review?: { reviewer: Reviewer; timeoutMs?: number | undefined; terms?: readonly ReviewTerm[] | undefined } | undefined
}
export type RecordingSession = {
  push(line: unknown): LongAudioPushResult
  /** Optional mono 16 kHz samples. Elapsed time comes from the wire, not this meter. */
  level(samples: Int16Array | Float32Array): void
  attach(listener: Listener): { snapshot: SessionSnapshot; viewId: string }
  detach(viewId: string): boolean
  status(): SessionStatus
  undelivered(): Delivery[]
  retryUndelivered(): Promise<number>
  takeUndelivered(): Delivery[]
  /** null locks all current and future reviews, not the destination. */
  lock(index: number | null, reason: LockReason): void
  undo(index: number): ReviewSnapshot
  redo(index: number): ReviewSnapshot
  /** The host must also suspend the producer. Late finals are still accepted. */
  suspend(): void
  resume(): void
  /** A timeout also allows that long for outstanding wire finals. Without one, finish the wire now. */
  stop(timeoutMs?: number): Promise<SessionSnapshot>
  cancel(): void
  stats(): Record<string, number>
}

const history = 4096
const lockCounters = { edited: 'lockEdited', sent: 'lockSent', left: 'lockLeft', cancelled: 'lockCancelled' } as const
const knownProblems = new Set(['engine-unavailable', 'engine-failed', 'engine-timeout', 'engine-stalled', 'storage-failed',
  'journal-corrupt', 'journal-busy', 'journal-version', 'invalid-audio', 'missing-final', 'range-mismatch', 'producer-failed'])

// Keep only wire fields. Read each data property once: a listener must never see arbitrary
// metadata, an accessor, or a second (possibly different) value after ledger validation.
function wire(line: unknown): Record<string, unknown> | null {
  try {
    if (typeof line === 'string') {
      if (line.length > VOICE_STREAM_MAX_WIRE_BYTES || new TextEncoder().encode(line).length > VOICE_STREAM_MAX_WIRE_BYTES) return null
      line = JSON.parse(line)
    }
    if (!line || typeof line !== 'object' || Array.isArray(line)) return null
    const copy: Record<string, unknown> = {}
    for (const key of ['type', 'recordingId', 'segmentIndex', 'revision', 'startSample', 'endSample', 'text', 'isFinal',
      'stableText', 'kind', 'levelDbfs', 'forced', 'revised', 'words', 'language', 'reason', 'retryHint', 'recoverable', 'state', 'segments']) {
      const field = Object.getOwnPropertyDescriptor(line, key)
      if (field && Object.hasOwn(field, 'value')) copy[key] = field.value
    }
    return copy
  } catch { return null }
}

// Keep ordinary inspection of session envelopes safe without a dependency on a host runtime.
function envelope<T extends object>(value: T): T {
  Object.defineProperty(value, Symbol.for('nodejs.util.inspect.custom'), { value: () => '[recording data]' })
  return Object.freeze(value)
}

function freezeList<T extends object>(items: T[]): void {
  items.forEach(item => Object.freeze(item))
  Object.freeze(items)
}

export function createRecordingSession({ recordingId, target, deliver, deliverWhen = 'committed', revise,
  deliveredThrough = 0, onStatus, review }: RecordingSessionOptions): RecordingSession {
  if (typeof target !== 'string' || !target || target.length > 512 || /[\ud800-\udfff]/u.test(target) ||
      new TextEncoder().encode(target).length > 512) throw new RangeError('Invalid target')
  if (!Number.isSafeInteger(deliveredThrough) || deliveredThrough < 0 || !['committed', 'reviewed'].includes(deliverWhen)) {
    throw new RangeError('Invalid delivery options')
  }
  const ledger = createLongAudioSession({ recordingId, collectText: false })
  recordingId = ledger.state().recordingId
  const counts = { viewErrors: 0, resyncs: 0, statusErrors: 0, deliveryErrors: 0, reviseErrors: 0, delivered: 0, revised: 0,
    lockEdited: 0, lockSent: 0, lockLeft: 0, lockCancelled: 0 }
  const commits: LongAudioSegment[] = [], reviews = new Map<number, ReviewSnapshot>()
  let state: SessionState = 'recording', seq = 0, elapsedMs = 0, suspended = false
  let partial: LongAudioSegment | null = null, problem: LongAudioError | null = null, end: LongAudioEndEvent | null = null
  const outbox = new Set<number>()
  let blocked = false, retrying = false, lastUndelivered = 0
  const indexes = () => Object.freeze(blocked ? [...outbox] : [])
  const snapshot = (): SessionSnapshot => envelope({ seq, recordingId, target, state, partial, problem, end,
    commits: Object.freeze(commits.slice()), reviews: Object.freeze([...reviews.values()]), undelivered: indexes() })

  // Each cursor owns at most one in-flight call. A stalled listener shares the same
  // ring as every other listener and catches up with a snapshot if it falls off.
  type View = { id: string; listener: Listener; cursor: number; busy: boolean }
  const views = new Map<string, View>(), subscriptions = new Map<Listener, View>()
  // Store only the sequence number for delivery updates; materialize the index array on read
  // so a long outage does not store O(N^2) copies in the ring buffer.
  const log: (SessionUpdate | number)[] = []
  let nextId = 0
  function detach(id: string): boolean {
    const view = views.get(id)
    if (!view) return false
    subscriptions.delete(view.listener)
    return views.delete(id)
  }
  async function read(view: View, first?: SessionSnapshot): Promise<void> {
    view.busy = true
    await null
    try {
      while (views.has(view.id) && (first || view.cursor < seq)) {
        if (!first && seq - view.cursor > history) {
          first = snapshot()
          counts.resyncs++
        }
        const entry = log[(view.cursor + 1) % history]
        const update: SessionUpdate = first
          ? envelope({ seq: first.seq, kind: 'snapshot' as const, target, value: first })
          : typeof entry === 'number'
            ? envelope({ seq: entry, kind: 'delivery' as const, target, value: indexes() })
            : entry
        first = undefined
        view.cursor = update.seq
        await view.listener(update)
      }
    } catch {
      counts.viewErrors++
      detach(view.id)
    } finally { view.busy = false }
  }
  function attach(listener: Listener) {
    if (typeof listener !== 'function') throw new TypeError('Expected a listener')
    const initial = snapshot(), old = subscriptions.get(listener)
    if (old) return { viewId: old.id, snapshot: initial }
    const view = { id: String(++nextId), listener, cursor: seq, busy: false }
    views.set(view.id, view)
    subscriptions.set(listener, view)
    void read(view, initial)
    return { viewId: view.id, snapshot: initial }
  }
  function emit<K extends keyof Values>(kind: K, value: Values[K]): void {
    seq++
    if (!views.size) return
    log[seq % history] = kind === 'delivery' ? seq : envelope({ seq, kind, target, value }) as SessionUpdate
    for (const view of views.values()) if (!view.busy) void read(view)
  }

  let meter = 0, lastAudio = -Infinity, timer: ReturnType<typeof setTimeout> | undefined
  const recent = new Float32Array(800)
  let position = 0
  const status = (): SessionStatus => envelope({ state, target, elapsedMs, attachedViews: views.size, undeliveredCount: blocked ? outbox.size : 0,
    level: performance.now() - lastAudio < 250 ? meter : 0 })
  function notify(): void {
    if (!onStatus) return
    const current = status()
    void Promise.resolve().then(() => onStatus?.(current)).catch(() => { counts.statusErrors++; onStatus = undefined })
  }
  function tick(): void {
    timer = undefined
    notify()
    if (onStatus && performance.now() - lastAudio < 250) timer = setTimeout(tick, 50)
  }
  function level(samples: Int16Array | Float32Array): void {
    if (state !== 'recording' || !samples.length) return
    const now = performance.now(), scale = samples instanceof Float32Array ? 32768 : 1
    if (now - lastAudio >= 250) recent.fill(0)
    for (let i = Math.max(0, samples.length - recent.length); i < samples.length; i++) {
      recent[position] = Number.isFinite(samples[i]) ? Math.abs(samples[i]) * scale : 0
      position = (position + 1) % recent.length
    }
    const peak = Math.max(1, ...recent)
    meter = Math.min(1, Math.max(0, (20 * Math.log10(peak / 32768) + 60) / 60))
    lastAudio = now
    if (onStatus && timer === undefined) timer = setTimeout(tick, 50)
  }
  function transition(next: SessionState): void {
    if (state === next) return
    state = next
    lastAudio = -Infinity
    clearTimeout(timer)
    timer = undefined
    if (!end) emit('state', state)
    notify()
  }

  // Only one destination call runs at a time. Keep its item in the outbox until
  // acknowledged: a stop deadline transfers even an in-flight item to the host.
  const replacements: Delivery[] = []
  const accepted = new Set<number>(), locked = new Set<number>()
  let allLocked = false, sending = false, generation = 0
  const waiters = new Set<() => void>()
  const delivery = (i: number, displayText = reviews.get(i)?.displayText ?? commits[i].text): Delivery =>
    envelope({ recordingId, target, commit: commits[i], displayText })
  const undelivered = () => indexes().map(i => delivery(i))
  function emitDelivery(): void {
    const count = blocked ? outbox.size : 0
    emit('delivery', [])
    if (count !== lastUndelivered) {
      lastUndelivered = count
      notify()
    }
  }
  function takeUndelivered(): Delivery[] {
    const items = undelivered()
    if (items.length) {
      outbox.clear()
      blocked = retrying = false
      emitDelivery()
      changed()
    }
    return items
  }
  function refuseRemaining(): void {
    retrying = false
    if (!outbox.size || blocked) return
    blocked = true
    emitDelivery()
  }
  function replace(i: number): void {
    if (deliverWhen === 'committed' && revise && accepted.has(i) && !locked.has(i) && !allLocked) {
      replacements.push(delivery(i))
    }
  }
  function open(i: number): boolean {
    const reviewState = reviews.get(i)?.state
    return reviewState === 'committed' || reviewState === 'reviewing'
  }
  function work(): boolean { return !!replacements.length || (!!outbox.size && (!blocked || retrying)) }
  function idle(): boolean { return !work() && !sending }
  function changed(): void {
    if (idle()) {
      for (const resolve of waiters) resolve()
      waiters.clear()
    }
    advanceStop()
  }
  async function drain(): Promise<void> {
    if (sending || idle()) return
    const token = generation
    sending = true
    await null
    while (token === generation && work()) {
      const revision = replacements.shift()
      const i = revision?.commit.segmentIndex ?? outbox.values().next().value!
      if (revision && (allLocked || locked.has(i))) continue
      if (deliverWhen === 'reviewed' && open(i)) break
      const sent = revision ?? delivery(i, deliverWhen === 'committed' && !retrying ? commits[i].text : undefined)
      let ok = false
      try { ok = await (revision ? revise! : deliver!)(sent) === true } catch {}
      if (token !== generation) return
      if (revision) {
        counts[ok ? 'revised' : 'reviseErrors']++
      } else if (!outbox.has(i)) continue // The host took ownership during a retry.
      else if (ok) {
        outbox.delete(i)
        counts.delivered++
        if (blocked) {
          if (!outbox.size) blocked = retrying = false
          emitDelivery()
        }
        if (revise) accepted.add(i)
        if (reviews.has(i) && reviews.get(i)!.displayText !== sent.displayText) replace(i)
      } else {
        counts.deliveryErrors++
        refuseRemaining()
      }
    }
    if (token === generation) {
      sending = false
      changed()
    }
  }
  async function retryUndelivered(): Promise<number> {
    if (!blocked) return 0
    retrying = true
    void drain()
    if (!idle()) await new Promise<void>(resolve => waiters.add(resolve))
    return blocked ? outbox.size : 0
  }

  function updateReview(value: ReviewSnapshot): void {
    const i = Number(value.utteranceId), previous = reviews.get(i)
    freezeList(value.edits)
    reviews.set(i, Object.freeze(value))
    emit('review', value)
    if (previous && previous.displayText !== value.displayText) replace(i)
    void drain()
    // A locked or busy review can settle synchronously inside a batch of commits.
    if (stopping || state === 'finishing') queueMicrotask(() => advanceStop())
  }
  const controller = review && createReviewController(review.reviewer, {
    terms: review.terms, timeoutMs: review.timeoutMs ?? 1500, onChange: updateReview,
  })
  function lockOne(i: number): void {
    locked.add(i)
    controller?.lock(String(i))
    const old = reviews.get(i)
    if (old && (old.canUndo || old.canRedo)) updateReview({ ...old, canUndo: false, canRedo: false })
  }
  function lock(i: number | null, reason: LockReason): void {
    if (typeof reason !== 'string' || !Object.hasOwn(lockCounters, reason) ||
        (i !== null && (!Number.isSafeInteger(i) || i < 0))) throw new RangeError('Invalid lock')
    counts[lockCounters[reason]]++
    if (i !== null) lockOne(i)
    else {
      allLocked = true
      for (const index of reviews.keys()) lockOne(index)
    }
  }
  function show(i: number, action: 'undo' | 'redo'): ReviewSnapshot {
    if (!Number.isSafeInteger(i) || i < 0) throw new RangeError('Invalid index')
    if (!controller || !reviews.has(i)) return { utteranceId: String(i), state: 'listening', rawText: '', displayText: '',
      edits: [], error: null, canUndo: false, canRedo: false }
    if (!allLocked && !locked.has(i)) controller[action](String(i))
    return reviews.get(i)!
  }
  function commit(segment: LongAudioSegment): void {
    const i = segment.segmentIndex
    if (segment.words) freezeList(segment.words)
    commits.push(Object.freeze(segment))
    if (partial?.segmentIndex === i) partial = null
    emit('commit', segment)
    if (!segment.text || (segment.kind && segment.kind !== 'speech')) return
    if (deliver && i >= deliveredThrough) {
      outbox.add(i)
      if (blocked) emitDelivery()
      void drain()
    }
    if (controller) {
      if (allLocked || locked.has(i)) controller.lock(String(i))
      controller.commit(String(i), segment.text)
    }
  }

  function sync(progress: LongAudioProgress): void {
    elapsedMs = Math.floor((progress.inputRange.endSample - progress.gapSamples) / 16)
    const next = progress.state
    if (next === 'recoverable') transition(next)
    if (progress.error) {
      const { reason, recoverable } = progress.error
      // Do not publish a producer-supplied hint or unknown reason: either could contain spoken text or a path.
      const safe = knownProblems.has(reason) ? reason : 'producer-error'
      if (problem?.reason !== safe || problem.recoverable !== recoverable) {
        problem = Object.freeze({ reason: safe, recoverable, retryHint: recoverable ? 'Resume from the last confirmed sample' : 'Start a new recording' })
        emit('problem', problem)
      }
    } else problem = null
    if (next === 'recording' && state === 'finishing') return
    if (next === 'recording' && suspended) {
      transition('suspended')
      return
    }
    if (next !== 'recording') partial = null
    if (!end && (next === 'completed' || next === 'cancelled' || next === 'failed')) {
      if (!idle() || controller?.stats().pending) {
        transition('finishing')
        return
      }
      end = Object.freeze({ type: 'end', recordingId, state: next, endSample: progress.inputRange.endSample, segments: commits.length })
      emit('end', end)
    }
    transition(next)
  }
  function push(line: unknown): LongAudioPushResult {
    const event = wire(line), result = ledger.push(event)
    if (result.status !== 'accepted') return result
    const progress = ledger.state()
    if (event?.type === 'resume') partial = null
    for (const segment of result.commits) commit(segment)
    if (event?.type === 'transcript' && event.isFinal === false && (!partial || Number(event.segmentIndex) >= partial.segmentIndex)) {
      // Only data validated by the ledger can reach this branch.
      const { segmentIndex, revision, startSample, endSample, text, stableText, language } = event as LongAudioSegment
      partial = Object.freeze({ type: 'transcript', recordingId, segmentIndex, revision, startSample, endSample,
        text: text.replace(/[\ud800-\udfff]/gu, '\ufffd'), isFinal: false,
        ...(typeof stableText === 'string' && text.startsWith(stableText) ? { stableText } : {}),
        ...(typeof language === 'string' && language && language.length <= VOICE_STREAM_MAX_LANGUAGE_LENGTH &&
          new TextEncoder().encode(language).length <= VOICE_STREAM_MAX_LANGUAGE_LENGTH ? { language } : {}) })
      emit('partial', partial)
    }
    if (progress.state === 'cancelled') abandon()
    sync(progress)
    if (event?.type === 'input' && onStatus && state === 'recording' && timer === undefined) timer = setTimeout(tick, 50)
    advanceStop()
    return result
  }

  // The same deadline covers late finals, review, and delivery. A callback that
  // resolves after the deadline cannot acknowledge a retry or reclaim a handoff.
  type Stop = { promise: Promise<SessionSnapshot>; resolve: (value: SessionSnapshot) => void; timer?: ReturnType<typeof setTimeout> }
  let stopping: Stop | undefined
  function abandon(): void {
    controller?.cancel()
    generation++
    sending = false
    replacements.length = 0
    refuseRemaining()
    for (const resolve of waiters) resolve()
    waiters.clear()
  }
  function advanceStop(expired = false): void {
    // A wire end can arrive before the host supplies a timeout to stop().
    if (!stopping) {
      if (state === 'finishing' && idle() && !controller?.stats().pending) sync(ledger.state())
      return
    }
    const progress = ledger.state()
    if (!expired) {
      if (stopping.timer !== undefined && progress.state === 'recording' && progress.pendingTail.startSample < progress.pendingTail.endSample) return
      if (controller?.stats().pending || !idle()) return
    }
    const stop = stopping
    stopping = undefined
    clearTimeout(stop.timer)
    if (expired) abandon()
    sync(ledger.finish())
    stop.resolve(snapshot())
  }
  function stop(timeoutMs?: number): Promise<SessionSnapshot> {
    if (stopping) return stopping.promise
    if (timeoutMs !== undefined && (!Number.isFinite(timeoutMs) || timeoutMs < 0 || timeoutMs >= 2 ** 31)) throw new RangeError('Invalid timeout')
    let resolve!: (value: SessionSnapshot) => void
    const promise = new Promise<SessionSnapshot>(done => { resolve = done })
    stopping = { promise, resolve }
    if (timeoutMs !== undefined) stopping.timer = setTimeout(() => advanceStop(true), timeoutMs)
    if (!end && state !== 'recoverable') transition('finishing')
    advanceStop()
    return promise
  }
  function cancel(): void {
    const progress = ledger.cancel()
    abandon()
    sync(progress)
    advanceStop()
  }
  notify()
  return {
    push, level, attach, detach, status, undelivered, retryUndelivered, takeUndelivered, lock, stop, cancel,
    undo: i => show(i, 'undo'), redo: i => show(i, 'redo'),
    suspend() {
      if (state === 'recording') {
        suspended = true
        transition('suspended')
      } else if (state === 'recoverable' || state === 'loading') {
        suspended = true
      }
    },
    resume() {
      if (state === 'suspended') {
        suspended = false
        transition('recording')
      } else if (state === 'recoverable') sync(ledger.resume())
    },
    stats: () => ({ ...counts, commits: commits.length, attachedViews: views.size, undeliveredCount: blocked ? outbox.size : 0,
      pendingReviews: controller?.stats().pending ?? 0, pendingDeliveries: (blocked && !retrying ? 0 : outbox.size) + replacements.length }),
  }
}
