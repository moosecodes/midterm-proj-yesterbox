import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  ChevronRight,
  Clock3,
  Inbox,
  LayoutDashboard,
  LogOut,
  Mail,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Activity,
  Unplug,
  Download,
  Trash2,
} from 'lucide-react'
import InboxView from './InboxView'
import ReviewQueue from './ReviewQueue'
import MetricsView from './MetricsView'
import {
  api,
  ApiError,
  type Inbox as InboxType,
  type Job,
  type Assessment,
  type Session,
} from './api'

type View = 'overview' | 'inbox' | 'review' | 'jobs' | 'metrics'
const time = (s: string) => {
  const d = new Date(s)
  return Number.isNaN(d.valueOf()) ? s : d.toLocaleString()
}
const FAILURE_TEXT: Record<string, string> = {
  ai_budget_exceeded:
    'Your AI spending limit was reached, so no messages were assessed. Try again after the limit resets.',
  ai_budget_unavailable:
    'AI spending limits are not configured correctly, so the assessment was not run.',
  google_not_connected: 'Google is not connected. Sign in with Google again.',
  google_connection_invalid: 'The stored Google connection is invalid. Sign in with Google again.',
  google_credentials_unavailable: 'Stored Google credentials could not be read.',
  google_authorization_expired: 'Google access has expired. Sign in with Google again.',
  google_access_denied: 'Google denied access to this mailbox.',
  google_disconnected: 'Cancelled because Google was disconnected.',
  retry_exhausted: 'The assessment kept failing and retries ran out.',
  worker_interrupted: 'The worker stopped before the assessment finished.',
}
const failureText = (code: string) => FAILURE_TEXT[code] ?? 'The assessment failed.'
const badge = (p: string) =>
  p.toLowerCase() === 'high'
    ? 'priority high'
    : p.toLowerCase() === 'medium'
      ? 'priority medium'
      : 'priority low'

