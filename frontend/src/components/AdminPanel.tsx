import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import { RefreshCw, Search, X } from 'lucide-react'
import { apiFetch } from '../api/client'
import { MESSAGES, useI18n } from '../i18n'
import type { UILanguage } from '../types/auth'
import type { AdminTaskRow } from '../types/task'
import TaskIdentifier from './TaskIdentifier'

function pickFields(rows: unknown[] | undefined, keys: string[]) {
  return (rows || [])
    .filter((row): row is Record<string, unknown> => Boolean(row) && typeof row === 'object')
    .map(row =>
      Object.fromEntries(
        keys
          .filter(key => key in row && (row[key] === null || ['string', 'number', 'boolean'].includes(typeof row[key])))
          .map(key => [key, row[key]]),
      ),
    )
}

export default function AdminPanel({ onExpired }: { onExpired: () => void }) {
  const { language, locale, t } = useI18n()
  const languageRef = useRef<UILanguage>(language)
  languageRef.current = language
  const time = (value: string | null) => (value ? new Date(value).toLocaleString(locale) : t.admin.notRecorded)
  const seconds = (value: number | null | undefined) => (typeof value === 'number' ? t.admin.secondsValue(value) : t.admin.notRecorded)

  const [input, setInput] = useState('')
  const [taskId, setTaskId] = useState('')
  const [offset, setOffset] = useState(0)
  const [rows, setRows] = useState<AdminTaskRow[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const searchTimer = useRef<number | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    setError('')
    void (async () => {
      try {
        const response = await apiFetch(
          `/api/admin/tasks?limit=20&offset=${offset}${taskId ? `&task_id=${encodeURIComponent(taskId)}` : ''}`,
          { signal: controller.signal },
        )
        if (controller.signal.aborted) return
        if (response.status === 401) { onExpired(); return }
        if (!response.ok) {
          const m = MESSAGES[languageRef.current].admin
          setError(response.status === 429 ? m.rateLimited : response.status === 422 ? m.invalidParams : m.forbidden)
          return
        }
        const value: unknown = await response.json()
        if (controller.signal.aborted) return
        if (!Array.isArray(value) || value.some(row => !row || typeof row.id !== 'string' || typeof row.user_id !== 'string')) {
          throw new Error('Invalid response')
        }
        setRows(value as AdminTaskRow[])
      } catch {
        if (!controller.signal.aborted) setError(MESSAGES[languageRef.current].admin.loadFailed)
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    })()
    return () => controller.abort()
  }, [taskId, offset, refresh, onExpired])

  useEffect(() => () => {
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
  }, [])

  function handleSearchChange(event: ChangeEvent<HTMLInputElement>) {
    const value = event.target.value
    setInput(value)
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
    const trimmed = value.trim()
    if (!trimmed) {
      setError('')
      setOffset(0)
      setTaskId('')
      return
    }
    searchTimer.current = window.setTimeout(() => {
      searchTimer.current = null
      setError('')
      setOffset(0)
      setTaskId(trimmed)
    }, 300)
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
    const trimmed = input.trim()
    setError('')
    setOffset(0)
    if (trimmed === taskId && offset === 0) setRefresh(n => n + 1)
    else setTaskId(trimmed)
  }

  function clearSearch() {
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
    setInput('')
    setError('')
    setOffset(0)
    setTaskId('')
  }

  const groups: Record<string, AdminTaskRow[]> = {}
  for (const row of rows) (groups[row.user_id] ??= []).push(row)

  return (
    <section className="task-section admin-section" aria-labelledby="admin-title">
      <div className="page-header">
        <div>
          <h2 id="admin-title">{t.admin.title}</h2>
          <p className="page-subtitle">{t.admin.subtitle}</p>
        </div>
      </div>
      <div className="task-toolbar-card">
        <form className="task-search-bar" onSubmit={submitSearch}>
          <label htmlFor="admin-task" className="sr-only">{t.admin.searchLabel}</label>
          <div className="search-input-wrap">
            <Search size={15} className="search-input-icon" aria-hidden="true" />
            <input id="admin-task" type="search" placeholder={t.admin.searchPlaceholder} value={input} onChange={handleSearchChange} autoComplete="off" spellCheck={false} />
            {input && <button type="button" className="search-clear-btn" onClick={clearSearch} aria-label={t.admin.clearSearchAria}><X size={14} aria-hidden="true" /></button>}
          </div>
          <button className="secondary" type="button" onClick={() => setRefresh(n => n + 1)}>
            <RefreshCw size={14} aria-hidden="true" />{t.admin.refreshBtn}
          </button>
        </form>
      </div>
      {error && <p className="message error" role="alert">{error}</p>}
      {loading && <p className="loading-state" role="status">{t.admin.loading}</p>}
      {!loading && !error && !rows.length && (
        <div className="empty-tasks">
          <Search size={32} aria-hidden="true" />
          <p>{t.admin.empty}</p>
          {taskId && <button type="button" className="secondary empty-cta" onClick={clearSearch}>{t.admin.clearSearchBtn}</button>}
        </div>
      )}
      {Object.entries(groups).map(([id, group]) => (
        <section className="admin-group" key={id}>
          <header className="admin-group-header">
            <h3>{t.admin.userHeading(id)}</h3>
            <span className="admin-group-count tabular">{t.admin.recordCount(group.length)}</span>
          </header>
          <ul className="admin-task-list">
            {group.map(row => (
              <li className="task-card admin-record" key={row.id}>
                <div className="admin-record-head">
                  <strong className={`task-state state-${row.status.toLowerCase()}`}>{t.format.taskStatuses[row.status] || row.status}</strong>
                  <TaskIdentifier taskId={row.id} />
                </div>
                <dl className="metadata">
                  <div><dt>{t.admin.submitted}</dt><dd className="tabular">{time(row.submitted_at)}</dd></div>
                  <div><dt>{t.admin.started}</dt><dd className="tabular">{time(row.started_at)}</dd></div>
                  <div><dt>{t.admin.finished}</dt><dd className="tabular">{time(row.finished_at)}</dd></div>
                  <div><dt>{t.admin.queueDuration}</dt><dd className="tabular">{seconds(row.queue_seconds)}</dd></div>
                  <div><dt>{t.admin.processingDuration}</dt><dd className="tabular">{seconds(row.processing_seconds)}</dd></div>
                  <div><dt>{t.admin.failureCategory}</dt><dd>{row.failure_category || t.admin.none}</dd></div>
                  <div><dt>{t.admin.failureCode}</dt><dd>{row.failure_code || t.admin.none}</dd></div>
                  <div><dt>{t.admin.retryCount}</dt><dd className="tabular">{row.retry_count}</dd></div>
                  <div><dt>{t.admin.remainingCredits}</dt><dd className="tabular">{row.quota_unlimited ? t.admin.unlimited : row.credits_available}</dd></div>
                </dl>
                <details>
                  <summary>{t.admin.detailsSummary}</summary>
                  <pre>{JSON.stringify({
                    retry_records: pickFields(row.retry_records, ['source', 'accepted_at', 'cooldown_triggered']),
                    quota_events: pickFields(row.quota_events, ['event_type', 'delta', 'created_at']),
                    model_calls: pickFields(row.model_calls, ['status', 'model_version', 'adapter_version', 'prompt_version', 'input_tokens', 'output_tokens', 'cached_tokens', 'estimated_cost', 'currency', 'error_category', 'diagnostic_reason', 'created_at', 'finished_at']),
                  }, null, 2)}</pre>
                </details>
              </li>
            ))}
          </ul>
        </section>
      ))}
      <div className="task-pagination admin-pagination">
        <button type="button" className="secondary" disabled={offset === 0 || loading} onClick={() => setOffset(n => Math.max(0, n - 20))}>{t.admin.prevPage}</button>
        <span className="tabular">{t.admin.pageLabel(offset / 20 + 1)}</span>
        <button type="button" className="secondary" disabled={rows.length < 20 || loading || offset >= 10000} onClick={() => setOffset(n => n + 20)}>{t.admin.nextPage}</button>
      </div>
    </section>
  )
}
