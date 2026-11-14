import { useCallback, useEffect, useState } from 'react'
import { Activity, RefreshCw } from 'lucide-react'
import { api, type OperationalMetrics } from './api'

const percent = (n: number | null) => (n === null ? '—' : `${(n * 100).toFixed(1)}%`)
const duration = (n: number | null) => (n === null ? '—' : `${n.toFixed(1)}s`)
export default function MetricsView() {
  const [data, setData] = useState<OperationalMetrics | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      setData(await api.metrics())
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load metrics')
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    void refresh()
  }, [refresh])
  const stats = data
    ? [
        ['Jobs observed', data.sample_size.toString()],
        ['Completed', data.status_counts.completed.toString()],
        ['Failed', data.status_counts.failed.toString()],
        ['Failure rate', percent(data.failure_rate)],
        ['Jobs in last 24 hours', data.last_24h_jobs.toString()],
        ['Retried jobs', data.retrying_or_retried.toString()],
        ['Messages assessed', data.total_assessed_messages.toString()],
        ['Message-level failures', data.total_failed_messages.toString()],
        ['End-to-end median', duration(data.end_to_end_seconds.p50)],
        ['End-to-end p95', duration(data.end_to_end_seconds.p95)],
      ]
    : []
  return (
    <section className="panel metrics-view">
      <div className="panel-title">
        <div>
          <h2>
            <Activity size={19} /> Operational metrics
          </h2>
          <p>Account-owned job activity, no email content</p>
        </div>
        <button className="outline-button" onClick={() => void refresh()} disabled={loading}>
          <RefreshCw size={15} /> {loading ? 'Loading…' : 'Refresh'}
        </button>
      </div>
      {error && (
        <p className="metrics-error" role="alert">
          {error}
        </p>
      )}
      {data && (
        <>
          <div className="metrics-cards">
            {stats.map(([label, value]) => (
              <div className="metrics-stat" key={label}>
                <span>{label}</span>
                <strong>{value}</strong>
              </div>
            ))}
          </div>
          <div className="metrics-notes">
            <p>
              <strong>OpenAI usage (recorded since instrumentation):</strong>{' '}
              {data.token_usage.calls} calls, {data.token_usage.prompt_tokens.toLocaleString()}{' '}
              input tokens, {data.token_usage.completion_tokens.toLocaleString()} output tokens.
            </p>
            <p>
              <strong>Estimated cost:</strong>{' '}
              {data.token_usage.estimated_usd === null
                ? 'Unavailable (model pricing not configured or no priced calls)'
                : `$${data.token_usage.estimated_usd.toFixed(6)}`}{' '}
              {data.token_usage.calls > 0 && !data.token_usage.fully_priced
                ? `(${data.token_usage.priced_calls} of ${data.token_usage.calls} calls priced; partial estimate only)`
                : ''}
              . Prices must match the reported model and are provided by the operator.
            </p>
            {data.token_usage.by_operation.length > 0 && (
              <div>
                <strong>Model usage by operation</strong>
                {data.token_usage.by_operation.map((item) => (
                  <p key={`${item.operation}-${item.model}`}>
                    <code>{item.operation}</code> · {item.model} · {item.calls} calls ·{' '}
                    {item.prompt_tokens + item.completion_tokens} tokens
                  </p>
                ))}
              </div>
            )}
            <p>
              Durations are from job creation to completion, including queue time. Failures are
              counted among terminal jobs only.{' '}
              {data.sample_truncated
                ? `Showing the most recent ${data.sample_limit} jobs, not a lifetime total.`
                : 'Metrics cover all currently retained jobs for this account.'}
            </p>
          </div>
          <div className="metrics-errors">
            <strong>Failure codes</strong>
            {Object.entries(data.safe_error_codes).length ? (
              Object.entries(data.safe_error_codes).map(([code, count]) => (
                <p key={code}>
                  <code>{code}</code> — {count}
                </p>
              ))
            ) : (
              <p>No recorded terminal job failures in this sample.</p>
            )}
          </div>
        </>
      )}
      {!data && !loading && !error && <p className="empty">No metrics available.</p>}
    </section>
  )
}
