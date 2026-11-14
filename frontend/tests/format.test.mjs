import assert from 'node:assert/strict'
import test from 'node:test'
import { formatDuration } from '../src/format.ts'

test('short durations keep one decimal place', () => {
  assert.equal(formatDuration(0), '0.0s')
  assert.equal(formatDuration(11.14), '11.1s')
  assert.equal(formatDuration(59.94), '59.9s')
})

test('minutes and hours are spelled out', () => {
  assert.equal(formatDuration(60), '1m 0s')
  assert.equal(formatDuration(252), '4m 12s')
  assert.equal(formatDuration(3599), '59m 59s')
  assert.equal(formatDuration(3600), '1h 0m')
  assert.equal(formatDuration(8486.5), '2h 21m')
})

test('a missing or invalid duration is a dash', () => {
  assert.equal(formatDuration(null), '—')
  assert.equal(formatDuration(Number.NaN), '—')
  assert.equal(formatDuration(-1), '—')
})
