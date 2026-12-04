import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import ImportForm from './ImportForm'
import TaskPanel from './TaskPanel'
import AdminPanel from './AdminPanel'
import FeedbackFooter from './FeedbackFooter'
import AppShell, { BrandMark, HealthStatus } from './AppShell'
import type { Health, WorkspaceView } from './AppShell'
import { apiFetch } from './api'
import { DEEPSEEK_MODEL } from './format'

type Mode = 'login' | 'register'
type Session = { user: { id: string; email: string; role: string }; csrf_token: string }

function isSession(value: unknown): value is Session {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<Session>
  return Boolean(candidate.user && typeof candidate.user.id === 'string'
    && typeof candidate.user.email === 'string' && typeof candidate.user.role === 'string'
    && typeof candidate.csrf_token === 'string' && candidate.csrf_token)
}

function requestError(status: number, mode: Mode): string {
  if (status === 429) return '尝试过于频繁，请稍后再试。'
  if (status === 401) return '邮箱或密码不正确，或账户当前不可用。'
  if (status === 400 || status === 422) return '请检查邮箱和密码格式后重试。'
  if (status === 409 && mode === 'register') return '无法使用此邮箱注册，请尝试登录或使用其他邮箱。'
  return '暂时无法完成操作，请稍后重试。'
}

