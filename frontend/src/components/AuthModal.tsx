import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { X } from 'lucide-react'
import { apiFetch, readApiError } from '../api/client'
import type { AuthModalMode, ThemePreference } from '../types/auth'
import { useI18n } from '../i18n'
import TurnstileWidget from './TurnstileWidget'

export default function AuthModal({
  open,
  prefillEmail = '',
  busy,
  error,
  notice,
  turnstileEnabled = false,
  turnstileSiteKey = '',
  themePreference = 'system',
  onClose,
  onClearMessages,
  onSubmitLogin,
  onSubmitRegister,
}: {
  open: boolean
  prefillEmail?: string
  busy: boolean
  error: string
  notice: string
  turnstileEnabled?: boolean
  turnstileSiteKey?: string
  themePreference?: ThemePreference
  onClose: () => void
  onClearMessages: () => void
  onSubmitLogin: (email: string, password: string) => Promise<boolean>
  onSubmitRegister: (email: string, password: string, username: string, turnstileToken?: string) => Promise<boolean>
}) {
  const { t } = useI18n()
  const [mode, setMode] = useState<AuthModalMode>('login')
  const [email, setEmail] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [turnstileToken, setTurnstileToken] = useState('')
  const [turnstileResetKey, setTurnstileResetKey] = useState(0)
  const [localBusy, setLocalBusy] = useState(false)
  const [localError, setLocalError] = useState('')
  const [localNotice, setLocalNotice] = useState('')

  const isBusy = busy || localBusy
  const turnstileTheme: 'light' | 'dark' | 'auto' =
    themePreference === 'light' ? 'light' : themePreference === 'system' ? 'auto' : 'dark'
  const needsTurnstile = turnstileEnabled && Boolean(turnstileSiteKey) && (mode === 'register' || mode === 'forgot')

  useEffect(() => {
    if (!open) {
      setMode('login')
      setEmail('')
      setUsername('')
      setPassword('')
      setCode('')
      setTurnstileToken('')
      setLocalBusy(false)
      setLocalError('')
      setLocalNotice('')
      return
    }
    if (prefillEmail) {
      setMode('login')
      setEmail(prefillEmail)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !isBusy) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, prefillEmail, isBusy, onClose])

  if (!open) return null

  function switchMode(next: AuthModalMode) {
    setMode(next)
    setPassword('')
    if (next !== 'reset') setCode('')
    setTurnstileToken('')
    setTurnstileResetKey(k => k + 1)
    setLocalError('')
    setLocalNotice('')
    onClearMessages()
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (isBusy) return
    setLocalError('')
    setLocalNotice('')
    onClearMessages()

    if (needsTurnstile && !turnstileToken) {
      setLocalError(t.auth.turnstileRequired)
      return
    }

    if (mode === 'login') {
      await onSubmitLogin(email, password)
      setPassword('')
      return
    }

    if (mode === 'register') {
      const ok = await onSubmitRegister(email, password, username, turnstileToken)
      setPassword('')
      if (!ok) {
        setTurnstileToken('')
        setTurnstileResetKey(k => k + 1)
      }
      return
    }

    if (mode === 'forgot') {
      setLocalBusy(true)
      try {
        const response = await apiFetch('/api/auth/forgot-password', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            email: email.trim(),
            ...(turnstileToken ? { turnstile_token: turnstileToken } : {}),
          }),
        })
        if (!response.ok) {
          const body = await readApiError(response)
          if (body.code === 'TURNSTILE_FAILED') setLocalError(t.app.turnstileFailed)
          else if (response.status === 429) setLocalError(t.app.rateLimited)
          else if (response.status === 400 || response.status === 422) setLocalError(t.app.invalidInputFormat)
          else setLocalError(t.auth.forgotFailed)
          setTurnstileToken('')
          setTurnstileResetKey(k => k + 1)
          return
        }
        setLocalNotice(t.auth.forgotSuccess)
        setMode('reset')
        setTurnstileToken('')
        setTurnstileResetKey(k => k + 1)
      } catch {
        setLocalError(t.app.connectFailedLocal)
      } finally {
        setLocalBusy(false)
      }
      return
    }

    // mode === 'reset'
    const cleanedCode = code.trim()
    if (!/^\d{6}$/.test(cleanedCode)) {
      setLocalError(t.auth.resetInvalidCode)
      return
    }
    setLocalBusy(true)
    try {
      const response = await apiFetch('/api/auth/reset-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: email.trim(),
          code: cleanedCode,
          new_password: password,
        }),
      })
      if (!response.ok) {
        const body = await readApiError(response)
        if (response.status === 429) setLocalError(t.app.rateLimited)
        else if (body.code === 'INVALID_CODE' || response.status === 400) setLocalError(t.auth.resetInvalidCode)
        else if (response.status === 422) setLocalError(t.app.invalidInputFormat)
        else setLocalError(t.auth.resetFailed)
        return
      }
      setPassword('')
      setCode('')
      setMode('login')
      setLocalNotice(t.auth.resetSuccess)
    } catch {
      setLocalError(t.app.connectFailedLocal)
    } finally {
      setLocalBusy(false)
    }
  }

  const title = mode === 'register'
    ? t.auth.titleRegister
    : mode === 'forgot'
      ? t.auth.titleForgot
      : mode === 'reset'
        ? t.auth.titleReset
        : t.auth.titleLogin

  const intro = mode === 'register'
    ? t.auth.introRegister
    : mode === 'forgot'
      ? t.auth.introForgot
      : mode === 'reset'
        ? t.auth.introReset
        : t.auth.introLogin

  const submitLabel = isBusy
    ? t.auth.submitting
    : mode === 'register'
      ? t.auth.submitRegister
      : mode === 'forgot'
        ? t.auth.submitForgot
        : mode === 'reset'
          ? t.auth.submitReset
          : t.auth.submitLogin

  const displayedError = localError || error
  const displayedNotice = localNotice || notice

  return (
    <div className="modal-backdrop" onClick={(event) => { if (event.target === event.currentTarget && !isBusy) onClose() }}>
      <section className="modal-card auth-modal" role="dialog" aria-modal="true" aria-labelledby="auth-modal-title">
        <div className="modal-header">
          <h2 id="auth-modal-title">{title}</h2>
          <button type="button" className="modal-close" onClick={onClose} disabled={isBusy} aria-label={t.auth.closeAria}>
            <X size={18} aria-hidden="true" />
          </button>
        </div>
        <p className="intro">{intro}</p>
        {displayedError && <p className="message error" role="alert">{displayedError}</p>}
        {displayedNotice && <p className="message notice" role="status">{displayedNotice}</p>}
        {(mode === 'login' || mode === 'register') && (
          <div className="mode-switch" aria-label={t.auth.modeAria}>
            <button type="button" aria-pressed={mode === 'login'} onClick={() => switchMode('login')} disabled={isBusy}>{t.auth.tabLogin}</button>
            <button type="button" aria-pressed={mode === 'register'} onClick={() => switchMode('register')} disabled={isBusy}>{t.auth.tabRegister}</button>
          </div>
        )}
        <form onSubmit={(event) => void handleSubmit(event)} aria-busy={isBusy}>
          <div className="field">
            <label htmlFor="auth-email">{t.auth.emailLabel}</label>
            <input id="auth-email" name="email" type="email" autoComplete="email" placeholder="you@example.com" required maxLength={254} value={email} onChange={(e) => setEmail(e.target.value)} disabled={isBusy} />
          </div>
          {mode === 'register' && (
            <div className="field">
              <label htmlFor="auth-username">{t.auth.usernameOptional}</label>
              <input id="auth-username" name="username" type="text" autoComplete="nickname" maxLength={32} value={username} onChange={(e) => setUsername(e.target.value)} disabled={isBusy} />
            </div>
          )}
          {mode === 'reset' && (
            <div className="field">
              <label htmlFor="auth-reset-code">{t.auth.codeLabel}</label>
              <input
                id="auth-reset-code"
                className="auth-code-input"
                name="code"
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder={t.auth.codePlaceholder}
                required
                maxLength={6}
                pattern="\d{6}"
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                disabled={isBusy}
              />
            </div>
          )}
          {(mode === 'login' || mode === 'register' || mode === 'reset') && (
            <div className="field">
              <label htmlFor="auth-password">{mode === 'reset' ? t.auth.newPasswordLabel : t.auth.passwordLabel}</label>
              <input
                id="auth-password"
                name="password"
                type="password"
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                required
                minLength={mode === 'login' ? 1 : 8}
                maxLength={128}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                disabled={isBusy}
              />
            </div>
          )}
          {mode === 'login' && (
            <div className="auth-links-row">
              <span />
              <button type="button" className="auth-link-btn" onClick={() => switchMode('forgot')} disabled={isBusy}>
                {t.auth.forgotLink}
              </button>
            </div>
          )}
          {(mode === 'register' || mode === 'forgot') && (
            <TurnstileWidget
              enabled={turnstileEnabled}
              siteKey={turnstileSiteKey}
              resetKey={turnstileResetKey}
              theme={turnstileTheme}
              onToken={setTurnstileToken}
              errorText={t.auth.turnstileLoadError}
            />
          )}
          <button className="primary" type="submit" disabled={isBusy || (needsTurnstile && !turnstileToken)}>
            {submitLabel}
          </button>
        </form>
        {mode === 'forgot' && (
          <div className="auth-links-row auth-inline-action">
            <button type="button" className="auth-link-btn" onClick={() => switchMode('reset')} disabled={isBusy}>
              {t.auth.goToReset}
            </button>
            <button type="button" className="auth-link-btn" onClick={() => switchMode('login')} disabled={isBusy}>
              {t.auth.backToLogin}
            </button>
          </div>
        )}
        {mode === 'reset' && (
          <div className="auth-links-row auth-inline-action">
            <button type="button" className="auth-link-btn" onClick={() => switchMode('forgot')} disabled={isBusy}>
              {t.auth.resendResetLink}
            </button>
            <button type="button" className="auth-link-btn" onClick={() => switchMode('login')} disabled={isBusy}>
              {t.auth.backToLogin}
            </button>
          </div>
        )}
      </section>
    </div>
  )
}
