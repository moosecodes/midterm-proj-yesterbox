import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Clock3,
  Mail,
  RefreshCw,
  ShieldCheck,
  Save,
  Sparkles,
} from 'lucide-react'
import {
  api,
  type Assessment,
  type CalendarHold as Hold,
  type DraftApproval,
  type GmailDraft,
  type HoldAdded,
  type Message,
  type MessageDetail,
} from './api'
import { assessmentCoverage, getPriorityTotals, reviewQueue } from './review'
import { createDraftSafety } from './draftSafety'
import CalendarAvailability from './CalendarAvailability'
import CalendarHold from './CalendarHold'

const CALENDAR_NOTES = {
  used: 'This reply states your availability from Google Calendar. Check the dates and times before saving; your calendar may have changed since.',
  permission:
    'This email asks about your availability, but Yesterbox cannot read your calendar. Sign in with Google again and allow the Calendar permission, or fill in the placeholder yourself.',
  unavailable:
    'This email asks about your availability, but your calendar could not be checked. Regenerate the reply to try again, or fill in the placeholder yourself.',
  unresolved:
    'This email asks about dates that have already passed or could not be understood. Fill in the placeholder yourself.',
}

export default function ReviewQueue({
  messages,
  assessments,
  assessmentDate,
  onInbox,
}: {
  messages: Message[]
  assessments: Assessment[]
  assessmentDate: string | null
  onInbox: (messageId: string) => void
}) {
  const queue = useMemo(() => reviewQueue(messages, assessments), [messages, assessments])
  const coverage = useMemo(() => assessmentCoverage(messages, assessments), [messages, assessments])
  const totals = useMemo(() => getPriorityTotals(messages, assessments), [messages, assessments])
  const [selected, setSelected] = useState<string | null>(null)
  // Selection and preview generation IDs guard against out-of-order promises.
  const draftSafetyRef = useRef(createDraftSafety())
  const generationEpochRef = useRef(0)
  const lastStoredTextRef = useRef('')
  function chooseMessage(messageId: string | null) {
    if (selected && revision !== null && (savingLocal || reply !== lastStoredTextRef.current)) {
      setLocalError('Working reply is still saving locally; retry navigation shortly.')
      return
    }
    if (!draftSafetyRef.current.select(messageId)) return // Pin context during Gmail write.
    generationEpochRef.current += 1
    setGenerating(false)
    setSelected(messageId)
  }
  const [detail, setDetail] = useState<MessageDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [reply, setReply] = useState('')
  const [draftTo, setDraftTo] = useState('')
  const [draftSubject, setDraftSubject] = useState('')
  const [generating, setGenerating] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [revision, setRevision] = useState<number | null>(null)
  const [savingLocal, setSavingLocal] = useState(false)
  const [localError, setLocalError] = useState<string | null>(null)
  const [staleConversation, setStaleConversation] = useState(false)
  const [hold, setHold] = useState<Hold | null>(null)
  // Tied to its message, so another email's note is never shown.
  const [calendarNote, setCalendarNote] = useState<{ messageId: string; text: string } | null>(null)
  const [approvals, setApprovals] = useState<DraftApproval[]>([])
  const [gmailDrafts, setGmailDrafts] = useState<GmailDraft[]>([])
  const [draftsLoading, setDraftsLoading] = useState(false)
  const [draftsError, setDraftsError] = useState<string | null>(null)
  const [draftsPartial, setDraftsPartial] = useState(false)
  const [resolving, setResolving] = useState(false)
  const [resolveNote, setResolveNote] = useState<string | null>(null)
  async function refreshDrafts() {
    setDraftsLoading(true)
    setDraftsError(null)
    try {
      const [history, existing] = await Promise.all([api.draftHistory(), api.gmailDrafts()])
      setApprovals(history.approvals)
      setGmailDrafts(existing.drafts)
      setDraftsPartial(existing.next_page_available)
    } catch (err) {
      setDraftsError(err instanceof Error ? err.message : 'Unable to load draft status')
    } finally {
      setDraftsLoading(false)
    }
  }
  useEffect(() => {
    void refreshDrafts()
  }, [])
  const selectedItem = queue.find((item) => item.message.message_id === selected)
  const approval = approvals.find((item) => item.message_id === selected)
  useEffect(() => {
    if (selected && !queue.some((item) => item.message.message_id === selected)) chooseMessage(null)
    // chooseMessage only calls state setters and is recreated every render;
    // listing it would re-run this effect on each render for no change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queue, selected])
  useEffect(() => {
    if (!selected) {
      setDetail(null)
      setError(null)
      setReply('')
      setRevision(null)
      lastStoredTextRef.current = ''
      return
    }
    let alive = true
    const selectedId = selected
    const epoch = generationEpochRef.current
    setSavingLocal(false)
    setLoading(true)
    setDetail(null)
    setError(null)
    setLocalError(null)
    setReply('')
    setRevision(null)
    lastStoredTextRef.current = ''
    setDraftTo('')
    setDraftSubject('')
    setSaved(false)
    setStaleConversation(false)
    setHold(null)
    setResolveNote(null)
    api
      .message(selectedId)
      .then((value) => {
        if (alive) setDetail(value)
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : 'Unable to load email')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    api
      .localDraft(selectedId)
      .then((draft) => {
        if (
          !alive ||
          !draft ||
          epoch !== generationEpochRef.current ||
          draft.message_id !== selectedId
        )
          return
        setReply(draft.body)
        setDraftTo(draft.to)
        setDraftSubject(draft.subject)
        setStaleConversation(draft.stale_conversation)
        setHold(draft.hold ?? null)
        setRevision(draft.revision)
        setSaved(draft.synced)
        lastStoredTextRef.current = draft.body
      })
      .catch((err) => {
        if (alive)
          setLocalError(
            err instanceof Error ? err.message : 'Unable to restore saved working reply',
          )
      })
    return () => {
      alive = false
    }
  }, [selected])

  // Debounced encrypted server-side autosave; revisions stop late requests
  // from overwriting a newer AI generation or an edit from another tab.
  useEffect(() => {
    if (
      !selected ||
      revision === null ||
      savingLocal ||
      generating ||
      saving ||
      reply === lastStoredTextRef.current
    )
      return
    const messageId = selected
    const body = reply
    const expected = revision
    const timer = window.setTimeout(() => {
      setSavingLocal(true)
      setLocalError(null)
      void api
        .editLocalDraft(messageId, body, expected)
        .then((result) => {
          if (!draftSafetyRef.current.isSelected(messageId)) return
          lastStoredTextRef.current = body
          setRevision(result.revision)
        })
        .catch((err) => {
          if (draftSafetyRef.current.isSelected(messageId))
            setLocalError(err instanceof Error ? err.message : 'Unable to save working reply')
        })
        .finally(() => {
          if (draftSafetyRef.current.isSelected(messageId)) setSavingLocal(false)
        })
    }, 600)
    return () => window.clearTimeout(timer)
  }, [selected, reply, revision, savingLocal, generating, saving])

  useEffect(() => {
    if (revision === null || (!savingLocal && reply === lastStoredTextRef.current)) return
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [reply, revision, savingLocal])

  async function generateReply() {
    if (
      !selectedItem ||
      generating ||
      saving ||
      savingLocal ||
      (revision !== null && reply !== lastStoredTextRef.current)
    )
      return
    const messageId = selectedItem.message.message_id
    const requestId = draftSafetyRef.current.beginPreview(messageId)
    if (requestId === null) return
    generationEpochRef.current += 1
    setGenerating(true)
    setError(null)
    setLocalError(null)
    setCalendarNote(null)
    try {
      const draft = await api.previewDraft(messageId)
      if (!draftSafetyRef.current.isCurrentPreview(messageId, requestId)) return
      if (!draftSafetyRef.current.acceptsPreview(messageId, requestId, draft.message_id))
        throw new Error('Draft response does not match the selected email')
      lastStoredTextRef.current = draft.body
      setReply(draft.body)
      setDraftTo(draft.to)
      setDraftSubject(draft.subject)
      setStaleConversation(draft.stale_conversation === true)
      setHold(draft.hold ?? null)
      setRevision(draft.revision)
      setSaved(false)
      if (draft.calendar_status)
        setCalendarNote({ messageId, text: CALENDAR_NOTES[draft.calendar_status] })
    } catch (err) {
      if (draftSafetyRef.current.isCurrentPreview(messageId, requestId))
        setError(err instanceof Error ? err.message : 'Unable to generate reply')
    } finally {
      if (draftSafetyRef.current.finishPreview(messageId, requestId)) setGenerating(false)
    }
  }
  function holdAdded(result: HoldAdded) {
    if (!draftSafetyRef.current.isSelected(result.message_id)) return
    setHold(result.hold)
    // Swap the sentence only if it is still as generated; autosave stores it.
    // Otherwise the panel shows the text to add.
    // Read the current text: it may have been edited while the hold was added.
    if (result.previous_sentence === result.hold.sentence) return
    setReply((current) => {
      const parts = current.split(result.previous_sentence)
      return parts.length === 2 ? parts.join(result.hold.sentence) : current
    })
    setSaved(false)
  }
  async function saveReply() {
    if (
      !selectedItem ||
      saving ||
      generating ||
      savingLocal ||
      revision === null ||
      reply !== lastStoredTextRef.current ||
      !reply.trim() ||
      saved ||
      (approval && approval.status !== 'saved') ||
      staleConversation
    )
      return
    const messageId = selectedItem.message.message_id
    if (!draftSafetyRef.current.isSelected(messageId)) return
    const replacing = approval?.status === 'saved'
    if (
      !window.confirm(
        replacing
          ? 'Replace the existing Gmail draft with this reviewed working reply? This will NOT send the email.'
          : 'Save this reviewed reply to Gmail Drafts? This will NOT send the email.',
      )
    )
      return
    // Guard in the same tick against double-clicks, and pin the target message.
    if (!draftSafetyRef.current.beginSave(messageId)) return
    setSaving(true)
    setError(null)
    try {
      if (replacing) await api.updateDraft(messageId, reply, revision)
      else await api.saveDraft(messageId, reply, revision)
      if (draftSafetyRef.current.isSelected(messageId)) setSaved(true)
      await refreshDrafts()
    } catch (err) {
      if (draftSafetyRef.current.isSelected(messageId))
        setError(err instanceof Error ? err.message : 'Unable to save draft')
    } finally {
      draftSafetyRef.current.finishSave(messageId)
      setSaving(false)
    }
  }
  async function resolveBlocked() {
    if (!approval || approval.status === 'saved' || resolving || saving) return
    const messageId = approval.message_id
    if (
      !window.confirm(
        'Have you checked Gmail Drafts for this conversation? Yesterbox will look again and unlock saving. This reads Gmail only; nothing is written or sent.',
      )
    )
      return
    setResolving(true)
    setError(null)
    setResolveNote(null)
    try {
      const result = await api.resolveDraft(approval.thread_id)
      await refreshDrafts()
      if (draftSafetyRef.current.isSelected(messageId))
        setResolveNote(
          result.resolution === 'adopted'
            ? 'Found one Gmail draft in this conversation. It is now the recorded draft; saving will update it.'
            : 'No Gmail draft exists in this conversation. You can save this reply as a new draft.',
        )
    } catch (err) {
      if (draftSafetyRef.current.isSelected(messageId))
        setError(err instanceof Error ? err.message : 'Unable to re-check Gmail')
    } finally {
      setResolving(false)
    }
  }
  return (
    <div className="review-workspace">
      <section className="panel review-overview">
        <div className="panel-title">
          <div>
            <h2>AI triage</h2>
            <p>
              {assessmentDate
                ? `Latest completed run: ${new Date(assessmentDate).toLocaleString()}`
                : 'No completed assessment yet'}
            </p>
          </div>
          <ShieldCheck size={19} />
        </div>
        <div className="review-metrics">
          <div>
            <strong>{queue.length}</strong>
            <span>Recommended replies</span>
          </div>
          <div>
            <strong>
              {coverage.assessed}/{coverage.total}
            </strong>
            <span>Current inbox assessed</span>
          </div>
          <div>
            <strong>{coverage.unassessed}</strong>
            <span>Not assessed</span>
          </div>
        </div>
        <div
          className="review-coverage"
          role="progressbar"
          aria-label="Assessment coverage"
          aria-valuemin={0}
          aria-valuemax={coverage.total || 1}
          aria-valuenow={coverage.assessed}
        >
          <div
            style={{ width: `${coverage.total ? (100 * coverage.assessed) / coverage.total : 0}%` }}
          />
        </div>
        <p className="review-footnote">
          Priorities refer only to emails in the loaded inbox. Assessments are AI recommendations,
          not instructions to act automatically.
        </p>
        <div className="review-priorities">
          <span className="priority high">{totals.high} high</span>
          <span className="priority medium">{totals.medium} medium</span>
          <span className="priority low">{totals.low} low</span>
        </div>
      </section>
      <details className="panel draft-activity">
        <summary className="panel-title">
          <div>
            <h2>Gmail Drafts & approvals</h2>
            <p>
              Account-specific draft metadata; email bodies are not stored in the approval history
            </p>
          </div>
        </summary>
        <div className="draft-activity-toolbar">
          <button
            type="button"
            className="outline-button"
            onClick={() => void refreshDrafts()}
            disabled={draftsLoading}
          >
            <RefreshCw size={15} />
            {draftsLoading ? 'Checking…' : 'Refresh drafts'}
          </button>
        </div>
        {draftsError && (
          <p className="reader-error">
            <AlertCircle size={15} />
            {draftsError}
          </p>
        )}
        <div className="draft-activity-summary">
          <strong>{gmailDrafts.length}</strong> Gmail drafts shown <span>•</span>{' '}
          <strong>{approvals.length}</strong> recent approvals
        </div>
        {draftsPartial && (
          <p className="review-footnote">More Gmail drafts exist beyond the 50 shown.</p>
        )}
        {approvals.length === 0 && (
          <p className="review-footnote">
            No locally recorded draft approvals yet. Existing Gmail drafts are checked separately.
          </p>
        )}
        {approvals.slice(0, 8).map((entry) => (
          <div className="draft-activity-row" key={`${entry.thread_id}-${entry.approved_at}`}>
            <span className={`draft-status ${entry.status}`}>
              {entry.status === 'uncertain' ? 'Check Gmail' : entry.status}
            </span>
            <span>{new Date(entry.approved_at * 1000).toLocaleString()}</span>
            <small>Message {entry.message_id.slice(-10)}</small>
          </div>
        ))}
      </details>
      <div className="review-columns">
        <section className="panel">
          <div className="panel-title">
            <div>
              <h2>Draft queue</h2>
              <p>Only messages flagged as needing an email reply</p>
            </div>
            <Mail size={18} />
          </div>
          {!assessmentDate && (
            <p className="empty">Run an AI assessment first. No reply decisions have been made.</p>
          )}
          {assessmentDate && !queue.length && (
            <div className="review-empty">
              <CheckCircle2 size={28} />
              <strong>No replies recommended</strong>
              <span>You can still read every message and its assessment in Inbox.</span>
            </div>
          )}
          {queue.map((item) => (
            <button
              className={`review-row ${selected === item.message.message_id ? 'chosen' : ''}`}
              key={item.message.message_id}
              onClick={() => chooseMessage(item.message.message_id)}
              disabled={
                saving || savingLocal || (revision !== null && reply !== lastStoredTextRef.current)
              }
            >
              <div className="review-row-top">
                <span className={`priority ${item.assessment.priority.toLowerCase()}`}>
                  {item.assessment.priority}
                </span>
                <small>{item.message.date_received}</small>
              </div>
              <strong>{item.message.subject || '(No subject)'}</strong>
              <span>{item.message.sender}</span>
              <p>{item.assessment.summary}</p>
            </button>
          ))}
        </section>
        <section className="panel">
          <div className="panel-title">
            <div>
              <h2>Review decision</h2>
              <p>No email is drafted or sent automatically</p>
            </div>
            <ShieldCheck size={18} />
          </div>
          {!selectedItem && (
            <div className="inbox-placeholder">
              <Clock3 size={28} />
              <strong>Select a recommended reply</strong>
              <span>
                Review the AI recommendation, then open the email in Inbox to decide what to do.
              </span>
            </div>
          )}
          {selectedItem && (
            <div className="review-detail">
              <button
                className="review-back"
                onClick={() => chooseMessage(null)}
                disabled={
                  saving ||
                  savingLocal ||
                  (revision !== null && reply !== lastStoredTextRef.current)
                }
              >
                <ArrowLeft size={15} /> Back to queue
              </button>
              <h3>{selectedItem.message.subject}</h3>
              <span className={`priority ${selectedItem.assessment.priority.toLowerCase()}`}>
                {selectedItem.assessment.priority} priority
              </span>
              <dl>
                <dt>AI summary</dt>
                <dd>{selectedItem.assessment.summary}</dd>
                <dt>Recommended action</dt>
                <dd>{selectedItem.assessment.recommended_action}</dd>
                <dt>Category</dt>
                <dd>{selectedItem.assessment.category}</dd>
                <dt>Deadline</dt>
                <dd>{selectedItem.assessment.deadline || 'None detected'}</dd>
              </dl>
              {selectedItem.assessment.body_truncated && (
                <p className="draft-notice" role="note">
                  This email is longer than Yesterbox reads, so the assessment covers only the
                  beginning. Read the full message before acting.
                </p>
              )}
              {loading && (
                <p className="review-footnote">
                  <RefreshCw size={14} /> Loading original email…
                </p>
              )}
              {error && (
                <p className="reader-error">
                  <AlertCircle size={15} />
                  {error}
                </p>
              )}
              {localError && (
                <p className="reader-error">
                  <AlertCircle size={15} />
                  {localError}
                </p>
              )}
              <button
                className="outline-button review-open-inbox"
                onClick={() => {
                  if (
                    !draftSafetyRef.current.isSaving() &&
                    !savingLocal &&
                    reply === lastStoredTextRef.current
                  )
                    onInbox(selectedItem.message.message_id)
                }}
                disabled={
                  saving ||
                  savingLocal ||
                  (revision !== null && reply !== lastStoredTextRef.current)
                }
              >
                Open in Inbox
              </button>
              {detail && (
                <details className="review-original" key={selectedItem.message.message_id}>
                  <summary>Original message (read-only)</summary>
                  <div>{detail.body_text || '(No plain-text content)'}</div>
                </details>
              )}
              {detail?.truncated && (
                <p className="draft-notice" role="alert">
                  This email is longer than 25,000 characters or some text could not be read. Reply
                  generation is disabled so no questions are silently omitted. Existing working
                  replies remain available.
                </p>
              )}
              <CalendarAvailability key={`calendar-${selectedItem.message.message_id}`} />
              <div className="draft-workspace">
                <h4>AI reply draft</h4>
                <p>
                  Generate a suggestion, review and edit it, then explicitly approve saving a Gmail
                  draft. Nothing is sent.
                </p>
                {approval?.status === 'saved' && (
                  <p className="review-footnote">
                    A Gmail draft already exists for this message. Saving the working reply will
                    replace that draft after confirmation; no additional Gmail draft will be
                    created.
                  </p>
                )}
                {approval && approval.status !== 'saved' && (
                  <p className="draft-notice">
                    A previous Gmail draft save had an unknown outcome, so saving is blocked to
                    avoid a duplicate. Check Gmail Drafts for this conversation, then let Yesterbox
                    look again.{' '}
                    <button
                      type="button"
                      className="outline-button"
                      onClick={() => void resolveBlocked()}
                      disabled={resolving || saving}
                    >
                      {resolving ? 'Checking Gmail…' : 'I checked Gmail — unlock saving'}
                    </button>
                  </p>
                )}
                {resolveNote && (
                  <p className="review-footnote" role="status">
                    {resolveNote}
                  </p>
                )}
                {staleConversation && (
                  <p className="draft-notice" role="status">
                    A newer message exists in this conversation. This preview uses the selected
                    older email and cannot be saved as a Gmail draft. Review the latest conversation
                    in Gmail before replying.
                  </p>
                )}
                <button
                  type="button"
                  className="outline-button"
                  onClick={() => void generateReply()}
                  disabled={
                    detail?.truncated === true ||
                    generating ||
                    saving ||
                    savingLocal ||
                    (revision !== null && reply !== lastStoredTextRef.current)
                  }
                >
                  <Sparkles size={16} />
                  {generating
                    ? 'Generating…'
                    : reply
                      ? 'Regenerate suggested reply'
                      : 'Generate suggested reply'}
                </button>
                {reply && calendarNote?.messageId === selectedItem.message.message_id && (
                  <p className="draft-notice" role="status">
                    {calendarNote.text}
                  </p>
                )}
                {reply && (
                  <div className="draft-editor">
                    <dl>
                      <dt>To</dt>
                      <dd>{draftTo}</dd>
                      <dt>Subject</dt>
                      <dd>{draftSubject}</dd>
                    </dl>
                    <label htmlFor="draft-body">Reply body — editable</label>
                    <textarea
                      id="draft-body"
                      value={reply}
                      maxLength={8000}
                      rows={19}
                      disabled={saving || generating}
                      onChange={(e) => {
                        setReply(e.target.value)
                        setSaved(false)
                      }}
                    />
                    {hold && (
                      <CalendarHold
                        key={`hold-${selectedItem.message.message_id}-${hold.sentence}`}
                        messageId={selectedItem.message.message_id}
                        hold={hold}
                        reply={reply}
                        disabled={saving || generating}
                        onAdded={holdAdded}
                      />
                    )}
                    <p className="review-footnote">
                      {savingLocal
                        ? 'Saving working reply locally…'
                        : reply !== lastStoredTextRef.current
                          ? 'Local changes pending…'
                          : 'Working reply saved securely in Yesterbox; not sent.'}
                    </p>
                    <div className="draft-actions">
                      <small>{reply.length}/8000 characters</small>
                      {saved ? (
                        <span className="draft-saved">
                          <CheckCircle2 size={17} /> Saved to Gmail Drafts; not sent (current
                          version)
                        </span>
                      ) : approval && approval.status !== 'saved' ? (
                        <span>
                          Gmail draft action pending review; local working reply is retained
                        </span>
                      ) : staleConversation ? (
                        <span>
                          Newer conversation message detected; local working reply cannot be saved
                          to Gmail
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="primary-button"
                          onClick={() => void saveReply()}
                          disabled={
                            !reply.trim() ||
                            saving ||
                            generating ||
                            savingLocal ||
                            revision === null ||
                            reply !== lastStoredTextRef.current
                          }
                        >
                          <Save size={16} />
                          {saving
                            ? 'Saving…'
                            : approval?.status === 'saved'
                              ? 'Approve & update Gmail draft'
                              : 'Approve & save to Gmail Drafts'}
                        </button>
                      )}
                    </div>
                  </div>
                )}
              </div>
              <p className="review-footnote">
                Drafts are created only after your approval. Yesterbox never sends mail.
              </p>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
