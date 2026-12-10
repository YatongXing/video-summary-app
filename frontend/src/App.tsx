import { useCallback, useEffect, useRef, useState } from 'react'
import ImportForm from './ImportForm'
import TaskPanel from './TaskPanel'
import AdminPanel from './AdminPanel'
import AppShell from './AppShell'
import AuthModal from './AuthModal'
import type { AuthMode } from './AuthModal'
import SettingsModal from './SettingsModal'
import type { AccountUser } from './SettingsModal'
import type { Health, WorkspaceView } from './AppShell'
import { apiFetch } from './api'
import { DEEPSEEK_MODEL } from './format'
import { applyTheme, isThemePreference, readStoredTheme, subscribeSystemTheme } from './theme'
import type { ThemePreference } from './theme'

type Session = { user: AccountUser; csrf_token: string }
type PendingAction = 'none' | 'tasks'

function isSession(value: unknown): value is Session {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<Session>
  const user = candidate.user as Partial<AccountUser> | undefined
  return Boolean(
    user
    && typeof user.id === 'string'
    && typeof user.email === 'string'
    && typeof user.username === 'string'
    && typeof user.role === 'string'
    && isThemePreference(user.theme_preference)
    && typeof candidate.csrf_token === 'string'
    && candidate.csrf_token,
  )
}

