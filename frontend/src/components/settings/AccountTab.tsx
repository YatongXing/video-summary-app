import { useState } from 'react'
import type { FormEvent } from 'react'
import { apiFetch, readApiError } from '../../api/client'
import { useI18n } from '../../i18n'
import type { AccountUser } from '../../types/auth'
import { maskEmail } from '../../utils/format'

export default function AccountTab({
  user,
  csrfToken,
  busy,
  setBusy,
  setError,
  setNotice,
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
  onUserUpdated: (next: AccountUser) => void
  onAccountDeleted: () => void
  onExpired: () => void
}) {
  const { t } = useI18n()
  const [revealEmail, setRevealEmail] = useState(false)
  const [editingField, setEditingField] = useState<'none' | 'username' | 'email' | 'password' | 'delete'>('none')
  const [usernameInput, setUsernameInput] = useState(user.username)
  const [emailInput, setEmailInput] = useState(user.email)
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')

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
      onUserUpdated(data.user); closeEditor(); setNotice(t.settings.emailUpdatedNotice)
    } catch { setError(t.settings.connectServiceFailed) }
    finally { setCurrentPassword(''); setBusy(false) }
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
        else setError(t.settings.accountDeleteBlocked)
        return
      }
      if (response.status === 429) { setError(t.settings.rateLimited); return }
      if (!response.ok) { setError(t.settings.accountDeleteFailed); return }
      onAccountDeleted()
    } catch { setError(t.settings.connectServiceFailed) }
    finally { setCurrentPassword(''); setBusy(false) }
  }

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
              </span>
            </div>
            <div className="settings-row-actions">
              <button type="button" className="secondary" onClick={() => openEditor('email')} disabled={busy} aria-label={t.settings.editEmailAria}>{t.settings.edit}</button>
            </div>
          </div>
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
