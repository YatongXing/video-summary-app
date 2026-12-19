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
import { forgetSignedOutAccount, readSignedOutAccounts, rememberSignedOutAccount } from './accounts'
import type { SignedInAccount, SignedOutAccount } from './accounts'
import { clearExpandedTaskIds } from './expandedTasks'
import { DEEPSEEK_MODEL, DEFAULT_ASR_MODEL, LEGACY_DEEPSEEK_MODEL, QWEN_MODEL } from './format'
import { applyTheme, isThemePreference, readStoredTheme, subscribeSystemTheme } from './theme'
import type { ThemePreference } from './theme'
import { I18nProvider, MESSAGES, applyLanguage, isUILanguage, readStoredLanguage } from './i18n'
import type { UILanguage } from './i18n'

type Session = { user: AccountUser; csrf_token: string }
type PendingAction = 'none' | 'tasks'

function isAccountUser(value: unknown): value is AccountUser {
  if (!value || typeof value !== 'object') return false
  const user = value as Partial<AccountUser>
  return Boolean(
    typeof user.id === 'string'
    && typeof user.email === 'string'
    && typeof user.username === 'string'
    && typeof user.role === 'string'
    && isThemePreference(user.theme_preference)
    && isUILanguage(user.language_preference),
  )
}

function isSession(value: unknown): value is Session {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<Session>
  return Boolean(isAccountUser(candidate.user) && typeof candidate.csrf_token === 'string' && candidate.csrf_token)
}

function requestError(status: number, mode: AuthMode, language: UILanguage, code = ''): string {
  const m = MESSAGES[language].app
  if (status === 409 && code === 'MAX_ACCOUNTS_REACHED') return m.maxAccountsReached
  if (status === 429) return m.rateLimited
  if (status === 401) return m.invalidCredentials
  if (status === 400 || status === 422) return m.invalidInputFormat
  if (status === 409 && mode === 'register') return m.emailInUseRegister
  return m.genericAuthError
}

