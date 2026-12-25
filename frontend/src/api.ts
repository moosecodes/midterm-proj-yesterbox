export type CalendarAvailabilityResult = {
  checked_at: string
  calendar_count: number
  start: string
  end: string
  duration_minutes: number
  busy: { start: string; end: string }[]
  available: { start: string; end: string }[]
  more_available: boolean
}
export type Session = {
  authenticated: boolean
  user_id: string
}
export type DisconnectResult = {
  connected: false
  google_revocation: 'confirmed' | 'unverified' | 'not_applicable'
  cancelled_jobs: number
}
export type Message = { message_id: string; date_received: string; sender: string; subject: string }
export type MessageDetail = {
  message_id: string
  sender: string
  recipient: string
  subject: string
  date: string
  body_text: string
  truncated: boolean
  has_attachments: boolean
}
export type Inbox = {
  account: string
  /** Messages on this page (at most 25). */
  count: number
  /** Messages in the whole inbox. */
  total: number
  /** Token for the next page; null on the last page. */
  next_page_token: string | null
  messages: Message[]
}
export type Assessment = {
  message_id: string
  category: string
  priority: string
  needs_reply: boolean
  summary: string
  recommended_action: string
  deadline: string | null
  body_truncated?: boolean
}
export type JobResult = {
  account: string
  count: number
  assessed: number
  failed: number
  assessments: Assessment[]
  errors: unknown[]
}
export type Job = {
  id: string
  kind: string
  status: string
  created_at: string
  updated_at: string
  error_code: string | null
  attempts: number
  result?: JobResult | null
}

export type CalendarHold = {
  title: string
  minutes: number
  time_zone: string
  options: { start: string; end: string }[]
  /** The availability text in the reply that belongs to this hold. */
  sentence: string
  /** Set once the hold is on the calendar. */
  event: { title: string; start: string; end: string; link: string | null } | null
}
export type HoldAdded = {
  message_id: string
  created: boolean
  hold: CalendarHold
  previous_sentence: string
}
export type DraftPreview = {
  message_id: string
  to: string
  subject: string
  body: string
  saved: false
  stale_conversation: boolean
  revision: number
  synced?: boolean
  /** How scheduling requests were handled; null when the email has none. */
  calendar_status?: 'used' | 'permission' | 'unavailable' | 'unresolved' | null
  hold?: CalendarHold | null
}
export type DraftApproval = {
  thread_id: string
  message_id: string
  status: 'pending' | 'saved' | 'uncertain'
  draft_id: string | null
  approved_at: number
  updated_at: number
}
export type GmailDraft = { draft_id: string; thread_id: string | null; message_id: string | null }
export type DraftSaved = {
  saved: true
  draft_id: string
  thread_id: string
  sent: false
  updated?: boolean
}
export type DraftResolution = {
  thread_id: string
  resolution: 'adopted' | 'released'
  draft_id: string | null
  sent: false
}
export type LocalDraft = Omit<DraftPreview, 'saved'> & { synced: boolean; updated_at: number }
export type LocalEdit = { message_id: string; revision: number; saved_locally: true }

