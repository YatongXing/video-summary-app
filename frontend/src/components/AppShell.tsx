import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import {
  Cpu,
  Database,
  Languages,
  ListChecks,
  LogIn,
  LogOut,
  RefreshCw,
  Settings,
  Upload,
} from 'lucide-react'
import type { AccountUser, Health, WorkspaceView } from '../types/auth'
import { useI18n } from '../i18n'
import FeedbackFooter from './FeedbackFooter'

export default function AppShell({
  user,
  checkingSession = false,
  view,
  onView,
  newTasks,
  busy,
  health,
  onRecheck,
  onOpenAuth,
  onOpenSettings,
  onToggleGuestLanguage,
  onLogout,
  supportEmail,
  children,
}: {
  user: AccountUser | null
  checkingSession?: boolean
  view: WorkspaceView
  onView: (view: WorkspaceView) => void
  newTasks: boolean
  busy: boolean
  health: Health
  onRecheck: () => void
  onOpenAuth: () => void
  onOpenSettings: () => void
  onToggleGuestLanguage: () => void
  onLogout: () => void
  supportEmail: unknown
  children: ReactNode
}) {
  const { t } = useI18n()
  const [menuOpen, setMenuOpen] = useState(false)
  const accountWrapRef = useRef<HTMLDivElement>(null)
  const admin = user?.role === 'ADMIN'

  useEffect(() => {
    if (!menuOpen) return
    const onPointerDown = (event: MouseEvent) => {
      if (accountWrapRef.current && !accountWrapRef.current.contains(event.target as Node)) setMenuOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [menuOpen])

  const displayName = user ? (user.username || user.email) : ''
  const healthLabels: Record<Health, string> = {
    checking: t.shell.healthChecking,
    healthy: t.shell.healthHealthy,
    unavailable: t.shell.healthUnavailable,
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">V</span>
          <span>Video Summary</span>
        </div>
        <nav className="side-nav" aria-label={t.shell.navAria}>
          <span className="side-nav-label">{t.shell.workspaceLabel}</span>
          <button type="button" className="nav-item" aria-current={view === 'import' ? 'page' : undefined} onClick={() => onView('import')}>
            <Upload size={16} aria-hidden="true" />{t.shell.navImport}
          </button>
          <button type="button" className="nav-item" aria-current={view === 'tasks' ? 'page' : undefined} onClick={() => onView('tasks')} title={newTasks ? t.shell.newTasksTitle : undefined}>
            <ListChecks size={16} aria-hidden="true" />{t.shell.navTasks}{newTasks && <span className="nav-badge" aria-hidden="true" />}
          </button>
          <button type="button" className="nav-item" aria-current={view === 'models' ? 'page' : undefined} onClick={() => onView('models')}>
            <Cpu size={16} aria-hidden="true" />{t.shell.navModels}
          </button>
          {admin && (
            <>
              <span className="side-nav-label">{t.shell.adminLabel}</span>
              <button type="button" className="nav-item" aria-current={view === 'metadata' ? 'page' : undefined} onClick={() => onView('metadata')}>
                <Database size={16} aria-hidden="true" />{t.shell.navMetadata}
              </button>
            </>
          )}
        </nav>
        <div className="sidebar-footer">
          <div className="status-row">
            <span className={`status-dot ${health}`} aria-hidden="true" />
            <span role="status">{healthLabels[health]}</span>
            <button className="text-button" type="button" onClick={onRecheck} disabled={health === 'checking' || busy}>
              <RefreshCw size={12} aria-hidden="true" />{t.shell.recheck}
            </button>
          </div>
          <FeedbackFooter configured={supportEmail} />
          <div className="account-wrap" ref={accountWrapRef}>
            {menuOpen && user && (
              <div className="account-popover" role="dialog" aria-label={t.shell.accountMenuAria}>
                <div className="account-popover-current">
                  <div className="account-avatar account-avatar-lg" aria-hidden="true">{displayName.slice(0, 1).toUpperCase()}</div>
                  <div className="account-popover-head">
                    <strong title={displayName}>{displayName}</strong>
                    <span title={user.email}>{user.email}</span>
                    <span className="account-role-pill">{admin ? t.shell.roleAdmin : t.shell.roleUser}</span>
                  </div>
                </div>
                <div className="account-popover-footer">
                  <button type="button" className="account-footer-action account-footer-logout" onClick={() => { setMenuOpen(false); onLogout() }} disabled={busy}>
                    <LogOut size={15} aria-hidden="true" />
                    <span>{busy ? t.shell.loggingOut : t.shell.logOut}</span>
                  </button>
                </div>
              </div>
            )}

            {user ? (
              <div className="account">
                <button type="button" className="account-trigger" aria-expanded={menuOpen} aria-haspopup="dialog" onClick={() => setMenuOpen(value => !value)}>
                  <div className="account-avatar" aria-hidden="true">{displayName.slice(0, 1).toUpperCase()}</div>
                  <div className="account-details">
                    <strong title={displayName}>{displayName}</strong>
                    <span>{admin ? t.shell.roleAdmin : t.shell.roleUser}</span>
                  </div>
                </button>
                <button type="button" className="icon-button" onClick={() => { setMenuOpen(false); onOpenSettings() }} disabled={busy} aria-label={t.shell.settings} title={t.shell.settings}>
                  <Settings size={16} aria-hidden="true" />
                  <span className="logout-text">{t.shell.settings}</span>
                </button>
              </div>
            ) : (
              <div className="account-guest-row">
                <button type="button" className="account-guest-button" onClick={onOpenAuth} disabled={busy}>
                  <LogIn size={16} aria-hidden="true" />
                  <span>{checkingSession ? t.shell.checkingSession : t.shell.signInOrRegister}</span>
                </button>
                <button type="button" className="guest-lang-button" onClick={onToggleGuestLanguage} disabled={busy} aria-label={t.shell.guestLangAria} title={t.shell.guestLangTitle}>
                  <Languages size={15} aria-hidden="true" />
                  <span>{t.shell.guestLangLabel}</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </aside>
      <main className="main">{children}</main>
    </div>
  )
}
