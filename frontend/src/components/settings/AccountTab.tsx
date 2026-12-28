import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { CheckCircle2, MailWarning, RefreshCw, Send } from 'lucide-react'
import { apiFetch, readApiError } from '../../api/client'
import { useI18n } from '../../i18n'
import type { AccountUser } from '../../types/auth'
import type { AccountCreditsResponse, CreditLedgerEntry, RedeemResponse } from '../../types/task'
import { maskEmail } from '../../utils/format'
import { isAccountUser } from '../../utils/validation'

const RESEND_COOLDOWN_SECONDS = 60
const LEDGER_PAGE_SIZE = 20

export default function AccountTab({
  user,
  csrfToken,
  busy,
  setBusy,
  setError,
  setNotice,
  emailVerificationRequired = false,
  trialMaxDurationSeconds = 900,
  onUserUpdated,
  onAccountDeleted,
  onExpired,
}: {
  user: AccountUser
  csrfToken: string
  busy: boolean
  setBusy: (v: boolean) => void
  setError: (v: string) => void
  setNotice: (v: string) => void
  emailVerificationRequired?: boolean
  trialMaxDurationSeconds?: number
  onUserUpdated: (next: AccountUser) => void
  onAccountDeleted: () => void
  onExpired: () => void
}) {
  const { locale, t } = useI18n()
  const userRef = useRef(user)
  userRef.current = user
  const onUserUpdatedRef = useRef(onUserUpdated)
  onUserUpdatedRef.current = onUserUpdated
  const onExpiredRef = useRef(onExpired)
  onExpiredRef.current = onExpired
  const [revealEmail, setRevealEmail] = useState(false)
  const [editingField, setEditingField] = useState<'none' | 'username' | 'email' | 'password' | 'delete'>('none')
  const [usernameInput, setUsernameInput] = useState(user.username)
  const [emailInput, setEmailInput] = useState(user.email)
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')

  // Email verification inline controls
  const [verifyCode, setVerifyCode] = useState('')
  const [resendCooldown, setResendCooldown] = useState(0)

  // Credits & redemption
  const [trialCredits, setTrialCredits] = useState<number>(user.trial_credits ?? 0)
  const [paidCredits, setPaidCredits] = useState<number>(user.paid_credits ?? 0)
  const [trialMaxSecs, setTrialMaxSecs] = useState<number>(trialMaxDurationSeconds)
  const [ledger, setLedger] = useState<CreditLedgerEntry[]>([])
  const [ledgerOffset, setLedgerOffset] = useState(0)
  const [ledgerTotal, setLedgerTotal] = useState<number | null>(null)
  const [ledgerLoading, setLedgerLoading] = useState(false)
  const [ledgerError, setLedgerError] = useState('')
  const [redeemInput, setRedeemInput] = useState('')
  const [redeemBusy, setRedeemBusy] = useState(false)
  const [redeemError, setRedeemError] = useState('')
  const [redeemNotice, setRedeemNotice] = useState('')

  useEffect(() => {
    setTrialMaxSecs(trialMaxDurationSeconds)
  }, [trialMaxDurationSeconds])

  useEffect(() => {
    if (typeof user.trial_credits === 'number') setTrialCredits(user.trial_credits)
    if (typeof user.paid_credits === 'number') setPaidCredits(user.paid_credits)
  }, [user.trial_credits, user.paid_credits])

  useEffect(() => {
    if (resendCooldown <= 0) return
    const timer = window.setInterval(() => {
      setResendCooldown(prev => (prev <= 1 ? 0 : prev - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [resendCooldown])

  const loadCredits = useCallback(async (offset = ledgerOffset) => {
    setLedgerLoading(true)
    setLedgerError('')
    try {
      const response = await apiFetch(`/api/account/credits?limit=${LEDGER_PAGE_SIZE}&offset=${offset}`)
      if (response.status === 401) { onExpiredRef.current(); return }
      if (!response.ok) {
        setLedgerError(t.settings.ledgerLoadFailed)
        return
      }
      const data = await response.json() as AccountCreditsResponse
      setTrialCredits(data.trial_credits ?? 0)
      setPaidCredits(data.paid_credits ?? 0)
      if (typeof data.trial_max_duration_seconds === 'number' && data.trial_max_duration_seconds > 0) {
        setTrialMaxSecs(data.trial_max_duration_seconds)
      }
      setLedger(Array.isArray(data.ledger) ? data.ledger : [])
      setLedgerTotal(typeof data.total === 'number' ? data.total : null)
      const current = userRef.current
      if (
        current.email_verified !== data.email_verified
        || current.trial_credits !== data.trial_credits
        || current.paid_credits !== data.paid_credits
      ) {
        onUserUpdatedRef.current({
          ...current,
          email_verified: data.email_verified,
          trial_credits: data.trial_credits,
          paid_credits: data.paid_credits,
        })
      }
    } catch {
      setLedgerError(t.settings.ledgerLoadFailed)
    } finally {
      setLedgerLoading(false)
    }
  }, [ledgerOffset, t.settings.ledgerLoadFailed])

  useEffect(() => {
    void loadCredits(ledgerOffset)
  }, [loadCredits, ledgerOffset])

  function openEditor(target: 'username' | 'email' | 'password' | 'delete') {
    setError('')
    setNotice('')
    setCurrentPassword('')
    setNewPassword('')
    setConfirmPassword('')
    if (target === 'username') setUsernameInput(user.username)
    if (target === 'email') setEmailInput(user.email)
    setEditingField(current => (current === target ? 'none' : target))
  }

  function closeEditor() {
    setEditingField('none')
    setCurrentPassword('')
    setNewPassword('')
    setConfirmPassword('')
  }

  async function saveUsername(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const cleaned = usernameInput.trim()
    if (!cleaned || cleaned.length > 32) { setError(t.settings.usernameLengthError); return }
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/account/username', {
        method: 'PATCH', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: cleaned }),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) { setError(response.status === 422 ? t.settings.usernameInvalidError : t.settings.usernameUpdateFailed); return }
      const data = await response.json() as { user: AccountUser }
      onUserUpdated(data.user); closeEditor(); setNotice(t.settings.usernameUpdatedNotice)
    } catch { setError(t.settings.connectServiceFailed) }
    finally { setBusy(false) }
  }

  async function saveEmail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/account/email', {
        method: 'PATCH', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword, email: emailInput.trim() }),
      })
      const body = response.ok ? {} : await readApiError(response)
      if (response.status === 401) { if (body.detail === 'Login required') { onExpired(); return } setError(t.settings.currentPasswordIncorrect); return }
      if (response.status === 409) { setError(t.settings.emailInUse); return }
      if (response.status === 429) { setError(t.settings.rateLimited); return }
      if (!response.ok) { setError(t.settings.emailInvalidError); return }
      const data = await response.json() as { user: AccountUser }
      onUserUpdated(data.user)
      closeEditor()
      setNotice(
        data.user.email_verified === false && emailVerificationRequired
          ? t.settings.emailUpdatedVerifyNotice
          : t.settings.emailUpdatedNotice,
      )
    } catch { setError(t.settings.connectServiceFailed) }
    finally { setCurrentPassword(''); setBusy(false) }
  }

  async function handleVerifyEmail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const cleaned = verifyCode.trim()
    if (!/^\d{6}$/.test(cleaned)) {
      setError(t.verifyEmail.errInvalidCode)
      return
    }
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/auth/verify-email', {
        method: 'POST', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: cleaned }),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        const body = await readApiError(response)
        if (body.code === 'INVALID_CODE') setError(t.verifyEmail.errInvalidCode)
        else if (body.code === 'CODE_EXPIRED') setError(t.verifyEmail.errCodeExpired)
        else if (body.code === 'CODE_LOCKED') setError(t.verifyEmail.errCodeLocked)
        else if (body.code === 'RATE_LIMITED' || response.status === 429) setError(t.verifyEmail.errRateLimited)
        else setError(t.verifyEmail.errGeneric)
        return
      }
      const data = await response.json().catch(() => null) as { user?: unknown } | null
      if (data && isAccountUser(data.user)) {
        onUserUpdated(data.user)
      } else {
        onUserUpdated({ ...user, email_verified: true })
      }
      setVerifyCode('')
      setNotice(t.verifyEmail.verifiedSuccess)
      void loadCredits(0)
    } catch { setError(t.verifyEmail.errNetwork) }
    finally { setBusy(false) }
  }

  async function handleResendVerification() {
    if (busy || resendCooldown > 0) return
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/auth/resend-verification', {
        method: 'POST', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        const body = await readApiError(response)
        if (body.code === 'COOLDOWN') {
          setResendCooldown(RESEND_COOLDOWN_SECONDS)
          setError(t.verifyEmail.errCooldown)
        } else if (body.code === 'ALREADY_VERIFIED') {
          onUserUpdated({ ...user, email_verified: true })
          setNotice(t.verifyEmail.errAlreadyVerified)
        } else if (body.code === 'RATE_LIMITED' || response.status === 429) {
          setError(t.verifyEmail.errRateLimited)
        } else {
          setError(t.verifyEmail.errGeneric)
        }
        return
      }
      const data = await response.json().catch(() => null) as { verification_email_sent?: boolean } | null
      setResendCooldown(RESEND_COOLDOWN_SECONDS)
      setNotice(
        data && data.verification_email_sent === false
          ? t.verifyEmail.resendSendFailed
          : t.verifyEmail.resendSent,
      )
    } catch { setError(t.verifyEmail.errNetwork) }
    finally { setBusy(false) }
  }

  async function handleRedeem(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (redeemBusy || busy) return
    const cleaned = redeemInput.trim()
    if (!cleaned) return
    setRedeemBusy(true)
    setRedeemError('')
    setRedeemNotice('')
    try {
      const response = await apiFetch('/api/account/redeem', {
        method: 'POST',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: cleaned }),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        const body = await readApiError(response)
        const mapped = body.code ? t.settings.redeemErrors[body.code] : undefined
        setRedeemError(mapped || (response.status === 429 ? t.settings.redeemErrors.RATE_LIMITED : t.settings.redeemGenericError))
        return
      }
      const data = await response.json() as RedeemResponse
      setTrialCredits(data.trial_credits)
      setPaidCredits(data.paid_credits)
      setRedeemInput('')
      setRedeemNotice(t.settings.redeemSuccess(data.credits_granted, data.code_prefix))
      onUserUpdated({
        ...user,
        trial_credits: data.trial_credits,
        paid_credits: data.paid_credits,
      })
      setLedgerOffset(0)
      void loadCredits(0)
    } catch {
      setRedeemError(t.settings.connectServiceFailed)
    } finally {
      setRedeemBusy(false)
    }
  }

  async function savePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    if (newPassword.length < 8 || newPassword.length > 128) { setError(t.settings.passwordLengthError); return }
    if (newPassword !== confirmPassword) { setError(t.settings.passwordMismatchError); return }
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/account/password', {
        method: 'PATCH', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
      })
      const body = response.ok ? {} : await readApiError(response)
      if (response.status === 401) { if (body.detail === 'Login required') { onExpired(); return } setError(t.settings.currentPasswordIncorrect); return }
      if (response.status === 429) { setError(t.settings.rateLimited); return }
      if (!response.ok) { setError(t.settings.passwordUpdateFailed); return }
      closeEditor(); setNotice(t.settings.passwordUpdatedNotice)
    } catch { setError(t.settings.connectServiceFailed) }
    finally { setCurrentPassword(''); setNewPassword(''); setConfirmPassword(''); setBusy(false) }
  }

  async function confirmDelete(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await apiFetch('/api/account', {
        method: 'DELETE', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword }),
      })
      const body = response.ok ? {} : await readApiError(response)
      if (response.status === 401) { if (body.detail === 'Login required') { onExpired(); return } setError(t.settings.deletePasswordIncorrect); return }
      if (response.status === 409) {
        if (body.code === 'LAST_ADMIN_PROTECTED') setError(t.settings.lastAdminError)
        else if (body.code === 'ACTIVE_TASKS_EXIST') setError(t.settings.activeTasksDeleteError)
        else if (body.code === 'CONCURRENT_UPLOAD_IN_PROGRESS') setError(t.settings.concurrentUploadDeleteError)
        else setError(t.settings.accountDeleteBlocked)
        return
      }
      if (response.status === 429) { setError(t.settings.rateLimited); return }
      if (!response.ok) { setError(t.settings.accountDeleteFailed); return }
      onAccountDeleted()
    } catch { setError(t.settings.connectServiceFailed) }
    finally { setCurrentPassword(''); setBusy(false) }
  }

  const isVerified = user.email_verified !== false
  const trialMins = Math.max(1, Math.floor(trialMaxSecs / 60))
  const hasMoreLedger = ledgerTotal !== null ? ledgerOffset + ledger.length < ledgerTotal : ledger.length === LEDGER_PAGE_SIZE

  return (
    <>
      <section className="settings-section" aria-labelledby="account-info-heading">
        <h3 id="account-info-heading" className="settings-section-title">{t.settings.accountInfoHeading}</h3>
        <div className="settings-card">
          <div className="settings-row">
            <div className="settings-row-meta">
              <span className="settings-row-label">{t.settings.usernameLabel}</span>
              <span className="settings-row-value">{user.username}</span>
            </div>
            <div className="settings-row-actions">
              <button type="button" className="secondary" onClick={() => openEditor('username')} disabled={busy} aria-label={t.settings.editUsernameAria}>{t.settings.edit}</button>
            </div>
          </div>
          {editingField === 'username' && (
            <form className="settings-inline-form" onSubmit={e => void saveUsername(e)}>
              <div className="field field-last">
                <label htmlFor="settings-username">{t.settings.newUsernameLabel}</label>
                <input id="settings-username" type="text" required maxLength={32} value={usernameInput} onChange={e => setUsernameInput(e.target.value)} disabled={busy} />
              </div>
              <div className="settings-form-actions">
                <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>{t.settings.cancel}</button>
                <button type="submit" className="primary" disabled={busy}>{busy ? t.settings.saving : t.settings.save}</button>
              </div>
            </form>
          )}
          <div className="settings-row">
            <div className="settings-row-meta">
              <span className="settings-row-label">{t.settings.emailLabel}</span>
              <span className="settings-row-value">
                <span>{revealEmail ? user.email : maskEmail(user.email)}</span>
                <button type="button" className="text-button" onClick={() => setRevealEmail(v => !v)}>{revealEmail ? t.settings.hide : t.settings.show}</button>
                {isVerified ? (
                  <span className="saas-pill is-ok"><CheckCircle2 size={11} aria-hidden="true" />{t.verifyEmail.verifiedBadge}</span>
                ) : (
                  <span className="saas-pill is-warn"><MailWarning size={11} aria-hidden="true" />{t.verifyEmail.unverifiedBadge}</span>
                )}
              </span>
            </div>
            <div className="settings-row-actions">
              <button type="button" className="secondary" onClick={() => openEditor('email')} disabled={busy} aria-label={t.settings.editEmailAria}>{t.settings.edit}</button>
            </div>
          </div>
          {!isVerified && (
            <form className="settings-inline-form" onSubmit={e => void handleVerifyEmail(e)}>
              <span className="settings-row-desc">{t.settings.emailVerifyInlineHint}</span>
              <div className="verify-banner-form">
                <label htmlFor="settings-verify-code" className="sr-only">{t.verifyEmail.codeLabel}</label>
                <input
                  id="settings-verify-code"
                  className="verify-code-input"
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  placeholder={t.verifyEmail.codePlaceholder}
                  maxLength={6}
                  value={verifyCode}
                  onChange={e => setVerifyCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                  disabled={busy}
                />
                <button type="submit" className="primary verify-submit-btn" disabled={busy || verifyCode.length !== 6}>
                  {busy ? t.verifyEmail.verifying : t.verifyEmail.verifyBtn}
                </button>
                <button type="button" className="secondary verify-resend-btn" onClick={() => void handleResendVerification()} disabled={busy || resendCooldown > 0}>
                  <Send size={13} aria-hidden="true" />
                  {resendCooldown > 0 ? t.verifyEmail.resendCooldown(resendCooldown) : t.verifyEmail.resendBtn}
                </button>
              </div>
            </form>
          )}
          {editingField === 'email' && (
            <form className="settings-inline-form" onSubmit={e => void saveEmail(e)}>
              <div className="field">
                <label htmlFor="settings-email">{t.settings.newEmailLabel}</label>
                <input id="settings-email" type="email" required maxLength={254} value={emailInput} onChange={e => setEmailInput(e.target.value)} disabled={busy} />
              </div>
              <div className="field field-last">
                <label htmlFor="settings-email-password">{t.settings.currentPasswordLabel}</label>
                <input id="settings-email-password" type="password" required maxLength={128} value={currentPassword} onChange={e => setCurrentPassword(e.target.value)} disabled={busy} />
              </div>
              <div className="settings-form-actions">
                <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>{t.settings.cancel}</button>
                <button type="submit" className="primary" disabled={busy}>{busy ? t.settings.saving : t.settings.save}</button>
              </div>
            </form>
          )}
        </div>
      </section>

      <hr className="settings-divider" />

      <section className="settings-section" aria-labelledby="account-credits-heading">
        <h3 id="account-credits-heading" className="settings-section-title">{t.settings.creditsHeading}</h3>
        <div className="credits-grid">
          <div className="credit-card">
            <span className="credit-card-label">{t.settings.trialCreditsLabel}</span>
            <strong className="credit-card-value tabular">{trialCredits}</strong>
            <span className="credit-card-note">{t.settings.trialCreditsNote(trialMins)}</span>
          </div>
          <div className="credit-card is-paid">
            <span className="credit-card-label">{t.settings.paidCreditsLabel}</span>
            <strong className="credit-card-value tabular">{paidCredits}</strong>
            <span className="credit-card-note">{t.settings.paidCreditsNote}</span>
          </div>
        </div>

        <div className="settings-card">
          <div className="settings-row settings-row-stack">
            <span className="settings-row-label">{t.settings.redeemHeading}</span>
            <form className="redeem-form" onSubmit={e => void handleRedeem(e)}>
              <label htmlFor="settings-redeem-code" className="sr-only">{t.settings.redeemHeading}</label>
              <input
                id="settings-redeem-code"
                type="text"
                placeholder={t.settings.redeemPlaceholder}
                maxLength={64}
                value={redeemInput}
                onChange={e => setRedeemInput(e.target.value)}
                disabled={redeemBusy || busy}
                autoComplete="off"
                spellCheck={false}
              />
              <button type="submit" className="primary" disabled={redeemBusy || busy || !redeemInput.trim()}>
                {redeemBusy ? t.settings.redeemingBtn : t.settings.redeemBtn}
              </button>
            </form>
            {redeemError && <p className="message error" style={{ margin: 0 }} role="alert">{redeemError}</p>}
            {redeemNotice && <p className="message notice" style={{ margin: 0 }} role="status">{redeemNotice}</p>}
          </div>
        </div>

        <div className="ledger-header-row">
          <span className="settings-row-label">{t.settings.ledgerHeading}</span>
          <button type="button" className="text-button" onClick={() => void loadCredits(ledgerOffset)} disabled={ledgerLoading}>
            <RefreshCw size={12} aria-hidden="true" />{t.settings.ledgerRefresh}
          </button>
        </div>
        {ledgerError && <p className="message error" style={{ margin: 0 }} role="alert">{ledgerError}</p>}
        {ledgerLoading && ledger.length === 0 ? (
          <p className="field-help">{t.settings.ledgerLoading}</p>
        ) : ledger.length === 0 ? (
          <p className="field-help">{t.settings.ledgerEmpty}</p>
        ) : (
          <ul className="ledger-list">
            {ledger.map(entry => {
              const eventLabel = t.settings.ledgerEventTypes[entry.event_type] || entry.event_type
              const bucketLabel = entry.bucket === 'TRIAL' ? t.settings.ledgerBucketTrial : t.settings.ledgerBucketPaid
              const codePrefix = entry.meta && typeof entry.meta.code_prefix === 'string' ? entry.meta.code_prefix : ''
              const note = entry.meta && typeof entry.meta.note === 'string' ? entry.meta.note : ''
              return (
                <li className="ledger-row" key={entry.id}>
                  <div className="ledger-row-main">
                    <strong>{eventLabel}</strong>
                    <span className={`saas-pill ${entry.bucket === 'PAID' ? 'is-info' : 'is-muted'}`}>{bucketLabel}</span>
                    {codePrefix && <span className="ledger-row-meta">{codePrefix}</span>}
                    {note && <span className="ledger-row-meta">{note}</span>}
                    {entry.task_id && <span className="ledger-row-meta">#{entry.task_id.slice(0, 8)}</span>}
                  </div>
                  <div className="ledger-row-right">
                    <span className={`ledger-delta tabular ${entry.delta >= 0 ? 'is-pos' : 'is-neg'}`}>
                      {entry.delta > 0 ? `+${entry.delta}` : entry.delta}
                    </span>
                    {entry.created_at && (
                      <span className="ledger-row-meta tabular">{new Date(entry.created_at).toLocaleString(locale)}</span>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        )}
        {(ledgerOffset > 0 || hasMoreLedger) && (
          <div className="settings-form-actions">
            <button type="button" className="secondary" disabled={ledgerOffset === 0 || ledgerLoading} onClick={() => setLedgerOffset(o => Math.max(0, o - LEDGER_PAGE_SIZE))}>
              {t.settings.ledgerPrev}
            </button>
            <button type="button" className="secondary" disabled={!hasMoreLedger || ledgerLoading} onClick={() => setLedgerOffset(o => o + LEDGER_PAGE_SIZE)}>
              {t.settings.ledgerNext}
            </button>
          </div>
        )}
      </section>

      <hr className="settings-divider" />

      <section className="settings-section" aria-labelledby="password-security-heading">
        <h3 id="password-security-heading" className="settings-section-title">{t.settings.securityHeading}</h3>
        <div className="settings-card">
          <div className="settings-row">
            <div className="settings-row-meta">
              <span className="settings-row-label">{t.settings.accountPasswordLabel}</span>
              <span className="settings-row-desc">{t.settings.passwordDesc}</span>
            </div>
            <div className="settings-row-actions">
              <button type="button" className="secondary" onClick={() => openEditor('password')} disabled={busy}>{t.settings.changePasswordBtn}</button>
            </div>
          </div>
          {editingField === 'password' && (
            <form className="settings-inline-form" onSubmit={e => void savePassword(e)}>
              <div className="field">
                <label htmlFor="settings-current-password">{t.settings.currentPasswordLabel}</label>
                <input id="settings-current-password" type="password" required maxLength={128} value={currentPassword} onChange={e => setCurrentPassword(e.target.value)} disabled={busy} />
              </div>
              <div className="field">
                <label htmlFor="settings-new-password">{t.settings.newPasswordLabel}</label>
                <input id="settings-new-password" type="password" required minLength={8} maxLength={128} value={newPassword} onChange={e => setNewPassword(e.target.value)} disabled={busy} />
              </div>
              <div className="field field-last">
                <label htmlFor="settings-confirm-password">{t.settings.confirmPasswordLabel}</label>
                <input id="settings-confirm-password" type="password" required minLength={8} maxLength={128} value={confirmPassword} onChange={e => setConfirmPassword(e.target.value)} disabled={busy} />
              </div>
              <div className="settings-form-actions">
                <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>{t.settings.cancel}</button>
                <button type="submit" className="primary" disabled={busy}>{busy ? t.settings.saving : t.settings.saveNewPassword}</button>
              </div>
            </form>
          )}
        </div>
      </section>

      <hr className="settings-divider" />

      <section className="settings-section" aria-labelledby="delete-account-heading">
        <div className="settings-row" style={{ padding: 0, borderBottom: 0 }}>
          <div className="settings-row-meta">
            <h3 id="delete-account-heading" className="settings-section-title">{t.settings.deleteHeading}</h3>
            <span className="settings-row-desc">{t.settings.deleteDesc}</span>
          </div>
          <div className="settings-row-actions">
            <button type="button" className="danger-button" onClick={() => openEditor('delete')} disabled={busy}>{t.settings.deleteBtn}</button>
          </div>
        </div>
        {editingField === 'delete' && (
          <form className="danger-confirm-box" onSubmit={e => void confirmDelete(e)}>
            <p>{t.settings.deleteConfirmText}</p>
            <div className="field field-last">
              <label htmlFor="settings-delete-password">{t.settings.currentPasswordLabel}</label>
              <input id="settings-delete-password" type="password" required maxLength={128} value={currentPassword} onChange={e => setCurrentPassword(e.target.value)} disabled={busy} />
            </div>
            <div className="settings-form-actions">
              <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>{t.settings.cancel}</button>
              <button type="submit" className="danger-button" disabled={busy}>{busy ? t.settings.deleting : t.settings.confirmDeleteBtn}</button>
            </div>
          </form>
        )}
      </section>
    </>
  )
}