export type OperationalMetrics = {
  sample_size: number
  sample_limit: number
  sample_truncated: boolean
  status_counts: { queued: number; running: number; completed: number; failed: number }
  terminal_jobs: number
  failure_rate: number | null
  last_24h_jobs: number
  last_24h_failed: number
  retrying_or_retried: number
  total_assessed_messages: number
  total_failed_messages: number
  end_to_end_seconds: { p50: number | null; p95: number | null; count: number }
  safe_error_codes: Record<string, number>
  token_usage: {
    status: 'tracked' | 'no_recorded_calls'
    scope: string
    calls: number
    prompt_tokens: number
    completion_tokens: number
    priced_calls: number
    estimated_usd: number | null
    fully_priced: boolean
    by_operation: {
      operation: string
      model: string
      calls: number
      prompt_tokens: number
      completion_tokens: number
      priced_calls: number
      estimated_usd: number | null
    }[]
  }
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    credentials: 'same-origin',
    headers: { Accept: 'application/json', ...init.headers },
  })
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`
    try {
      const data = (await response.json()) as { detail?: string }
      if (typeof data.detail === 'string') message = data.detail
    } catch {
      /* preserve status */
    }
    throw new ApiError(response.status, message)
  }
  return response.json() as Promise<T>
}

export const api = {
  async calendarAvailability(start: string, end: string, durationMinutes: number) {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<CalendarAvailabilityResult>('/api/v2/calendar/availability', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({ start, end, duration_minutes: durationMinutes }),
    })
  },
  me: () => request<Session>('/auth/me'),
  metrics: () => request<OperationalMetrics>('/api/v2/metrics'),
  inbox: (pageToken?: string) =>
    request<Inbox>(
      pageToken ? `/api/v2/inbox?page_token=${encodeURIComponent(pageToken)}` : '/api/v2/inbox',
    ),
  message: (id: string) => request<MessageDetail>(`/api/v2/messages/${encodeURIComponent(id)}`),
  jobs: () => request<{ jobs: Job[] }>('/api/v2/jobs?limit=25&offset=0'),
  job: (id: string) => request<Job>(`/api/v2/jobs/${encodeURIComponent(id)}`),
  draftHistory: () => request<{ approvals: DraftApproval[] }>('/api/v2/drafts/history?limit=50'),
  async localDraft(messageId: string): Promise<LocalDraft | null> {
    try {
      return await request<LocalDraft>(`/api/v2/drafts/local/${encodeURIComponent(messageId)}`)
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) return null
      throw err
    }
  },
  async editLocalDraft(
    messageId: string,
    body: string,
    expectedRevision: number,
  ): Promise<LocalEdit> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<LocalEdit>(`/api/v2/drafts/local/${encodeURIComponent(messageId)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({ body, expected_revision: expectedRevision }),
    })
  },
  gmailDrafts: () =>
    request<{ drafts: GmailDraft[]; next_page_available: boolean }>('/api/v2/drafts?limit=50'),
  async queueAssessments(): Promise<Job> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<Job>('/api/v2/jobs/assessments', {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrf_token },
    })
  },
  async addCalendarHold(messageId: string, title: string, start: string, minutes: number) {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<HoldAdded>('/api/v2/calendar/holds', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({ message_id: messageId, title, start, duration_minutes: minutes }),
    })
  },
  async previewDraft(messageId: string): Promise<DraftPreview> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<DraftPreview>('/api/v2/drafts/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({
        message_id: messageId,
        time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      }),
    })
  },
  async saveDraft(messageId: string, body: string, revision?: number): Promise<DraftSaved> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<DraftSaved>('/api/v2/drafts/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({ message_id: messageId, body, approved: true, revision }),
    })
  },
  async updateDraft(messageId: string, body: string, revision: number): Promise<DraftSaved> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<DraftSaved>('/api/v2/drafts/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({ message_id: messageId, body, approved: true, revision }),
    })
  },
  async resolveDraft(threadId: string): Promise<DraftResolution> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<DraftResolution>('/api/v2/drafts/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({ thread_id: threadId, checked_gmail: true }),
    })
  },
  async exportMyData(): Promise<Blob> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    const response = await fetch('/api/v2/account/export', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-CSRF-Token': csrf_token, Accept: 'application/json' },
    })
    if (!response.ok) {
      let message = `${response.status} ${response.statusText}`
      try {
        const data = (await response.json()) as { detail?: string }
        if (typeof data.detail === 'string') message = data.detail
      } catch {
        /* preserve HTTP error */
      }
      throw new ApiError(response.status, message)
    }
    return response.blob()
  },
  async disconnectGoogle(): Promise<DisconnectResult> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    return request<DisconnectResult>('/api/v2/account/disconnect-google', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token },
      body: JSON.stringify({ confirm: 'DISCONNECT' }),
    })
  },
  async logout(): Promise<void> {
    const { csrf_token } = await request<{ csrf_token: string }>('/auth/csrf')
    await request('/auth/logout', { method: 'POST', headers: { 'X-CSRF-Token': csrf_token } })
  },
}
