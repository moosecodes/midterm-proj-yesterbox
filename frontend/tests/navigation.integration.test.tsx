import React from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { usePageNavigation, viewPaths } from '../src/navigation'

function Navigation() {
  const [view, navigate] = usePageNavigation()
  return (
    <>
      <output data-testid="view">{view}</output>
      {Object.keys(viewPaths).map((key) => (
        <button key={key} onClick={() => navigate(key as keyof typeof viewPaths)}>
          {key}
        </button>
      ))}
    </>
  )
}

afterEach(() => {
  cleanup()
  window.history.replaceState(null, '', '/')
  vi.restoreAllMocks()
})

describe('page URL navigation', () => {
  it.each(Object.entries(viewPaths))('opens %s from its direct URL', (view, path) => {
    window.history.replaceState(null, '', path)
    render(<Navigation />)
    expect(screen.getByTestId('view').textContent).toBe(view)
  })

  it('updates URLs and avoids duplicate history entries for the current page', () => {
    render(<Navigation />)
    const push = vi.spyOn(window.history, 'pushState')
    fireEvent.click(screen.getByRole('button', { name: 'review' }))
    expect(window.location.pathname).toBe('/drafts')
    expect(screen.getByTestId('view').textContent).toBe('review')
    fireEvent.click(screen.getByRole('button', { name: 'review' }))
    expect(push).toHaveBeenCalledTimes(1)
  })

  it('syncs the page when browser history changes', () => {
    render(<Navigation />)
    window.history.replaceState(null, '', '/metrics')
    fireEvent(window, new PopStateEvent('popstate'))
    expect(screen.getByTestId('view').textContent).toBe('metrics')
    window.history.replaceState(null, '', '/inbox')
    fireEvent(window, new PopStateEvent('popstate'))
    expect(screen.getByTestId('view').textContent).toBe('inbox')
  })

  it('redirects the previous review URL to drafts', () => {
    window.history.replaceState(null, '', '/review')
    render(<Navigation />)
    expect(window.location.pathname).toBe('/drafts')
    expect(screen.getByTestId('view').textContent).toBe('review')
  })

  it.each(['/', '/unknown', '/overview/'])('normalizes %s to overview', (path) => {
    window.history.replaceState(null, '', path)
    render(<Navigation />)
    expect(window.location.pathname).toBe('/overview')
    expect(screen.getByTestId('view').textContent).toBe('overview')
  })
})