export default function App() {
  const [health, setHealth] = useState<Health>('checking')
  const [config, setConfig] = useState<{ support_email?: unknown; default_model?: unknown; available_models?: unknown; default_asr_model?: unknown; available_asr_models?: unknown; bilibili_import_enabled?: unknown }>({})
  const availableModels = Array.isArray(config.available_models)
    ? config.available_models.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : [QWEN_MODEL]
  const resolvedModels = availableModels.length > 0 ? availableModels : [QWEN_MODEL]
  const defaultModel = typeof config.default_model === 'string' && resolvedModels.includes(config.default_model)
    ? config.default_model
    : resolvedModels[0]
  const availableAsrModels = Array.isArray(config.available_asr_models)
    ? config.available_asr_models.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : [DEFAULT_ASR_MODEL]
  const resolvedAsrModels = availableAsrModels.length > 0 ? availableAsrModels : [DEFAULT_ASR_MODEL]
  const defaultAsrModel = typeof config.default_asr_model === 'string' && resolvedAsrModels.includes(config.default_asr_model)
    ? config.default_asr_model
    : resolvedAsrModels[0]
  const deepseekAvailable = resolvedModels.some(id => id === DEEPSEEK_MODEL || id === LEGACY_DEEPSEEK_MODEL || id.startsWith('deepseek-'))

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

  const [languagePreference, setLanguagePreference] = useState<UILanguage>(() => readStoredLanguage())
  const languageRef = useRef<UILanguage>(languagePreference)
  languageRef.current = languagePreference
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
      if (!next) {
        setWorkspaceView('import')
        setSettingsOpen(false)
        if (prevUserId || forceImportReset) setImportResetKey(value => value + 1)
      } else if (forceImportReset || (prevUserId && prevUserId !== nextUserId)) {
        setWorkspaceView('import')
        setSettingsOpen(false)
        setImportResetKey(value => value + 1)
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
      const payload: unknown = await response.json()
      if (!payload || typeof payload !== 'object') return
      const record = payload as { accounts?: unknown; accounts_csrf_token?: unknown }
      if (!Array.isArray(record.accounts)) return
      const valid = record.accounts.filter((item): item is SignedInAccount => (
        isAccountUser(item) && typeof (item as Partial<SignedInAccount>).active === 'boolean'
      ))
      setSignedInAccounts(valid)
      setAccountsCsrfToken(typeof record.accounts_csrf_token === 'string' ? record.accounts_csrf_token : '')
      if (valid.length > 0) {
        setSignedOutAccounts(current => {
          let updated = current
          for (const account of valid) {
            updated = forgetSignedOutAccount(forgetSignedOutAccount(updated, account.id), account.email)
          }
          return updated
        })
      }
    } catch {
      /* Ignore transient account-list fetch failures. */
    }
  }, [])

  const expireSession = useCallback(() => {
    if (boundary !== sessionGeneration.current) return
    const expiredUserId = sessionUserId.current
    ++authGeneration.current
    if (expiredUserId) clearExpandedTaskIds(expiredUserId)
    installSession(null)
    void refreshAccounts()
    setAuthPrefillEmail('')
    setAuthError(MESSAGES[languageRef.current].app.sessionExpired)
    setAuthNotice('')
    setAuthModalOpen(true)
  }, [boundary, installSession, refreshAccounts])

  const importedVideo = useCallback(() => {
    setTaskRefresh(value => value + 1)
    if (viewRef.current !== 'tasks') setNewTasks(true)
  }, [])

  const openAuthModal = useCallback((nextPending: PendingAction = 'none', prefillEmail = '') => {
    setPendingAction(nextPending)
    setAuthPrefillEmail(prefillEmail)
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
      const [meResponse] = await Promise.all([apiFetch('/api/auth/me'), refreshAccounts()])
      if (n !== authGeneration.current) return
      if (meResponse.status === 401) {
        installSession(null)
        return
      }
      if (!meResponse.ok) throw new Error('Session unavailable')
      const result: unknown = await meResponse.json()
      if (n !== authGeneration.current) return
      if (!isSession(result)) throw new Error('Invalid session response')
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
    setBusy(true)
    setError('')
    setNotice('')
    setAuthError('')
    setAuthNotice('')
    const payload = mode === 'register'
      ? {
          email: email.trim(),
          password,
          add_account: true,
          language_preference: languageRef.current,
          ...(username.trim() ? { username: username.trim() } : {}),
        }
      : { email: email.trim(), password, add_account: true }
    try {
      const response = await apiFetch(`/api/auth/${mode}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      if (n !== authGeneration.current) return
      if (!response.ok) {
        const body = await response.json().catch(() => null) as { code?: unknown } | null
        const code = body && typeof body.code === 'string' ? body.code : ''
        setAuthError(requestError(response.status, mode, languageRef.current, code))
        if (response.status === 401) installSession(null)
        return
      }
      const result: unknown = await response.json()
      if (n !== authGeneration.current) return
      if (!isSession(result)) throw new Error('Invalid session response')
      clearExpandedTaskIds(result.user.id)
      installSession(result)
      await refreshAccounts()
      setAuthModalOpen(false)
      setAuthPrefillEmail('')
      if (pendingAction === 'tasks') {
        setWorkspaceView('tasks')
        setNewTasks(false)
      }
      setPendingAction('none')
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
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/auth/switch', {
        method: 'POST',
        csrfToken: csrf,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId }),
      })
      if (n !== authGeneration.current) return
      if (response.status === 401) {
        await refreshAccounts()
        setError(MESSAGES[languageRef.current].app.targetSessionExpired)
        return
      }
      if (!response.ok) {
        setError(MESSAGES[languageRef.current].app.switchAccountFailed)
        return
      }
      const result: unknown = await response.json()
      if (n !== authGeneration.current) return
      if (!isSession(result)) throw new Error('Invalid session response')
      installSession(result, { forceImportReset: true })
      await refreshAccounts()
    } catch {
      setError(MESSAGES[languageRef.current].app.switchAccountNetworkFailed)
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }

  async function logoutAccount(userId: string) {
    if (busy) return
    const csrf = accountsCsrfToken || session?.csrf_token || ''
    if (!csrf) return
    const target = signedInAccounts.find(account => account.id === userId)
    authBusy.current = true
    const n = ++authGeneration.current
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/auth/logout', {
        method: 'POST',
        csrfToken: csrf,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId }),
      })
      if (n !== authGeneration.current) return
      if (!response.ok && response.status !== 401) {
        setError(MESSAGES[languageRef.current].app.logoutAccountFailed)
        return
      }
      if (target) {
        setSignedOutAccounts(current => rememberSignedOutAccount(current, {
          id: target.id,
          email: target.email,
          username: target.username,
          role: target.role,
        }))
      }
      clearExpandedTaskIds(userId)
      if (session?.user.id === userId) {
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

  async function logout() {
    if (!session || busy) return
    const currentUser = session.user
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
        setError(MESSAGES[languageRef.current].app.logoutFailed)
        return
      }
      setSignedOutAccounts(current => rememberSignedOutAccount(current, {
        id: currentUser.id,
        email: currentUser.email,
        username: currentUser.username,
        role: currentUser.role,
      }))
      clearExpandedTaskIds(currentUser.id)
      installSession(null)
      await refreshAccounts()
      setNotice(MESSAGES[languageRef.current].app.loggedOut)
    } catch {
      setError(MESSAGES[languageRef.current].app.logoutConfirmFailed)
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }

  function handleUserUpdated(nextUser: AccountUser) {
    setSession(current => (current ? { ...current, user: nextUser } : null))
    setSignedInAccounts(current => current.map(account => (
      account.id === nextUser.id ? { ...nextUser, active: account.active } : account
    )))
  }

  function handleThemeChange(nextTheme: ThemePreference) {
    setThemePreference(nextTheme)
    applyTheme(nextTheme, true)
    setSession(current => (current ? { ...current, user: { ...current.user, theme_preference: nextTheme } } : null))
  }

  function handleLanguageChange(nextLanguage: UILanguage) {
    setLanguagePreference(nextLanguage)
    applyLanguage(nextLanguage, true)
    setSession(current => (current ? { ...current, user: { ...current.user, language_preference: nextLanguage } } : null))
    setSignedInAccounts(current => current.map(account => (
      account.id === session?.user.id ? { ...account, language_preference: nextLanguage } : account
    )))
  }

  function handleAccountDeleted() {
    const deletedId = session?.user.id ?? ''
    const deletedEmail = session?.user.email ?? ''
    ++authGeneration.current
    if (deletedId || deletedEmail) {
      setSignedOutAccounts(current => forgetSignedOutAccount(forgetSignedOutAccount(current, deletedId), deletedEmail))
    }
    if (deletedId) clearExpandedTaskIds(deletedId)
    installSession(null)
    void refreshAccounts()
    setNotice(MESSAGES[languageRef.current].app.accountDeleted)
  }

  const recheck = () => { void checkHealth(); void checkSession() }
  const admin = session?.user.role === 'ADMIN'
  const view: WorkspaceView = session ? (admin || workspaceView !== 'metadata' ? workspaceView : 'tasks') : 'import'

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
        onRecheck={recheck}
        onOpenAuth={() => openAuthModal('none')}
        onOpenSettings={() => { if (session) setSettingsOpen(true) }}
        onToggleGuestLanguage={() => handleLanguageChange(languagePreference === 'zh' ? 'en' : 'zh')}
        onSwitchAccount={(userId) => void switchAccount(userId)}
        onLogoutAccount={(userId) => void logoutAccount(userId)}
        onAddAccount={() => openAuthModal('none')}
        onSignInKnownAccount={(email) => openAuthModal('none', email)}
        onRemoveSignedOutAccount={(userId) => setSignedOutAccounts(current => forgetSignedOutAccount(current, userId))}
        onLogout={() => void logout()}
        supportEmail={config.support_email}
      >
        <h1 id="app-title" className="sr-only">{MESSAGES[languagePreference].appTitleSrOnly}</h1>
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
              availableModels={resolvedModels}
              defaultModel={defaultModel}
              availableAsrModels={resolvedAsrModels}
              defaultAsrModel={defaultAsrModel}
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
                userId={session.user.id}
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
        prefillEmail={authPrefillEmail}
        busy={busy}
        error={authError}
        notice={authNotice}
        onClose={() => { setAuthModalOpen(false); setAuthPrefillEmail(''); setPendingAction('none') }}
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
          onUserUpdated={handleUserUpdated}
          onThemeChange={handleThemeChange}
          onLanguageChange={handleLanguageChange}
          onAccountDeleted={handleAccountDeleted}
          onExpired={() => { setSettingsOpen(false); expireSession() }}
        />
      )}
    </I18nProvider>
  )
}
