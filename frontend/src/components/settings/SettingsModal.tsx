import { useEffect, useState } from 'react'
import { Languages, Palette, User, X } from 'lucide-react'
import { useI18n } from '../../i18n'
import type { AccountUser, ThemePreference, UILanguage } from '../../types/auth'
import AccountTab from './AccountTab'
import AppearanceTab from './AppearanceTab'
import LanguageTab from './LanguageTab'

export type SettingsTab = 'account' | 'appearance' | 'language'

export default function SettingsModal({
  open,
  user,
  csrfToken,
  themePreference,
  languagePreference,
  emailVerificationRequired = false,
  trialMaxDurationSeconds = 900,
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
  emailVerificationRequired?: boolean
  trialMaxDurationSeconds?: number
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

  useEffect(() => {
    if (!open) {
      setError('')
      setNotice('')
      return
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, busy, onClose])

  if (!open) return null

  const headerTitle = tab === 'account' ? t.settings.tabAccount : tab === 'appearance' ? t.settings.tabAppearance : t.settings.tabLanguage

  return (
    <div className="modal-backdrop" onClick={e => { if (e.target === e.currentTarget && !busy) onClose() }}>
      <section className="settings-modal" role="dialog" aria-modal="true" aria-labelledby="settings-modal-title">
        <aside className="settings-sidebar">
          <span className="settings-sidebar-label">{t.settings.sidebarTitle}</span>
          <nav className="settings-nav" aria-label={t.settings.navAria}>
            <button type="button" className="settings-nav-item" aria-current={tab === 'account' ? 'page' : undefined} onClick={() => { setTab('account'); setError(''); setNotice('') }}>
              <User size={16} aria-hidden="true" />{t.settings.tabAccount}
            </button>
            <div className="settings-nav-group" role="group" aria-labelledby="settings-group-experience">
              <span id="settings-group-experience" className="settings-nav-group-label">{t.settings.groupExperience}</span>
              <button type="button" className="settings-nav-item" aria-current={tab === 'appearance' ? 'page' : undefined} onClick={() => { setTab('appearance'); setError(''); setNotice('') }}>
                <Palette size={16} aria-hidden="true" />{t.settings.tabAppearance}
              </button>
              <button type="button" className="settings-nav-item" aria-current={tab === 'language' ? 'page' : undefined} onClick={() => { setTab('language'); setError(''); setNotice('') }}>
                <Languages size={16} aria-hidden="true" />{t.settings.tabLanguage}
              </button>
            </div>
          </nav>
        </aside>
        <div className="settings-detail">
          <header className="settings-detail-header">
            <h2 id="settings-modal-title">{headerTitle}</h2>
            <button type="button" className="modal-close" onClick={onClose} disabled={busy} aria-label={t.settings.closeAria}>
              <X size={18} aria-hidden="true" />
            </button>
          </header>
          <div className="settings-detail-body">
            {error && <p className="message error" role="alert">{error}</p>}
            {notice && <p className="message notice" role="status">{notice}</p>}
            {tab === 'account' ? (
              <AccountTab
                user={user}
                csrfToken={csrfToken}
                busy={busy}
                setBusy={setBusy}
                setError={setError}
                setNotice={setNotice}
                emailVerificationRequired={emailVerificationRequired}
                trialMaxDurationSeconds={trialMaxDurationSeconds}
                onUserUpdated={onUserUpdated}
                onAccountDeleted={onAccountDeleted}
                onExpired={onExpired}
              />
            ) : tab === 'appearance' ? (
              <AppearanceTab
                csrfToken={csrfToken}
                themePreference={themePreference}
                onThemeChange={onThemeChange}
                onUserUpdated={onUserUpdated}
                onExpired={onExpired}
                setError={setError}
                setNotice={setNotice}
              />
            ) : (
              <LanguageTab
                csrfToken={csrfToken}
                languagePreference={languagePreference}
                busy={busy}
                onLanguageChange={onLanguageChange}
                onUserUpdated={onUserUpdated}
                onExpired={onExpired}
                setError={setError}
                setNotice={setNotice}
              />
            )}
          </div>
        </div>
      </section>
    </div>
  )
}
