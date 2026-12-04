import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import { FileText, FolderOpen, RefreshCw, RotateCcw, Search, Trash2, Upload, X, XCircle } from 'lucide-react'
import ResultPanel from './ResultPanel'
import TaskIdentifier from './TaskIdentifier'
import { apiFetch } from './api'
import { NOTE_LANGUAGE_LABELS, NOTE_STYLE_LABELS, TASK_STATUS_LABELS, formatDurationZh } from './format'
import type { NoteLanguage, NoteStyle } from './format'

type Quota = { credits: number | null; unlimited: boolean; recovery_seconds: number | null }
type Task = {
  id: string; input_kind?: 'LOCAL' | 'BILIBILI'; status: string; filename: string | null; submitted_at: string
  started_at: string | null; finished_at: string | null; retry_count: number
  cooldown_seconds: number; retry_allowed: boolean; retry_reason: string | null
  failure_category: string | null; failure_code?: string | null; refund_status: string
  output_language?: NoteLanguage; note_style?: NoteStyle
  duration_seconds?: number; queue_seconds?: number | null; processing_seconds?: number | null; target_seconds?: number | null
}
const failures: Record<string, string> = {
  USER_INPUT: '视频输入不符合要求', INTERNAL: '系统内部错误', EXTERNAL_TIMEOUT: '模型服务超时',
  EXTERNAL_RATE_LIMIT: '模型服务限流', EXTERNAL_UNAVAILABLE: '模型服务暂不可用', UNKNOWN: '原因暂未确定', USER_CANCELLED: '用户主动取消',
}
const modelFailures: Record<string, string> = {
  MODEL_VISUAL_TOO_FEW: '去除连续重复帧后不足四帧，无法生成画面拼图。',
  MODEL_VISUAL_MEDIA: '无法按时间点抽取所选视频的画面。',
  MODEL_WORKSPACE_SPACE: '处理空间不足，请稍后重试。',
  MODEL_TEMP_UPLOAD_TOO_LARGE: '视频超过平台临时存储单文件上限，无法继续处理此历史任务。',
  MODEL_AUTH: '千问拒绝了 API Key 或模型权限。请检查项目 .env 后重新应用配置。',
  MODEL_NO_SPEECH: '语音转写没有可用文字，请尝试勾选“结合画面”重新导入。',
  MODEL_INPUT: '千问拒绝了视频或请求参数。请核对视频格式，或尝试较短的 H.264 视频。',
  MODEL_INVALID_RESPONSE: '千问返回的结果不完整或未通过校验，请先核对模型用量。',
}
const refunds: Record<string, string> = { NOT_CHARGED: '尚未扣除机会', CHARGED: '已扣除一次机会', REFUNDED: '已按规则返还机会', UNLIMITED: '管理员不限处理次数' }
function validTask(value: unknown): value is Task {
  if (!value || typeof value !== 'object') return false
  const t = value as Partial<Task>
  return typeof t.id === 'string' && typeof t.status === 'string' && t.status in TASK_STATUS_LABELS
    && typeof t.retry_count === 'number' && typeof t.retry_allowed === 'boolean'
    && typeof t.cooldown_seconds === 'number' && Number.isFinite(t.cooldown_seconds)
}
function validQuota(value: unknown): value is Quota {
  if (!value || typeof value !== 'object') return false
  const q = value as Partial<Quota>
  return typeof q.unlimited === 'boolean' && (q.credits === null || typeof q.credits === 'number')
    && (q.recovery_seconds === null || typeof q.recovery_seconds === 'number' && Number.isFinite(q.recovery_seconds))
}
export default function TaskPanel({ csrfToken, refreshVersion, visible = true, onExpired, onImport }: {
  csrfToken: string; refreshVersion: number; visible?: boolean; onExpired: () => void; onImport?: () => void
}) {
  const [selectedTask, setSelectedTask] = useState<string | null>(null)
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null)
  const [searchInput, setSearchInput] = useState('')
  const [searchQuery, setSearchQuery] = useState('')
  const [pageVisible, setPageVisible] = useState(() => typeof document === 'undefined' ? true : document.visibilityState === 'visible')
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
  const retryKeys = useRef(new Map<string, string>())
  const mutating = useRef(false)

  const refresh = useCallback(async () => {
    refreshing.current?.abort()
    const controller = new AbortController()
    refreshing.current = controller
    const requestVersion = ++version.current
    const query = searchQuery ? `&filename=${encodeURIComponent(searchQuery)}` : ''
    try {
      const [q, t] = await Promise.all([
        apiFetch('/api/quota', { signal: controller.signal }),
        apiFetch(`/api/tasks?limit=20&offset=${offset}${query}`, { signal: controller.signal }),
      ])
      if (!mounted.current || requestVersion !== version.current) return
      if (q.status === 401 || t.status === 401) { onExpired(); return }
      if (!q.ok || !t.ok) throw new Error('Unavailable')
      const quotaValue: unknown = await q.json()
      const taskValue: unknown = await t.json()
      if (!validQuota(quotaValue) || !Array.isArray(taskValue) || !taskValue.every(validTask)) throw new Error('Invalid response')
      if (!mounted.current || requestVersion !== version.current) return
      setQuota(quotaValue); setTasks(taskValue); setError('')
      setSelectedTask(current => current && taskValue.some(task => task.id === current && task.status === 'SUCCEEDED') ? current : null)
      setActiveTaskId(current => current && taskValue.some(task => task.id === current) ? current : (taskValue[0]?.id ?? null))
      received.current = performance.now(); setElapsed(0)
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      if (mounted.current && requestVersion === version.current) setError('暂时无法刷新账户与任务信息，当前显示可能不是最新状态。')
    } finally {
      if (mounted.current && requestVersion === version.current) setLoading(false)
    }
  }, [offset, searchQuery, onExpired])

  useEffect(() => {
    mounted.current = true
    void refresh()
    return () => {
      mounted.current = false
      refreshing.current?.abort()
    }
  }, [refresh, refreshVersion])

  useEffect(() => () => {
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
  }, [])

  useEffect(() => {
    const onVisibility = () => setPageVisible(document.visibilityState === 'visible')
    document.addEventListener('visibilitychange', onVisibility)
    return () => document.removeEventListener('visibilitychange', onVisibility)
  }, [])

  const hasActiveTasks = tasks.some(task => task.status === 'QUEUED' || task.status === 'PROCESSING')
  const isShown = visible && pageVisible
  const prevShown = useRef(isShown)
  useEffect(() => {
    const returnedToView = isShown && !prevShown.current
    prevShown.current = isShown
    if (!hasActiveTasks || !isShown) return
    if (returnedToView) void refresh()
    const interval = window.setInterval(() => void refresh(), 60000)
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

  useEffect(() => setOffset(0), [refreshVersion])

  function handleSearchChange(event: ChangeEvent<HTMLInputElement>) {
    const value = event.target.value
    setSearchInput(value)
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
    const trimmed = value.trim()
    if (!trimmed) {
      setOffset(0)
      setSearchQuery('')
      return
    }
    searchTimer.current = window.setTimeout(() => {
      searchTimer.current = null
      setOffset(0)
      setSearchQuery(trimmed)
    }, 300)
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
    setOffset(0)
    setSearchQuery(searchInput.trim())
  }

  function clearSearch() {
    if (searchTimer.current !== null) {
      window.clearTimeout(searchTimer.current)
      searchTimer.current = null
    }
    setSearchInput('')
    setOffset(0)
    setSearchQuery('')
  }

  async function act(task: Task, action: 'cancel' | 'retry') {
    if (mutating.current) return
    mutating.current = true; setPending(task.id); setActionError(''); setNotice('')
    if (action === 'retry' && !retryKeys.current.has(task.id)) retryKeys.current.set(task.id, crypto.randomUUID())
    try {
      const response = await apiFetch(`/api/tasks/${task.id}/${action}`, {
        method: 'POST',
        csrfToken,
        ...(action === 'retry' ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ request_key: retryKeys.current.get(task.id) }) } : {}),
      })
      if (!mounted.current) return
      if (response.status === 401) { onExpired(); return }
      if (response.status < 500 && action === 'retry') retryKeys.current.delete(task.id)
      if (response.ok) {
        setNotice(action === 'retry' ? '重试请求已接受，请查看任务状态和等待时间。' : '取消请求已处理，请以刷新后的任务状态为准。')
      } else if (response.status === 429) {
        setActionError('任务正在等待或已达到重试上限，请查看刷新后的状态。')
      } else if (response.status === 409 || response.status === 404) {
        setActionError('任务状态已经变化或不可访问，请查看刷新后的状态。')
      } else if (response.status === 403) {
        setActionError('无法授权此操作，请刷新登录状态后重试。')
      } else {
        setActionError('尚未确认操作结果。请刷新状态后再试；重试请求将复用原请求标识。')
      }
      // Keep the operation explanation while refreshing authoritative state.
      await refresh()
    } catch {
      if (mounted.current) setActionError('连接中断，尚未确认操作结果。请刷新后再试；重试请求将复用原请求标识。')
    } finally { mutating.current = false; if (mounted.current) setPending(null) }
  }

  async function removeTask(task: Task) {
    if (mutating.current || !window.confirm('删除此任务及其关联资料？访问将立即禁止，实际清理在后台进行。')) return
    mutating.current = true; setPending(task.id); setActionError(''); setNotice('')
    try {
      const response = await apiFetch(`/api/tasks/${task.id}`, { method: 'DELETE', csrfToken })
      if (!mounted.current) return
      if (response.status === 401) { onExpired(); return }
      if (response.status !== 202) throw new Error()
      const accepted = await response.json()
      if (!mounted.current) return
      if (accepted.accepted !== true || accepted.task_id !== task.id) throw new Error()
      refreshing.current?.abort(); ++version.current
      setTasks(current => {
        const next = current.filter(row => row.id !== task.id)
        setActiveTaskId(active => active === task.id ? (next[0]?.id ?? null) : active)
        return next
      }); setSelectedTask(null)
      setNotice('删除请求已接受，任务已移出列表。实际内容清理在后台进行，尚不能据此确认完成。')
    } catch { if (mounted.current) setActionError('删除请求结果未确认，请刷新任务状态后再试。') }
    finally { mutating.current = false; if (mounted.current) setPending(null) }
  }

  const recovery = quota?.recovery_seconds === null ? null : Math.max(0, (quota?.recovery_seconds ?? 0) - elapsed)
  const effectiveActiveId = activeTaskId && tasks.some(task => task.id === activeTaskId) ? activeTaskId : (tasks[0]?.id ?? null)

  return (
    <section className="task-section" aria-labelledby="tasks-title">
      <div className="page-header">
        <div>
          <h2 id="tasks-title">我的视频任务</h2>
          <p className="page-subtitle">选择左侧任务查看详情与进度，或打开已完成的视频笔记。</p>
        </div>
        {quota && <div className="quota-card"><strong>{quota.unlimited ? '管理员 · 处理次数不限' : `可用处理机会：${quota.credits} / 1`}</strong><div className="quota-meta">{!quota.unlimited && recovery !== null && <span className="tabular">下次恢复约需 {formatDurationZh(recovery)}（以服务器结果为准）</span>}<span>同一任务重试不额外扣机会</span></div></div>}
      </div>
      {error && <p className="message error" role="alert">{error}</p>}
      {actionError && <p className="message error" role="alert">{actionError}</p>}
      {notice && <p className="message notice" role="status">{notice}</p>}
      <div className="task-toolbar-card">
        <form className="task-search-bar" onSubmit={submitSearch}>
          <label htmlFor="task-search" className="sr-only">按视频名称搜索</label>
          <div className="search-input-wrap">
            <Search size={15} className="search-input-icon" aria-hidden="true" />
            <input
              id="task-search"
              type="search"
              placeholder="按视频名称搜索（留空查看全部）"
              value={searchInput}
              onChange={handleSearchChange}
              autoComplete="off"
              spellCheck={false}
            />
            {searchInput && (
              <button type="button" className="search-clear-btn" onClick={clearSearch} aria-label="清空搜索">
                <X size={14} aria-hidden="true" />
              </button>
            )}
          </div>
          <button type="button" className="secondary" onClick={() => void refresh()} disabled={pending !== null}><RefreshCw size={14} aria-hidden="true" />刷新</button>
        </form>
      </div>
      {loading ? <p className="loading-state" role="status">正在读取任务…</p> : tasks.length === 0 ? (
        searchQuery ? (
          <div className="empty-tasks">
            <Search size={32} aria-hidden="true" />
            <p>未找到匹配的视频任务。</p>
            <span>没有文件名包含「{searchQuery}」的任务，可尝试其他关键词或清空搜索。</span>
            <button type="button" className="secondary empty-cta" onClick={clearSearch}>清空搜索</button>
          </div>
        ) : (
          <div className="empty-tasks">
            <FolderOpen size={32} aria-hidden="true" />
            <p>当前页暂无视频任务。</p>
            <span>导入本地视频或 Bilibili 链接，即可开始自动整理双语笔记。</span>
            {onImport && <button type="button" className="primary empty-cta" onClick={onImport}><Upload size={15} aria-hidden="true" />去导入视频</button>}
          </div>
        )
      ) : (
        <ul className="task-list">{tasks.map(task => {
          const cooldown = Math.max(0, task.cooldown_seconds - elapsed)
          const isActive = task.id === effectiveActiveId
          const statusClass = `task-state state-${task.status.toLowerCase()}`
          const statusLabel = TASK_STATUS_LABELS[task.status]
          return <li className={`task-card${isActive ? ' is-active' : ''}`} key={task.id}>
            <div
              className="task-row-item"
              role="button"
              tabIndex={0}
              aria-current={isActive ? 'true' : undefined}
              onClick={() => setActiveTaskId(task.id)}
              onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setActiveTaskId(task.id) } }}
            >
              <div className="task-row-top">
                <strong className="task-row-name">{task.filename || '未命名视频'}</strong>
                <span className={statusClass}>{statusLabel}</span>
              </div>
              <div className="task-row-sub">
                {task.submitted_at && <span className="task-time tabular">{new Date(task.submitted_at).toLocaleString()}</span>}
                {(task.output_language || task.note_style) && (
                  <span className="task-row-setting">
                    {task.output_language ? NOTE_LANGUAGE_LABELS[task.output_language] : '中文'} · {task.note_style ? NOTE_STYLE_LABELS[task.note_style] : '详细解析'}
                  </span>
                )}
              </div>
            </div>
            <div className="task-detail-pane">
              <div className="task-heading">
                <div className="task-heading-main">
                  <h3>{task.filename || '未命名视频'}</h3>
                  <span className={statusClass}>{statusLabel}</span>
                </div>
                <div className="task-actions">
                  {task.status === 'SUCCEEDED' && <button className={selectedTask === task.id ? 'secondary' : 'primary'} type="button" onClick={() => { setActiveTaskId(task.id); setSelectedTask(current => current === task.id ? null : task.id) }} aria-expanded={selectedTask === task.id}><FileText size={14} aria-hidden="true" />{selectedTask === task.id ? '收起结果' : '查看结果'}</button>}
                  {(task.status === 'QUEUED' || task.status === 'PROCESSING') && <button type="button" className="secondary" disabled={pending !== null} onClick={() => void act(task, 'cancel')}><XCircle size={14} aria-hidden="true" />{pending === task.id ? '正在处理…' : '取消任务'}</button>}
                  {task.status === 'FAILED' && <button type="button" className="secondary" disabled={pending !== null || !task.retry_allowed || cooldown > 0} onClick={() => void act(task, 'retry')}><RotateCcw size={14} aria-hidden="true" />{pending === task.id ? '正在处理…' : '重试任务'}</button>}
                  <button className="secondary danger-outline" type="button" disabled={pending !== null} onClick={() => void removeTask(task)}><Trash2 size={14} aria-hidden="true" />删除任务</button>
                </div>
              </div>
              <TaskIdentifier taskId={task.id} />
              <div className="task-meta-grid">
                {task.submitted_at && <div className="task-meta-item"><span>提交时间</span><strong className="tabular">{new Date(task.submitted_at).toLocaleString()}</strong></div>}
                {(task.output_language || task.note_style) && (
                  <div className="task-meta-item">
                    <span>笔记设置</span>
                    <strong>{task.output_language ? NOTE_LANGUAGE_LABELS[task.output_language] : '中文'} · {task.note_style ? NOTE_STYLE_LABELS[task.note_style] : '详细解析'}</strong>
                  </div>
                )}
                <div className="task-meta-item"><span>额度与重试</span><strong className="tabular">{refunds[task.refund_status] || '额度状态待确认'} · 已接受重试 {task.retry_count} / 20 次</strong></div>
              </div>
              {(task.status === 'QUEUED' || task.status === 'PROCESSING' || task.status === 'SUCCEEDED') && <div className="task-progress">
                <progress aria-label={statusLabel} {...(task.status === 'SUCCEEDED' ? { value: 100, max: 100 } : task.status === 'QUEUED' ? { value: 0, max: 100 } : {})} />
                {task.status === 'QUEUED' && <span className="tabular">等待可用处理名额{typeof task.queue_seconds === 'number' ? ` · 已排队 ${formatDurationZh(task.queue_seconds + elapsed)}` : ''}</span>}
                {task.status === 'PROCESSING' && <span className="tabular">正在分析音视频{typeof task.processing_seconds === 'number' ? ` · 已处理 ${formatDurationZh(task.processing_seconds + elapsed)}` : ''}。完成时间尚不能准确估计。</span>}
                {task.target_seconds != null && <span>60 分钟视频处理目标：20 分钟内完成（不含排队，目标尚待实际验证）。</span>}
                {task.status === 'SUCCEEDED' && <span className="tabular">处理已完成{typeof task.processing_seconds === 'number' ? ` · 实际处理 ${formatDurationZh(task.processing_seconds)}` : ''}</span>}
              </div>}
              {task.failure_category && <p className="task-failure-msg">{(task.failure_code && modelFailures[task.failure_code]) || failures[task.failure_category] || '任务失败，原因待核实'}</p>}
              {task.failure_code && <p className="task-failure-code">错误代码：<code>{task.failure_code}</code></p>}
              {cooldown > 0 && <p className="task-wait tabular">再次尝试约需等待 {formatDurationZh(cooldown)}。等待结束后仍须由服务器确认。</p>}
              {task.status === 'FAILED' && !task.retry_allowed && cooldown <= 0 && <p className="field-help">{task.retry_count >= 20 ? '已达到累计重试上限。' : task.retry_reason === 'MODEL_DISABLED' ? '此任务的处理模型暂未启用。' : task.retry_reason === 'MODEL_REQUEST_UNCONFIRMED' ? '上次模型调用状态未确认，请联系管理员核对。' : '当前状态暂不可重试，请刷新确认。'}</p>}
              {selectedTask === task.id && task.status === 'SUCCEEDED' && <ResultPanel key={`result-${task.id}`} taskId={task.id} onExpired={onExpired} />}
            </div>
          </li>
        })}</ul>
      )}
      <div className="task-pagination"><button type="button" className="secondary" onClick={() => setOffset(Math.max(0, offset - 20))} disabled={offset === 0 || pending !== null}>上一页</button><span className="tabular">第 {offset / 20 + 1} 页</span><button type="button" className="secondary" onClick={() => setOffset(offset + 20)} disabled={tasks.length < 20 || pending !== null}>下一页</button></div>
    </section>
  )
}
