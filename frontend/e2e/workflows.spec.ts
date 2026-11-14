import { expect, test, type Page, type Route } from '@playwright/test'

// All auth/API responses in this suite are synthetic. No real Gmail/OpenAI access.
const NOW = '2026-11-05T13:00:00Z'
const MESSAGES = [
  {
    message_id: 'mail-a',
    date_received: '11/05/2026',
    sender: 'Alice <alice@example.test>',
    subject: 'Approve the website',
  },
  {
    message_id: 'mail-b',
    date_received: '11/04/2026',
    sender: 'Bob <bob@example.test>',
    subject: 'Confirm the meeting',
  },
]
const ASSESSMENTS = MESSAGES.map((m, i) => ({
  message_id: m.message_id,
  category: 'work',
  priority: i === 0 ? 'high' : 'medium',
  needs_reply: true,
  summary: i === 0 ? 'Website approval requested' : 'Meeting confirmation requested',
  recommended_action: 'Reply after reviewing the message',
  deadline: null,
}))
const COMPLETED_JOB = {
  id: 'job-completed',
  kind: 'inbox_assessments',
  status: 'completed',
  created_at: NOW,
  updated_at: NOW,
  error_code: null,
  attempts: 1,
  result: {
    account: 'demo@example.test',
    count: 2,
    assessed: 2,
    failed: 0,
    assessments: ASSESSMENTS,
    errors: [],
  },
}
const respond = (route: Route, value: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(value) })

type WorkingReply = {
  message_id: string
  to: string
  subject: string
  body: string
  stale_conversation: boolean
  revision: number
  synced: boolean
  updated_at: number
}

type MockOptions = {
  authenticated?: boolean
  deletionEnabled?: boolean
  preview?: (messageId: string, route: Route) => Promise<void>
  save?: (messageId: string, body: string, route: Route) => Promise<void>
}

