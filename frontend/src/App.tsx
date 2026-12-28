import { useCallback, useEffect, useRef, useState } from 'react'
import { apiFetch } from './api/client'
import AdminPanel from './components/AdminPanel'
import AppShell from './components/AppShell'
import AuthModal from './components/AuthModal'
import EmailVerifyBanner from './components/EmailVerifyBanner'
import ImportForm from './components/ImportForm'
import ModelsPanel from './components/ModelsPanel'
import TaskPanel from './components/TaskPanel'
import SettingsModal from './components/settings/SettingsModal'
import { useAuthSession } from './hooks/useAuthSession'
import { usePublicConfig } from './hooks/usePublicConfig'
import { useUserModels } from './hooks/useUserModels'
import { I18nProvider, MESSAGES, applyLanguage, readStoredLanguage } from './i18n'
import type {
  AccountUser,
  AuthMode,
  Health,
  Session,
  ThemePreference,
  UILanguage,
  WorkspaceView,
} from './types/auth'
import type { Quota } from './types/task'
import { clearExpandedTaskIds } from './utils/expandedTasks'
import { applyTheme, readStoredTheme, subscribeSystemTheme } from './utils/theme'

export default function App() {
  const {
    enabledPlatforms,
    urlImportEnabled,
    supportedExtensions,
    maxUploadBytes,
    supportEmail,
    turnstileEnabled,
    turnstileSiteKey,
    emailVerificationRequired,
    trialCreditsOnVerify,
    trialMaxDurationSeconds,
    trialMaxUploadBytes,
    presignedUploadEnabled,
    legacyDirectUploadEnabled,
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
  const [importResetKey, setImportResetKey] = useState(0)
  const viewRef = useRef<WorkspaceView>('import')
  viewRef.current = workspaceView
  const prevUserIdRef = useRef('')

  const onSessionInstalled = useCallback((next: Session, changed: boolean) => {
    if (changed) {
      setNewTasks(false)
      if (prevUserIdRef.current && prevUserIdRef.current !== next.user.id) {
        setWorkspaceView('import')
        setSettingsOpen(false)
        setImportResetKey(v => v + 1)
      }
      prevUserIdRef.current = next.user.id
    }
    setThemePreference(next.user.theme_preference)
    applyTheme(next.user.theme_preference, true)
    setLanguagePreference(next.user.language_preference)
    applyLanguage(next.user.language_preference, true)
  }, [])

  const onSessionCleared = useCallback(() => {
    if (prevUserIdRef.current) setImportResetKey(v => v + 1)
    prevUserIdRef.current = ''
    setNewTasks(false)
    setWorkspaceView('import')
    setSettingsOpen(false)
  }, [])

  const onExpiredModal = useCallback((msg: string) => {
    setAuthPrefillEmail('')
    setAuthError(msg)
    setAuthNotice('')
    setAuthModalOpen(true)
  }, [])

  const auth = useAuthSession({
    languageRef,
    onSessionInstalled,
    onSessionCleared,
    onExpiredModal,
    onError: setError,
    onNotice: setNotice,
  })

  const checkHealth = useCallback(async () => {
    setHealth('checking')
    try {
      const response = await apiFetch('/api/health/live')
      setHealth(response.ok ? 'healthy' : 'unavailable')
    } catch {
      setHealth('unavailable')
    }
  }, [])

  useEffect(() => {
    void checkHealth()
  }, [checkHealth])

  async function handleAuthSubmit(mode: AuthMode, email: string, password: string, username = '', turnstileToken = ''): Promise<boolean> {
    setAuthError('')
    setAuthNotice('')
    const res = await auth.submitAuth(mode, email, password, username, turnstileToken)
    if (!res.ok) {
      if (res.error) setAuthError(res.error)
      return false
    }
    setAuthModalOpen(false)
    setAuthPrefillEmail('')
    if (mode === 'register' && res.verificationEmailSent === false) {
      setNotice(MESSAGES[languageRef.current].verifyEmail.registerEmailSendFailed)
    }
    if (pendingView === 'tasks') { setWorkspaceView('tasks'); setNewTasks(false) }
    else if (pendingView === 'models') { setWorkspaceView('models') }
    setPendingView('none')
    return true
  }

  const openAuth = (nextPending: 'none' | 'tasks' | 'models' = 'none', email = '') => {
    setPendingView(nextPending); setAuthPrefillEmail(email); setAuthError(''); setAuthNotice(''); setAuthModalOpen(true)
  }

  const changeView = (next: WorkspaceView) => {
    if (!auth.session && (next === 'tasks' || next === 'models' || next === 'metadata')) {
      openAuth(next === 'models' ? 'models' : 'tasks')
      return
    }
    setWorkspaceView(next)
    if (next === 'tasks') setNewTasks(false)
  }

  const admin = auth.session?.user.role === 'ADMIN'
  const view: WorkspaceView = auth.session ? (admin || workspaceView !== 'metadata' ? workspaceView : 'tasks') : 'import'
  const userModels = useUserModels(Boolean(auth.session), `${auth.session?.user.id ?? ''}:${auth.boundary}`)
  const showVerifyBanner = Boolean(auth.session && emailVerificationRequired && auth.session.user.email_verified === false)

  const handleQuotaLoaded = useCallback((quota: Quota) => {
    if (typeof quota.trial_credits !== 'number' && typeof quota.paid_credits !== 'number' && typeof quota.email_verified !== 'boolean') {
      return
    }
    auth.setSession(curr => {
      if (!curr) return null
      const nextTrial = typeof quota.trial_credits === 'number' ? quota.trial_credits : curr.user.trial_credits
      const nextPaid = typeof quota.paid_credits === 'number' ? quota.paid_credits : curr.user.paid_credits
      const nextVerified = typeof quota.email_verified === 'boolean' ? quota.email_verified : curr.user.email_verified
      if (nextTrial === curr.user.trial_credits && nextPaid === curr.user.paid_credits && nextVerified === curr.user.email_verified) {
        return curr
      }
      return {
        ...curr,
        user: {
          ...curr.user,
          trial_credits: nextTrial,
          paid_credits: nextPaid,
          email_verified: nextVerified,
        },
      }
    })
  }, [auth.setSession])

  return (
    <I18nProvider language={languagePreference}>
      <AppShell
        user={auth.session ? auth.session.user : null}
        checkingSession={auth.checkingSession}
        view={view}
        onView={changeView}
        newTasks={newTasks}
        busy={auth.busy}
        health={health}
        onRecheck={() => { void checkHealth(); void auth.checkSession() }}
        onOpenAuth={() => openAuth('none')}
        onOpenSettings={() => { if (auth.session) setSettingsOpen(true) }}
        onToggleGuestLanguage={() => {
          const next = languagePreference === 'zh' ? 'en' : 'zh'
          setLanguagePreference(next); applyLanguage(next, true)
        }}
        onLogout={() => void auth.logout()}
        supportEmail={supportEmail}
      >
        <h1 id="app-title" className="sr-only">{MESSAGES[languagePreference].appTitleSrOnly}</h1>
        {showVerifyBanner && auth.session && (
          <EmailVerifyBanner
            user={auth.session.user}
            csrfToken={auth.session.csrf_token}
            trialCreditsOnVerify={trialCreditsOnVerify}
            onUserUpdated={(nextUser: AccountUser) => {
              auth.setSession(curr => (curr ? { ...curr, user: nextUser } : null))
              setNotice(MESSAGES[languageRef.current].verifyEmail.verifiedSuccess)
            }}
            onExpired={auth.expireSession}
          />
        )}
        {error && <p className="message error" role="alert">{error}</p>}
        {notice && <p className="message notice" role="status">{notice}</p>}
        {auth.session && view === 'metadata' ? (
          <AdminPanel key={`admin-${auth.session.user.id}-${auth.boundary}`} csrfToken={auth.session.csrf_token} onExpired={auth.expireSession} />
        ) : auth.session && view === 'models' ? (
          <ModelsPanel
            key={`models-${auth.session.user.id}-${auth.boundary}`}
            csrfToken={auth.session.csrf_token}
            isAdmin={admin}
            onExpired={auth.expireSession}
            onModelsChanged={userModels.refresh}
          />
        ) : (
          <>
            <div className="page-frame" hidden={view !== 'import'}>
              <ImportForm
                key={`import-${importResetKey}`}
                active={view === 'import' && !authModalOpen && !settingsOpen}
                csrfToken={auth.session?.csrf_token ?? ''}
                authenticated={Boolean(auth.session)}
                isAdmin={admin}
                emailVerified={auth.session?.user.email_verified !== false}
                emailVerificationRequired={emailVerificationRequired}
                trialCredits={auth.session?.user.trial_credits ?? 0}
                paidCredits={auth.session?.user.paid_credits ?? 0}
                trialMaxDurationSeconds={trialMaxDurationSeconds}
                trialMaxUploadBytes={trialMaxUploadBytes}
                presignedUploadEnabled={presignedUploadEnabled}
                legacyDirectUploadEnabled={legacyDirectUploadEnabled}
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
                onExpired={auth.expireSession}
                onImported={() => { setTaskRefresh(v => v + 1); void auth.checkSession(); if (viewRef.current !== 'tasks') setNewTasks(true) }}
                onViewTasks={() => changeView('tasks')}
              />
            </div>
            {auth.session && (
              <div className="page-frame page-frame-fill" hidden={view !== 'tasks'}>
                <TaskPanel
                  key={`tasks-${auth.session.user.id}-${auth.boundary}`}
                  userId={auth.session.user.id}
                  csrfToken={auth.session.csrf_token}
                  refreshVersion={taskRefresh}
                  visible={view === 'tasks'}
                  onExpired={auth.expireSession}
                  onImport={() => changeView('import')}
                  onQuotaLoaded={handleQuotaLoaded}
                />
              </div>
            )}
          </>
        )}
      </AppShell>

      <AuthModal
        open={authModalOpen}
        prefillEmail={authPrefillEmail}
        busy={auth.busy}
        error={authError}
        notice={authNotice}
        turnstileEnabled={turnstileEnabled}
        turnstileSiteKey={turnstileSiteKey}
        themePreference={themePreference}
        onClose={() => { setAuthModalOpen(false); setAuthPrefillEmail(''); setPendingView('none') }}
        onClearMessages={() => { setAuthError(''); setAuthNotice('') }}
        onSubmitLogin={(email, password) => handleAuthSubmit('login', email, password)}
        onSubmitRegister={(email, password, username, turnstileToken) => handleAuthSubmit('register', email, password, username, turnstileToken)}
      />

      {auth.session && (
        <SettingsModal
          open={settingsOpen}
          user={auth.session.user}
          csrfToken={auth.session.csrf_token}
          themePreference={themePreference}
          languagePreference={languagePreference}
          emailVerificationRequired={emailVerificationRequired}
          trialMaxDurationSeconds={trialMaxDurationSeconds}
          onClose={() => setSettingsOpen(false)}
          onUserUpdated={(nextUser: AccountUser) => {
            auth.setSession(curr => (curr ? { ...curr, user: nextUser } : null))
          }}
          onThemeChange={(nextTheme: ThemePreference) => {
            setThemePreference(nextTheme); applyTheme(nextTheme, true)
            auth.setSession(curr => (curr ? { ...curr, user: { ...curr.user, theme_preference: nextTheme } } : null))
          }}
          onLanguageChange={(nextLang: UILanguage) => {
            setLanguagePreference(nextLang); applyLanguage(nextLang, true)
            auth.setSession(curr => (curr ? { ...curr, user: { ...curr.user, language_preference: nextLang } } : null))
          }}
          onAccountDeleted={() => {
            const id = auth.session!.user.id
            auth.invalidate()
            clearExpandedTaskIds(id)
            auth.installSession(null)
            setNotice(MESSAGES[languageRef.current].app.accountDeleted)
          }}
          onExpired={() => { setSettingsOpen(false); auth.expireSession() }}
        />
      )}
    </I18nProvider>
  )
}
