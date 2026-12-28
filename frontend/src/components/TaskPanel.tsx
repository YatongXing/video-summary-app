import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import { ChevronsUp, FileText, FolderOpen, RefreshCw, RotateCcw, Search, Trash2, Upload, X, XCircle } from 'lucide-react'
import { apiFetch, readApiError } from '../api/client'
import { MESSAGES, useI18n } from '../i18n'
import type { UILanguage } from '../types/auth'
import type { Quota, Task } from '../types/task'
import { readExpandedTaskIds, writeExpandedTaskIds } from '../utils/expandedTasks'
import { formatDuration, formatModelName } from '../utils/format'
import { validQuota, validTask } from '../utils/validation'
import ResultPanel from './ResultPanel'
import TaskIdentifier from './TaskIdentifier'

export default function TaskPanel({
  userId,
  csrfToken,
  refreshVersion,
  visible = true,
  onExpired,
  onImport,
  onQuotaLoaded,
}: {
  userId: string
  csrfToken: string
  refreshVersion: number
  visible?: boolean
  onExpired: () => void
  onImport?: () => void
  onQuotaLoaded?: (quota: Quota) => void
}) {
  const { language, locale, t } = useI18n()
  const languageRef = useRef<UILanguage>(language)
  languageRef.current = language

  const [expandedTaskIds, setExpandedTaskIds] = useState<string[]>(() => readExpandedTaskIds(userId))
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null)
  const [searchInput, setSearchInput] = useState('')
  const [searchQuery, setSearchQuery] = useState('')
  const [pageVisible, setPageVisible] = useState(() => (typeof document === 'undefined' ? true : document.visibilityState === 'visible'))
  const [quota, setQuota] = useState<Quota | null>(null)
  const [tasks, setTasks] = useState<Task[]>([])
  const [offset, setOffset] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [actionError, setActionError] = useState('')
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState<string | null>(null)
  const [elapsed, setElapsed] = useState(0)

  const received = useRef(performance.now())
  const mounted = useRef(true)
  const refreshing = useRef<AbortController | null>(null)
  const searchTimer = useRef<number | null>(null)
  const version = useRef(0)
  const mutating = useRef(false)

  const refresh = useCallback(async () => {
    refreshing.current?.abort()
    const controller = new AbortController()
    refreshing.current = controller
    const requestVersion = ++version.current
    const query = searchQuery ? `&filename=${encodeURIComponent(searchQuery)}` : ''
    try {
      const [q, taskRes] = await Promise.all([
        apiFetch('/api/quota', { signal: controller.signal }),
        apiFetch(`/api/tasks?limit=20&offset=${offset}${query}`, { signal: controller.signal }),
      ])
      if (!mounted.current || requestVersion !== version.current) return
      if (q.status === 401 || taskRes.status === 401) { onExpired(); return }
      if (!q.ok || !taskRes.ok) throw new Error('Unavailable')
      const quotaValue: unknown = await q.json()
      const taskValue: unknown = await taskRes.json()
      if (!validQuota(quotaValue) || !Array.isArray(taskValue) || !taskValue.every(validTask)) throw new Error('Invalid response')
      if (!mounted.current || requestVersion !== version.current) return
      setQuota(quotaValue)
      onQuotaLoaded?.(quotaValue)
      setTasks(taskValue)
      setError('')
      setExpandedTaskIds(current => {
        const nonSucceeded = new Set(taskValue.filter(task => task.status !== 'SUCCEEDED').map(task => task.id))
        const next = current.filter(id => !nonSucceeded.has(id))
        return next.length === current.length ? current : next
      })
      setActiveTaskId(current => (current && taskValue.some(task => task.id === current) ? current : (taskValue[0]?.id ?? null)))
      received.current = performance.now()
      setElapsed(0)
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      if (mounted.current && requestVersion === version.current) setError(MESSAGES[languageRef.current].tasks.refreshError)
    } finally {
      if (mounted.current && requestVersion === version.current) setLoading(false)
    }
  }, [offset, searchQuery, onExpired, onQuotaLoaded])

  useEffect(() => {
    mounted.current = true
    void refresh()
    return () => {
      mounted.current = false
      refreshing.current?.abort()
    }
  }, [refresh, refreshVersion])

  useEffect(() => () => { if (searchTimer.current !== null) window.clearTimeout(searchTimer.current) }, [])

  useEffect(() => {
    const onVisibility = () => setPageVisible(document.visibilityState === 'visible')
    document.addEventListener('visibilitychange', onVisibility)
    return () => document.removeEventListener('visibilitychange', onVisibility)
  }, [])

  const hasActiveTasks = tasks.some(task => task.status === 'QUEUED' || task.status === 'PROCESSING')
  const isShown = visible && pageVisible
  useEffect(() => {
    if (!hasActiveTasks || !isShown) return
    const interval = window.setInterval(() => void refresh(), 5000)
    return () => window.clearInterval(interval)
  }, [hasActiveTasks, isShown, refresh])

  const hasLocalCountdown = hasActiveTasks
    || tasks.some(task => task.cooldown_seconds > 0)
    || Boolean(quota && !quota.unlimited && quota.recovery_seconds !== null && quota.recovery_seconds > 0)
  useEffect(() => {
    if (!hasLocalCountdown) return
    const clock = window.setInterval(() => setElapsed((performance.now() - received.current) / 1000), 1000)
    return () => window.clearInterval(clock)
  }, [hasLocalCountdown])

  useEffect(() => { writeExpandedTaskIds(userId, expandedTaskIds) }, [userId, expandedTaskIds])
  useEffect(() => setOffset(0), [refreshVersion])

  function handleSearchChange(event: ChangeEvent<HTMLInputElement>) {
    const value = event.target.value
    setSearchInput(value)
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
    const trimmed = value.trim()
    if (!trimmed) { setOffset(0); setSearchQuery(''); return }
    searchTimer.current = window.setTimeout(() => { setOffset(0); setSearchQuery(trimmed) }, 300)
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
    setOffset(0)
    setSearchQuery(searchInput.trim())
  }

  function clearSearch() {
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
    setSearchInput('')
    setOffset(0)
    setSearchQuery('')
  }

  async function act(task: Task, action: 'cancel' | 'retry') {
    if (mutating.current) return
    mutating.current = true
    setPending(task.id)
    setActionError('')
    setNotice('')
    try {
      const response = await apiFetch(`/api/tasks/${task.id}/${action}`, {
        method: 'POST',
        csrfToken,
      })
      if (!mounted.current) return
      if (response.status === 401) { onExpired(); return }
      const m = MESSAGES[languageRef.current].tasks
      if (response.ok) setNotice(action === 'retry' ? m.retryAccepted : m.cancelAccepted)
      else {
        const errBody = await readApiError(response)
        if (errBody.code === 'INSUFFICIENT_CREDITS' || response.status === 402) setActionError(m.actInsufficientCredits)
        else if (errBody.code === 'MEDIA_EXPIRED') setActionError(m.actMediaExpired)
        else if (errBody.code === 'TRIAL_DURATION_EXCEEDED') setActionError(m.actTrialDurationExceeded)
        else if (errBody.code === 'EMAIL_NOT_VERIFIED') setActionError(m.actEmailNotVerified)
        else if (errBody.code === 'TRIAL_RATE_LIMITED') setActionError(m.actTrialRateLimited)
        else if (errBody.code === 'USER_QUEUE_LIMIT') setActionError(m.actQueueLimit)
        else if (errBody.code === 'MODEL_DISABLED') setActionError(m.actModelDisabled)
        else if (response.status === 429) setActionError(m.actRateLimited)
        else if (response.status === 409 || response.status === 404) setActionError(m.actStateChanged)
        else if (response.status === 403) setActionError(m.actForbidden)
        else setActionError(m.actUnconfirmed)
      }
      await refresh()
    } catch {
      if (mounted.current) setActionError(MESSAGES[languageRef.current].tasks.actNetworkError)
    } finally {
      mutating.current = false
      if (mounted.current) setPending(null)
    }
  }

  async function removeTask(task: Task) {
    if (mutating.current || !window.confirm(t.tasks.deleteConfirm)) return
    mutating.current = true
    setPending(task.id)
    setActionError('')
    setNotice('')
    try {
      const response = await apiFetch(`/api/tasks/${task.id}`, { method: 'DELETE', csrfToken })
      if (!mounted.current) return
      if (response.status === 401) { onExpired(); return }
      if (response.status !== 202) throw new Error()
      refreshing.current?.abort()
      ++version.current
      setTasks(current => {
        const next = current.filter(row => row.id !== task.id)
        setActiveTaskId(active => (active === task.id ? (next[0]?.id ?? null) : active))
        return next
      })
      setExpandedTaskIds(current => current.filter(id => id !== task.id))
      setNotice(MESSAGES[languageRef.current].tasks.deleteAccepted)
      void (async () => {
        try {
          const qRes = await apiFetch('/api/quota')
          if (!mounted.current || !qRes.ok) return
          const quotaValue: unknown = await qRes.json()
          if (mounted.current && validQuota(quotaValue)) {
            setQuota(quotaValue)
            onQuotaLoaded?.(quotaValue)
          }
        } catch { /* ignore */ }
      })()
    } catch {
      if (mounted.current) setActionError(MESSAGES[languageRef.current].tasks.deleteUnconfirmed)
    } finally {
      mutating.current = false
      if (mounted.current) setPending(null)
    }
  }

  const recovery = quota?.recovery_seconds === null ? null : Math.max(0, (quota?.recovery_seconds ?? 0) - elapsed)
  const effectiveActiveId = activeTaskId && tasks.some(task => task.id === activeTaskId) ? activeTaskId : (tasks[0]?.id ?? null)
  const expandedSet = new Set(expandedTaskIds)

  return (
    <section className="task-section" aria-labelledby="tasks-title">
      <div className="page-header">
        <div>
          <h2 id="tasks-title">{t.tasks.title}</h2>
          <p className="page-subtitle">{t.tasks.subtitle}</p>
        </div>
        {quota && (
          <div className="quota-card">
            <strong>{quota.unlimited ? t.tasks.quotaUnlimited : t.tasks.quotaAvailable(quota.credits)}</strong>
            <div className="quota-meta">
              {!quota.unlimited && typeof quota.trial_credits === 'number' && typeof quota.paid_credits === 'number' && (
                <span className="tabular">{t.tasks.quotaBalances(quota.trial_credits, quota.paid_credits)}</span>
              )}
              {!quota.unlimited && recovery !== null && <span className="tabular">{t.tasks.quotaRecovery(formatDuration(recovery, language))}</span>}
              <span>{t.tasks.quotaRetryHint}</span>
            </div>
          </div>
        )}
      </div>
      {error && <p className="message error" role="alert">{error}</p>}
      {actionError && <p className="message error" role="alert">{actionError}</p>}
      {notice && <p className="message notice" role="status">{notice}</p>}
      <div className="task-toolbar-card">
        <form className="task-search-bar" onSubmit={submitSearch}>
          <label htmlFor="task-search" className="sr-only">{t.tasks.searchLabel}</label>
          <div className="search-input-wrap">
            <Search size={15} className="search-input-icon" aria-hidden="true" />
            <input id="task-search" type="search" placeholder={t.tasks.searchPlaceholder} value={searchInput} onChange={handleSearchChange} autoComplete="off" spellCheck={false} />
            {searchInput && <button type="button" className="search-clear-btn" onClick={clearSearch} aria-label={t.tasks.clearSearchAria}><X size={14} aria-hidden="true" /></button>}
          </div>
          <button type="button" className="secondary" onClick={() => void refresh()} disabled={pending !== null}>
            <RefreshCw size={14} aria-hidden="true" />{t.tasks.refreshBtn}
          </button>
          {expandedTaskIds.length > 0 && (
            <button type="button" className="secondary task-collapse-all-btn" onClick={() => setExpandedTaskIds([])} disabled={pending !== null}>
              <ChevronsUp size={14} aria-hidden="true" />{t.tasks.collapseAllResultsBtn(expandedTaskIds.length)}
            </button>
          )}
        </form>
      </div>
      {loading ? (
        <p className="loading-state" role="status">{t.tasks.loading}</p>
      ) : tasks.length === 0 ? (
        searchQuery ? (
          <div className="empty-tasks">
            <Search size={32} aria-hidden="true" />
            <p>{t.tasks.emptySearchTitle}</p>
            <span>{t.tasks.emptySearchDesc(searchQuery)}</span>
            <button type="button" className="secondary empty-cta" onClick={clearSearch}>{t.tasks.clearSearchBtn}</button>
          </div>
        ) : (
          <div className="empty-tasks">
            <FolderOpen size={32} aria-hidden="true" />
            <p>{t.tasks.emptyTitle}</p>
            <span>{t.tasks.emptyDesc}</span>
            {onImport && <button type="button" className="primary empty-cta" onClick={onImport}><Upload size={15} aria-hidden="true" />{t.tasks.goImportBtn}</button>}
          </div>
        )
      ) : (
        <ul className="task-list">
          {tasks.map(task => {
            const cooldown = Math.max(0, task.cooldown_seconds - elapsed)
            const isActive = task.id === effectiveActiveId
            const isExpanded = task.status === 'SUCCEEDED' && expandedSet.has(task.id)
            const statusClass = `task-state state-${task.status.toLowerCase()}`
            const statusLabel = t.format.taskStatuses[task.status] ?? task.status
            const stageLabel = task.stage ? (t.tasks.stageLabels[task.stage] ?? task.stage) : statusLabel
            const noteLangLabel = t.format.noteLanguages[task.output_language ?? 'zh']
            const noteStyleLabel = t.format.noteStyles[task.note_style ?? 'detailed']
            const modelFailure = task.failure_code ? t.tasks.modelFailures[task.failure_code] : undefined
            const failureMessage = (typeof modelFailure === 'function'
              ? modelFailure(formatModelName(task.requested_model, language))
              : modelFailure) || (task.failure_category ? t.tasks.failures[task.failure_category] : '') || t.tasks.failureFallback

            return (
              <li className={`task-card${isActive ? ' is-active' : ''}${isExpanded ? ' is-expanded' : ''}`} key={task.id}>
                <div
                  className="task-row-item"
                  role="button"
                  tabIndex={0}
                  aria-current={isActive ? 'true' : undefined}
                  onClick={() => setActiveTaskId(task.id)}
                  onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setActiveTaskId(task.id) } }}
                >
                  <div className="task-row-top">
                    <strong className="task-row-name">{task.filename || t.tasks.unnamedVideo}</strong>
                    <span className={statusClass}>{statusLabel}</span>
                  </div>
                  <div className="task-row-sub">
                    {task.submitted_at && <span className="task-time tabular">{new Date(task.submitted_at).toLocaleString(locale)}</span>}
                    {task.status === 'PROCESSING' && task.stage && <span className="task-stage-badge">{stageLabel}</span>}
                    {(task.output_language || task.note_style) && <span className="task-row-setting">{noteLangLabel} · {noteStyleLabel}</span>}
                    {isExpanded && <span className="task-row-expanded"><FileText size={11} aria-hidden="true" />{t.tasks.resultExpandedBadge}</span>}
                  </div>
                </div>
                <div className="task-detail-pane">
                  <div className="task-heading">
                    <div className="task-heading-main">
                      <h3>{task.filename || t.tasks.unnamedVideo}</h3>
                      <span className={statusClass}>{statusLabel}</span>
                      {task.status === 'PROCESSING' && task.stage && <span className="task-stage-badge">{stageLabel}</span>}
                    </div>
                    <div className="task-actions">
                      {task.status === 'SUCCEEDED' && (
                        <button
                          className={isExpanded ? 'secondary' : 'primary'}
                          type="button"
                          onClick={() => {
                            setActiveTaskId(task.id)
                            setExpandedTaskIds(current => (current.includes(task.id) ? current.filter(id => id !== task.id) : [...current, task.id]))
                          }}
                          aria-expanded={isExpanded}
                        >
                          <FileText size={14} aria-hidden="true" />
                          {isExpanded ? t.tasks.hideResultBtn : t.tasks.viewResultBtn}
                        </button>
                      )}
                      {(task.status === 'QUEUED' || task.status === 'PROCESSING') && (
                        <button type="button" className="secondary" disabled={pending !== null} onClick={() => void act(task, 'cancel')}>
                          <XCircle size={14} aria-hidden="true" />{pending === task.id ? t.tasks.processingBtn : t.tasks.cancelTaskBtn}
                        </button>
                      )}
                      {task.status === 'FAILED' && (
                        <button type="button" className="secondary" disabled={pending !== null || !task.retry_allowed || cooldown > 0} onClick={() => void act(task, 'retry')}>
                          <RotateCcw size={14} aria-hidden="true" />{pending === task.id ? t.tasks.processingBtn : t.tasks.retryTaskBtn}
                        </button>
                      )}
                      <button className="secondary danger-outline" type="button" disabled={pending !== null} onClick={() => void removeTask(task)}>
                        <Trash2 size={14} aria-hidden="true" />{t.tasks.deleteTaskBtn}
                      </button>
                    </div>
                  </div>
                  <TaskIdentifier taskId={task.id} />
                  <div className="task-meta-grid">
                    {task.submitted_at && (
                      <div className="task-meta-item">
                        <span>{t.tasks.submittedAtLabel}</span>
                        <strong className="tabular">{new Date(task.submitted_at).toLocaleString(locale)}</strong>
                      </div>
                    )}
                    <div className="task-meta-item">
                      <span>{t.tasks.noteSettingsLabel}</span>
                      <strong>{noteLangLabel} · {noteStyleLabel}</strong>
                      {task.requested_model && <span className="task-meta-sub">{t.tasks.modelMetaLabel}: {formatModelName(task.requested_model, language)}</span>}
                      {task.asr_used === true && task.requested_asr_model && <span className="task-meta-sub">{t.tasks.asrModelMetaLabel}: {formatModelName(task.requested_asr_model, language)}</span>}
                    </div>
                    <div className="task-meta-item">
                      <span>{t.tasks.quotaAndRetryLabel}</span>
                      <strong>{t.tasks.refunds[task.refund_status] || t.tasks.refundUnknown}</strong>
                      {task.billing_bucket && (
                        <span className="task-meta-sub">{t.tasks.billingBucketLabels[task.billing_bucket] || task.billing_bucket}</span>
                      )}
                      <span className="task-meta-sub tabular">{t.tasks.retryCountText(task.retry_count)}</span>
                    </div>
                  </div>
                  {(task.status === 'QUEUED' || task.status === 'PROCESSING' || task.status === 'SUCCEEDED') && (
                    <div className="task-progress">
                      <progress aria-label={statusLabel} {...(task.status === 'SUCCEEDED' ? { value: 100, max: 100 } : task.status === 'QUEUED' ? { value: 0, max: 100 } : {})} />
                      {task.status === 'QUEUED' && <span className="tabular">{t.tasks.waitingSlot}{typeof task.queue_seconds === 'number' ? t.tasks.queuedDuration(formatDuration(task.queue_seconds + elapsed, language)) : ''}</span>}
                      {task.status === 'PROCESSING' && <span className="tabular">{stageLabel}{typeof task.processing_seconds === 'number' ? t.tasks.processingDuration(formatDuration(task.processing_seconds + elapsed, language)) : ''}</span>}
                      {task.status === 'SUCCEEDED' && <span className="tabular">{t.tasks.completedLabel}{typeof task.processing_seconds === 'number' ? t.tasks.completedDuration(formatDuration(task.processing_seconds, language)) : ''}</span>}
                    </div>
                  )}
                  {task.failure_category && <p className="task-failure-msg">{failureMessage}</p>}
                  {task.failure_code && <p className="task-failure-code">{t.tasks.errorCodePrefix}<code>{task.failure_code}</code></p>}
                  {task.status === 'FAILED' && task.source_type === 'URL' && (
                    <div className="task-url-tip" role="note">
                      <span>{t.tasks.urlFailureTip}</span>
                      {onImport && (
                        <button type="button" className="secondary" onClick={onImport}>
                          {t.tasks.urlFailureUploadBtn}
                        </button>
                      )}
                    </div>
                  )}
                  {cooldown > 0 && <p className="task-wait tabular">{t.tasks.cooldownWait(formatDuration(cooldown, language))}</p>}
                  {task.status === 'FAILED' && !task.retry_allowed && cooldown <= 0 && (
                    <p className="field-help">{task.retry_reason === 'RETRY_LIMIT' ? t.tasks.retryLimitReached : task.retry_reason === 'MODEL_DISABLED' ? t.tasks.retryModelDisabled : task.retry_reason === 'MEDIA_EXPIRED' ? t.tasks.retryMediaExpired : t.tasks.retryUnavailable}</p>
                  )}
                  {isExpanded && <ResultPanel key={`result-${task.id}`} taskId={task.id} onExpired={onExpired} />}
                </div>
              </li>
            )
          })}
        </ul>
      )}
      <div className="task-pagination">
        <button type="button" className="secondary" onClick={() => setOffset(Math.max(0, offset - 20))} disabled={offset === 0 || pending !== null}>{t.tasks.prevPage}</button>
        <span className="tabular">{t.tasks.pageLabel(offset / 20 + 1)}</span>
        <button type="button" className="secondary" onClick={() => setOffset(offset + 20)} disabled={tasks.length < 20 || pending !== null}>{t.tasks.nextPage}</button>
      </div>
    </section>
  )
}
