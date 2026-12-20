import { Check } from 'lucide-react'
import { apiFetch } from '../../api/client'
import { useI18n } from '../../i18n'
import type { AccountUser, ThemePreference } from '../../types/auth'
import { systemDarkPreferred } from '../../utils/theme'

export default function AppearanceTab({
  csrfToken,
  themePreference,
  onThemeChange,
  onUserUpdated,
  onExpired,
  setError,
  setNotice,
}: {
  csrfToken: string
  themePreference: ThemePreference
  onThemeChange: (next: ThemePreference) => void
  onUserUpdated: (next: AccountUser) => void
  onExpired: () => void
  setError: (v: string) => void
  setNotice: (v: string) => void
}) {
  const { t } = useI18n()

  async function selectTheme(next: ThemePreference) {
    setError('')
    setNotice('')
    onThemeChange(next)
    try {
      const response = await apiFetch('/api/account/preferences', {
        method: 'PATCH', csrfToken, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ theme_preference: next }),
      })
      if (response.status === 401) { onExpired(); return }
      if (response.ok) {
        const data = await response.json() as { user: AccountUser }
        onUserUpdated(data.user)
      }
    } catch { /* local preference applied */ }
  }

  const swatches: Array<{ id: 'light' | 'gray' | 'black'; label: string; className: string }> = [
    { id: 'light', label: t.settings.swatchLight, className: 'theme-swatch-light' },
    { id: 'gray', label: t.settings.swatchGray, className: 'theme-swatch-gray' },
    { id: 'black', label: t.settings.swatchBlack, className: 'theme-swatch-black' },
  ]

  return (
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
              const next: ThemePreference = themePreference === 'system' ? (systemDarkPreferred() ? 'gray' : 'light') : 'system'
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
                  <button type="button" className={`theme-swatch ${item.className}`} aria-label={item.label} aria-pressed={selected} onClick={() => void selectTheme(item.id)}>
                    {selected && <span className="theme-swatch-check" aria-hidden="true"><Check size={13} strokeWidth={3} /></span>}
                  </button>
                  <span className="theme-swatch-label">{item.label}</span>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </section>
  )
}
