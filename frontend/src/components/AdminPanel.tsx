import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import { Check, Copy, RefreshCw, Search, X } from 'lucide-react'
import { apiFetch } from '../api/client'
import { MESSAGES, useI18n } from '../i18n'
import type { UILanguage } from '../types/auth'
import type {
  AdminCodeListResponse,
  AdminCodeRow,
  AdminGrantResponse,
  AdminTaskRow,
  AdminUserListResponse,
  AdminUserRow,
} from '../types/task'
import TaskIdentifier from './TaskIdentifier'

type AdminTab = 'tasks' | 'codes' | 'users'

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

function makeIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch { /* fallback below */ }
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    area.remove()
    return ok
  } catch {
    return false
  }
}

export default function AdminPanel({
  csrfToken,
  onExpired,
}: {
  csrfToken: string
  onExpired: () => void
}) {
  const { language, locale, t } = useI18n()
  const languageRef = useRef<UILanguage>(language)
  languageRef.current = language
  const time = (value: string | null) => (value ? new Date(value).toLocaleString(locale) : t.admin.notRecorded)
  const seconds = (value: number | null | undefined) => (typeof value === 'number' ? t.admin.secondsValue(value) : t.admin.notRecorded)

  const [tab, setTab] = useState<AdminTab>('tasks')

  // Tasks tab state
  const [input, setInput] = useState('')
  const [taskId, setTaskId] = useState('')
  const [offset, setOffset] = useState(0)
  const [rows, setRows] = useState<AdminTaskRow[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const searchTimer = useRef<number | null>(null)

  // Redemption Codes tab state
  const [codes, setCodes] = useState<AdminCodeRow[]>([])
  const [codesTotal, setCodesTotal] = useState(0)
  const [codesOffset, setCodesOffset] = useState(0)
  const [codesLoading, setCodesLoading] = useState(false)
  const [codesError, setCodesError] = useState('')
  const [codesRefresh, setCodesRefresh] = useState(0)
  const [createCredits, setCreateCredits] = useState('5')
  const [createCount, setCreateCount] = useState('1')
  const [createMaxUses, setCreateMaxUses] = useState('1')
  const [createExpiresDays, setCreateExpiresDays] = useState('')
  const [createNote, setCreateNote] = useState('')
  const [creatingCodes, setCreatingCodes] = useState(false)
  const [createdPlaintext, setCreatedPlaintext] = useState<AdminCodeRow[]>([])
  const [copiedId, setCopiedId] = useState<string | null>(null)
  const [disablingId, setDisablingId] = useState<string | null>(null)

  // Users tab state
  const [userSearchInput, setUserSearchInput] = useState('')
  const [userSearchQuery, setUserSearchQuery] = useState('')
  const [users, setUsers] = useState<AdminUserRow[]>([])
  const [usersTotal, setUsersTotal] = useState(0)
  const [usersOffset, setUsersOffset] = useState(0)
  const [usersLoading, setUsersLoading] = useState(false)
  const [usersError, setUsersError] = useState('')
  const [usersNotice, setUsersNotice] = useState('')
  const [usersRefresh, setUsersRefresh] = useState(0)
  const userSearchTimer = useRef<number | null>(null)
  const [adjustingUserId, setAdjustingUserId] = useState<string | null>(null)
  const [adjustBucket, setAdjustBucket] = useState<'PAID' | 'TRIAL'>('PAID')
  const [adjustDelta, setAdjustDelta] = useState('5')
  const [adjustNote, setAdjustNote] = useState('')
  const [adjustBusy, setAdjustBusy] = useState(false)

  useEffect(() => {
    if (tab !== 'tasks') return
    const controller = new AbortController()
    setError('')
    setLoading(true)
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
  }, [tab, taskId, offset, refresh, onExpired])

  const loadCodes = useCallback(async (signal?: AbortSignal) => {
    setCodesLoading(true)
    setCodesError('')
    try {
      const response = await apiFetch(`/api/admin/codes?limit=50&offset=${codesOffset}`, { signal })
      if (signal?.aborted) return
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        setCodesError(MESSAGES[languageRef.current].admin.codesLoadFailed)
        return
      }
      const data = await response.json() as AdminCodeListResponse
      if (signal?.aborted) return
      setCodes(Array.isArray(data.codes) ? data.codes : [])
      setCodesTotal(typeof data.total === 'number' ? data.total : 0)
    } catch {
      if (!signal?.aborted) setCodesError(MESSAGES[languageRef.current].admin.codesLoadFailed)
    } finally {
      if (!signal?.aborted) setCodesLoading(false)
    }
  }, [codesOffset, onExpired])

  useEffect(() => {
    if (tab !== 'codes') return
    const controller = new AbortController()
    void loadCodes(controller.signal)
    return () => controller.abort()
  }, [tab, codesRefresh, loadCodes])

  const loadUsers = useCallback(async (signal?: AbortSignal) => {
    setUsersLoading(true)
    setUsersError('')
    try {
      const qs = userSearchQuery ? `&q=${encodeURIComponent(userSearchQuery)}` : ''
      const response = await apiFetch(`/api/admin/users?limit=50&offset=${usersOffset}${qs}`, { signal })
      if (signal?.aborted) return
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        setUsersError(MESSAGES[languageRef.current].admin.usersLoadFailed)
        return
      }
      const data = await response.json() as AdminUserListResponse
      if (signal?.aborted) return
      setUsers(Array.isArray(data.users) ? data.users : [])
      setUsersTotal(typeof data.total === 'number' ? data.total : 0)
    } catch {
      if (!signal?.aborted) setUsersError(MESSAGES[languageRef.current].admin.usersLoadFailed)
    } finally {
      if (!signal?.aborted) setUsersLoading(false)
    }
  }, [userSearchQuery, usersOffset, onExpired])

  useEffect(() => {
    if (tab !== 'users') return
    const controller = new AbortController()
    void loadUsers(controller.signal)
    return () => controller.abort()
  }, [tab, usersRefresh, loadUsers])

  useEffect(() => () => {
    if (searchTimer.current !== null) window.clearTimeout(searchTimer.current)
    if (userSearchTimer.current !== null) window.clearTimeout(userSearchTimer.current)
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

  function handleUserSearchChange(event: ChangeEvent<HTMLInputElement>) {
    const value = event.target.value
    setUserSearchInput(value)
    if (userSearchTimer.current !== null) window.clearTimeout(userSearchTimer.current)
    const trimmed = value.trim()
    if (!trimmed) {
      setUsersOffset(0)
      setUserSearchQuery('')
      return
    }
    userSearchTimer.current = window.setTimeout(() => {
      userSearchTimer.current = null
      setUsersOffset(0)
      setUserSearchQuery(trimmed)
    }, 300)
  }

  function submitUserSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (userSearchTimer.current !== null) window.clearTimeout(userSearchTimer.current)
    const trimmed = userSearchInput.trim()
    setUsersOffset(0)
    if (trimmed === userSearchQuery && usersOffset === 0) setUsersRefresh(n => n + 1)
    else setUserSearchQuery(trimmed)
  }

  async function handleCreateCodes(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (creatingCodes) return
    const credits = Number.parseInt(createCredits, 10)
    const count = Number.parseInt(createCount, 10)
    const maxUses = Number.parseInt(createMaxUses, 10)
    const expiresDays = createExpiresDays.trim() ? Number.parseInt(createExpiresDays.trim(), 10) : null
    if (!Number.isFinite(credits) || credits < 1 || !Number.isFinite(count) || count < 1 || !Number.isFinite(maxUses) || maxUses < 1) {
      setCodesError(t.admin.codesCreateFailed)
      return
    }
    setCreatingCodes(true)
    setCodesError('')
    try {
      const response = await apiFetch('/api/admin/codes', {
        method: 'POST',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          credits,
          count,
          max_uses: maxUses,
          ...(expiresDays && expiresDays >= 1 ? { expires_in_days: expiresDays } : {}),
          note: createNote.trim(),
        }),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        setCodesError(t.admin.codesCreateFailed)
        return
      }
      const data = await response.json() as { codes?: AdminCodeRow[] }
      setCreatedPlaintext(Array.isArray(data.codes) ? data.codes : [])
      setCreateNote('')
      setCodesOffset(0)
      setCodesRefresh(n => n + 1)
    } catch {
      setCodesError(t.admin.codesCreateFailed)
    } finally {
      setCreatingCodes(false)
    }
  }

  async function handleDisableCode(row: AdminCodeRow) {
    if (disablingId || !window.confirm(t.admin.codesDisableConfirm(row.code_prefix))) return
    setDisablingId(row.id)
    setCodesError('')
    try {
      const response = await apiFetch(`/api/admin/codes/${row.id}/disable`, {
        method: 'POST',
        csrfToken,
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        setCodesError(t.admin.codesDisableFailed)
        return
      }
      setCodesRefresh(n => n + 1)
    } catch {
      setCodesError(t.admin.codesDisableFailed)
    } finally {
      setDisablingId(null)
    }
  }

  async function handleCopy(text: string, marker: string) {
    const ok = await copyText(text)
    if (ok) {
      setCopiedId(marker)
      window.setTimeout(() => {
        setCopiedId(curr => (curr === marker ? null : curr))
      }, 1800)
    }
  }

  async function handleAdjustCredits(event: FormEvent<HTMLFormElement>, target: AdminUserRow) {
    event.preventDefault()
    if (adjustBusy) return
    const delta = Number.parseInt(adjustDelta, 10)
    if (!Number.isInteger(delta) || delta === 0) {
      setUsersError(t.admin.usersAdjustDeltaInvalid)
      return
    }
    setAdjustBusy(true)
    setUsersError('')
    setUsersNotice('')
    try {
      const response = await apiFetch(`/api/admin/users/${target.id}/credits`, {
        method: 'POST',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          bucket: adjustBucket,
          delta,
          note: adjustNote.trim(),
          idempotency_key: makeIdempotencyKey(),
        }),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        setUsersError(t.admin.usersAdjustFailed)
        return
      }
      const data = await response.json() as AdminGrantResponse
      setUsersNotice(t.admin.usersAdjustSuccess(data.email, data.delta, data.bucket))
      setUsers(prev => prev.map(u => (u.id === target.id
        ? { ...u, trial_credits: data.trial_credits, paid_credits: data.paid_credits }
        : u)))
      setAdjustingUserId(null)
      setAdjustNote('')
    } catch {
      setUsersError(t.admin.usersAdjustFailed)
    } finally {
      setAdjustBusy(false)
    }
  }

  function codeStatus(row: AdminCodeRow): { label: string; cls: string } {
    if (row.disabled_at) return { label: t.admin.codesStatusDisabled, cls: 'is-muted' }
    if (row.expires_at && new Date(row.expires_at).getTime() <= Date.now()) {
      return { label: t.admin.codesStatusExpired, cls: 'is-warn' }
    }
    if (row.used_count >= row.max_uses) return { label: t.admin.codesStatusExhausted, cls: 'is-err' }
    return { label: t.admin.codesStatusActive, cls: 'is-ok' }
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

      <div className="mode-switch admin-tabs" role="tablist" aria-label={t.admin.tabsAria}>
        <button type="button" role="tab" aria-selected={tab === 'tasks'} aria-pressed={tab === 'tasks'} onClick={() => setTab('tasks')}>
          {t.admin.tabTasks}
        </button>
        <button type="button" role="tab" aria-selected={tab === 'codes'} aria-pressed={tab === 'codes'} onClick={() => setTab('codes')}>
          {t.admin.tabCodes}
        </button>
        <button type="button" role="tab" aria-selected={tab === 'users'} aria-pressed={tab === 'users'} onClick={() => setTab('users')}>
          {t.admin.tabUsers}
        </button>
      </div>

      {tab === 'tasks' && (
        <>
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
                      <div><dt>{t.admin.billingBucket}</dt><dd>{row.billing_bucket || 'NONE'}</dd></div>
                      <div><dt>{t.admin.remainingCredits}</dt><dd className="tabular">{row.quota_unlimited ? t.admin.unlimited : (typeof row.trial_credits === 'number' && typeof row.paid_credits === 'number' ? t.tasks.quotaBalances(row.trial_credits, row.paid_credits) : row.credits_available)}</dd></div>
                    </dl>
                    <details>
                      <summary>{t.admin.detailsSummary}</summary>
                      <pre>{JSON.stringify({
                        credit_events: pickFields(row.credit_events, ['event_type', 'bucket', 'delta', 'created_at']),
                        quota_events: pickFields(row.quota_events, ['event_type', 'delta', 'created_at']),
                        model_calls: pickFields(row.model_calls, ['status', 'model_version', 'execution_phase', 'input_tokens', 'output_tokens', 'cached_tokens', 'error_category', 'diagnostic_reason', 'created_at', 'finished_at']),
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
        </>
      )}

      {tab === 'codes' && (
        <>
          <div className="admin-card">
            <h3>{t.admin.codesCreateHeading}</h3>
            <form className="admin-form-grid" onSubmit={e => void handleCreateCodes(e)}>
              <div className="field">
                <label htmlFor="admin-code-credits">{t.admin.codesCreditsLabel}</label>
                <input id="admin-code-credits" type="number" min={1} max={100000} required value={createCredits} onChange={e => setCreateCredits(e.target.value)} disabled={creatingCodes} />
              </div>
              <div className="field">
                <label htmlFor="admin-code-count">{t.admin.codesCountLabel}</label>
                <input id="admin-code-count" type="number" min={1} max={100} required value={createCount} onChange={e => setCreateCount(e.target.value)} disabled={creatingCodes} />
              </div>
              <div className="field">
                <label htmlFor="admin-code-max-uses">{t.admin.codesMaxUsesLabel}</label>
                <input id="admin-code-max-uses" type="number" min={1} max={100000} required value={createMaxUses} onChange={e => setCreateMaxUses(e.target.value)} disabled={creatingCodes} />
              </div>
              <div className="field">
                <label htmlFor="admin-code-expires">{t.admin.codesExpiresDaysLabel}</label>
                <input id="admin-code-expires" type="number" min={1} max={3650} placeholder="—" value={createExpiresDays} onChange={e => setCreateExpiresDays(e.target.value)} disabled={creatingCodes} />
              </div>
              <div className="field">
                <label htmlFor="admin-code-note">{t.admin.codesNoteLabel}</label>
                <input id="admin-code-note" type="text" maxLength={200} placeholder={t.admin.codesNotePlaceholder} value={createNote} onChange={e => setCreateNote(e.target.value)} disabled={creatingCodes} />
              </div>
              <button type="submit" className="primary" disabled={creatingCodes}>
                {creatingCodes ? t.admin.codesCreatingBtn : t.admin.codesCreateBtn}
              </button>
            </form>
            {createdPlaintext.length > 0 && (
              <div className="admin-created-box" role="status">
                <div className="admin-created-head">
                  <strong>{t.admin.codesCreatedTitle}</strong>
                  <div className="admin-created-actions">
                    <button
                      type="button"
                      className="secondary"
                      onClick={() => void handleCopy(createdPlaintext.map(c => c.code || '').filter(Boolean).join('\n'), '__all__')}
                    >
                      {copiedId === '__all__' ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
                      {copiedId === '__all__' ? t.admin.codesCopied : t.admin.codesCopyAll}
                    </button>
                    <button type="button" className="secondary" onClick={() => setCreatedPlaintext([])}>
                      {t.admin.codesDismiss}
                    </button>
                  </div>
                </div>
                <ul className="admin-created-list">
                  {createdPlaintext.map(item => (
                    <li key={item.id}>
                      <code>{item.code || item.code_prefix}</code>
                      <button
                        type="button"
                        className="secondary"
                        onClick={() => void handleCopy(item.code || '', item.id)}
                      >
                        {copiedId === item.id ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
                        {copiedId === item.id ? t.admin.codesCopied : t.admin.codesCopyOne}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          <div className="task-toolbar-card">
            <div className="task-search-bar" style={{ justifyContent: 'space-between' }}>
              <strong style={{ fontSize: 'var(--text-sm)' }}>{t.admin.codesListHeading} ({codesTotal})</strong>
              <button type="button" className="secondary" onClick={() => setCodesRefresh(n => n + 1)} disabled={codesLoading}>
                <RefreshCw size={14} aria-hidden="true" />{t.admin.refreshBtn}
              </button>
            </div>
          </div>

          {codesError && <p className="message error" role="alert">{codesError}</p>}
          {codesLoading && codes.length === 0 ? (
            <p className="loading-state" role="status">{t.admin.loading}</p>
          ) : codes.length === 0 ? (
            <div className="empty-tasks"><p>{t.admin.codesEmpty}</p></div>
          ) : (
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>{t.admin.codesColPrefix}</th>
                    <th>{t.admin.codesColCredits}</th>
                    <th>{t.admin.codesColUsage}</th>
                    <th>{t.admin.codesColStatus}</th>
                    <th>{t.admin.codesColExpires}</th>
                    <th>{t.admin.codesColNote}</th>
                    <th>{t.admin.codesColAction}</th>
                  </tr>
                </thead>
                <tbody>
                  {codes.map(row => {
                    const st = codeStatus(row)
                    return (
                      <tr key={row.id}>
                        <td><code>{row.code_prefix}</code></td>
                        <td className="tabular">{row.credits}</td>
                        <td className="tabular">{row.used_count} / {row.max_uses}</td>
                        <td><span className={`saas-pill ${st.cls}`}>{st.label}</span></td>
                        <td className="tabular">{row.expires_at ? new Date(row.expires_at).toLocaleDateString(locale) : t.admin.codesNeverExpires}</td>
                        <td>{row.note || '—'}</td>
                        <td>
                          {!row.disabled_at && (
                            <button type="button" className="secondary" disabled={disablingId !== null} onClick={() => void handleDisableCode(row)}>
                              {t.admin.codesDisableBtn}
                            </button>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}

          <div className="task-pagination admin-pagination">
            <button type="button" className="secondary" disabled={codesOffset === 0 || codesLoading} onClick={() => setCodesOffset(n => Math.max(0, n - 50))}>{t.admin.prevPage}</button>
            <span className="tabular">{t.admin.pageLabel(codesOffset / 50 + 1)}</span>
            <button type="button" className="secondary" disabled={codesOffset + codes.length >= codesTotal || codesLoading || codesOffset >= 10000} onClick={() => setCodesOffset(n => n + 50)}>{t.admin.nextPage}</button>
          </div>
        </>
      )}

      {tab === 'users' && (
        <>
          <div className="task-toolbar-card">
            <form className="task-search-bar" onSubmit={submitUserSearch}>
              <label htmlFor="admin-user-search" className="sr-only">{t.admin.usersSearchAria}</label>
              <div className="search-input-wrap">
                <Search size={15} className="search-input-icon" aria-hidden="true" />
                <input
                  id="admin-user-search"
                  type="search"
                  placeholder={t.admin.usersSearchPlaceholder}
                  value={userSearchInput}
                  onChange={handleUserSearchChange}
                  autoComplete="off"
                  spellCheck={false}
                />
                {userSearchInput && (
                  <button
                    type="button"
                    className="search-clear-btn"
                    aria-label={t.admin.clearSearchAria}
                    onClick={() => {
                      if (userSearchTimer.current !== null) window.clearTimeout(userSearchTimer.current)
                      setUserSearchInput('')
                      setUsersOffset(0)
                      setUserSearchQuery('')
                    }}
                  >
                    <X size={14} aria-hidden="true" />
                  </button>
                )}
              </div>
              <button className="secondary" type="button" onClick={() => setUsersRefresh(n => n + 1)} disabled={usersLoading}>
                <RefreshCw size={14} aria-hidden="true" />{t.admin.refreshBtn}
              </button>
            </form>
          </div>

          {usersError && <p className="message error" role="alert">{usersError}</p>}
          {usersNotice && <p className="message notice" role="status">{usersNotice}</p>}
          {usersLoading && users.length === 0 ? (
            <p className="loading-state" role="status">{t.admin.loading}</p>
          ) : users.length === 0 ? (
            <div className="empty-tasks"><p>{t.admin.usersEmpty}</p></div>
          ) : (
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>{t.admin.usersColEmail}</th>
                    <th>{t.admin.usersColRole}</th>
                    <th>{t.admin.usersColVerified}</th>
                    <th>{t.admin.usersColTrial}</th>
                    <th>{t.admin.usersColPaid}</th>
                    <th>{t.admin.usersColAction}</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map(u => (
                    <Fragment key={u.id}>
                      <tr>
                        <td>
                          <strong>{u.email}</strong>
                          <div className="field-help">{u.username}</div>
                        </td>
                        <td><span className={`saas-pill ${u.role === 'ADMIN' ? 'is-info' : 'is-muted'}`}>{u.role}</span></td>
                        <td>
                          <span className={`saas-pill ${u.email_verified ? 'is-ok' : 'is-warn'}`}>
                            {u.email_verified ? t.verifyEmail.verifiedBadge : t.verifyEmail.unverifiedBadge}
                          </span>
                        </td>
                        <td className="tabular">{u.trial_credits}</td>
                        <td className="tabular"><strong>{u.paid_credits}</strong></td>
                        <td>
                          <button
                            type="button"
                            className="secondary"
                            onClick={() => {
                              setAdjustingUserId(curr => (curr === u.id ? null : u.id))
                              setAdjustBucket('PAID')
                              setAdjustDelta('5')
                              setAdjustNote('')
                              setUsersError('')
                            }}
                          >
                            {adjustingUserId === u.id ? t.admin.usersAdjustCancel : t.admin.usersAdjustBtn}
                          </button>
                        </td>
                      </tr>
                      {adjustingUserId === u.id && (
                        <tr className="admin-adjust-row">
                          <td colSpan={6}>
                            <form className="admin-adjust-form" onSubmit={e => void handleAdjustCredits(e, u)}>
                              <div className="field">
                                <label htmlFor={`adj-bucket-${u.id}`}>{t.admin.usersAdjustBucket}</label>
                                <select id={`adj-bucket-${u.id}`} value={adjustBucket} onChange={e => setAdjustBucket(e.target.value === 'TRIAL' ? 'TRIAL' : 'PAID')} disabled={adjustBusy}>
                                  <option value="PAID">PAID</option>
                                  <option value="TRIAL">TRIAL</option>
                                </select>
                              </div>
                              <div className="field">
                                <label htmlFor={`adj-delta-${u.id}`}>{t.admin.usersAdjustDelta}</label>
                                <input id={`adj-delta-${u.id}`} type="number" step={1} required value={adjustDelta} onChange={e => setAdjustDelta(e.target.value)} disabled={adjustBusy} />
                              </div>
                              <div className="field is-note">
                                <label htmlFor={`adj-note-${u.id}`}>{t.admin.usersAdjustNote}</label>
                                <input id={`adj-note-${u.id}`} type="text" maxLength={200} value={adjustNote} onChange={e => setAdjustNote(e.target.value)} disabled={adjustBusy} />
                              </div>
                              <button type="submit" className="primary" disabled={adjustBusy}>
                                {adjustBusy ? t.admin.usersAdjusting : t.admin.usersAdjustSubmit}
                              </button>
                            </form>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className="task-pagination admin-pagination">
            <button type="button" className="secondary" disabled={usersOffset === 0 || usersLoading} onClick={() => setUsersOffset(n => Math.max(0, n - 50))}>{t.admin.prevPage}</button>
            <span className="tabular">{t.admin.pageLabel(usersOffset / 50 + 1)}</span>
            <button type="button" className="secondary" disabled={usersOffset + users.length >= usersTotal || usersLoading || usersOffset >= 10000} onClick={() => setUsersOffset(n => n + 50)}>{t.admin.nextPage}</button>
          </div>
        </>
      )}
    </section>
  )
}
