import assert from 'node:assert/strict'
import test from 'node:test'
import { authErrorMessage, GENERIC_AUTH_ERROR, withoutAuthError } from '../src/authErrors.ts'

test('every code the server can send has its own message', () => {
  for (const code of [
    'cancelled',
    'expired',
    'gmail_permissions',
    'google_unreachable',
    'no_refresh_token',
    'failed',
    'server_error',
  ]) {
    const message = authErrorMessage(`?auth_error=${code}`)
    assert.ok(message && message !== GENERIC_AUTH_ERROR, code)
  }
})

test('no auth_error means nothing to show', () => {
  assert.equal(authErrorMessage(''), null)
  assert.equal(authErrorMessage('?other=1'), null)
})

test('unknown codes get the generic message and are never echoed', () => {
  for (const code of [
    'nope',
    '<script>alert(1)</script>',
    'constructor',
    '__proto__',
    'toString',
  ]) {
    const message = authErrorMessage(`?auth_error=${encodeURIComponent(code)}`)
    assert.equal(message, GENERIC_AUTH_ERROR)
  }
})

test('the code is removed from the address and other parts are kept', () => {
  assert.equal(withoutAuthError('https://x.test/?auth_error=failed'), '/')
  assert.equal(
    withoutAuthError('https://x.test/drafts?a=1&auth_error=failed#top'),
    '/drafts?a=1#top',
  )
})
