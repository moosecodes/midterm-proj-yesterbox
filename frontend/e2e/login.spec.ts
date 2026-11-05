import { test, expect } from '@playwright/test'

test('displays Google login when unauthenticated', async ({ page }) => {
  // Block all backend calls before loading the application.
  await page.route('**/auth/**', async route => {
    if (new URL(route.request().url()).pathname === '/auth/me') {
      return route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Not authenticated' }),
      })
    }

    return route.abort()
  })

  await page.route('**/api/**', route => route.abort())

  await page.goto('/')

  await expect(
    page.getByRole('link', { name: /Continue with Google/i })
  ).toBeVisible()

  await expect(
    page.getByText('Never sends email.', { exact: false })
  ).toBeVisible()
})