async function mockBackend(page: Page, options: MockOptions = {}) {
  let jobs = [COMPLETED_JOB]
  const saveRequests: { message_id: string; body: string; approved: boolean; revision?: number }[] =
    []
  const previewRequests: string[] = []
  const localEdits: { message_id: string; body: string; expected_revision: number }[] = []
  const localDrafts = new Map<string, WorkingReply>()
  const unexpected: string[] = []

  // Install before navigation. Fail closed: no backend request passes through.
  await page.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    const payload = () => JSON.parse(request.postData() || '{}') as Record<string, unknown>

    if (path === '/auth/me' && method === 'GET') {
      return respond(
        route,
        options.authenticated === false
          ? { detail: 'Not authenticated' }
          : {
              authenticated: true,
              user_id: 'test-user',
              account_deletion_enabled: options.deletionEnabled === true,
            },
        options.authenticated === false ? 401 : 200,
      )
    }
    if (path === '/auth/csrf' && method === 'GET')
      return respond(route, { csrf_token: 'offline-csrf-token' })
    if (path === '/api/v2/account/delete' && method === 'POST') {
      if (!options.deletionEnabled)
        return respond(route, { detail: 'Account deletion is disabled' }, 503)
      if (request.headers()['x-csrf-token'] !== 'offline-csrf-token')
        throw new Error('Deletion request lacks CSRF token')
      if (payload().confirm !== 'DELETE MY ACCOUNT')
        return respond(route, { detail: 'Invalid confirmation' }, 422)
      return respond(route, { pending_operator_approval: true }, 202)
    }
    if (path === '/api/v2/inbox' && method === 'GET')
      return respond(route, { account: 'demo@example.test', count: 2, messages: MESSAGES })
    if (path === '/api/v2/jobs' && method === 'GET') return respond(route, { jobs })
    if (path === '/api/v2/jobs/job-completed' && method === 'GET')
      return respond(route, COMPLETED_JOB)
    if (path.startsWith('/api/v2/messages/') && method === 'GET') {
      const id = decodeURIComponent(path.split('/').at(-1) || '')
      const message = MESSAGES.find((m) => m.message_id === id)
      if (!message) return respond(route, { detail: 'Message not found' }, 404)
      return respond(route, {
        message_id: id,
        sender: message.sender,
        recipient: 'demo@example.test',
        subject: message.subject,
        date: message.date_received,
        body_text: `Original email body for ${id}`,
        truncated: false,
        has_attachments: false,
      })
    }
    if (path === '/api/v2/drafts/history' && method === 'GET')
      return respond(route, { approvals: [] })
    if (path === '/api/v2/drafts' && method === 'GET')
      return respond(route, { drafts: [], next_page_available: false })
    // Working replies are now persisted on the server and loaded for every selection.
    const localMatch = /^\/api\/v2\/drafts\/local\/([^/]+)$/.exec(path)
    if (localMatch && method === 'GET') {
      const id = decodeURIComponent(localMatch[1])
      const draft = localDrafts.get(id)
      return draft
        ? respond(route, draft)
        : respond(route, { detail: 'Local draft not found' }, 404)
    }
    if (localMatch && method === 'PUT') {
      const id = decodeURIComponent(localMatch[1])
      if (request.headers()['x-csrf-token'] !== 'offline-csrf-token')
        throw new Error('Local edit lacks CSRF token')
      const data = payload()
      const current = localDrafts.get(id)
      if (!current) return respond(route, { detail: 'Local draft not found' }, 404)
      if (data.expected_revision !== current.revision)
        return respond(route, { detail: 'Stale working reply revision' }, 409)
      const body = String(data.body)
      localEdits.push({ message_id: id, body, expected_revision: current.revision })
      const next = {
        ...current,
        body,
        revision: current.revision + 1,
        synced: false,
        updated_at: Date.now() / 1000,
      }
      localDrafts.set(id, next)
      return respond(route, { message_id: id, revision: next.revision, saved_locally: true })
    }
    if (path === '/api/v2/drafts/preview' && method === 'POST') {
      const id = String(payload().message_id)
      previewRequests.push(id)
      if (request.headers()['x-csrf-token'] !== 'offline-csrf-token')
        throw new Error('Preview lacks CSRF token')
      if (options.preview) return options.preview(id, route)
      const prior = localDrafts.get(id)
      const next: WorkingReply = {
        message_id: id,
        to: `${id}@example.test`,
        subject: `Re: ${id}`,
        body: `Suggested reply for ${id}`,
        stale_conversation: false,
        revision: (prior?.revision ?? 0) + 1,
        synced: false,
        updated_at: Date.now() / 1000,
      }
      localDrafts.set(id, next)
      return respond(route, { ...next, saved: false })
    }
    if (path === '/api/v2/drafts/save' && method === 'POST') {
      const data = payload()
      if (request.headers()['x-csrf-token'] !== 'offline-csrf-token')
        throw new Error('Save lacks CSRF token')
      saveRequests.push(
        data as { message_id: string; body: string; approved: boolean; revision?: number },
      )
      if (options.save) return options.save(String(data.message_id), String(data.body), route)
      return respond(route, {
        saved: true,
        draft_id: 'mock-draft',
        thread_id: 'mock-thread',
        sent: false,
      })
    }
    if (path === '/api/v2/jobs/assessments' && method === 'POST') {
      if (request.headers()['x-csrf-token'] !== 'offline-csrf-token')
        throw new Error('Assessment lacks CSRF token')
      const job = { ...COMPLETED_JOB, id: 'job-queued', status: 'queued', result: null }
      jobs = [job, ...jobs] as typeof jobs
      return respond(route, job, 202)
    }
    // Everything else under auth/API (including a hypothetical /send) is blocked.
    if (path.startsWith('/api/') || path.startsWith('/auth/')) {
      unexpected.push(`${method} ${path}`)
      return route.abort()
    }
    // Never allow cross-origin network traffic from these tests.
    if (url.origin !== 'http://127.0.0.1:5173') {
      unexpected.push(`EXTERNAL ${url.origin}`)
      return route.abort()
    }
    return route.continue()
  })
  return { saveRequests, previewRequests, localEdits, localDrafts, unexpected }
}

