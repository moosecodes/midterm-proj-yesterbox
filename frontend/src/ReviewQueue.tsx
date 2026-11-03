import { useEffect, useMemo, useState } from 'react'
import { AlertCircle, ArrowLeft, CheckCircle2, Clock3, Mail, RefreshCw, ShieldCheck, Save, Sparkles } from 'lucide-react'
import { api, type Assessment, type Message, type MessageDetail } from './api'
import { assessmentCoverage, getPriorityTotals, reviewQueue } from './review'

export default function ReviewQueue({ messages, assessments, assessmentDate, onInbox }: {
  messages: Message[]
  assessments: Assessment[]
  assessmentDate: string | null
  onInbox: (messageId: string) => void
}) {
  const queue = useMemo(() => reviewQueue(messages, assessments), [messages, assessments])
  const coverage = useMemo(() => assessmentCoverage(messages, assessments), [messages, assessments])
  const totals = useMemo(() => getPriorityTotals(messages, assessments), [messages, assessments])
  const [selected, setSelected] = useState<string | null>(null)
  const [detail, setDetail] = useState<MessageDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [reply, setReply] = useState('')
  const [draftTo, setDraftTo] = useState('')
  const [draftSubject, setDraftSubject] = useState('')
  const [generating, setGenerating] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const selectedItem = queue.find(item => item.message.message_id === selected)
  useEffect(() => {
    if (!selected) { setDetail(null); setError(null); return }
    let alive = true
    setLoading(true); setDetail(null); setError(null); setReply(''); setDraftTo(''); setDraftSubject(''); setSaved(false)
    api.message(selected).then(value => { if (alive) setDetail(value) }).catch(err => {
      if (alive) setError(err instanceof Error ? err.message : 'Unable to load email')
    }).finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [selected])

  async function generateReply() {
    if (!selectedItem || generating) return
    setGenerating(true); setError(null); setSaved(false); setReply('')
    try {
      const draft = await api.previewDraft(selectedItem.message.message_id)
      setReply(draft.body); setDraftTo(draft.to); setDraftSubject(draft.subject)
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to generate reply') }
    finally { setGenerating(false) }
  }
  async function saveReply() {
    if (!selectedItem || saving || !reply.trim() || saved) return
    if (!window.confirm('Save this reviewed reply to Gmail Drafts? This will not send the email.')) return
    setSaving(true); setError(null)
    try { await api.saveDraft(selectedItem.message.message_id, reply); setSaved(true) }
    catch (err) { setError(err instanceof Error ? err.message : 'Unable to save draft') }
    finally { setSaving(false) }
  }
  return <div className="review-workspace">
    <section className="panel review-overview">
      <div className="panel-title"><div><h2>AI triage</h2><p>{assessmentDate ? `Latest completed run: ${new Date(assessmentDate).toLocaleString()}` : 'No completed assessment yet'}</p></div><ShieldCheck size={19}/></div>
      <div className="review-metrics">
        <div><strong>{queue.length}</strong><span>Recommended replies</span></div>
        <div><strong>{coverage.assessed}/{coverage.total}</strong><span>Current inbox assessed</span></div>
        <div><strong>{coverage.unassessed}</strong><span>Not assessed</span></div>
      </div>
      <div className="review-coverage" role="progressbar" aria-label="Assessment coverage" aria-valuemin={0} aria-valuemax={coverage.total || 1} aria-valuenow={coverage.assessed}>
        <div style={{ width: `${coverage.total ? (100 * coverage.assessed / coverage.total) : 0}%` }}/>
      </div>
      <p className="review-footnote">Priorities refer only to emails in the loaded inbox. Assessments are AI recommendations, not instructions to act automatically.</p>
      <div className="review-priorities"><span className="priority high">{totals.high} high</span><span className="priority medium">{totals.medium} medium</span><span className="priority low">{totals.low} low</span></div>
    </section>
    <div className="review-columns">
      <section className="panel">
        <div className="panel-title"><div><h2>Reply review queue</h2><p>Only messages flagged as needing an email reply</p></div><Mail size={18}/></div>
        {!assessmentDate && <p className="empty">Run an AI assessment first. No reply decisions have been made.</p>}
        {assessmentDate && !queue.length && <div className="review-empty"><CheckCircle2 size={28}/><strong>No replies recommended</strong><span>You can still review any message manually from Inbox.</span></div>}
        {queue.map(item => <button className={`review-row ${selected === item.message.message_id ? 'chosen' : ''}`} key={item.message.message_id} onClick={() => setSelected(item.message.message_id)}>
          <div className="review-row-top"><span className={`priority ${item.assessment.priority.toLowerCase()}`}>{item.assessment.priority}</span><small>{item.message.date_received}</small></div>
          <strong>{item.message.subject || '(No subject)'}</strong><span>{item.message.sender}</span><p>{item.assessment.summary}</p>
        </button>)}
      </section>
      <section className="panel">
        <div className="panel-title"><div><h2>Review decision</h2><p>No email is drafted or sent automatically</p></div><ShieldCheck size={18}/></div>
        {!selectedItem && <div className="inbox-placeholder"><Clock3 size={28}/><strong>Select a recommended reply</strong><span>Review the AI recommendation, then open the email in Inbox to decide what to do.</span></div>}
        {selectedItem && <div className="review-detail">
          <button className="review-back" onClick={() => setSelected(null)}><ArrowLeft size={15}/> Back to queue</button>
          <h3>{selectedItem.message.subject}</h3>
          <span className={`priority ${selectedItem.assessment.priority.toLowerCase()}`}>{selectedItem.assessment.priority} priority</span>
          <dl><dt>AI summary</dt><dd>{selectedItem.assessment.summary}</dd><dt>Recommended action</dt><dd>{selectedItem.assessment.recommended_action}</dd><dt>Category</dt><dd>{selectedItem.assessment.category}</dd><dt>Deadline</dt><dd>{selectedItem.assessment.deadline || 'None detected'}</dd></dl>
          {loading && <p className="review-footnote"><RefreshCw size={14}/> Loading original email…</p>}
          {error && <p className="reader-error"><AlertCircle size={15}/>{error}</p>}
          {detail && <div className="review-original"><strong>Original message (read-only)</strong><div>{detail.body_text || '(No plain-text content)'}</div></div>}
          <div className="draft-workspace">
            <h4>AI reply draft</h4>
            <p>Generate a suggestion, review and edit it, then explicitly approve saving a Gmail draft. Nothing is sent.</p>
            {!saved && <button type="button" className="outline-button" onClick={() => void generateReply()} disabled={generating || saving}>
              <Sparkles size={16}/>{generating ? 'Generating…' : reply ? 'Regenerate suggested reply' : 'Generate suggested reply'}
            </button>}
            {reply && <div className="draft-editor">
              <dl><dt>To</dt><dd>{draftTo}</dd><dt>Subject</dt><dd>{draftSubject}</dd></dl>
              <label htmlFor="draft-body">Reply body — editable</label>
              <textarea id="draft-body" value={reply} maxLength={8000} rows={9} disabled={saved || saving} onChange={e => setReply(e.target.value)}/>
              <div className="draft-actions"><small>{reply.length}/8000 characters</small>
                {saved ? <span className="draft-saved"><CheckCircle2 size={17}/> Saved to Gmail Drafts; not sent</span> :
                <button type="button" className="primary-button" onClick={() => void saveReply()} disabled={!reply.trim() || saving || generating}><Save size={16}/>{saving ? 'Saving…' : 'Approve & save to Gmail Drafts'}</button>}
              </div>
            </div>}
          </div>
          <button className="outline-button" onClick={() => onInbox(selectedItem.message.message_id)}>Open in Inbox</button>
          <p className="review-footnote">Drafts are created only after your approval. Yesterbox never sends mail.</p>
        </div>}
      </section>
    </div>
  </div>
}
