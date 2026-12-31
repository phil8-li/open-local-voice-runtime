import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { createReviewController } from './dist/review.js'

const data = JSON.parse(readFileSync(new URL('./fixtures/review-lock-parity.json', import.meta.url)))
for (const item of data.cases) test(`lock ${item.lock}`, async () => {
  const calls = [], pending = Promise.withResolvers()
  const controller = createReviewController(async (request, signal) => {
    calls.push({ request, signal })
    if (item.lock === 'during') await pending.promise
    return [data.edit]
  })
  if (item.lock === 'before') assert.equal(controller.lock('a').state, 'listening')
  const choices = [...data.alternatives]
  controller.commit('a', data.text, { alternatives: choices, context: data.context })
  choices.length = 0
  if (item.lock === 'during') await Promise.resolve()
  else await controller.wait()
  if (item.lock === 'undone') assert.equal(controller.undo('a').canRedo, true)
  const result = controller.lock('a')
  pending.resolve()
  await controller.wait()
  assert.deepEqual([result.state, result.displayText], [item.state, item.display])
  assert.deepEqual([result.error, result.canUndo, result.canRedo], [null, false, false])
  for (const action of ['lock', 'undo', 'redo']) assert.deepEqual(controller[action]('a'), result)
  assert.equal(controller.supersede('a', 'next').state, 'skipped')
  await controller.wait()
  if (item.lock === 'during') {
    assert.equal(calls[0].signal.aborted, true)
    assert.equal(controller.stats().late, 1)
  }
  assert.equal(calls.length, item.calls)
  if (calls.length) {
    assert.deepEqual(calls[0].request.alternatives, data.alternatives)
    assert.equal(calls[0].request.context, data.context)
    assert.ok(Object.isFrozen(calls[0].request.alternatives))
  }
  controller.close()
})

test('lock history is FIFO, repeated locks do not extend it', async () => {
  const controller = createReviewController(() => [])
  for (let i = 0; i < 4096; i++) controller.lock(String(i))
  controller.lock('0')
  controller.lock('next')
  assert.equal(controller.commit('0', 'ok').state, 'committed')
  assert.equal(controller.commit('1', 'ok').state, 'skipped')
  assert.equal(controller.supersede('next', 'ok').state, 'skipped')
  await controller.wait()
  controller.close()
})

test('bad input is rejected without leaking the text', () => {
  const controller = createReviewController(() => [])
  for (const value of ['', null, 1]) assert.throws(() => controller.lock(value), TypeError)
  for (const context of [{ context: 1 }, { alternatives: 'secret' }, { alternatives: [1] }]) {
    assert.throws(() => controller.commit('a', 'secret', context), error => error instanceof TypeError && !error.message.includes('secret'))
  }
  controller.close()
})
