import React from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'

const mocks = vi.hoisted(() => ({ me: vi.fn() }))
vi.mock('../src/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/api')>()),
  api: mocks,
}))
import App from '../src/App'
import { ApiError } from '../src/api'

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  window.history.replaceState(null, '', '/')
})

describe('sign-in problems on the login page', () => {
  it('explains a refused sign-in and removes the code from the address', async () => {
    mocks.me.mockRejectedValue(new ApiError(401, 'Not authenticated'))
    window.history.replaceState(null, '', '/?auth_error=gmail_permissions')
    render(<App />)
    expect((await screen.findByRole('alert')).textContent).toMatch(/permission to read your Gmail/)
    expect(window.location.search).toBe('')
    expect(screen.getByRole('link', { name: /Continue with Google/ })).toBeTruthy()
  })

  it('never shows text taken from the address', async () => {
    mocks.me.mockRejectedValue(new ApiError(401, 'Not authenticated'))
    window.history.replaceState(null, '', '/?auth_error=%3Cb%3Ehello%3C%2Fb%3E')
    render(<App />)
    expect((await screen.findByRole('alert')).textContent).toBe(
      'Sign-in could not be completed. Please try again.',
    )
    expect(screen.queryByText(/hello/)).toBeNull()
  })

  it('shows plain wording and a retry button when the server cannot be reached', async () => {
    mocks.me.mockRejectedValue(new TypeError('Failed to fetch'))
    render(<App />)
    expect((await screen.findByRole('alert')).textContent).toMatch(/Can't reach Yesterbox/)
    expect(screen.queryByText(/Failed to fetch/)).toBeNull()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeTruthy()
  })

  it('shows no error for an ordinary signed-out visit', async () => {
    mocks.me.mockRejectedValue(new ApiError(401, 'Not authenticated'))
    render(<App />)
    await waitFor(() =>
      expect(screen.getByRole('link', { name: /Continue with Google/ })).toBeTruthy(),
    )
    expect(screen.queryByRole('alert')).toBeNull()
  })
})
