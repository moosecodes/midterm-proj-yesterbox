import { useEffect, useMemo, useState } from 'react'
import {
  ArrowDownUp,
  ArrowLeft,
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  Search,
  X,
  Paperclip,
} from 'lucide-react'
import { api, type Message, type Assessment, type MessageDetail } from './api'

type Priority = 'all' | 'high' | 'medium' | 'low' | 'unassessed'
type Sort = 'newest' | 'oldest' | 'priority'
const PRIORITY_RANK: Record<string, number> = { high: 0, medium: 1, low: 2 }
const rank = (p?: string) => PRIORITY_RANK[p?.toLowerCase() || ''] ?? 3
export const PAGE_SIZE = 25
const dateNumber = (value: string) => {
  const match = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(value)
  return match ? new Date(Number(match[3]), Number(match[1]) - 1, Number(match[2])).getTime() : 0
}

export default function InboxView({
  messages,
  assessments,
  count,
  focusId,
  page = 1,
  total = count,
  hasNext = false,
  pageBusy = false,
  onPage,
}: {
  messages: Message[]
  assessments: Assessment[]
  count: number
  focusId?: string | null
  /** 1-based page number; pages hold up to PAGE_SIZE messages. */
  page?: number
  total?: number
  hasNext?: boolean
  pageBusy?: boolean
  onPage?: (direction: 1 | -1) => void
}) {
  const [query, setQuery] = useState('')
  const [priority, setPriority] = useState<Priority>('all')
  const [sort, setSort] = useState<Sort>('newest')
  const [selectedId, setSelectedId] = useState<string | null>(focusId || null)
  useEffect(() => {
    if (focusId) setSelectedId(focusId)
  }, [focusId])
  const [detail, setDetail] = useState<MessageDetail | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const byId = useMemo(() => new Map(assessments.map((a) => [a.message_id, a])), [assessments])

  const filtered = useMemo(
    () =>
      messages
        .filter((m) => {
          const a = byId.get(m.message_id)
          const matchesText = `${m.sender} ${m.subject}`
            .toLocaleLowerCase()
            .includes(query.trim().toLocaleLowerCase())
          const matchesPriority =
            priority === 'all' ||
            (priority === 'unassessed' ? !a : a?.priority.toLowerCase() === priority)
          return matchesText && matchesPriority
        })
        .sort((a, b) => {
          if (sort === 'priority')
            return (
              rank(byId.get(a.message_id)?.priority) - rank(byId.get(b.message_id)?.priority) ||
              dateNumber(b.date_received) - dateNumber(a.date_received)
            )
          return sort === 'newest'
            ? dateNumber(b.date_received) - dateNumber(a.date_received)
            : dateNumber(a.date_received) - dateNumber(b.date_received)
        }),
    [messages, byId, query, priority, sort],
  )

  useEffect(() => {
    if (!selectedId) {
      setDetail(null)
      setError(null)
      return
    }
    let active = true
    setPending(true)
    setDetail(null)
    setError(null)
    api
      .message(selectedId)
      .then((result) => {
        if (active) setDetail(result)
      })
      .catch((e) => {
        if (active) setError(e instanceof Error ? e.message : 'Unable to load message')
      })
      .finally(() => {
        if (active) setPending(false)
      })
    return () => {
      active = false
    }
  }, [selectedId])

  return (
    <div className="inbox-workspace">
      <section className="panel inbox-browser">
        <div className="panel-title">
          <div>
            <h2>Inbox</h2>
            <p>
              {count
                ? `${(page - 1) * PAGE_SIZE + 1}–${(page - 1) * PAGE_SIZE + count} of ${total}`
                : `0 of ${total}`}
              {filtered.length !== count && ` · ${filtered.length} match`}
            </p>
          </div>
          <ArrowDownUp size={17} />
        </div>
        <div className="inbox-filters">
          <label className="inbox-search">
            <Search size={17} />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Search sender or subject"
              placeholder="Search sender or subject"
            />
          </label>
          <div className="filter-row">
            <label>
              Priority{' '}
              <select value={priority} onChange={(e) => setPriority(e.target.value as Priority)}>
                <option value="all">All</option>
                <option value="high">High</option>
                <option value="medium">Medium</option>
                <option value="low">Low</option>
                <option value="unassessed">Not assessed</option>
              </select>
            </label>
            <label>
              Sort{' '}
              <select value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
                <option value="newest">Newest</option>
                <option value="oldest">Oldest</option>
                <option value="priority">Priority</option>
              </select>
            </label>
          </div>
        </div>
        <div className="inbox-results">
          {filtered.map((m) => {
            const a = byId.get(m.message_id)
            return (
              <button
                key={m.message_id}
                type="button"
                onClick={() => setSelectedId(m.message_id)}
                className={`inbox-select-row ${selectedId === m.message_id ? 'chosen' : ''}`}
              >
                <span className="inbox-row-name">{m.sender.replace(/<[^>]*>/g, '').trim()}</span>
                <span className="inbox-row-date">{m.date_received}</span>
                <strong>{m.subject || '(No subject)'}</strong>
                <span className="inbox-row-summary">{a?.summary || 'No AI assessment yet'}</span>
                {a && (
                  <span
                    className={`priority ${a.priority.toLowerCase() === 'high' ? 'high' : a.priority.toLowerCase() === 'medium' ? 'medium' : 'low'}`}
                  >
                    {a.priority}
                  </span>
                )}
              </button>
            )
          })}
          {!filtered.length && <p className="empty">No messages match these filters.</p>}
        </div>
        {onPage && (page > 1 || hasNext) && (
          <nav className="inbox-pager" aria-label="Inbox pages">
            <button
              type="button"
              className="text-button"
              onClick={() => onPage(-1)}
              disabled={pageBusy || page <= 1}
            >
              <ChevronLeft size={16} /> Newer
            </button>
            <span>Page {page}</span>
            <button
              type="button"
              className="text-button"
              onClick={() => onPage(1)}
              disabled={pageBusy || !hasNext}
            >
              Older <ChevronRight size={16} />
            </button>
          </nav>
        )}
        <p className="inbox-hint">
          Shows {PAGE_SIZE} messages per page, newest first. Filters apply to this page. Priority
          comes from your latest completed assessment.
        </p>
      </section>
      <section className="panel inbox-reading-panel" aria-live="polite">
        {!selectedId && (
          <div className="inbox-placeholder">
            <Search size={28} />
            <strong>Select a message</strong>
            <span>Read the email and its AI assessment without changing your Gmail inbox.</span>
          </div>
        )}
        {selectedId && (
          <>
            <div className="reading-toolbar">
              <button type="button" onClick={() => setSelectedId(null)}>
                <ArrowLeft size={16} /> Back
              </button>
              <button type="button" onClick={() => setSelectedId(null)} aria-label="Close message">
                <X size={18} />
              </button>
            </div>
            {pending && <p className="empty">Loading message…</p>}
            {error && (
              <div className="reader-error">
                <AlertCircle size={17} />
                {error}
              </div>
            )}
            {detail && (
              <article className="reading-content">
                <h2>{detail.subject || '(No subject)'}</h2>
                <dl>
                  <dt>From</dt>
                  <dd>{detail.sender}</dd>
                  <dt>To</dt>
                  <dd>{detail.recipient}</dd>
                  <dt>Date</dt>
                  <dd>{detail.date}</dd>
                </dl>
                {detail.has_attachments && (
                  <p className="attachment-note">
                    <Paperclip size={15} /> This message has attachments. Attachments are not
                    downloaded.
                  </p>
                )}
                <div className="plain-message">
                  {detail.body_text || '(No displayable text body)'}
                </div>
                {detail.truncated && (
                  <p className="inbox-hint">Message text was truncated for safety.</p>
                )}
                {byId.get(selectedId) ? (
                  <div className="reading-assessment">
                    <h3>AI assessment</h3>
                    <div>
                      <strong>Priority:</strong> {byId.get(selectedId)?.priority}
                    </div>
                    <div>
                      <strong>Category:</strong> {byId.get(selectedId)?.category}
                    </div>
                    <p>{byId.get(selectedId)?.summary}</p>
                    <p>
                      <strong>Recommended action:</strong>{' '}
                      {byId.get(selectedId)?.recommended_action}
                    </p>
                    <p>
                      <strong>Needs reply:</strong>{' '}
                      {byId.get(selectedId)?.needs_reply ? 'Yes' : 'No'}
                    </p>
                    {byId.get(selectedId)?.deadline && (
                      <p>
                        <strong>Deadline:</strong> {byId.get(selectedId)?.deadline}
                      </p>
                    )}
                    {byId.get(selectedId)?.body_truncated && (
                      <p className="draft-notice" role="note">
                        This email is longer than Yesterbox reads, so the assessment covers only the
                        beginning. Read the full message before acting.
                      </p>
                    )}
                  </div>
                ) : (
                  <p className="inbox-hint">
                    This message has no assessment in the latest completed job.
                  </p>
                )}
              </article>
            )}
          </>
        )}
      </section>
    </div>
  )
}
