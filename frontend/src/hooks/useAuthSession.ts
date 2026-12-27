import { useCallback, useEffect, useRef, useState } from 'react'
import { apiFetch, readApiError } from '../api/client'
import { MESSAGES } from '../i18n'
import type { AuthMode, Session, UILanguage } from '../types/auth'
import { clearExpandedTaskIds } from '../utils/expandedTasks'
import { isSession } from '../utils/validation'

function authErrorMessage(status: number, code: string | undefined, mode: AuthMode, language: UILanguage): string {
  const m = MESSAGES[language].app
  if (code === 'TURNSTILE_FAILED') return m.turnstileFailed
  if (status === 429) return m.rateLimited
  if (status === 401) return m.invalidCredentials
  if (status === 400 || status === 422) return m.invalidInputFormat
  if (status === 409 && mode === 'register') return m.emailInUseRegister
  return m.genericAuthError
}

export function useAuthSession({
  languageRef,
  onSessionInstalled,
  onSessionCleared,
  onExpiredModal,
  onError,
  onNotice,
}: {
  languageRef: React.MutableRefObject<UILanguage>
  onSessionInstalled: (next: Session, changed: boolean) => void
  onSessionCleared: () => void
  onExpiredModal: (msg: string) => void
  onError: (msg: string) => void
  onNotice: (msg: string) => void
}) {
  const [session, setSession] = useState<Session | null>(null)
  const [checkingSession, setCheckingSession] = useState(true)
  const [busy, setBusy] = useState(false)
  const [boundary, setBoundary] = useState(0)

  const authBusy = useRef(false)
  const authGeneration = useRef(0)
  const sessionIdentity = useRef('')
  const sessionUserId = useRef('')
  const sessionGeneration = useRef(0)

  const installSession = useCallback((next: Session | null) => {
    const identity = next ? `${next.user.id}|${next.user.role}|${next.csrf_token}` : ''
    const nextUserId = next ? next.user.id : ''
    const changed = identity !== sessionIdentity.current
    if (changed) {
      sessionIdentity.current = identity
      sessionUserId.current = nextUserId
      ++sessionGeneration.current
      setBoundary(sessionGeneration.current)
    }
    setSession(next)
    if (next) onSessionInstalled(next, changed)
    else onSessionCleared()
  }, [onSessionInstalled, onSessionCleared])

  const expireSession = useCallback(() => {
    if (boundary !== sessionGeneration.current) return
    const expiredId = sessionUserId.current
    ++authGeneration.current
    if (expiredId) clearExpandedTaskIds(expiredId)
    installSession(null)
    onExpiredModal(MESSAGES[languageRef.current].app.sessionExpired)
  }, [boundary, installSession, languageRef, onExpiredModal])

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
      if (!response.ok) throw new Error()
      const result: unknown = await response.json()
      if (n !== authGeneration.current) return
      if (!isSession(result)) throw new Error()
      installSession(result)
    } catch {
      if (n !== authGeneration.current) return
      installSession(null)
      onError(MESSAGES[languageRef.current].app.sessionCheckFailed)
    } finally {
      if (n === authGeneration.current) setCheckingSession(false)
    }
  }, [installSession, languageRef, onError])

  useEffect(() => {
    void checkSession()
    const onFocus = () => void checkSession()
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [checkSession])

  const submitAuth = useCallback(async (
    mode: AuthMode,
    email: string,
    password: string,
    username = '',
    turnstileToken = '',
  ): Promise<{ ok: true; verificationEmailSent?: boolean } | { ok: false; error: string }> => {
    if (busy) return { ok: false, error: '' }
    authBusy.current = true
    const n = ++authGeneration.current
    setBusy(true)
    onError('')
    onNotice('')
    const payload = mode === 'register'
      ? {
          email: email.trim(),
          password,
          language_preference: languageRef.current,
          ...(username.trim() ? { username: username.trim() } : {}),
          ...(turnstileToken ? { turnstile_token: turnstileToken } : {}),
        }
      : { email: email.trim(), password }
    try {
      const response = await apiFetch(`/api/auth/${mode}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      if (n !== authGeneration.current) return { ok: false, error: '' }
      if (!response.ok) {
        const errBody = await readApiError(response)
        if (response.status === 401) installSession(null)
        return { ok: false, error: authErrorMessage(response.status, errBody.code, mode, languageRef.current) }
      }
      const result: unknown = await response.json()
      if (n !== authGeneration.current || !isSession(result)) return { ok: false, error: '' }
      const verificationEmailSent = (result as { verification_email_sent?: boolean }).verification_email_sent
      clearExpandedTaskIds(result.user.id)
      installSession(result)
      return { ok: true, verificationEmailSent }
    } catch {
      return { ok: false, error: MESSAGES[languageRef.current].app.connectFailedLocal }
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }, [busy, installSession, languageRef, onError, onNotice])

  const logout = useCallback(async () => {
    if (busy || !session) return
    const targetId = session.user.id
    authBusy.current = true
    const n = ++authGeneration.current
    setBusy(true)
    onError('')
    onNotice('')
    try {
      const response = await apiFetch('/api/auth/logout', {
        method: 'POST',
        csrfToken: session.csrf_token,
      })
      if (n !== authGeneration.current) return
      if (!response.ok && response.status !== 401) {
        onError(MESSAGES[languageRef.current].app.logoutFailed)
        return
      }
      clearExpandedTaskIds(targetId)
      installSession(null)
      onNotice(MESSAGES[languageRef.current].app.loggedOut)
    } catch {
      onError(MESSAGES[languageRef.current].app.logoutConfirmFailed)
    } finally {
      authBusy.current = false
      setBusy(false)
    }
  }, [busy, session, installSession, languageRef, onError, onNotice])

  const invalidate = useCallback(() => {
    ++authGeneration.current
  }, [])

  return {
    session,
    setSession,
    checkingSession,
    busy,
    boundary,
    installSession,
    expireSession,
    checkSession,
    submitAuth,
    logout,
    invalidate,
  }
}
