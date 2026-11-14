import { test, expect } from '@playwright/test'

test.describe('Yesterbox browser smoke tests', () => {
  test('loads the application without crashing', async ({ page }) => {
    const errors: string[] = []

    page.on('pageerror', (error) => {
      errors.push(error.message)
    })

    // This browser smoke test is intentionally unauthenticated and offline.
    await page.route('**/auth/me', (route) =>
      route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Not authenticated' }),
      }),
    )

    await page.goto('/')

    await expect(page.locator('body')).toBeVisible()
    await expect(page.locator('#root')).toBeAttached()

    expect(errors).toEqual([])
  })
})
