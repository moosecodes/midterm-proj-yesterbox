import { useCallback, useEffect, useState } from 'react'

export const viewPaths = {
  overview: '/overview',
  inbox: '/inbox',
  review: '/drafts',
  jobs: '/jobs',
  metrics: '/metrics',
} as const
export type View = keyof typeof viewPaths

function currentView(): View {
  const path = window.location.pathname.replace(/\/+$/, '')
  if (path === '/review') return 'review'
  return (Object.keys(viewPaths) as View[]).find((view) => viewPaths[view] === path) ?? 'overview'
}

export function usePageNavigation() {
  const [view, updateView] = useState<View>(currentView)

  useEffect(() => {
    const sync = () => {
      const next = currentView()
      const path = viewPaths[next]
      if (window.location.pathname !== path) {
        window.history.replaceState(null, '', path + window.location.search + window.location.hash)
      }
      updateView(next)
    }
    sync()
    window.addEventListener('popstate', sync)
    return () => window.removeEventListener('popstate', sync)
  }, [])

  const navigate = useCallback((next: View) => {
    const path = viewPaths[next]
    if (window.location.pathname !== path) window.history.pushState(null, '', path)
    updateView(next)
  }, [])

  return [view, navigate] as const
}
