import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { Assessment, Message } from '../src/api'

const mocks = vi.hoisted(() => ({
  message: vi.fn(),
  draftHistory: vi.fn(),
  gmailDrafts: vi.fn(),
  previewDraft: vi.fn(),
  addCalendarHold: vi.fn(),
  saveDraft: vi.fn(),
  updateDraft: vi.fn(),
  resolveDraft: vi.fn(),
  localDraft: vi.fn(),
  editLocalDraft: vi.fn(),
}))
vi.mock('../src/api', () => ({
  api: mocks,
  ApiError: class extends Error {
    constructor(
      readonly status: number,
      message: string,
    ) {
      super(message)
    }
  },
}))

import ReviewQueue from '../src/ReviewQueue'

const messages: Message[] = [
  {
    message_id: 'email-a',
    subject: 'Approval request A',
    sender: 'alex@example.test',
    date_received: '2026-11-03',
  },
  {
    message_id: 'email-b',
    subject: 'Approval request B',
    sender: 'bob@example.test',
    date_received: '2026-11-03',
  },
]
const assessments: Assessment[] = messages.map((message) => ({
  message_id: message.message_id,
  priority: 'High',
  needs_reply: true,
  summary: `Please reply to ${message.message_id}`,
  recommended_action: 'Reply with a decision',
  category: 'Action required',
  deadline: null,
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}
const draft = (message_id: string, body = `Response for ${message_id}`) => ({
  message_id,
  body,
  to: 'recipient@example.test',
  subject: 'Re: Request',
  saved: false as const,
  revision: 1,
  stale_conversation: false,
})
function mount() {
  const onInbox = vi.fn()
  render(
    <ReviewQueue
      messages={messages}
      assessments={assessments}
      assessmentDate="2026-11-03T12:00:00Z"
      onInbox={onInbox}
    />,
  )
  return { onInbox }
}
function selectEmail(subject: string) {
  // The list row contains the subject; the detail heading is a distinct h3.
  fireEvent.click(screen.getByRole('button', { name: new RegExp(subject) }))
}
function generate() {
  fireEvent.click(
    screen.getByRole('button', { name: /Generate suggested reply|Regenerate suggested reply/ }),
  )
}

beforeEach(() => {
  mocks.message.mockImplementation(async (id: string) => ({
    message_id: id,
    subject: `Original ${id}`,
    sender: 'sender@example.test',
    recipient: 'me@example.test',
    date: '2026-11-03',
    body_text: `Original body of ${id}`,
    truncated: false,
    has_attachments: false,
  }))
  mocks.draftHistory.mockResolvedValue({ approvals: [] })
  mocks.gmailDrafts.mockResolvedValue({ drafts: [], next_page_available: false })
  mocks.previewDraft.mockImplementation(async (id: string) => draft(id))
  mocks.saveDraft.mockResolvedValue({
    saved: true,
    draft_id: 'draft-1',
    thread_id: 'thread-1',
    sent: false,
  })
  mocks.updateDraft.mockResolvedValue({
    saved: true,
    draft_id: 'draft-1',
    thread_id: 'thread-1',
    sent: false,
    updated: true,
  })
  mocks.localDraft.mockResolvedValue(null)
  mocks.editLocalDraft.mockImplementation(
    async (message_id: string, _body: string, expectedRevision: number) => ({
      message_id,
      revision: expectedRevision + 1,
      saved_locally: true,
    }),
  )
  vi.stubGlobal(
    'confirm',
    vi.fn(() => true),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('ReviewQueue integration — draft safety', () => {
  it('discards Email A preview after selecting Email B, then allows Email B generation', async () => {
    const pendingA = deferred<ReturnType<typeof draft>>()
    mocks.previewDraft.mockImplementation((id: string) =>
      id === 'email-a' ? pendingA.promise : Promise.resolve(draft(id)),
    )
    mount()
    selectEmail('Approval request A')
    generate()
    expect(mocks.previewDraft).toHaveBeenCalledWith('email-a')
    selectEmail('Approval request B')
    pendingA.resolve(draft('email-a', 'SECRET A REPLY'))
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Approval request B' })).toBeTruthy(),
    )
    expect(screen.queryByDisplayValue('SECRET A REPLY')).toBeNull()
    generate()
    await waitFor(() => expect(screen.getByDisplayValue('Response for email-b')).toBeTruthy())
    expect(screen.queryByDisplayValue('SECRET A REPLY')).toBeNull()
    expect(mocks.previewDraft).toHaveBeenCalledTimes(2)
  })

  it('shows an error on failed generation and permits retry', async () => {
    mocks.previewDraft.mockRejectedValueOnce(new Error('Temporary AI failure'))
    mount()
    selectEmail('Approval request A')
    generate()
    expect(await screen.findByText('Temporary AI failure')).toBeTruthy()
    generate()
    await waitFor(() => expect(screen.getByDisplayValue('Response for email-a')).toBeTruthy())
    expect(mocks.previewDraft).toHaveBeenCalledTimes(2)
  })

  it('rejects a backend preview linked to a different email', async () => {
    mocks.previewDraft.mockResolvedValue(draft('email-b', 'WRONG EMAIL CONTENT'))
    mount()
    selectEmail('Approval request A')
    generate()
    expect(await screen.findByText('Draft response does not match the selected email')).toBeTruthy()
    expect(screen.queryByDisplayValue('WRONG EMAIL CONTENT')).toBeNull()
    expect(mocks.saveDraft).not.toHaveBeenCalled()
  })

  it('requires explicit confirmation before saving an unsent Gmail draft', async () => {
    const confirmation = vi.fn(() => false)
    vi.stubGlobal('confirm', confirmation)
    mount()
    selectEmail('Approval request A')
    generate()
    const editor = await screen.findByRole('textbox', { name: /Reply body/ })
    fireEvent.change(editor, { target: { value: 'Reviewed and edited reply' } })
    await waitFor(() => expect(mocks.editLocalDraft).toHaveBeenCalled())
    await waitFor(() =>
      expect(
        screen
          .getByRole('button', { name: /Approve & save to Gmail Drafts/ })
          .hasAttribute('disabled'),
      ).toBe(false),
    )
    fireEvent.click(screen.getByRole('button', { name: /Approve & save to Gmail Drafts/ }))
    expect(confirmation).toHaveBeenCalledOnce()
    expect(mocks.saveDraft).not.toHaveBeenCalled()
    confirmation.mockReturnValue(true)
    fireEvent.click(screen.getByRole('button', { name: /Approve & save to Gmail Drafts/ }))
    await waitFor(() =>
      expect(mocks.saveDraft).toHaveBeenCalledWith('email-a', 'Reviewed and edited reply', 2),
    )
    expect(await screen.findByText(/Saved to Gmail Drafts; not sent/)).toBeTruthy()
  })

  it('pins selection and prevents duplicate saves while a Gmail save is pending', async () => {
    const pendingSave = deferred<{
      saved: true
      draft_id: string
      thread_id: string
      sent: false
    }>()
    mocks.saveDraft.mockReturnValue(pendingSave.promise)
    const { onInbox } = mount()
    selectEmail('Approval request A')
    generate()
    await screen.findByRole('textbox', { name: /Reply body/ })
    fireEvent.click(screen.getByRole('button', { name: /Approve & save to Gmail Drafts/ }))
    expect(mocks.saveDraft).toHaveBeenCalledOnce()
    const queueSection = screen.getByRole('heading', { name: 'Draft queue' }).closest('section')!
    expect(
      within(queueSection)
        .getByRole('button', { name: /Approval request B/ })
        .hasAttribute('disabled'),
    ).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: /Open in Inbox/ }))
    expect(onInbox).not.toHaveBeenCalled()
    pendingSave.resolve({ saved: true, draft_id: 'draft-1', thread_id: 'thread-1', sent: false })
    expect(await screen.findByText(/Saved to Gmail Drafts; not sent/)).toBeTruthy()
    expect(mocks.saveDraft).toHaveBeenCalledOnce()
  })
})

describe('ReviewQueue integration — preview regeneration with existing approvals', () => {
  it.each(['saved', 'pending', 'uncertain'] as const)(
    'permits fresh previews with %s approval while preserving draft safety',
    async (status) => {
      mocks.draftHistory.mockResolvedValue({
        approvals: [
          {
            thread_id: 'thread-1',
            message_id: 'email-a',
            status,
            draft_id: status === 'saved' ? 'draft-1' : null,
            approved_at: 1762500000,
            updated_at: 1762500000,
          },
        ],
      })
      mocks.previewDraft
        .mockResolvedValueOnce(draft('email-a', 'First unsaved preview'))
        .mockResolvedValueOnce(draft('email-a', 'Second unsaved preview'))
      mount()
      selectEmail('Approval request A')
      await screen.findByText(
        /A Gmail draft already exists|A previous Gmail draft save had an unknown outcome/,
      )

      generate()
      expect(await screen.findByDisplayValue('First unsaved preview')).toBeTruthy()
      if (status !== 'saved')
        expect(screen.queryByRole('button', { name: /Approve & update Gmail draft/ })).toBeNull()
      generate()
      expect(await screen.findByDisplayValue('Second unsaved preview')).toBeTruthy()
      expect(screen.queryByDisplayValue('First unsaved preview')).toBeNull()
      expect(mocks.previewDraft).toHaveBeenCalledTimes(2)
      expect(mocks.saveDraft).not.toHaveBeenCalled()
      if (status === 'saved')
        expect(screen.getByRole('button', { name: /Approve & update Gmail draft/ })).toBeTruthy()
      else expect(screen.getByText(/Gmail draft action pending review/)).toBeTruthy()
    },
  )
})

describe('ReviewQueue integration — old conversation preview', () => {
  it('warns and never offers save for a stale conversation preview', async () => {
    mocks.previewDraft.mockResolvedValue({
      ...draft('email-a', 'Older message suggestion'),
      stale_conversation: true,
    })
    mount()
    selectEmail('Approval request A')
    generate()
    expect(await screen.findByDisplayValue('Older message suggestion')).toBeTruthy()
    expect(screen.getByText(/A newer message exists in this conversation/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Approve & save to Gmail Drafts/ })).toBeNull()
    expect(mocks.saveDraft).not.toHaveBeenCalled()
  })

  it('resets stale warning when moving to a current message', async () => {
    mocks.previewDraft.mockImplementation(async (id: string) => ({
      ...draft(id),
      stale_conversation: id === 'email-a',
    }))
    mount()
    selectEmail('Approval request A')
    generate()
    expect(await screen.findByText(/A newer message exists in this conversation/)).toBeTruthy()
    selectEmail('Approval request B')
    expect(screen.queryByText(/A newer message exists in this conversation/)).toBeNull()
    generate()
    expect(await screen.findByDisplayValue('Response for email-b')).toBeTruthy()
    expect(screen.queryByText(/A newer message exists in this conversation/)).toBeNull()
    expect(screen.getByRole('button', { name: /Approve & save to Gmail Drafts/ })).toBeTruthy()
  })
})