async function openReview(page: Page) {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'A clearer way to start.' })).toBeVisible()
  await page.getByRole('button', { name: 'Review queue' }).click()
  await expect(page.getByRole('heading', { name: 'Your review queue.' })).toBeVisible()
}

async function selectReview(page: Page, subject: string) {
  await page.locator('.review-row').filter({ hasText: subject }).click()
  await expect(page.getByRole('heading', { name: subject })).toBeVisible()
}

test('unauthenticated browser displays login without contacting Google', async ({ page }) => {
  const mock = await mockBackend(page, { authenticated: false })
  await page.goto('/')
  await expect(page.getByRole('link', { name: /Continue with Google/ })).toBeVisible()
  await expect(page.getByText('Never sends email.', { exact: false })).toBeVisible()
  expect(mock.unexpected).toEqual([])
})

test('authenticated dashboard opens Inbox and retrieves a selected email', async ({ page }) => {
  const mock = await mockBackend(page)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'A clearer way to start.' })).toBeVisible()
  await page.getByRole('button', { name: 'Inbox', exact: false }).click()
  await expect(page.getByRole('heading', { name: 'Your inbox.' })).toBeVisible()
  await page.locator('.inbox-select-row').filter({ hasText: 'Approve the website' }).click()
  await expect(page.getByText('Original email body for mail-a')).toBeVisible()
  expect(mock.unexpected).toEqual([])
})