function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [authLoading, setAuthLoading] = useState(true)
  const [view, setView] = useState<View>('overview')
  const [inboxFocus, setInboxFocus] = useState<string | null>(null)
  const [inbox, setInbox] = useState<InboxType | null>(null)
  const [jobs, setJobs] = useState<Job[]>([])
  const [selectedJob, setSelectedJob] = useState<Job | null>(null)
  const [busy, setBusy] = useState(false)
  const [queueBusy, setQueueBusy] = useState(false)
  const [disconnectBusy, setDisconnectBusy] = useState(false)
  const [exportBusy, setExportBusy] = useState(false)
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false)
  const [deleteConfirmation, setDeleteConfirmation] = useState('')
  const [deleteBusy, setDeleteBusy] = useState(false)
  const [deletionPending, setDeletionPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    api
      .me()
      .then((s) => {
        if (active) setSession(s)
      })
      .catch((e) => {
        if (active && !(e instanceof ApiError && e.status === 401))
          setError(`Authentication check failed: ${String(e)}`)
      })
      .finally(() => {
        if (active) setAuthLoading(false)
      })
    return () => {
      active = false
    }
  }, [])

  const load = useCallback(async (silent = false) => {
    if (!silent) setBusy(true)
    try {
      const [newInbox, history] = await Promise.all([api.inbox(), api.jobs()])
      setInbox(newInbox)
      setJobs(history.jobs)
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to load dashboard')
    } finally {
      if (!silent) setBusy(false)
    }
  }, [])

  useEffect(() => {
    if (session) void load()
  }, [session, load])

  const activeJob = useMemo(
    () => jobs.find((j) => j.status === 'queued' || j.status === 'running'),
    [jobs],
  )
  useEffect(() => {
    if (!session || !activeJob) return
    const interval = window.setInterval(() => {
      void load(true)
    }, 5000)
    return () => window.clearInterval(interval)
  }, [session, activeJob, load])

  const latestCompleted = jobs.find((j) => j.status === 'completed')
  // Reload details only when a different job, or a newer version of it, is the latest.
  const latestId = latestCompleted?.id
  const latestUpdatedAt = latestCompleted?.updated_at
  const [detailJob, setDetailJob] = useState<Job | null>(null)
  useEffect(() => {
    if (!session || !latestId) {
      setDetailJob(null)
      return
    }
    let active = true
    api
      .job(latestId)
      .then((j) => {
        if (active) setDetailJob(j)
      })
      .catch(() => {
        if (active) setDetailJob(null)
      })
    return () => {
      active = false
    }
  }, [session, latestId, latestUpdatedAt])
  const assessments = useMemo(() => detailJob?.result?.assessments ?? [], [detailJob])
  const byId = useMemo(() => new Map(assessments.map((a) => [a.message_id, a])), [assessments])
  const high = assessments.filter((a) => a.priority?.toLowerCase() === 'high').length
  const replies = assessments.filter((a) => a.needs_reply).length

  async function queue() {
    setQueueBusy(true)
    setError(null)
    try {
      await api.queueAssessments()
      await load()
      setView('jobs')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to queue assessment')
    } finally {
      setQueueBusy(false)
    }
  }
  async function openJob(job: Job) {
    try {
      setSelectedJob(await api.job(job.id))
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to open job')
    }
  }
  async function logout() {
    try {
      await api.logout()
      setSession(null)
      setInbox(null)
      setJobs([])
      setSelectedJob(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to log out')
    }
  }

  async function disconnect() {
    if (
      !window.confirm(
        'Disconnect Google from Yesterbox? Queued and running jobs will be invalidated, although in-flight requests may briefly continue. Gmail messages, Gmail drafts, and Yesterbox working replies will NOT be deleted. Google may also revoke other grants to this OAuth project.',
      )
    )
      return
    setDisconnectBusy(true)
    setError(null)
    try {
      const result = await api.disconnectGoogle()
      setSession(null)
      setInbox(null)
      setJobs([])
      setSelectedJob(null)
      setError(
        result.google_revocation === 'unverified'
          ? 'Google disconnected locally. Revocation at Google could not be confirmed. Remove Yesterbox access in Google Account settings to finish revoking access.'
          : 'Google disconnected. Sign in with Google to reconnect your Yesterbox account.',
      )
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to disconnect Google')
    } finally {
      setDisconnectBusy(false)
    }
  }

  async function exportData() {
    if (exportBusy || disconnectBusy) return
    setExportBusy(true)
    setError(null)
    try {
      const blob = await api.exportMyData()
      const url = window.URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `yesterbox-data-${new Date().toISOString().slice(0, 10)}.json`
      document.body.appendChild(link)
      try {
        link.click()
      } finally {
        link.remove()
        window.setTimeout(() => window.URL.revokeObjectURL(url), 5000)
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to export account data')
    } finally {
      setExportBusy(false)
    }
  }

  async function requestDeletion() {
    if (
      !session?.account_deletion_enabled ||
      deleteConfirmation !== 'DELETE MY ACCOUNT' ||
      deleteBusy
    )
      return
    setDeleteBusy(true)
    setError(null)
    try {
      const result = await api.requestAccountDeletion(deleteConfirmation)
      if (!result.pending_operator_approval)
        throw new Error('Unexpected deletion response; contact support')
      setDeleteDialogOpen(false)
      setDeleteConfirmation('')
      setSession(null)
      setInbox(null)
      setJobs([])
      setSelectedJob(null)
      setDeletionPending(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to request account deletion')
      setDeleteDialogOpen(false)
      setDeleteConfirmation('')
    } finally {
      setDeleteBusy(false)
    }
  }

  if (deletionPending)
    return (
      <main className="center-screen" role="status">
        <div className="login-panel">
          <ShieldCheck size={30} />
          <h1>Deletion request received</h1>
          <p>
            Your Yesterbox access is disabled. Account data has not yet been permanently deleted: an
            operator must complete independent checkpoint approval and cleanup.
          </p>
          <p>
            Contact the project operator for status. Gmail messages and drafts stored at Google are
            not deleted by Yesterbox.
          </p>
        </div>
      </main>
    )
  if (authLoading)
    return (
      <div className="center-screen">
        <div className="spinner" />
        <p>Checking your session…</p>
      </div>
    )
  if (!session)
    return (
      <div className="login-page">
        <div className="login-panel">
          <div className="logo-badge">
            <Mail size={26} />
          </div>
          <p className="eyebrow">YOUR INBOX, REIMAGINED</p>
          <h1>
            Make room for
            <br />
            <em>what matters.</em>
          </h1>
          <p className="login-copy">
            Yesterbox uses AI to prioritize your Gmail inbox and surface the next best action. You
            stay in control.
          </p>
          <a className="primary-button wide" href="/auth/login">
            Continue with Google <ArrowRight size={18} />
          </a>
          <div className="login-safe">
            <ShieldCheck size={17} /> Read and assess only. Never sends email.
          </div>
          {error && <p className="error-text">{error}</p>}
        </div>
        <div className="login-art">
          <div className="art-glow" />
          <div className="art-card first">
            <span className="dot coral" /> Review your priorities{' '}
            <span className="mini">Today</span>
          </div>
          <div className="art-card second">
            <Sparkles size={17} /> 8 messages organized
          </div>
          <div className="art-card third">
            <CheckCircle2 size={18} /> You're in control
          </div>
        </div>
      </div>
    )

  return (
    <div className="app-shell">
      {deleteDialogOpen && (
        <div className="account-delete-backdrop" role="presentation">
          <section
            className="account-delete-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-title"
          >
            <h2 id="delete-title">Request account deletion</h2>
            <p>
              This immediately disables Yesterbox access, but permanent cleanup happens later after
              operator approval and verification. Gmail messages and Gmail drafts stored at Google
              are not deleted.
            </p>
            <label htmlFor="delete-confirm">
              Type <strong>DELETE MY ACCOUNT</strong> to continue
            </label>
            <input
              id="delete-confirm"
              autoFocus
              autoComplete="off"
              value={deleteConfirmation}
              onChange={(e) => setDeleteConfirmation(e.target.value)}
              disabled={deleteBusy}
            />
            <div className="account-delete-actions">
              <button
                className="outline-button"
                onClick={() => {
                  setDeleteDialogOpen(false)
                  setDeleteConfirmation('')
                }}
                disabled={deleteBusy}
              >
                Cancel
              </button>
              <button
                className="primary-button"
                onClick={() => void requestDeletion()}
                disabled={deleteBusy || deleteConfirmation !== 'DELETE MY ACCOUNT'}
              >
                {deleteBusy ? 'Submitting…' : 'Disable account and request deletion'}
              </button>
            </div>
          </section>
        </div>
      )}
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">
            <Mail size={20} />
          </span>
          <span>
            yesterbox<span className="brand-period">.</span>
          </span>
        </div>
        <div className="side-label">WORKSPACE</div>
        {(
          [
            ['overview', LayoutDashboard, 'Overview'],
            ['inbox', Inbox, 'Inbox'],
            ['review', Sparkles, 'Review queue'],
            ['jobs', Clock3, 'Assessment jobs'],
            ['metrics', Activity, 'Metrics'],
          ] as const
        ).map(([id, Icon, label]) => (
          <button
            key={id}
            className={`nav-link ${view === id ? 'active' : ''}`}
            onClick={() => setView(id)}
          >
            <Icon size={18} />
            {label}
            {id === 'inbox' && inbox && <span className="nav-count">{inbox.count}</span>}
          </button>
        ))}
        <div className="sidebar-bottom">
          <div className="security-note">
            <ShieldCheck size={19} />
            <div>
              <strong>Human in control</strong>
              <span>No automatic sending</span>
            </div>
          </div>
          <button
            className="logout"
            disabled={exportBusy || disconnectBusy}
            onClick={() => void exportData()}
          >
            <Download size={17} />
            {exportBusy ? 'Preparing export…' : 'Export my data'}
          </button>
          <button className="logout" disabled={disconnectBusy} onClick={() => void disconnect()}>
            <Unplug size={17} />
            {disconnectBusy ? 'Disconnecting…' : 'Disconnect Google'}
          </button>
          {session.account_deletion_enabled && (
            <button
              className="logout"
              disabled={deleteBusy || exportBusy || disconnectBusy}
              onClick={() => {
                setDeleteConfirmation('')
                setDeleteDialogOpen(true)
              }}
            >
              <Trash2 size={17} /> Request account deletion
            </button>
          )}
          <button
            className="logout"
            disabled={deleteBusy || disconnectBusy}
            onClick={() => void logout()}
          >
            <LogOut size={17} /> Sign out
          </button>
        </div>
      </aside>
      <main className="main">
        <header className="topbar">
          <div className="breadcrumb">
            Workspace <ChevronRight size={14} />{' '}
            <strong>
              {view === 'overview'
                ? 'Overview'
                : view === 'inbox'
                  ? 'Inbox'
                  : view === 'review'
                    ? 'Review queue'
                    : view === 'jobs'
                      ? 'Assessment jobs'
                      : 'Metrics'}
            </strong>
          </div>
          <div className="top-actions">
            <span className="connected">
              <span className="connected-dot" /> Google connected
            </span>
            <button
              className="icon-button"
              title="Refresh"
              aria-label="Refresh"
              onClick={() => void load()}
              disabled={busy}
            >
              <RefreshCw size={17} className={busy ? 'rotating' : ''} />
            </button>
            <span className="avatar">{(inbox?.account || 'Y').slice(0, 1).toUpperCase()}</span>
          </div>
        </header>
        <div className="content">
          <div className="heading-row">
            <div>
              <p className="eyebrow">YESTERBOX / {view.toUpperCase()}</p>
              <h1>
                {view === 'overview'
                  ? 'A clearer way to start.'
                  : view === 'inbox'
                    ? 'Your inbox.'
                    : view === 'review'
                      ? 'Your review queue.'
                      : view === 'jobs'
                        ? 'Assessment history.'
                        : 'Operational metrics.'}
              </h1>
              <p className="subtitle">
                {view === 'overview'
                  ? 'The important things, without the noise.'
                  : view === 'inbox'
                    ? `Recent messages from ${inbox?.account || 'your Gmail account'}`
                    : view === 'review'
                      ? 'Prioritized reply recommendations. Your decision is final.'
                      : view === 'jobs'
                        ? 'Track your AI-powered inbox reviews.'
                        : 'Account-specific job performance and reliability.'}
              </p>
            </div>
            <button
              className="primary-button"
              onClick={() => void queue()}
              disabled={queueBusy || !!activeJob}
            >
              <Sparkles size={17} />
              {queueBusy ? 'Starting…' : activeJob ? 'Assessment running' : 'Run AI assessment'}
            </button>
          </div>
          {error && (
            <div className="error-banner">
              <AlertCircle size={18} />
              <span>{error}</span>
              <button onClick={() => setError(null)}>Dismiss</button>
            </div>
          )}
          {activeJob && (
            <div className="review-running" role="status">
              <RefreshCw size={16} className="rotating" />
              <span>
                AI assessment {activeJob.status.replace('_', ' ')}. Results will refresh
                automatically.
              </span>
              <button onClick={() => setView('jobs')}>View job</button>
            </div>
          )}
          {view === 'overview' && (
            <>
              <div className="stat-grid">
                <Stat
                  icon={<Mail size={20} />}
                  label="Recent messages"
                  value={inbox?.count ?? '—'}
                  detail="From your Gmail inbox"
                />
                <Stat
                  icon={<AlertCircle size={20} />}
                  label="High priority"
                  value={detailJob ? high : '—'}
                  detail={detailJob ? 'From latest assessment' : 'Run an assessment to see'}
                />
                <Stat
                  icon={<Sparkles size={20} />}
                  label="Needs a reply"
                  value={detailJob ? replies : '—'}
                  detail="Your approval required"
                />
              </div>
              <div className="two-col">
                <section className="panel">
                  <div className="panel-title">
                    <div>
                      <h2>Recent messages</h2>
                      <p>What landed in your inbox</p>
                    </div>
                    <button className="text-button" onClick={() => setView('inbox')}>
                      View all <ArrowRight size={16} />
                    </button>
                  </div>
                  <div className="message-list">
                    {(inbox?.messages || []).slice(0, 5).map((m) => (
                      <MessageRow
                        key={m.message_id}
                        message={m}
                        assessment={byId.get(m.message_id)}
                      />
                    ))}
                    {inbox?.messages.length === 0 && <p className="empty">No recent messages.</p>}
                  </div>
                </section>
                <section className="panel">
                  <div className="panel-title">
                    <div>
                      <h2>AI assessment</h2>
                      <p>Latest processing activity</p>
                    </div>
                    <Sparkles size={20} className="accent-icon" />
                  </div>
                  {detailJob ? (
                    <>
                      <div className="assessment-head">
                        <span className="status-pill completed">
                          <CheckCircle2 size={15} /> Completed
                        </span>
                        <strong>{detailJob.result?.assessed ?? 0} analyzed</strong>
                        <p>Last run {time(detailJob.updated_at)}</p>
                      </div>
                      <div className="assessment-metrics">
                        <div>
                          <strong>{high}</strong>
                          <span>High priority</span>
                        </div>
                        <div>
                          <strong>{replies}</strong>
                          <span>Need response</span>
                        </div>
                        <div>
                          <strong>{detailJob.result?.failed ?? 0}</strong>
                          <span>Errors</span>
                        </div>
                      </div>
                      <button
                        className="outline-button"
                        onClick={() => {
                          setSelectedJob(detailJob)
                          setView('jobs')
                        }}
                      >
                        View assessment details <ArrowRight size={16} />
                      </button>
                    </>
                  ) : (
                    <div className="assessment-empty">
                      <Sparkles size={28} />
                      <strong>No completed assessments yet</strong>
                      <span>Run an assessment to get AI-powered summaries and priorities.</span>
                    </div>
                  )}
                </section>
              </div>
            </>
          )}
          {view === 'inbox' && (
            <InboxView
              messages={inbox?.messages || []}
              assessments={assessments}
              count={inbox?.count || 0}
              focusId={inboxFocus}
            />
          )}
          {view === 'review' && (
            <ReviewQueue
              messages={inbox?.messages || []}
              assessments={assessments}
              assessmentDate={detailJob?.updated_at || null}
              onInbox={(id) => {
                setInboxFocus(id)
                setView('inbox')
              }}
            />
          )}
          {view === 'metrics' && <MetricsView />}
          {view === 'jobs' && (
            <div className="two-col jobs-layout">
              <section className="panel">
                <div className="panel-title">
                  <div>
                    <h2>Recent assessment jobs</h2>
                    <p>Most recent 25 assessments</p>
                  </div>
                  <span className="record-count">{jobs.length} jobs</span>
                </div>
                {jobs.length ? (
                  jobs.map((j) => (
                    <button
                      key={j.id}
                      className={`job-row ${selectedJob?.id === j.id ? 'selected' : ''}`}
                      onClick={() => void openJob(j)}
                    >
                      <span className={`status-indicator ${j.status}`} />
                      <span className="job-meta">
                        <strong>
                          {j.kind === 'inbox_assessments' ? 'Inbox assessment' : j.kind}
                        </strong>
                        <small>
                          {time(j.created_at)} · {j.attempts} attempt(s)
                        </small>
                      </span>
                      <span className={`status-pill ${j.status}`}>{j.status}</span>
                      <ChevronRight size={16} />
                    </button>
                  ))
                ) : (
                  <p className="empty">No jobs yet. Run an AI assessment to get started.</p>
                )}
              </section>
              <section className="panel">
                <div className="panel-title">
                  <div>
                    <h2>Job details</h2>
                    <p>AI summaries and recommended actions</p>
                  </div>
                </div>
                {selectedJob ? (
                  <>
                    <div className="job-summary">
                      <span className={`status-pill ${selectedJob.status}`}>
                        {selectedJob.status}
                      </span>
                      <p>
                        ID: <code>{selectedJob.id}</code>
                      </p>
                      {selectedJob.error_code && (
                        <p>
                          Failure: {failureText(selectedJob.error_code)}{' '}
                          <code>{selectedJob.error_code}</code>
                        </p>
                      )}
                    </div>
                    {selectedJob.result?.assessments?.length ? (
                      selectedJob.result.assessments.map((a) => (
                        <div className="assessment-item" key={a.message_id}>
                          <div className="assessment-item-top">
                            <span className={badge(a.priority)}>{a.priority}</span>
                            {a.needs_reply && <span className="reply-tag">Reply recommended</span>}
                          </div>
                          <strong>{a.summary}</strong>
                          <p>{a.recommended_action}</p>
                          {a.deadline && <small>Deadline: {a.deadline}</small>}
                          {a.body_truncated && (
                            <small> Assessed from the beginning of a long email.</small>
                          )}
                        </div>
                      ))
                    ) : (
                      <p className="empty">
                        {selectedJob.status === 'completed'
                          ? 'No assessment details returned.'
                          : 'Results not available for this job.'}
                      </p>
                    )}
                  </>
                ) : (
                  <p className="empty">Select a job to view its results.</p>
                )}
              </section>
            </div>
          )}
          <footer>
            Yesterbox AI <span>·</span> Drafts require your approval <span>·</span> No automatic
            sending
          </footer>
        </div>
      </main>
    </div>
  )
}
function Stat({
  icon,
  label,
  value,
  detail,
}: {
  icon: React.ReactNode
  label: string
  value: string | number
  detail: string
}) {
  return (
    <div className="stat-card">
      <div className="stat-icon">{icon}</div>
      <p>{label}</p>
      <strong>{value}</strong>
      <span>{detail}</span>
    </div>
  )
}
function MessageRow({
  message,
  assessment,
}: {
  message: InboxType['messages'][number]
  assessment?: Assessment
}) {
  const sender = message.sender.replace(/<[^>]+>/g, '').trim()
  return (
    <div className="message-row">
      <div className="sender-icon">{sender.slice(0, 1).toUpperCase() || 'M'}</div>
      <div className="message-main">
        <div className="message-head">
          <strong>{sender}</strong>
          <time>{message.date_received}</time>
        </div>
        <p>{message.subject}</p>
        {assessment && (
          <div className="message-ai">
            <span className={badge(assessment.priority)}>{assessment.priority}</span>
            <span>{assessment.summary}</span>
          </div>
        )}
      </div>
    </div>
  )
}
export default App