describe('ReviewQueue integration — persistent working draft', () => {
  it('keeps the existing local working reply when regeneration fails', async () => {
    mocks.localDraft.mockResolvedValue({
      ...draft('email-a', 'My current working reply'),
      synced: false,
      revision: 4,
      updated_at: 1762500000,
    })
    mocks.previewDraft.mockRejectedValueOnce(new Error('Temporary model failure'))
    mount()
    selectEmail('Approval request A')
    expect(await screen.findByDisplayValue('My current working reply')).toBeTruthy()
    generate()
    expect(await screen.findByText('Temporary model failure')).toBeTruthy()
    expect(screen.getByDisplayValue('My current working reply')).toBeTruthy()
    expect(mocks.editLocalDraft).not.toHaveBeenCalled()
  })

  it('restores the single local working reply after selecting the message again', async () => {
    mocks.localDraft.mockResolvedValue({
      ...draft('email-a', 'Persisted locally'),
      synced: false,
      revision: 3,
      updated_at: 1762500000,
    })
    mount()
    selectEmail('Approval request A')
    expect(await screen.findByDisplayValue('Persisted locally')).toBeTruthy()
    selectEmail('Approval request B')
    selectEmail('Approval request A')
    expect(await screen.findByDisplayValue('Persisted locally')).toBeTruthy()
    expect(mocks.previewDraft).not.toHaveBeenCalled()
  })

  it('replaces the existing Gmail draft explicitly, never creating a second draft', async () => {
    mocks.draftHistory.mockResolvedValue({
      approvals: [
        {
          thread_id: 'thread-1',
          message_id: 'email-a',
          status: 'saved',
          draft_id: 'draft-1',
          approved_at: 1762500000,
          updated_at: 1762500000,
        },
      ],
    })
    mount()
    selectEmail('Approval request A')
    generate()
    expect(await screen.findByRole('button', { name: /Approve & update Gmail draft/ })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Approve & update Gmail draft/ }))
    await waitFor(() =>
      expect(mocks.updateDraft).toHaveBeenCalledWith('email-a', 'Response for email-a', 1),
    )
    expect(mocks.saveDraft).not.toHaveBeenCalled()
  })
})

