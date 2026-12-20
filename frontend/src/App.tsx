import { useCallback, useEffect, useRef, useState } from 'react'
import { apiFetch, readApiError } from './api/client'
import AdminPanel from './components/AdminPanel'
import AppShell from './components/AppShell'
import AuthModal from './components/AuthModal'
import ImportForm from './components/ImportForm'
import ModelsPanel from './components/ModelsPanel'
import TaskPanel from './components/TaskPanel'
import SettingsModal from './components/settings/SettingsModal'
import { usePublicConfig } from './hooks/usePublicConfig'
import { useUserModels } from './hooks/useUserModels'
import { I18nProvider, MESSAGES, applyLanguage, readStoredLanguage } from './i18n'
import type {
  AccountUser,
  AuthMode,
  Health,
  Session,
  SignedInAccount,
  SignedOutAccount,
  ThemePreference,
  UILanguage,
  WorkspaceView,
} from './types/auth'
import { forgetSignedOutAccount, readSignedOutAccounts, rememberSignedOutAccount } from './utils/accounts'
import { clearExpandedTaskIds } from './utils/expandedTasks'
import { applyTheme, readStoredTheme, subscribeSystemTheme } from './utils/theme'
import { isAccountUser, isSession } from './utils/validation'

function authErrorMessage(status: number, mode: AuthMode, language: UILanguage, code = ''): string {
  const m = MESSAGES[language].app
  if (status === 409 && code === 'MAX_ACCOUNTS_REACHED') return m.maxAccountsReached
  if (status === 429) return m.rateLimited
  if (status === 401) return m.invalidCredentials
  if (status === 400 || status === 422) return m.invalidInputFormat
  if (status === 409 && mode === 'register') return m.emailInUseRegister
  return m.genericAuthError
}

