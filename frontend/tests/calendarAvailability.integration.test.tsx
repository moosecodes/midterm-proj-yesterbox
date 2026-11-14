import React from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

const mocks = vi.hoisted(() => ({ calendarAvailability: vi.fn() }))
vi.mock('../src/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/api')>()),
  api: mocks,
}))
import CalendarAvailability from '../src/CalendarAvailability'
import { ApiError } from '../src/api'

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

function fillAndSubmit() {
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-11-16T09:00' } })
  fireEvent.change(screen.getByLabelText('Until'), { target: { value: '2026-11-16T12:00' } })
  fireEvent.click(screen.getByRole('button', { name: 'Check availability' }))
}

const result = {
  calendar_count: 2,
  checked_at: '2026-11-16T14:00:00Z',
  duration_minutes: 30,
  busy: [],
  available: [{ start: '2026-11-16T15:00:00Z', end: '2026-11-16T18:00:00Z' }],
  more_available: false,
}

describe('calendar availability', () => {
  it('checks local inputs as explicit UTC timestamps and clears results after edits', async () => {
    mocks.calendarAvailability.mockResolvedValue(result)
    render(<CalendarAvailability />)
    fillAndSubmit()
    await screen.findByText('2 owned calendars checked')
    expect(mocks.calendarAvailability).toHaveBeenCalledWith(
      new Date('2026-11-16T09:00').toISOString(),
      new Date('2026-11-16T12:00').toISOString(),
      30,
    )
    fireEvent.change(screen.getByLabelText('Meeting duration'), { target: { value: '60' } })
    expect(screen.queryByText('2 owned calendars checked')).toBeNull()
  })

  it('offers reconnection when Google permission is missing', async () => {
    mocks.calendarAvailability.mockRejectedValue(new ApiError(403, 'Calendar permission required'))
    render(<CalendarAvailability />)
    fillAndSubmit()
    await screen.findByRole('alert')
    expect(screen.getByRole('link', { name: 'Reconnect Google' }).getAttribute('href')).toBe(
      '/auth/login',
    )
    expect(screen.queryByText('No busy periods in the selected range.')).toBeNull()
  })

  it('does not show an outdated response after the time range changes', async () => {
    let resolve!: (value: typeof result) => void
    mocks.calendarAvailability.mockReturnValue(
      new Promise((done) => {
        resolve = done
      }),
    )
    render(<CalendarAvailability />)
    fillAndSubmit()
    fireEvent.change(screen.getByLabelText('Until'), { target: { value: '2026-11-16T13:00' } })
    resolve(result)
    await waitFor(() => expect(screen.queryByText('2 owned calendars checked')).toBeNull())
  })

  it('reports that no meeting windows fit without claiming an API failure is free time', async () => {
    mocks.calendarAvailability.mockResolvedValue({
      ...result,
      available: [],
      busy: [{ start: '2026-11-16T15:00:00Z', end: '2026-11-16T18:00:00Z' }],
    })
    render(<CalendarAvailability />)
    fillAndSubmit()
    await screen.findByText('No windows long enough were found.')
    expect(screen.queryByText('No busy periods in the selected range.')).toBeNull()
  })
})