describe('ReviewQueue integration — unlocking a blocked conversation', () => {
  const blocked = {
    approvals: [
      {
        thread_id: 'thread-1',
        message_id: 'email-a',
        status: 'uncertain' as const,
        draft_id: null,
        approved_at: 1762500000,
        updated_at: 1762500000,
      },
    ],
  }

  it('re-checks Gmail on request and then allows saving again', async () => {
    mocks.draftHistory.mockResolvedValueOnce(blocked).mockResolvedValue({ approvals: [] })
    mocks.resolveDraft.mockResolvedValue({
      thread_id: 'thread-1',
      resolution: 'released',
      draft_id: null,
      sent: false,
    })
    mount()
    selectEmail('Approval request A')
    generate()
    const unlock = await screen.findByRole('button', { name: /I checked Gmail/ })
    expect(screen.queryByRole('button', { name: /Approve & save to Gmail Drafts/ })).toBeNull()
    fireEvent.click(unlock)
    await waitFor(() => expect(mocks.resolveDraft).toHaveBeenCalledWith('thread-1'))
    expect(
      await screen.findByRole('button', { name: /Approve & save to Gmail Drafts/ }),
    ).toBeTruthy()
    expect(screen.getByText(/No Gmail draft exists in this conversation/)).toBeTruthy()
    expect(mocks.saveDraft).not.toHaveBeenCalled()
  })

  it('does nothing when the owner has not confirmed checking Gmail', async () => {
    mocks.draftHistory.mockResolvedValue(blocked)
    vi.stubGlobal(
      'confirm',
      vi.fn(() => false),
    )
    mount()
    selectEmail('Approval request A')
    fireEvent.click(await screen.findByRole('button', { name: /I checked Gmail/ }))
    expect(mocks.resolveDraft).not.toHaveBeenCalled()
  })

  it('says when a reply uses calendar availability, or why it could not', async () => {
    mocks.previewDraft.mockResolvedValueOnce({ ...draft('email-a'), calendar_status: 'used' })
    render(
      <ReviewQueue
        messages={messages}
        assessments={assessments}
        assessmentDate={null}
        onInbox={vi.fn()}
      />,
    )
    fireEvent.click(await screen.findByText('Approval request A'))
    fireEvent.click(await screen.findByRole('button', { name: 'Generate suggested reply' }))
    await screen.findByText(/states your availability from Google Calendar/)
    mocks.previewDraft.mockResolvedValueOnce({ ...draft('email-a'), calendar_status: 'permission' })
    fireEvent.click(screen.getByRole('button', { name: 'Regenerate suggested reply' }))
    await screen.findByText(/allow the Calendar permission/)
    expect(screen.queryByText(/states your availability/)).toBeNull()
  })

  describe('calendar hold', () => {
    const start = '2027-01-07T21:00:00+00:00'
    const end = '2027-01-07T21:30:00+00:00'
    const free = "I'm available on Thursday, January 7 at 3:00 PM CST."
    const held = "I'm available on Thursday, January 7 at 3:00 PM CST and have penciled that in."
    const hold = {
      title: 'Hold: Budget with Alex',
      minutes: 30,
      time_zone: 'America/Chicago',
      options: [{ start, end }],
      sentence: free,
      event: null,
    }
    const added = {
      message_id: 'email-a',
      created: true,
      previous_sentence: free,
      hold: {
        ...hold,
        sentence: held,
        event: {
          title: hold.title,
          start,
          end,
          link: 'https://www.google.com/calendar/event?eid=1',
        },
      },
    }
    async function openReply(body = `Hi,\n\n${free}`) {
      mocks.previewDraft.mockResolvedValue({ ...draft('email-a', body), hold })
      render(
        <ReviewQueue
          messages={messages}
          assessments={assessments}
          assessmentDate={null}
          onInbox={vi.fn()}
        />,
      )
      fireEvent.click(await screen.findByText('Approval request A'))
      fireEvent.click(await screen.findByRole('button', { name: 'Generate suggested reply' }))
      return await screen.findByRole('button', { name: 'Add hold to calendar' })
    }

    it('adds nothing until clicked, then updates the reply', async () => {
      mocks.addCalendarHold.mockResolvedValue(added)
      const button = await openReply()
      expect(mocks.addCalendarHold).not.toHaveBeenCalled()
      fireEvent.click(button)
      await screen.findByText('Tentative hold on your calendar')
      expect(mocks.addCalendarHold).toHaveBeenCalledWith(
        'email-a',
        hold.title,
        '2027-01-07T21:00:00.000Z',
        30,
      )
      expect((screen.getByLabelText(/Reply body/) as HTMLTextAreaElement).value).toBe(
        `Hi,\n\n${held}`,
      )
      expect(screen.queryByText(/does not mention this hold/)).toBeNull()
    })

    it('leaves an edited reply alone and shows the sentence to add', async () => {
      mocks.addCalendarHold.mockResolvedValue(added)
      const button = await openReply()
      const editor = screen.getByLabelText(/Reply body/) as HTMLTextAreaElement
      fireEvent.change(editor, { target: { value: 'My own words' } })
      fireEvent.click(button)
      await screen.findByText(/does not mention this hold/)
      expect(editor.value).toBe('My own words')
    })

    it('keeps edits made while the hold is being added', async () => {
      const pending = deferred<typeof added>()
      mocks.addCalendarHold.mockReturnValue(pending.promise)
      fireEvent.click(await openReply())
      const editor = screen.getByLabelText(/Reply body/) as HTMLTextAreaElement
      fireEvent.change(editor, { target: { value: `Hello Alex, ${free} Bring notes.` } })
      pending.resolve(added)
      await screen.findByText('Tentative hold on your calendar')
      expect(editor.value).toBe(`Hello Alex, ${held} Bring notes.`)
    })

    it('keeps the reply unchanged when the hold fails', async () => {
      mocks.addCalendarHold.mockRejectedValue(new Error('You are no longer free at that time'))
      fireEvent.click(await openReply())
      await screen.findByText(/no longer free/)
      expect((screen.getByLabelText(/Reply body/) as HTMLTextAreaElement).value).toContain(free)
      expect(screen.queryByText(/penciled/)).toBeNull()
    })
  })
})
