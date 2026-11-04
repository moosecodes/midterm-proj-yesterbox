import assert from 'node:assert/strict'
import test from 'node:test'
import { createDraftSafety } from '../src/draftSafety.ts'

test('late preview for A cannot be shown under selected B', () => {
  const gate = createDraftSafety()
  assert.equal(gate.select('A'), true)
  const a = gate.beginPreview('A')
  assert.equal(typeof a, 'number')
  gate.select('B')
  assert.equal(gate.isCurrentPreview('A', a), false)
  assert.equal(gate.finishPreview('A', a), false)
  const b = gate.beginPreview('B')
  assert.equal(gate.isCurrentPreview('B', b), true)
  assert.equal(gate.finishPreview('B', b), true)
})

test('wrong-message server preview is never accepted', () => {
  const gate = createDraftSafety()
  gate.select('A')
  const a = gate.beginPreview('A')
  assert.equal(gate.acceptsPreview('A', a, 'B'), false)
  assert.equal(gate.acceptsPreview('A', a, 'A'), true)
  gate.finishPreview('A', a)
})

test('late preview errors are also ignored after navigating away', () => {
  const gate = createDraftSafety()
  gate.select('A')
  const a = gate.beginPreview('A')
  gate.select(null)
  assert.equal(gate.isCurrentPreview('A', a), false)
  assert.equal(gate.finishPreview('A', a), false)
})

test('second preview request cannot start until current preview finishes', () => {
  const gate = createDraftSafety()
  gate.select('A')
  const a = gate.beginPreview('A')
  assert.equal(gate.beginPreview('A'), null)
  gate.finishPreview('A', a)
  const next = gate.beginPreview('A')
  assert.notEqual(next, a)
})

test('failed preview settles and allows retry', () => {
  const gate = createDraftSafety()
  gate.select('A')
  const a = gate.beginPreview('A')
  assert.equal(gate.finishPreview('A', a), true)
  assert.equal(typeof gate.beginPreview('A'), 'number')
})

test('save requires selected message and forbids duplicate pending writes', () => {
  const gate = createDraftSafety()
  gate.select('A')
  assert.equal(gate.beginSave('B'), false)
  assert.equal(gate.beginSave('A'), true)
  assert.equal(gate.beginSave('A'), false)
  assert.equal(gate.select('B'), false)
  assert.equal(gate.isSelected('A'), true)
  gate.finishSave('A')
  assert.equal(gate.select('B'), true)
  assert.equal(gate.beginSave('A'), false)
})

test('save is forbidden during pending preview, and unlocked after it settles', () => {
  const gate = createDraftSafety()
  gate.select('A')
  const a = gate.beginPreview('A')
  assert.equal(gate.beginSave('A'), false)
  gate.finishPreview('A', a)
  assert.equal(gate.beginSave('A'), true)
  gate.finishSave('A')
  assert.equal(gate.isSaving(), false)
})

test('failed save unlocks selection and permits retry', () => {
  const gate = createDraftSafety()
  gate.select('A')
  gate.beginSave('A')
  gate.finishSave('A')
  assert.equal(gate.beginSave('A'), true)
  gate.finishSave('A')
})
