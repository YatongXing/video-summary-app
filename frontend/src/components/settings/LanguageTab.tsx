import { apiFetch } from '../../api/client'
import { useI18n } from '../../i18n'
import type { AccountUser, UILanguage } from '../../types/auth'

export default function LanguageTab({
  csrfToken,
  languagePreference,
  busy,
  onLanguageChange,
  onUserUpdated,
  onExpired,
  setError,
  setNotice,
}: {
  csrfToken: string
  languagePreference: UILanguage
  busy: boolean
  onLanguageChange: (next: UILanguage) => void
  onUserUpdated: (next: AccountUser) => void
  onExpired: () => void
  setError: (v: string) => void
  setNotice: (v: string) => void
}) {
  const { t } = useI18n()

  async function selectLanguage(next: UILanguage) {
    setError('')
    setNotice('')
    onLanguageChange(next)
    try {
      const response = await apiFetch('/api/account/preferences', {
        method: 'PATCH', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language_preference: next }),
      })
      if (response.status === 401) { onExpired(); return }
      if (response.ok) {
        const data = await response.json() as { user: AccountUser }
        onUserUpdated(data.user)
      }
    } catch { /* local preference applied */ }
  }

  return (
    <section className="settings-section" aria-labelledby="language-select-heading">
      <h3 id="language-select-heading" className="settings-section-title">{t.settings.languageHeading}</h3>
      <div className="settings-card">
        <div className="settings-row settings-row-stack">
          <div className="settings-row-meta">
            <label htmlFor="settings-language" className="settings-row-label">{t.settings.languageLabel}</label>
            <span className="settings-row-desc">{t.settings.languageDesc}</span>
          </div>
          <select id="settings-language" className="settings-language-select" value={languagePreference} disabled={busy} onChange={e => void selectLanguage(e.target.value === 'en' ? 'en' : 'zh')}>
            <option value="zh">简体中文</option>
            <option value="en">English</option>
          </select>
        </div>
      </div>
    </section>
  )
}
