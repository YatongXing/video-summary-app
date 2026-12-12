import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Check, Languages, Palette, User, X } from 'lucide-react'
import { apiFetch } from './api'
import { useI18n } from './i18n'
import type { UILanguage } from './i18n'
import type { ThemePreference } from './theme'
import { systemDarkPreferred } from './theme'

export type SettingsTab = 'account' | 'appearance' | 'language'

export type AccountUser = {
  id: string
  email: string
  username: string
  role: string
  theme_preference: ThemePreference
  language_preference: UILanguage
}

function maskEmail(email: string): string {
  const at = email.indexOf('@')
  if (at <= 0) return email
  const local = email.slice(0, at)
  const domain = email.slice(at)
  const prefix = local.slice(0, Math.min(2, local.length))
  return `${prefix}****${domain}`
}

async function readErrorBody(response: Response): Promise<{ code?: string; detail?: string }> {
  try {
    const data: unknown = await response.json()
    if (data && typeof data === 'object') {
      const record = data as Record<string, unknown>
      return {
        code: typeof record.code === 'string' ? record.code : undefined,
        detail: typeof record.detail === 'string' ? record.detail : undefined,
      }
    }
  } catch {
    /* Ignore malformed error payloads. */
  }
  return {}
}

export default function SettingsModal({
  open,
  user,
  csrfToken,
  themePreference,
  languagePreference,
  onClose,
  onUserUpdated,
  onThemeChange,
  onLanguageChange,
  onAccountDeleted,
  onExpired,
}: {
  open: boolean
  user: AccountUser
  csrfToken: string
  themePreference: ThemePreference
  languagePreference: UILanguage
  onClose: () => void
  onUserUpdated: (next: AccountUser) => void
  onThemeChange: (next: ThemePreference) => void
  onLanguageChange: (next: UILanguage) => void
  onAccountDeleted: () => void
  onExpired: () => void
}) {
  const { t } = useI18n()
  const [tab, setTab] = useState<SettingsTab>('account')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const [revealEmail, setRevealEmail] = useState(false)
  const [editingField, setEditingField] = useState<'none' | 'username' | 'email' | 'password' | 'delete'>('none')

  const [usernameInput, setUsernameInput] = useState(user.username)
  const [emailInput, setEmailInput] = useState(user.email)
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')

  useEffect(() => {
    if (!open) {
      setEditingField('none')
      setRevealEmail(false)
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setError('')
      setNotice('')
      return
    }
    setUsernameInput(user.username)
    setEmailInput(user.email)
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, busy, onClose, user.username, user.email])

  if (!open) return null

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
    if (!cleaned || cleaned.length > 32) {
      setError(t.settings.usernameLengthError)
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/account/username', {
        method: 'PATCH',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: cleaned }),
      })
      if (response.status === 401) { onExpired(); return }
      if (!response.ok) {
        setError(response.status === 422 ? t.settings.usernameInvalidError : t.settings.usernameUpdateFailed)
        return
      }
      const data = await response.json() as { user: AccountUser }
      onUserUpdated(data.user)
      closeEditor()
      setNotice(t.settings.usernameUpdatedNotice)
    } catch {
      setError(t.settings.connectServiceFailed)
    } finally {
      setBusy(false)
    }
  }

  async function saveEmail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/account/email', {
        method: 'PATCH',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword, email: emailInput.trim() }),
      })
      const body = response.ok ? {} : await readErrorBody(response)
      if (response.status === 401) {
        if (body.detail === 'Login required') { onExpired(); return }
        setError(t.settings.currentPasswordIncorrect)
        return
      }
      if (response.status === 409) {
        setError(t.settings.emailInUse)
        return
      }
      if (response.status === 429) {
        setError(t.settings.rateLimited)
        return
      }
      if (!response.ok) {
        setError(t.settings.emailInvalidError)
        return
      }
      const data = await response.json() as { user: AccountUser }
      onUserUpdated(data.user)
      closeEditor()
      setNotice(t.settings.emailUpdatedNotice)
    } catch {
      setError(t.settings.connectServiceFailed)
    } finally {
      setCurrentPassword('')
      setBusy(false)
    }
  }

  async function savePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    if (newPassword.length < 8 || newPassword.length > 128) {
      setError(t.settings.passwordLengthError)
      return
    }
    if (newPassword !== confirmPassword) {
      setError(t.settings.passwordMismatchError)
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/account/password', {
        method: 'PATCH',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
      })
      const body = response.ok ? {} : await readErrorBody(response)
      if (response.status === 401) {
        if (body.detail === 'Login required') { onExpired(); return }
        setError(t.settings.currentPasswordIncorrect)
        return
      }
      if (response.status === 429) {
        setError(t.settings.rateLimited)
        return
      }
      if (!response.ok) {
        setError(t.settings.passwordUpdateFailed)
        return
      }
      closeEditor()
      setNotice(t.settings.passwordUpdatedNotice)
    } catch {
      setError(t.settings.connectServiceFailed)
    } finally {
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setBusy(false)
    }
  }

  async function confirmDelete(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await apiFetch('/api/account', {
        method: 'DELETE',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword }),
      })
      const body = response.ok ? {} : await readErrorBody(response)
      if (response.status === 401) {
        if (body.detail === 'Login required') { onExpired(); return }
        setError(t.settings.deletePasswordIncorrect)
        return
      }
      if (response.status === 409) {
        if (body.code === 'LAST_ADMIN_PROTECTED') {
          setError(t.settings.lastAdminError)
        } else if (body.code === 'ACTIVE_TASKS_EXIST') {
          setError(t.settings.activeTasksDeleteError)
        } else {
          setError(t.settings.accountDeleteBlocked)
        }
        return
      }
      if (response.status === 429) {
        setError(t.settings.rateLimited)
        return
      }
      if (!response.ok) {
        setError(t.settings.accountDeleteFailed)
        return
      }
      onAccountDeleted()
    } catch {
      setError(t.settings.connectServiceFailed)
    } finally {
      setCurrentPassword('')
      setBusy(false)
    }
  }

  async function selectTheme(next: ThemePreference) {
    setError('')
    setNotice('')
    onThemeChange(next)
    try {
      const response = await apiFetch('/api/account/preferences', {
        method: 'PATCH',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ theme_preference: next }),
      })
      if (response.status === 401) { onExpired(); return }
      if (response.ok) {
        const data = await response.json() as { user: AccountUser }
        onUserUpdated(data.user)
      }
    } catch {
      /* Local preference already applied; ignore transient network errors. */
    }
  }

  async function selectLanguage(next: UILanguage) {
    setError('')
    setNotice('')
    onLanguageChange(next)
    try {
      const response = await apiFetch('/api/account/preferences', {
        method: 'PATCH',
        csrfToken,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language_preference: next }),
      })
      if (response.status === 401) { onExpired(); return }
      if (response.ok) {
        const data = await response.json() as { user: AccountUser }
        onUserUpdated(data.user)
      }
    } catch {
      /* Local preference already applied; ignore transient network errors. */
    }
  }

  const swatches: Array<{ id: 'light' | 'gray' | 'black'; label: string; className: string }> = [
    { id: 'light', label: t.settings.swatchLight, className: 'theme-swatch-light' },
    { id: 'gray', label: t.settings.swatchGray, className: 'theme-swatch-gray' },
    { id: 'black', label: t.settings.swatchBlack, className: 'theme-swatch-black' },
  ]

  const headerTitle = tab === 'account'
    ? t.settings.tabAccount
    : tab === 'appearance'
      ? t.settings.tabAppearance
      : t.settings.tabLanguage

  return (
    <div
      className="modal-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onClose()
      }}
    >
      <section
        className="settings-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-modal-title"
      >
        <aside className="settings-sidebar">
          <span className="settings-sidebar-label">{t.settings.sidebarTitle}</span>
          <nav className="settings-nav" aria-label={t.settings.navAria}>
            <button
              type="button"
              className="settings-nav-item"
              aria-current={tab === 'account' ? 'page' : undefined}
              onClick={() => { setTab('account'); setError(''); setNotice('') }}
            >
              <User size={16} aria-hidden="true" />{t.settings.tabAccount}
            </button>
            <div className="settings-nav-group" role="group" aria-labelledby="settings-group-experience">
              <span id="settings-group-experience" className="settings-nav-group-label">{t.settings.groupExperience}</span>
              <button
                type="button"
                className="settings-nav-item"
                aria-current={tab === 'appearance' ? 'page' : undefined}
                onClick={() => { setTab('appearance'); setError(''); setNotice('') }}
              >
                <Palette size={16} aria-hidden="true" />{t.settings.tabAppearance}
              </button>
              <button
                type="button"
                className="settings-nav-item"
                aria-current={tab === 'language' ? 'page' : undefined}
                onClick={() => { setTab('language'); setError(''); setNotice('') }}
              >
                <Languages size={16} aria-hidden="true" />{t.settings.tabLanguage}
              </button>
            </div>
          </nav>
        </aside>

        <div className="settings-detail">
          <header className="settings-detail-header">
            <h2 id="settings-modal-title">{headerTitle}</h2>
            <button
              type="button"
              className="modal-close"
              onClick={onClose}
              disabled={busy}
              aria-label={t.settings.closeAria}
            >
              <X size={18} aria-hidden="true" />
            </button>
          </header>

          <div className="settings-detail-body">
            {error && <p className="message error" role="alert">{error}</p>}
            {notice && <p className="message notice" role="status">{notice}</p>}

            {tab === 'account' ? (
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
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openEditor('username')}
                          disabled={busy}
                          aria-label={t.settings.editUsernameAria}
                        >
                          {t.settings.edit}
                        </button>
                      </div>
                    </div>
                    {editingField === 'username' && (
                      <form className="settings-inline-form" onSubmit={(event) => void saveUsername(event)}>
                        <div className="field field-last">
                          <label htmlFor="settings-username">{t.settings.newUsernameLabel}</label>
                          <input
                            id="settings-username"
                            type="text"
                            required
                            maxLength={32}
                            value={usernameInput}
                            onChange={(event) => setUsernameInput(event.target.value)}
                            disabled={busy}
                          />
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
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => setRevealEmail(value => !value)}
                          >
                            {revealEmail ? t.settings.hide : t.settings.show}
                          </button>
                        </span>
                      </div>
                      <div className="settings-row-actions">
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openEditor('email')}
                          disabled={busy}
                          aria-label={t.settings.editEmailAria}
                        >
                          {t.settings.edit}
                        </button>
                      </div>
                    </div>
                    {editingField === 'email' && (
                      <form className="settings-inline-form" onSubmit={(event) => void saveEmail(event)}>
                        <div className="field">
                          <label htmlFor="settings-email">{t.settings.newEmailLabel}</label>
                          <input
                            id="settings-email"
                            type="email"
                            required
                            maxLength={254}
                            value={emailInput}
                            onChange={(event) => setEmailInput(event.target.value)}
                            disabled={busy}
                          />
                        </div>
                        <div className="field field-last">
                          <label htmlFor="settings-email-password">{t.settings.currentPasswordLabel}</label>
                          <input
                            id="settings-email-password"
                            type="password"
                            required
                            maxLength={128}
                            value={currentPassword}
                            onChange={(event) => setCurrentPassword(event.target.value)}
                            disabled={busy}
                          />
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
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openEditor('password')}
                          disabled={busy}
                        >
                          {t.settings.changePasswordBtn}
                        </button>
                      </div>
                    </div>
                    {editingField === 'password' && (
                      <form className="settings-inline-form" onSubmit={(event) => void savePassword(event)}>
                        <div className="field">
                          <label htmlFor="settings-current-password">{t.settings.currentPasswordLabel}</label>
                          <input
                            id="settings-current-password"
                            type="password"
                            required
                            maxLength={128}
                            value={currentPassword}
                            onChange={(event) => setCurrentPassword(event.target.value)}
                            disabled={busy}
                          />
                        </div>
                        <div className="field">
                          <label htmlFor="settings-new-password">{t.settings.newPasswordLabel}</label>
                          <input
                            id="settings-new-password"
                            type="password"
                            required
                            minLength={8}
                            maxLength={128}
                            value={newPassword}
                            onChange={(event) => setNewPassword(event.target.value)}
                            disabled={busy}
                          />
                        </div>
                        <div className="field field-last">
                          <label htmlFor="settings-confirm-password">{t.settings.confirmPasswordLabel}</label>
                          <input
                            id="settings-confirm-password"
                            type="password"
                            required
                            minLength={8}
                            maxLength={128}
                            value={confirmPassword}
                            onChange={(event) => setConfirmPassword(event.target.value)}
                            disabled={busy}
                          />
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
                      <button
                        type="button"
                        className="danger-button"
                        onClick={() => openEditor('delete')}
                        disabled={busy}
                      >
                        {t.settings.deleteBtn}
                      </button>
                    </div>
                  </div>
                  {editingField === 'delete' && (
                    <form className="danger-confirm-box" onSubmit={(event) => void confirmDelete(event)}>
                      <p>{t.settings.deleteConfirmText}</p>
                      <div className="field field-last">
                        <label htmlFor="settings-delete-password">{t.settings.currentPasswordLabel}</label>
                        <input
                          id="settings-delete-password"
                          type="password"
                          required
                          maxLength={128}
                          value={currentPassword}
                          onChange={(event) => setCurrentPassword(event.target.value)}
                          disabled={busy}
                        />
                      </div>
                      <div className="settings-form-actions">
                        <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>{t.settings.cancel}</button>
                        <button type="submit" className="danger-button" disabled={busy}>
                          {busy ? t.settings.deleting : t.settings.confirmDeleteBtn}
                        </button>
                      </div>
                    </form>
                  )}
                </section>
              </>
            ) : tab === 'appearance' ? (
              <section className="settings-section" aria-labelledby="appearance-theme-heading">
                <h3 id="appearance-theme-heading" className="settings-section-title">{t.settings.themeHeading}</h3>
                <div className="settings-card">
                  <div className="settings-row">
                    <div className="settings-row-meta">
                      <span className="settings-row-label">{t.settings.followSystemLabel}</span>
                      <span className="settings-row-desc">{t.settings.followSystemDesc}</span>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-label={t.settings.followSystemLabel}
                      aria-checked={themePreference === 'system'}
                      className="theme-switch"
                      onClick={() => {
                        const next: ThemePreference = themePreference === 'system'
                          ? (systemDarkPreferred() ? 'gray' : 'light')
                          : 'system'
                        void selectTheme(next)
                      }}
                    >
                      <span className="theme-switch-thumb" />
                    </button>
                  </div>
                  <div className="settings-row" style={{ display: 'grid', justifyContent: 'stretch', gap: 12 }}>
                    <span className="settings-row-label">{t.settings.defaultThemeLabel}</span>
                    <div className="theme-swatches" role="group" aria-label={t.settings.defaultThemeLabel}>
                      {swatches.map(item => {
                        const selected = themePreference === item.id
                        return (
                          <div key={item.id} className="theme-swatch-item">
                            <button
                              type="button"
                              className={`theme-swatch ${item.className}`}
                              aria-label={item.label}
                              aria-pressed={selected}
                              onClick={() => void selectTheme(item.id)}
                            >
                              {selected && (
                                <span className="theme-swatch-check" aria-hidden="true">
                                  <Check size={13} strokeWidth={3} />
                                </span>
                              )}
                            </button>
                            <span className="theme-swatch-label">{item.label}</span>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                </div>
              </section>
            ) : (
              <section className="settings-section" aria-labelledby="language-select-heading">
                <h3 id="language-select-heading" className="settings-section-title">{t.settings.languageHeading}</h3>
                <div className="settings-card">
                  <div className="settings-row settings-row-stack">
                    <div className="settings-row-meta">
                      <label htmlFor="settings-language" className="settings-row-label">{t.settings.languageLabel}</label>
                      <span className="settings-row-desc">{t.settings.languageDesc}</span>
                    </div>
                    <select
                      id="settings-language"
                      className="settings-language-select"
                      value={languagePreference}
                      disabled={busy}
                      onChange={(event) => void selectLanguage(event.target.value === 'en' ? 'en' : 'zh')}
                    >
                      <option value="zh">简体中文</option>
                      <option value="en">English</option>
                    </select>
                  </div>
                </div>
              </section>
            )}
          </div>
        </div>
      </section>
    </div>
  )
}
