import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { MailWarning, Send } from 'lucide-react'
import { apiFetch, readApiError } from '../api/client'
import { useI18n } from '../i18n'
import type { AccountUser } from '../types/auth'
import { isAccountUser } from '../utils/validation'

const RESEND_COOLDOWN_SECONDS = 60

export default function EmailVerifyBanner({
  user,
  csrfToken,
  trialCreditsOnVerify,
  onUserUpdated,
  onExpired,
}: {
  user: AccountUser
  csrfToken: string
  trialCreditsOnVerify: number
  onUserUpdated: (next: AccountUser) => void
  onExpired: () => void
}) {
  const { t } = useI18n()
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [cooldown, setCooldown] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    if (cooldown <= 0) return
    const timer = window.setInterval(() => {
      setCooldown(prev => (prev <= 1 ? 0 : prev - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [cooldown])

  function mapVerifyError(codeKey: string | undefined, status: number): string {
    if (codeKey === 'INVALID_CODE') return t.verifyEmail.errInvalidCode
    if (codeKey === 'CODE_EXPIRED') return t.verifyEmail.errCodeExpired
    if (codeKey === 'CODE_LOCKED') return t.verifyEmail.errCodeLocked
    if (codeKey === 'ALREADY_VERIFIED') return t.verifyEmail.errAlreadyVerified
    if (codeKey === 'COOLDOWN') return t.verifyEmail.errCooldown
    if (codeKey === 'RATE_LIMITED' || status === 429) return t.verifyEmail.errRateLimited
    return t.verifyEmail.errGeneric
  }

  async function handleVerify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const cleaned = code.trim()
    if (!/^\d{6}$/.test(cleaned)) {
      setError(t.verifyEmail.errInvalidCode)
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/auth/verify-email', {
        method: 'POST',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: cleaned }),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        const body = await readApiError(response)
        setError(mapVerifyError(body.code, response.status))
        return
      }
      const data = await response.json().catch(() => null) as { user?: unknown } | null
      if (data && isAccountUser(data.user)) {
        onUserUpdated(data.user)
      } else {
        onUserUpdated({ ...user, email_verified: true })
      }
      setCode('')
    } catch {
      setError(t.verifyEmail.errNetwork)
    } finally {
      setBusy(false)
    }
  }

  async function handleResend() {
    if (busy || cooldown > 0) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/auth/resend-verification', {
        method: 'POST',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        const body = await readApiError(response)
        if (body.code === 'COOLDOWN') setCooldown(RESEND_COOLDOWN_SECONDS)
        setError(mapVerifyError(body.code, response.status))
        return
      }
      const data = await response.json().catch(() => null) as { verification_email_sent?: boolean } | null
      setCooldown(RESEND_COOLDOWN_SECONDS)
      setNotice(
        data && data.verification_email_sent === false
          ? t.verifyEmail.resendSendFailed
          : t.verifyEmail.resendSent,
      )
    } catch {
      setError(t.verifyEmail.errNetwork)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="verify-banner" role="region" aria-label={t.verifyEmail.bannerAria}>
      <div className="verify-banner-main">
        <div className="verify-banner-copy">
          <MailWarning size={18} className="verify-banner-icon" aria-hidden="true" />
          <div>
            <strong>{t.verifyEmail.bannerTitle}</strong>
            <p>
              {trialCreditsOnVerify > 0
                ? t.verifyEmail.bannerDescWithTrial(user.email, trialCreditsOnVerify)
                : t.verifyEmail.bannerDesc(user.email)}
            </p>
          </div>
        </div>
        <form className="verify-banner-form" onSubmit={e => void handleVerify(e)}>
          <label htmlFor="banner-verify-code" className="sr-only">{t.verifyEmail.codeLabel}</label>
          <input
            id="banner-verify-code"
            className="verify-code-input"
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            placeholder={t.verifyEmail.codePlaceholder}
            maxLength={6}
            value={code}
            onChange={e => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
            disabled={busy}
          />
          <button type="submit" className="primary verify-submit-btn" disabled={busy || code.length !== 6}>
            {busy ? t.verifyEmail.verifying : t.verifyEmail.verifyBtn}
          </button>
          <button type="button" className="secondary verify-resend-btn" onClick={() => void handleResend()} disabled={busy || cooldown > 0}>
            <Send size={13} aria-hidden="true" />
            {cooldown > 0 ? t.verifyEmail.resendCooldown(cooldown) : t.verifyEmail.resendBtn}
          </button>
        </form>
      </div>
      {error && <p className="verify-banner-feedback is-error" role="alert">{error}</p>}
      {notice && <p className="verify-banner-feedback is-notice" role="status">{notice}</p>}
    </section>
  )
}
