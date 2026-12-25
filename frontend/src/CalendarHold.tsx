import { useState } from 'react'
import { CalendarPlus, CheckCircle2 } from 'lucide-react'
import { api, ApiError, type CalendarHold as Hold, type HoldAdded } from './api'

const DURATIONS = [15, 30, 45, 60, 90, 120]
const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone
const show = (value: string) =>
  new Date(value).toLocaleString([], { dateStyle: 'full', timeStyle: 'short' })
/** Value for a datetime-local input, in the browser's time zone. */
function inputValue(value: string) {
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}

export default function CalendarHold({
  messageId,
  hold,
  reply,
  disabled,
  onAdded,
}: {
  messageId: string
  hold: Hold
  reply: string
  disabled: boolean
  onAdded: (result: HoldAdded) => void
}) {
  const [title, setTitle] = useState(hold.title)
  const [start, setStart] = useState(() =>
    hold.options.length ? inputValue(hold.options[0].start) : '',
  )
  const [minutes, setMinutes] = useState(hold.minutes)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<{ text: string; reconnect: boolean } | null>(null)

  async function add(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (adding || disabled) return
    setAdding(true)
    setError(null)
    try {
      onAdded(await api.addCalendarHold(messageId, title, new Date(start).toISOString(), minutes))
    } catch (err) {
      setError({
        text: err instanceof Error ? err.message : 'Unable to add the hold',
        reconnect: err instanceof ApiError && err.status === 403,
      })
    } finally {
      setAdding(false)
    }
  }

  if (hold.event)
    return (
      <section className="calendar-hold" aria-label="Calendar hold">
        <h5>
          <CheckCircle2 size={16} /> Tentative hold on your calendar
        </h5>
        <p>
          {hold.event.title}: {show(hold.event.start)}.{' '}
          {hold.event.link && (
            <a href={hold.event.link} target="_blank" rel="noreferrer">
              Open in Google Calendar
            </a>
          )}
        </p>
        {!reply.includes(hold.sentence) && (
          <p className="draft-notice" role="status">
            Your reply does not mention this hold. To include it, add: “{hold.sentence}”
          </p>
        )}
        <p className="calendar-hint">
          No one has been invited. Confirm, move or delete it in Google Calendar.
        </p>
      </section>
    )

  return (
    <section className="calendar-hold" aria-label="Calendar hold">
      <h5>
        <CalendarPlus size={16} /> Hold this time on your calendar
      </h5>
      <form className="calendar-form" onSubmit={(event) => void add(event)}>
        <label>
          Title
          <input
            value={title}
            maxLength={200}
            required
            onChange={(event) => setTitle(event.target.value)}
          />
        </label>
        {hold.options.length > 1 && (
          <label>
            Suggested times
            <select
              value={hold.options.find((option) => inputValue(option.start) === start)?.start ?? ''}
              onChange={(event) => event.target.value && setStart(inputValue(event.target.value))}
            >
              <option value="">Custom time</option>
              {hold.options.map((option) => (
                <option key={option.start} value={option.start}>
                  {show(option.start)}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          Start ({timezone})
          <input
            type="datetime-local"
            value={start}
            required
            onChange={(event) => setStart(event.target.value)}
          />
        </label>
        <label>
          Length
          <select value={minutes} onChange={(event) => setMinutes(Number(event.target.value))}>
            {[...new Set([...DURATIONS, hold.minutes])]
              .sort((a, b) => a - b)
              .map((value) => (
                <option key={value} value={value}>
                  {value} minutes
                </option>
              ))}
          </select>
        </label>
        <button className="outline-button" type="submit" disabled={adding || disabled}>
          {adding ? 'Adding…' : 'Add hold to calendar'}
        </button>
      </form>
      <p className="calendar-hint">
        Adds a tentative event to your main calendar and updates the reply. No one is invited.
      </p>
      {error && (
        <p className="draft-notice" role="alert">
          {error.text} {error.reconnect && <a href="/auth/login">Reconnect Google</a>}
        </p>
      )}
    </section>
  )
}
