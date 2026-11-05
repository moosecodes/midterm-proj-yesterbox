import { test, expect } from '@playwright/test'

test.describe('Yesterbox browser smoke tests', () => {
  test('loads the application without crashing', async ({ page }) => {
    const errors: string[] = []

    page.on('pageerror', error => {
      errors.push(error.message)
    })

    await page.goto('/')

    await expect(page.locator('body')).toBeVisible()
    await expect(page.locator('#root')).toBeAttached()

    expect(errors).toEqual([])
  })
})