test('Review Queue loads prioritized reply recommendations', async ({ page }) => {
  const mock = await mockBackend(page)
  await openReview(page)
  await expect(page.locator('.review-row')).toHaveCount(2)
  await selectReview(page, 'Approve the website')
  await expect(page.getByText('Original email body for mail-a')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Generate suggested reply' })).toBeVisible()
  expect(mock.unexpected).toEqual([])
})

test('stale preview for Email A never appears when Email B is selected', async ({ page }) => {
  let releaseA: (() => void) | undefined
  let markAStarted!: () => void
  const aStarted = new Promise<void>((resolve) => {
    markAStarted = resolve
  })
  const mock = await mockBackend(page, {
    preview: async (id, route) => {
      if (id === 'mail-a') {
        const gate = new Promise<void>((resolve) => {
          releaseA = resolve
        })
        markAStarted()
        await gate
      }
      return respond(route, {
        message_id: id,
        to: 'person@example.test',
        subject: 'Re: Test',
        body: `Suggested reply for ${id}`,
        saved: false,
        stale_conversation: false,
        revision: 1,
      })
    },
  })
  await openReview(page)
  await selectReview(page, 'Approve the website')
  await page.getByRole('button', { name: 'Generate suggested reply' }).click()
  await aStarted
  await selectReview(page, 'Confirm the meeting')
  releaseA?.()
  await expect(page.getByRole('button', { name: 'Generate suggested reply' })).toBeVisible()
  await page.getByRole('button', { name: 'Generate suggested reply' }).click()
  await expect(page.locator('#draft-body')).toHaveValue('Suggested reply for mail-b')
  await expect(page.locator('#draft-body')).not.toHaveValue('Suggested reply for mail-a')
  expect(mock.previewRequests).toEqual(['mail-a', 'mail-b'])
  expect(mock.unexpected).toEqual([])
})

test('generated working reply is restored after leaving and revisiting the email', async ({
  page,
}) => {
  const mock = await mockBackend(page)
  await openReview(page)
  await selectReview(page, 'Approve the website')
  await page.getByRole('button', { name: 'Generate suggested reply' }).click()
  await expect(page.locator('#draft-body')).toHaveValue('Suggested reply for mail-a')
  await page.getByRole('button', { name: 'Back to queue' }).click()
  await selectReview(page, 'Approve the website')
  await expect(page.locator('#draft-body')).toHaveValue('Suggested reply for mail-a')
  expect(mock.previewRequests).toEqual(['mail-a'])
  expect(mock.unexpected).toEqual([])
})

test('mismatched preview response is rejected', async ({ page }) => {
  const mock = await mockBackend(page, {
    preview: async (_id, route) =>
      respond(route, {
        message_id: 'wrong-mail',
        to: 'someone@example.test',
        subject: 'Re: Wrong',
        body: 'UNSAFE RESPONSE',
        saved: false,
      }),
  })
  await openReview(page)
  await selectReview(page, 'Approve the website')
  await page.getByRole('button', { name: 'Generate suggested reply' }).click()
  await expect(page.getByText('Draft response does not match the selected email')).toBeVisible()
  await expect(page.locator('#draft-body')).toHaveCount(0)
  expect(mock.saveRequests).toHaveLength(0)
  expect(mock.unexpected).toEqual([])
})

test('cancelled approval makes no save; confirmed approval saves exactly one unsent draft', async ({
  page,
}) => {
  let releaseSave: (() => void) | undefined
  let markSaveStarted!: () => void
  const saveStarted = new Promise<void>((resolve) => {
    markSaveStarted = resolve
  })
  const mock = await mockBackend(page, {
    save: async (_id, _body, route) => {
      const gate = new Promise<void>((resolve) => {
        releaseSave = resolve
      })
      markSaveStarted()
      await gate
      return respond(route, {
        saved: true,
        draft_id: 'mock-draft',
        thread_id: 'mock-thread',
        sent: false,
      })
    },
  })
  await openReview(page)
  await selectReview(page, 'Approve the website')
  await page.getByRole('button', { name: 'Generate suggested reply' }).click()
  await expect(page.locator('#draft-body')).toHaveValue('Suggested reply for mail-a')
  await page.locator('#draft-body').fill('Reviewed and approved response')
  // Editing now autosaves to the local store before Gmail saving is enabled.
  await expect(page.getByRole('button', { name: 'Approve & save to Gmail Drafts' })).toBeEnabled()
  expect(mock.localEdits).toEqual([
    { message_id: 'mail-a', body: 'Reviewed and approved response', expected_revision: 1 },
  ])

  page.once('dialog', (dialog) => dialog.dismiss())
  await page.getByRole('button', { name: 'Approve & save to Gmail Drafts' }).click()
  expect(mock.saveRequests).toHaveLength(0)

  page.once('dialog', (dialog) => dialog.accept())
  await page.getByRole('button', { name: 'Approve & save to Gmail Drafts' }).click()
  await saveStarted
  await expect(page.getByRole('button', { name: 'Saving…' })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Back to queue' })).toBeDisabled()
  // While pending, no second save can be submitted.
  expect(mock.saveRequests).toHaveLength(1)
  expect(mock.saveRequests[0]).toEqual({
    message_id: 'mail-a',
    body: 'Reviewed and approved response',
    approved: true,
    revision: 2,
  })
  releaseSave?.()
  await expect(page.getByText('Saved to Gmail Drafts; not sent')).toBeVisible()
  expect(mock.saveRequests).toHaveLength(1)
  expect(mock.unexpected).toEqual([])
})

test('deletion option stays hidden when the production feature flag is off', async ({ page }) => {
  const mock = await mockBackend(page, { deletionEnabled: false })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'A clearer way to start.' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Request account deletion' })).toHaveCount(0)
  expect(mock.unexpected).toEqual([])
})

test('enabled deletion uses typed confirmation and reports pending approval, not completion', async ({
  page,
}) => {
  const mock = await mockBackend(page, { deletionEnabled: true })
  await page.goto('/')
  await page.getByRole('button', { name: 'Request account deletion' }).click()
  const dialog = page.getByRole('dialog', { name: 'Request account deletion' })
  await expect(dialog).toBeVisible()
  const submit = dialog.getByRole('button', { name: 'Disable account and request deletion' })
  await expect(submit).toBeDisabled()
  await dialog.getByLabel(/Type DELETE MY ACCOUNT/).fill('DELETE MY ACCOUNT')
  await expect(submit).toBeEnabled()
  await submit.click()
  await expect(page.getByRole('heading', { name: 'Deletion request received' })).toBeVisible()
  await expect(page.getByText(/not yet been permanently deleted/)).toBeVisible()
  await expect(page.getByRole('link', { name: /Continue with Google/ })).toHaveCount(0)
  expect(mock.unexpected).toEqual([])
})
