import assert from 'node:assert/strict'
import test from 'node:test'
import { reviewQueue, assessmentCoverage, getPriorityTotals } from '../src/review.ts'
const messages = [
  { message_id: 'a', subject: 'A' },
  { message_id: 'b', subject: 'B' },
  { message_id: 'c', subject: 'C' },
]
const assessments = [
  { message_id: 'a', priority: 'low', needs_reply: true },
  { message_id: 'b', priority: 'high', needs_reply: true },
  { message_id: 'c', priority: 'medium', needs_reply: false },
  { message_id: 'old', priority: 'high', needs_reply: true },
]
test('only currently loaded reply candidates appear, ordered by priority', () => {
  assert.deepEqual(
    reviewQueue(messages, assessments).map((x) => x.message.message_id),
    ['b', 'a'],
  )
})
test('coverage does not count assessments for old messages', () => {
  assert.deepEqual(assessmentCoverage(messages, assessments), {
    assessed: 3,
    total: 3,
    unassessed: 0,
  })
})
test('unassessed messages counted accurately', () => {
  assert.deepEqual(assessmentCoverage(messages, assessments.slice(0, 1)), {
    assessed: 1,
    total: 3,
    unassessed: 2,
  })
})
test('priority totals exclude absent messages', () => {
  assert.deepEqual(getPriorityTotals(messages, assessments), { high: 1, medium: 1, low: 1 })
})
