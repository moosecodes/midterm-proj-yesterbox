import { useRef, useState } from 'react'
import { CalendarDays } from 'lucide-react'
import { api, ApiError, type CalendarAvailabilityResult } from './api'

const formatTime = (value: string) => new Date(value).toLocaleString()

export default function CalendarAvailability() {
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [duration, setDuration] = useState(30)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [reconnect, setReconnect] = useState(false)
  const [result, setResult] = useState<CalendarAvailabilityResult | null>(null)
  const requestId = useRef(0)
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone

  function invalidate() {
    requestId.current += 1
    setResult(null)
    setError(null)
    setReconnect(false)
    setBusy(false)
  }

  async function check(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const id = ++requestId.current
    setBusy(true)
    setError(null)
    setResult(null)
    setReconnect(false)
    try {
      const data = await api.calendarAvailability(
        new Date(start).toISOString(),
        new Date(end).toISOString(),
        duration,
      )
      if (id === requestId.current) setResult(data)
    } catch (err) {
      if (id !== requestId.current) return
      setError(err instanceof Error ? err.message : 'Unable to check availability')
      setReconnect(err instanceof ApiError && err.status === 403)
    } finally {
      if (id === requestId.current) setBusy(false)
    }
  }

  return (
    <section className="calendar-availability" aria-labelledby="calendar-heading">
      <h4 id="calendar-heading">
        <CalendarDays size={18} /> Calendar availability
      </h4>
      <p>
        Check all calendars you own before replying. Times use {timezone}. Only free/busy times are
        read; no events are created.
      </p>
      <form className="calendar-form" onSubmit={(event) => void check(event)}>
        <label>
          From
          <input
            type="datetime-local"
            required
            value={start}
            onChange={(event) => {
              invalidate()
              setStart(event.target.value)
            }}
          />
        </label>
        <label>
          Until
          <input
            type="datetime-local"
            required
            value={end}
            min={start || undefined}
            onChange={(event) => {
              invalidate()
              setEnd(event.target.value)
            }}
          />
        </label>
        <label>
          Meeting duration
          <select
            value={duration}
            onChange={(event) => {
              invalidate()
              setDuration(Number(event.target.value))
            }}
          >
            {[15, 30, 45, 60, 90, 120].map((minutes) => (
              <option key={minutes} value={minutes}>
                {minutes} minutes
              </option>
            ))}
          </select>
        </label>
        <button className="outline-button" type="submit" disabled={busy}>
          {busy ? 'Checking…' : 'Check availability'}
        </button>
      </form>
      <p className="calendar-hint">
        Choose a range of up to 14 days. Results include evenings and weekends within that range and
        do not confirm anyone else's availability.
      </p>
      {error && (
        <p className="draft-notice" role="alert">
          {error} {reconnect && <a href="/auth/login">Reconnect Google</a>}
        </p>
      )}
      {result && (
        <div className="calendar-result" role="status">
          <p>
            <strong>{result.calendar_count} owned calendars checked</strong> ·{' '}
            {formatTime(result.checked_at)}
          </p>
          <p>
            {result.busy.length
              ? `${result.busy.length} busy periods in the selected range.`
              : 'No busy periods in the selected range.'}
          </p>
          <h5>Available windows for a {result.duration_minutes}-minute meeting</h5>
          {result.available.length ? (
            <ul>
              {result.available.map((period) => (
                <li key={period.start}>
                  {formatTime(period.start)} – {formatTime(period.end)}
                </li>
              ))}
            </ul>
          ) : (
            <p>No windows long enough were found.</p>
          )}
          {result.more_available && (
            <p>Showing the first 20 available windows. Narrow the range to see more.</p>
          )}
          {result.busy.length > 0 && (
            <details>
              <summary>Busy periods</summary>
              <ul>
                {result.busy.map((period) => (
                  <li key={period.start}>
                    {formatTime(period.start)} – {formatTime(period.end)}
                  </li>
                ))}
              </ul>
            </details>
          )}
          <p className="calendar-hint">
            Availability can change. Review these times before adding them to your reply; calendar
            results are not automatically inserted into drafts.
          </p>
        </div>
      )}
    </section>
  )
}