function requestError(status: number, mode: AuthMode): string {
  if (status === 429) return '尝试过于频繁，请稍后再试。'
  if (status === 401) return '邮箱或密码不正确，或账户当前不可用。'
  if (status === 400 || status === 422) return '请检查输入格式后重试。'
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

  const [themePreference, setThemePreference] = useState<ThemePreference>(() => readStoredTheme())
  useEffect(() => {
    applyTheme(themePreference, false)
    return subscribeSystemTheme(themePreference, () => applyTheme('system', false))
  }, [themePreference])

  const [session, setSession] = useState<Session | null>(null)
  const [checkingSession, setCheckingSession] = useState(true)
  const [busy, setBusy] = useState(false)
  const authBusy = useRef(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [authModalOpen, setAuthModalOpen] = useState(false)
  const [authError, setAuthError] = useState('')
  const [authNotice, setAuthNotice] = useState('')
  const [pendingAction, setPendingAction] = useState<PendingAction>('none')
  const [settingsOpen, setSettingsOpen] = useState(false)

  const [taskRefresh, setTaskRefresh] = useState(0)
  const [workspaceView, setWorkspaceView] = useState<WorkspaceView>('import')
  const [newTasks, setNewTasks] = useState(false)
  const viewRef = useRef<WorkspaceView>('import')
  viewRef.current = workspaceView

  const authGeneration = useRef(0)
  const sessionIdentity = useRef('')
  const sessionUserId = useRef('')
  const sessionGeneration = useRef(0)
  const [boundary, setBoundary] = useState(0)
  const [importResetKey, setImportResetKey] = useState(0)

  const installSession = useCallback((next: Session | null) => {
    const identity = next ? `${next.user.id}|${next.user.role}|${next.csrf_token}` : ''
    const nextUserId = next ? next.user.id : ''
    const prevUserId = sessionUserId.current
    if (identity !== sessionIdentity.current) {
      sessionIdentity.current = identity
      sessionUserId.current = nextUserId
      ++sessionGeneration.current
      setBoundary(sessionGeneration.current)
      setNewTasks(false)
      if (!next) {
        setWorkspaceView('import')
        setSettingsOpen(false)
        if (prevUserId) setImportResetKey(value => value + 1)
      } else if (prevUserId && prevUserId !== nextUserId) {
        setWorkspaceView('import')
        setImportResetKey(value => value + 1)
      }
    }
    if (next) {
      setThemePreference(next.user.theme_preference)
      applyTheme(next.user.theme_preference, true)
    }
    setSession(next)
  }, [])

  const expireSession = useCallback(() => {
    if (boundary !== sessionGeneration.current) return
    ++authGeneration.current
    installSession(null)
    setAuthError('登录已失效，请重新登录。')
    setAuthNotice('')
    setAuthModalOpen(true)
  }, [boundary, installSession])

  const importedVideo = useCallback(() => {
    setTaskRefresh(value => value + 1)
    if (viewRef.current !== 'tasks') setNewTasks(true)
  }, [])

  const openAuthModal = useCallback((nextPending: PendingAction = 'none') => {
    setPendingAction(nextPending)
    setAuthError('')
    setAuthNotice('')
    setAuthModalOpen(true)
  }, [])

  const changeView = useCallback((next: WorkspaceView) => {
    if (!session && (next === 'tasks' || next === 'metadata')) {
      openAuthModal('tasks')
      return
    }
    setWorkspaceView(next)
    if (next === 'tasks') setNewTasks(false)
  }, [session, openAuthModal])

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
    if (authBusy.current) return
    const n = ++authGeneration.current
    try {
      const response = await apiFetch('/api/auth/me')
      if (n !== authGeneration.current) return
      if (response.status === 401) {
        installSession(null)
        return
      }
      if (!response.ok) throw new Error('Session unavailable')
      const result: unknown = await response.json()
      if (n !== authGeneration.current) return
      if (!isSession(result)) throw new Error('Invalid session response')
      installSession(result)
    } catch {
      if (n !== authGeneration.current) return
      installSession(null)
      setError('暂时无法确认登录状态，请检查服务连接后重试。')
    } finally {
      if (n === authGeneration.current) setCheckingSession(false)
    }
  }, [installSession])

  useEffect(() => {
    void checkHealth()
    void checkSession()
    const onFocus = () => void checkSession()
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [checkHealth, checkSession])

  async function submitAuth(mode: AuthMode, email: string, password: string, username = '') {
    if (busy) return
    authBusy.current = true
    const n = ++authGeneration.current
    setBusy(true)
    setError('')
    setNotice('')
    setAuthError('')
    setAuthNotice('')
    const payload = mode === 'register'
      ? {
          email: email.trim(),
          password,
          ...(username.trim() ? { username: username.trim() } : {}),
        }
      : { email: email.trim(), password }
    try {
      const response = await apiFetch(`/api/auth/${mode}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      if (n !== authGeneration.current) return
      if (!response.ok) {
        setAuthError(requestError(response.status, mode))
        if (response.status === 401) installSession(null)
        return
      }
      const result: unknown = await response.json()
      if (n !== authGeneration.current) return
      if (!isSession(result)) throw new Error('Invalid session response')
      installSession(result)
      setAuthModalOpen(false)
      if (pendingAction === 'tasks') {
        setWorkspaceView('tasks')
        setNewTasks(false)
      }
      setPendingAction('none')
    } catch {
      setAuthError('无法连接服务，请确认本地服务已启动后重试。')
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }

  async function logout() {
    if (!session || busy) return
    authBusy.current = true
    const n = ++authGeneration.current
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/auth/logout', {
        method: 'POST',
        csrfToken: session.csrf_token,
      })
      if (n !== authGeneration.current) return
      if (!response.ok && response.status !== 401) {
        setError('暂时无法退出，请重试。')
        return
      }
      installSession(null)
      setNotice('已退出登录。')
    } catch {
      setError('无法连接服务，尚未确认退出，请重试。')
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }

  function handleUserUpdated(nextUser: AccountUser) {
    setSession(current => (current ? { ...current, user: nextUser } : null))
  }

  function handleThemeChange(nextTheme: ThemePreference) {
    setThemePreference(nextTheme)
    applyTheme(nextTheme, true)
    setSession(current => (current ? { ...current, user: { ...current.user, theme_preference: nextTheme } } : null))
  }

  function handleAccountDeleted() {
    ++authGeneration.current
    installSession(null)
    setNotice('账户已永久删除。')
  }

  const recheck = () => { void checkHealth(); void checkSession() }
  const admin = session?.user.role === 'ADMIN'
  const view: WorkspaceView = session ? (admin || workspaceView !== 'metadata' ? workspaceView : 'tasks') : 'import'

  return (
    <>
      <AppShell
        user={session ? session.user : null}
        checkingSession={checkingSession}
        view={view}
        onView={changeView}
        newTasks={newTasks}
        busy={busy}
        health={health}
        onRecheck={recheck}
        onOpenAuth={() => openAuthModal('none')}
        onOpenSettings={() => { if (session) setSettingsOpen(true) }}
        onLogout={() => void logout()}
        supportEmail={config.support_email}
      >
        <h1 id="app-title" className="sr-only">Video Summary 工作区</h1>
        {error && <p className="message error" role="alert">{error}</p>}
        {notice && <p className="message notice" role="status">{notice}</p>}
        {session && view === 'metadata' ? (
          <AdminPanel key={`admin-${session.user.id}-${boundary}`} onExpired={expireSession} />
        ) : <>
          <div className="page-frame" hidden={view !== 'import'}>
            <ImportForm
              key={`import-${importResetKey}`}
              csrfToken={session?.csrf_token ?? ''}
              authenticated={Boolean(session)}
              deepseekAvailable={deepseekAvailable}
              bilibiliAvailable={config.bilibili_import_enabled === true}
              onRequireAuth={() => openAuthModal('none')}
              onExpired={expireSession}
              onImported={importedVideo}
              onViewTasks={() => changeView('tasks')}
            />
          </div>
          {session && (
            <div className="page-frame page-frame-fill" hidden={view !== 'tasks'}>
              <TaskPanel
                key={`tasks-${session.user.id}-${boundary}`}
                csrfToken={session.csrf_token}
                refreshVersion={taskRefresh}
                visible={view === 'tasks'}
                onExpired={expireSession}
                onImport={() => changeView('import')}
              />
            </div>
          )}
        </>}
      </AppShell>

      <AuthModal
        open={authModalOpen}
        busy={busy}
        error={authError}
        notice={authNotice}
        onClose={() => { setAuthModalOpen(false); setPendingAction('none') }}
        onClearMessages={() => { setAuthError(''); setAuthNotice('') }}
        onSubmitLogin={(email, password) => submitAuth('login', email, password)}
        onSubmitRegister={(email, password, username) => submitAuth('register', email, password, username)}
      />

      {session && (
        <SettingsModal
          open={settingsOpen}
          user={session.user}
          csrfToken={session.csrf_token}
          themePreference={themePreference}
          onClose={() => setSettingsOpen(false)}
          onUserUpdated={handleUserUpdated}
          onThemeChange={handleThemeChange}
          onAccountDeleted={handleAccountDeleted}
          onExpired={() => { setSettingsOpen(false); expireSession() }}
        />
      )}
    </>
  )
}