export default function App() {
  const {
    availableModels,
    defaultModel,
    availableAsrModels,
    defaultAsrModel,
    enabledPlatforms,
    urlImportEnabled,
    supportedExtensions,
    maxUploadBytes,
    supportEmail,
  } = usePublicConfig()

  const [health, setHealth] = useState<Health>('checking')
  const [themePreference, setThemePreference] = useState<ThemePreference>(() => readStoredTheme())
  const [languagePreference, setLanguagePreference] = useState<UILanguage>(() => readStoredLanguage())
  const languageRef = useRef<UILanguage>(languagePreference)
  languageRef.current = languagePreference

  useEffect(() => {
    applyTheme(themePreference, false)
    return subscribeSystemTheme(themePreference, () => applyTheme('system', false))
  }, [themePreference])

  useEffect(() => {
    applyLanguage(languagePreference, false)
  }, [languagePreference])

  const [session, setSession] = useState<Session | null>(null)
  const [signedInAccounts, setSignedInAccounts] = useState<SignedInAccount[]>([])
  const [accountsCsrfToken, setAccountsCsrfToken] = useState('')
  const [signedOutAccounts, setSignedOutAccounts] = useState<SignedOutAccount[]>(() => readSignedOutAccounts())
  const [checkingSession, setCheckingSession] = useState(true)
  const [busy, setBusy] = useState(false)
  const authBusy = useRef(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [authModalOpen, setAuthModalOpen] = useState(false)
  const [authPrefillEmail, setAuthPrefillEmail] = useState('')
  const [authError, setAuthError] = useState('')
  const [authNotice, setAuthNotice] = useState('')
  const [pendingView, setPendingView] = useState<'none' | 'tasks' | 'models'>('none')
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

  const installSession = useCallback((next: Session | null, { forceImportReset = false }: { forceImportReset?: boolean } = {}) => {
    const identity = next ? `${next.user.id}|${next.user.role}|${next.csrf_token}` : ''
    const nextUserId = next ? next.user.id : ''
    const prevUserId = sessionUserId.current
    if (identity !== sessionIdentity.current || forceImportReset) {
      sessionIdentity.current = identity
      sessionUserId.current = nextUserId
      ++sessionGeneration.current
      setBoundary(sessionGeneration.current)
      setNewTasks(false)
      if (!next || forceImportReset || (prevUserId && prevUserId !== nextUserId)) {
        setWorkspaceView('import')
        setSettingsOpen(false)
        if (prevUserId || forceImportReset) setImportResetKey(v => v + 1)
      }
    }
    if (next) {
      setThemePreference(next.user.theme_preference)
      applyTheme(next.user.theme_preference, true)
      setLanguagePreference(next.user.language_preference)
      applyLanguage(next.user.language_preference, true)
      setSignedOutAccounts(current => forgetSignedOutAccount(forgetSignedOutAccount(current, next.user.id), next.user.email))
    }
    setSession(next)
  }, [])

  const refreshAccounts = useCallback(async () => {
    try {
      const response = await apiFetch('/api/auth/accounts')
      if (!response.ok) return
      const payload = await response.json() as { accounts?: unknown; accounts_csrf_token?: unknown }
      if (!Array.isArray(payload.accounts)) return
      const valid = payload.accounts.filter((item): item is SignedInAccount => isAccountUser(item) && typeof (item as Partial<SignedInAccount>).active === 'boolean')
      setSignedInAccounts(valid)
      setAccountsCsrfToken(typeof payload.accounts_csrf_token === 'string' ? payload.accounts_csrf_token : '')
      if (valid.length > 0) {
        setSignedOutAccounts(current => valid.reduce((acc, a) => forgetSignedOutAccount(forgetSignedOutAccount(acc, a.id), a.email), current))
      }
    } catch { /* ignore transient error */ }
  }, [])

  const expireSession = useCallback(() => {
    if (boundary !== sessionGeneration.current) return
    const expiredId = sessionUserId.current
    ++authGeneration.current
    if (expiredId) clearExpandedTaskIds(expiredId)
    installSession(null)
    void refreshAccounts()
    setAuthPrefillEmail('')
    setAuthError(MESSAGES[languageRef.current].app.sessionExpired)
    setAuthNotice('')
    setAuthModalOpen(true)
  }, [boundary, installSession, refreshAccounts])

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
      const [meResponse] = await Promise.all([apiFetch('/api/auth/me'), refreshAccounts()])
      if (n !== authGeneration.current) return
      if (meResponse.status === 401) { installSession(null); return }
      if (!meResponse.ok) throw new Error()
      const result: unknown = await meResponse.json()
      if (n !== authGeneration.current) return
      if (!isSession(result)) throw new Error()
      installSession(result)
    } catch {
      if (n !== authGeneration.current) return
      installSession(null)
      setError(MESSAGES[languageRef.current].app.sessionCheckFailed)
    } finally {
      if (n === authGeneration.current) setCheckingSession(false)
    }
  }, [installSession, refreshAccounts])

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
    setBusy(true); setError(''); setNotice(''); setAuthError(''); setAuthNotice('')
    const payload = mode === 'register'
      ? { email: email.trim(), password, add_account: true, language_preference: languageRef.current, ...(username.trim() ? { username: username.trim() } : {}) }
      : { email: email.trim(), password, add_account: true }
    try {
      const response = await apiFetch(`/api/auth/${mode}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      })
      if (n !== authGeneration.current) return
      if (!response.ok) {
        const body = await readApiError(response)
        setAuthError(authErrorMessage(response.status, mode, languageRef.current, body.code ?? ''))
        if (response.status === 401) installSession(null)
        return
      }
      const result: unknown = await response.json()
      if (n !== authGeneration.current || !isSession(result)) return
      clearExpandedTaskIds(result.user.id)
      installSession(result)
      await refreshAccounts()
      setAuthModalOpen(false)
      setAuthPrefillEmail('')
      if (pendingView === 'tasks') { setWorkspaceView('tasks'); setNewTasks(false) }
      else if (pendingView === 'models') { setWorkspaceView('models') }
      setPendingView('none')
    } catch {
      setAuthError(MESSAGES[languageRef.current].app.connectFailedLocal)
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }

  async function switchAccount(userId: string) {
    if (busy) return
    const csrf = accountsCsrfToken || session?.csrf_token || ''
    if (!csrf) return
    authBusy.current = true
    const n = ++authGeneration.current
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/auth/switch', {
        method: 'POST', csrfToken: csrf, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ user_id: userId }),
      })
      if (n !== authGeneration.current) return
      if (response.status === 401) { await refreshAccounts(); setError(MESSAGES[languageRef.current].app.targetSessionExpired); return }
      if (!response.ok) { setError(MESSAGES[languageRef.current].app.switchAccountFailed); return }
      const result: unknown = await response.json()
      if (n !== authGeneration.current || !isSession(result)) return
      installSession(result, { forceImportReset: true })
      await refreshAccounts()
    } catch {
      setError(MESSAGES[languageRef.current].app.switchAccountNetworkFailed)
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }

  async function logoutAccount(userId?: string) {
    if (busy) return
    const targetId = userId ?? session?.user.id
    if (!targetId) return
    const csrf = userId ? (accountsCsrfToken || session?.csrf_token || '') : (session?.csrf_token || '')
    if (!csrf) return
    const target = userId ? signedInAccounts.find(a => a.id === userId) : session?.user
    authBusy.current = true
    const n = ++authGeneration.current
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/auth/logout', {
        method: 'POST',
        csrfToken: csrf,
        ...(userId ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ user_id: userId }) } : {}),
      })
      if (n !== authGeneration.current) return
      if (!response.ok && response.status !== 401) {
        setError(userId ? MESSAGES[languageRef.current].app.logoutAccountFailed : MESSAGES[languageRef.current].app.logoutFailed)
        return
      }
      if (target) {
        setSignedOutAccounts(current => rememberSignedOutAccount(current, { id: target.id, email: target.email, username: target.username, role: target.role }))
      }
      clearExpandedTaskIds(targetId)
      if (!userId || session?.user.id === targetId) {
        installSession(null)
        setNotice(MESSAGES[languageRef.current].app.loggedOut)
      }
      await refreshAccounts()
    } catch {
      setError(MESSAGES[languageRef.current].app.logoutConfirmFailed)
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }

  const openAuth = (nextPending: 'none' | 'tasks' | 'models' = 'none', email = '') => {
    setPendingView(nextPending); setAuthPrefillEmail(email); setAuthError(''); setAuthNotice(''); setAuthModalOpen(true)
  }

  const changeView = (next: WorkspaceView) => {
    if (!session && (next === 'tasks' || next === 'models' || next === 'metadata')) {
      openAuth(next === 'models' ? 'models' : 'tasks')
      return
    }
    setWorkspaceView(next)
    if (next === 'tasks') setNewTasks(false)
  }

  const admin = session?.user.role === 'ADMIN'
  const view: WorkspaceView = session ? (admin || workspaceView !== 'metadata' ? workspaceView : 'tasks') : 'import'
  const userModels = useUserModels(Boolean(session), `${session?.user.id ?? ''}:${boundary}`)

  return (
    <I18nProvider language={languagePreference}>
      <AppShell
        user={session ? session.user : null}
        checkingSession={checkingSession}
        signedInAccounts={signedInAccounts}
        signedOutAccounts={signedOutAccounts}
        view={view}
        onView={changeView}
        newTasks={newTasks}
        busy={busy}
        health={health}
        onRecheck={() => { void checkHealth(); void checkSession() }}
        onOpenAuth={() => openAuth('none')}
        onOpenSettings={() => { if (session) setSettingsOpen(true) }}
        onToggleGuestLanguage={() => {
          const next = languagePreference === 'zh' ? 'en' : 'zh'
          setLanguagePreference(next); applyLanguage(next, true)
        }}
        onSwitchAccount={(id) => void switchAccount(id)}
        onLogoutAccount={(id) => void logoutAccount(id)}
        onAddAccount={() => openAuth('none')}
        onSignInKnownAccount={(email) => openAuth('none', email)}
        onRemoveSignedOutAccount={(id) => setSignedOutAccounts(current => forgetSignedOutAccount(current, id))}
        onLogout={() => void logoutAccount()}
        supportEmail={supportEmail}
      >
        <h1 id="app-title" className="sr-only">{MESSAGES[languagePreference].appTitleSrOnly}</h1>
        {error && <p className="message error" role="alert">{error}</p>}
        {notice && <p className="message notice" role="status">{notice}</p>}
        {session && view === 'metadata' ? (
          <AdminPanel key={`admin-${session.user.id}-${boundary}`} onExpired={expireSession} />
        ) : session && view === 'models' ? (
          <ModelsPanel
            key={`models-${session.user.id}-${boundary}`}
            csrfToken={session.csrf_token}
            onExpired={expireSession}
            onModelsChanged={userModels.refresh}
          />
        ) : (
          <>
            <div className="page-frame" hidden={view !== 'import'}>
              <ImportForm
                key={`import-${importResetKey}`}
                active={view === 'import' && !authModalOpen && !settingsOpen}
                csrfToken={session?.csrf_token ?? ''}
                authenticated={Boolean(session)}
                availableModels={availableModels}
                defaultModel={defaultModel}
                availableAsrModels={availableAsrModels}
                defaultAsrModel={defaultAsrModel}
                videoModelGroups={userModels.videoGroups}
                videoModelDefault={userModels.videoDefault}
                asrModelGroups={userModels.asrGroups}
                asrModelDefault={userModels.asrDefault}
                modelsLoaded={userModels.loaded}
                urlImportEnabled={urlImportEnabled}
                enabledPlatforms={enabledPlatforms}
                supportedExtensions={supportedExtensions}
                maxUploadBytes={maxUploadBytes}
                onRequireAuth={() => openAuth('none')}
                onOpenModelSettings={() => changeView('models')}
                onExpired={expireSession}
                onImported={() => { setTaskRefresh(v => v + 1); if (viewRef.current !== 'tasks') setNewTasks(true) }}
                onViewTasks={() => changeView('tasks')}
              />
            </div>
            {session && (
              <div className="page-frame page-frame-fill" hidden={view !== 'tasks'}>
                <TaskPanel
                  key={`tasks-${session.user.id}-${boundary}`}
                  userId={session.user.id}
                  csrfToken={session.csrf_token}
                  refreshVersion={taskRefresh}
                  visible={view === 'tasks'}
                  onExpired={expireSession}
                  onImport={() => changeView('import')}
                />
              </div>
            )}
          </>
        )}
      </AppShell>

      <AuthModal
        open={authModalOpen}
        prefillEmail={authPrefillEmail}
        busy={busy}
        error={authError}
        notice={authNotice}
        onClose={() => { setAuthModalOpen(false); setAuthPrefillEmail(''); setPendingView('none') }}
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
          languagePreference={languagePreference}
          onClose={() => setSettingsOpen(false)}
          onUserUpdated={(nextUser: AccountUser) => {
            setSession(curr => (curr ? { ...curr, user: nextUser } : null))
            setSignedInAccounts(curr => curr.map(a => (a.id === nextUser.id ? { ...nextUser, active: a.active } : a)))
          }}
          onThemeChange={(nextTheme: ThemePreference) => {
            setThemePreference(nextTheme); applyTheme(nextTheme, true)
            setSession(curr => (curr ? { ...curr, user: { ...curr.user, theme_preference: nextTheme } } : null))
          }}
          onLanguageChange={(nextLang: UILanguage) => {
            setLanguagePreference(nextLang); applyLanguage(nextLang, true)
            setSession(curr => (curr ? { ...curr, user: { ...curr.user, language_preference: nextLang } } : null))
            setSignedInAccounts(curr => curr.map(a => (a.id === session.user.id ? { ...a, language_preference: nextLang } : a)))
          }}
          onAccountDeleted={() => {
            const id = session.user.id
            const email = session.user.email
            ++authGeneration.current
            setSignedOutAccounts(curr => forgetSignedOutAccount(forgetSignedOutAccount(curr, id), email))
            clearExpandedTaskIds(id)
            installSession(null)
            void refreshAccounts()
            setNotice(MESSAGES[languageRef.current].app.accountDeleted)
          }}
          onExpired={() => { setSettingsOpen(false); expireSession() }}
        />
      )}
    </I18nProvider>
  )
}