export default function App() {
  const [health, setHealth] = useState<Health>('checking')
  const [config, setConfig] = useState<{ support_email?: unknown; available_models?: unknown; bilibili_import_enabled?: unknown }>({})
  const deepseekAvailable = Array.isArray(config.available_models) && config.available_models.includes(DEEPSEEK_MODEL)
  useEffect(() => {
    const controller = new AbortController()
    void (async () => {
      try {
        const response = await apiFetch('/api/config/public', { signal: controller.signal })
        if (!response.ok) return
        const value: unknown = await response.json()
        if (!controller.signal.aborted && value && typeof value === 'object') setConfig(value)
      } catch { /* Fall back to the default model and omit feedback if configuration is unavailable. */ }
    })()
    return () => controller.abort()
  }, [])
  const [mode, setMode] = useState<Mode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [session, setSession] = useState<Session | null>(null)
  const [checkingSession, setCheckingSession] = useState(true)
  const [busy, setBusy] = useState(false)
  const authBusy=useRef(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [taskRefresh, setTaskRefresh] = useState(0)
  const [workspaceView, setWorkspaceView] = useState<WorkspaceView>('tasks')
  const [newTasks, setNewTasks] = useState(false)
  const viewRef = useRef<WorkspaceView>('tasks')
  viewRef.current = workspaceView
  const authGeneration=useRef(0), sessionIdentity=useRef(''), sessionGeneration=useRef(0)
  const [boundary,setBoundary]=useState(0)
  const installSession=useCallback((next:Session|null)=>{
    const identity=next?next.user.id+'|'+next.user.role+'|'+next.csrf_token:''
    if(identity!==sessionIdentity.current){sessionIdentity.current=identity;++sessionGeneration.current;setBoundary(sessionGeneration.current);setWorkspaceView('tasks');setNewTasks(false)}
    setSession(next)
  },[])
  const expireSession = useCallback(() => { if(boundary!==sessionGeneration.current)return; ++authGeneration.current;installSession(null);setError('登录已失效，请重新登录。') }, [boundary,installSession])
  const importedVideo = useCallback(() => { setTaskRefresh(value => value + 1); if (viewRef.current !== 'tasks') setNewTasks(true) }, [])
  const changeView = useCallback((next: WorkspaceView) => { setWorkspaceView(next); if (next === 'tasks') setNewTasks(false) }, [])

  const checkHealth = useCallback(async () => {
    setHealth('checking')
    try {
      const response = await apiFetch('/api/health/live')
      setHealth(response.ok ? 'healthy' : 'unavailable')
    } catch {
      setHealth('unavailable')
    }
  }, [])

  const checkSession = useCallback(async () => {
    if(authBusy.current)return
    const n=++authGeneration.current
    try {
      const response = await apiFetch('/api/auth/me')
      if(n!==authGeneration.current)return
      if (response.status === 401) {
        installSession(null)
        return
      }
      if (!response.ok) throw new Error('Session unavailable')
      const result: unknown = await response.json()
      if(n!==authGeneration.current)return
      if (!isSession(result)) throw new Error('Invalid session response')
      installSession(result)
    } catch {
      if(n!==authGeneration.current)return
      installSession(null)
      setError('暂时无法确认登录状态，请检查服务连接后重试。')
    } finally {
      if(n===authGeneration.current)setCheckingSession(false)
    }
  }, [installSession])

  useEffect(() => {
    void checkHealth()
    void checkSession()
    const onFocus = () => void checkSession()
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [checkHealth, checkSession])

  function changeMode(next: Mode) {
    setMode(next)
    setPassword('')
    setError('')
    setNotice('')
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    authBusy.current=true
    const n=++authGeneration.current
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch(`/api/auth/${mode}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim(), password }),
      })
      if(n!==authGeneration.current)return
      if (!response.ok) {
        setError(requestError(response.status, mode))
        if (response.status === 401) installSession(null)
        return
      }
      if (mode === 'register') {
        setMode('login')
        setNotice('注册成功。请使用刚才的邮箱和密码登录。')
      } else {
        const result: unknown = await response.json()
        if(n!==authGeneration.current)return
        if (!isSession(result)) throw new Error('Invalid session response')
        installSession(result)
      }
    } catch {
      setError('无法连接服务，请确认本地服务已启动后重试。')
    } finally {
      setPassword('')
      authBusy.current=false; setBusy(false)
    }
  }

  async function logout() {
    if (!session || busy) return
    authBusy.current=true
    const n=++authGeneration.current
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/auth/logout', {
        method: 'POST',
        csrfToken: session.csrf_token,
      })
      if(n!==authGeneration.current)return
      if (!response.ok && response.status !== 401) {
        setError('暂时无法退出，请重试。')
        return
      }
      installSession(null)
      setPassword('')
      setNotice('已退出登录。')
    } catch {
      setError('无法连接服务，尚未确认退出，请重试。')
    } finally {
      authBusy.current=false; setBusy(false)
    }
  }

  const recheck = () => { void checkHealth(); void checkSession() }

  if (session && !checkingSession) {
    const admin = session.user.role === 'ADMIN'
    const view = admin || workspaceView !== 'metadata' ? workspaceView : 'tasks'
    return (
      <AppShell email={session.user.email} admin={admin} view={view} onView={changeView} newTasks={newTasks} busy={busy}
        health={health} onRecheck={recheck} onLogout={() => void logout()} supportEmail={config.support_email}>
        <h1 id="app-title" className="sr-only">Video Summary 工作区</h1>
        {error && <p className="message error" role="alert">{error}</p>}
        {notice && <p className="message notice" role="status">{notice}</p>}
        {view === 'metadata' ? (
          <AdminPanel key={`admin-${session.user.id}-${boundary}`} onExpired={expireSession} />
        ) : <>
          <div className="page-frame" hidden={view !== 'import'}>
            <ImportForm key={session.user.id+boundary} csrfToken={session.csrf_token} deepseekAvailable={deepseekAvailable} bilibiliAvailable={config.bilibili_import_enabled === true} onExpired={expireSession} onImported={importedVideo} onViewTasks={() => changeView('tasks')} />
          </div>
          <div className="page-frame page-frame-fill" hidden={view !== 'tasks'}>
            <TaskPanel key={`tasks-${session.user.id}-${boundary}`} csrfToken={session.csrf_token} refreshVersion={taskRefresh} visible={view === 'tasks'} onExpired={expireSession} onImport={() => changeView('import')} />
          </div>
        </>}
      </AppShell>
    )
  }

  return (
    <main className="auth-page">
      <div className="auth-wrap">
        <header className="brand"><BrandMark /><span>Video Summary</span></header>
        <section className="panel auth-card" aria-labelledby="app-title">
          <h1 id="app-title">{mode === 'register' ? '创建你的账户' : '登录你的工作区'}</h1>
          <p className="intro">{mode === 'register' ? '用邮箱注册，即可私密地管理你的视频与笔记。' : '用邮箱和密码登录，继续整理你的视频笔记。'}</p>
          {error && <p className="message error" role="alert">{error}</p>}
          {notice && <p className="message notice" role="status">{notice}</p>}
          {checkingSession ? <p role="status" className="checking">正在确认登录状态…</p> : (
            <>
              <div className="mode-switch" aria-label="账户操作">
                <button type="button" aria-pressed={mode === 'login'} onClick={() => changeMode('login')} disabled={busy}>登录</button>
                <button type="button" aria-pressed={mode === 'register'} onClick={() => changeMode('register')} disabled={busy}>注册账户</button>
              </div>
              <form onSubmit={(event) => void submit(event)} aria-busy={busy}>
                <div className="field"><label htmlFor="email">邮箱</label><input id="email" name="email" type="email" autoComplete="username" placeholder="you@example.com" required maxLength={254} value={email} onChange={(event) => setEmail(event.target.value)} disabled={busy} /></div>
                <div className="field"><label htmlFor="password">密码</label><input id="password" name="password" type="password" autoComplete={mode === 'register' ? 'new-password' : 'current-password'} required maxLength={128} value={password} onChange={(event) => setPassword(event.target.value)} disabled={busy} /></div>
                <button className="primary" type="submit" disabled={busy}>{busy ? '正在处理…' : mode === 'register' ? '创建个人账户' : '登录'}</button>
              </form>
              <p className="account-note">{mode === 'register' ? '注册完成后，用同一邮箱和密码登录即可。' : '为保护账户安全，每次登录都需要输入密码。'}</p>
            </>
          )}
          <footer className="auth-status"><HealthStatus health={health} busy={busy} onRecheck={recheck} /></footer>
        </section>
        <p className="footer-note">本地工作空间 · 账户访问受保护</p>
        <FeedbackFooter configured={config.support_email} />
      </div>
    </main>
  )
}
