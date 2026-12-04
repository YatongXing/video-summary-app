import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import { RefreshCw, Search, X } from 'lucide-react'
import TaskIdentifier from './TaskIdentifier'
import { apiFetch } from './api'
import { TASK_STATUS_LABELS } from './format'

type Row = {
  id: string; user_id: string; status: string; submitted_at: string; started_at: string | null; finished_at: string | null
  failure_category: string | null; failure_code: string | null; retry_count: number; credits_available: number | null; quota_unlimited: boolean
  queue_seconds?: number | null; processing_seconds?: number | null
  retry_records?: unknown[]; quota_events?: unknown[]; model_calls?: unknown[]
}
const time = (value: string | null) => value ? new Date(value).toLocaleString() : '尚未记录'
const seconds = (value: number | null | undefined) => typeof value === 'number' ? `${Math.round(value)} 秒` : '尚未记录'
function records(rows: unknown[] | undefined, keys: string[]) {
  return (rows || []).filter((row): row is Record<string, unknown> => !!row && typeof row === 'object').map(row => Object.fromEntries(keys.filter(key => key in row && (row[key] === null || ['string', 'number', 'boolean'].includes(typeof row[key]))).map(key => [key, row[key]])))
}
export default function AdminPanel({ onExpired }: { onExpired: () => void }) {
  const [input, setInput] = useState(''), [taskId, setTaskId] = useState('')
  const [offset, setOffset] = useState(0), [rows, setRows] = useState<Row[]>([])
  const [error, setError] = useState(''), [loading, setLoading] = useState(true), [refresh, setRefresh] = useState(0)
  const searchTimer = useRef<number | null>(null)
  useEffect(() => {
    const controller = new AbortController(); setError('')
    void (async () => {
      try {
        const response = await apiFetch(`/api/admin/tasks?limit=20&offset=${offset}${taskId ? `&task_id=${encodeURIComponent(taskId)}` : ''}`, { signal: controller.signal })
        if (controller.signal.aborted) return
        if (response.status === 401) { onExpired(); return }
        if (!response.ok) {
          setError(response.status === 429 ? '查询过于频繁，请稍后再试。' : response.status === 422 ? '查询参数无效，请刷新后重试。' : '无法读取管理员任务记录，请确认权限后重试。')
          return
        }
        const value: unknown = await response.json()
        if (controller.signal.aborted) return
        if (!Array.isArray(value) || value.some(row => !row || typeof row.id !== 'string' || typeof row.user_id !== 'string')) throw new Error('Invalid response')
        setRows(value)
      } catch { if (!controller.signal.aborted) setError('无法读取管理员任务记录，请稍后重试。') }
      finally { if (!controller.signal.aborted) setLoading(false) }
    })()
    return () => controller.abort()
  }, [taskId, offset, refresh, onExpired])
  useEffect(() => () => {
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
  }, [])
  function handleSearchChange(event: ChangeEvent<HTMLInputElement>) {
    const value = event.target.value
    setInput(value)
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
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
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
    const trimmed = input.trim()
    setError('')
    setOffset(0)
    if (trimmed === taskId && offset === 0) { setRefresh(n => n + 1); return }
    setTaskId(trimmed)
  }
  function clearSearch() {
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
    setInput('')
    setError('')
    setOffset(0)
    setTaskId('')
  }
  const groups: Record<string, Row[]> = {}
  for (const row of rows) (groups[row.user_id] ??= []).push(row)
  return <section className="task-section admin-section" aria-labelledby="admin-title">
    <div className="page-header">
      <div>
        <h2 id="admin-title">任务元数据</h2>
        <p className="page-subtitle">仅显示任务状态、时间、错误、重试与额度统计；查看本人笔记内容请切换到「我的任务」。</p>
      </div>
    </div>
    <div className="task-toolbar-card">
      <form className="task-search-bar" onSubmit={submitSearch}>
        <label htmlFor="admin-task" className="sr-only">按 Task ID 搜索</label>
        <div className="search-input-wrap">
          <Search size={15} className="search-input-icon" aria-hidden="true" />
          <input id="admin-task" type="search" placeholder="按 Task ID 搜索（留空查看全部）" value={input} onChange={handleSearchChange} autoComplete="off" spellCheck={false} />
          {input && <button type="button" className="search-clear-btn" onClick={clearSearch} aria-label="清空搜索"><X size={14} aria-hidden="true" /></button>}
        </div>
        <button className="secondary" type="button" onClick={() => setRefresh(n => n + 1)}><RefreshCw size={14} aria-hidden="true" />刷新</button>
      </form>
    </div>
    {error && <p className="message error" role="alert">{error}</p>}
    {loading && <p className="loading-state" role="status">正在读取管理记录…</p>}
    {!loading && !error && !rows.length && <div className="empty-tasks">
      <Search size={32} aria-hidden="true" />
      <p>当前页没有匹配的任务记录。</p>
      {taskId && <button type="button" className="secondary empty-cta" onClick={clearSearch}>清空搜索</button>}
    </div>}
    {Object.entries(groups).map(([id, group]) => <section className="admin-group" key={id}>
      <header className="admin-group-header"><h3>用户 {id}</h3><span className="admin-group-count tabular">{group.length} 条记录</span></header>
      <ul className="admin-task-list">{group.map(row => <li className="task-card admin-record" key={row.id}>
        <div className="admin-record-head">
          <strong className={`task-state state-${row.status.toLowerCase()}`}>{TASK_STATUS_LABELS[row.status] || row.status}</strong>
          <TaskIdentifier taskId={row.id} />
        </div>
        <dl className="metadata">
          <div><dt>提交</dt><dd className="tabular">{time(row.submitted_at)}</dd></div>
          <div><dt>开始</dt><dd className="tabular">{time(row.started_at)}</dd></div>
          <div><dt>结束</dt><dd className="tabular">{time(row.finished_at)}</dd></div>
          <div><dt>排队时长</dt><dd className="tabular">{seconds(row.queue_seconds)}</dd></div>
          <div><dt>实际处理时长</dt><dd className="tabular">{seconds(row.processing_seconds)}</dd></div>
          <div><dt>错误分类</dt><dd>{row.failure_category || '无'}</dd></div>
          <div><dt>错误代码</dt><dd>{row.failure_code || '无'}</dd></div>
          <div><dt>重试次数</dt><dd className="tabular">{row.retry_count}</dd></div>
          <div><dt>账户剩余机会</dt><dd className="tabular">{row.quota_unlimited ? '不限' : row.credits_available}</dd></div>
        </dl>
        <details><summary>重试与额度记录</summary><pre>{JSON.stringify({ retry_records: records(row.retry_records, ['source', 'accepted_at', 'cooldown_triggered']), quota_events: records(row.quota_events, ['event_type', 'delta', 'created_at']), model_calls: records(row.model_calls, ['status', 'model_version', 'adapter_version', 'prompt_version', 'input_tokens', 'output_tokens', 'cached_tokens', 'estimated_cost', 'currency', 'error_category', 'created_at', 'finished_at']) }, null, 2)}</pre></details>
      </li>)}</ul>
    </section>)}
    <div className="task-pagination admin-pagination"><button type="button" className="secondary" disabled={offset === 0 || loading} onClick={() => setOffset(n => Math.max(0, n - 20))}>上一页</button><span className="tabular">第 {offset / 20 + 1} 页</span><button type="button" className="secondary" disabled={rows.length < 20 || loading || offset >= 10000} onClick={() => setOffset(n => n + 20)}>下一页</button></div>
  </section>
}
