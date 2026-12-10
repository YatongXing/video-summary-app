import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { Database, ListChecks, LogIn, LogOut, RefreshCw, Settings, Upload } from 'lucide-react'
import FeedbackFooter from './FeedbackFooter'

export type WorkspaceView = 'import' | 'tasks' | 'metadata'
export type Health = 'checking' | 'healthy' | 'unavailable'
export type ShellUser = { id: string; email: string; username: string; role: string }

const healthLabels: Record<Health, string> = {
  checking: '正在检查连接',
  healthy: '服务连接正常',
  unavailable: '服务暂时不可用',
}

export function BrandMark() {
  return <span className="brand-mark" aria-hidden="true">V</span>
}

export function HealthStatus({ health, busy, onRecheck }: { health: Health; busy: boolean; onRecheck: () => void }) {
  return (
    <div className="status-row">
      <span className={`status-dot ${health}`} aria-hidden="true" />
      <span role="status">{healthLabels[health]}</span>
      <button className="text-button" type="button" onClick={onRecheck} disabled={health === 'checking' || busy}>
        <RefreshCw size={12} aria-hidden="true" />重新检查
      </button>
    </div>
  )
}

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
  onLogout,
  supportEmail,
  children,
}: {
  user: ShellUser | null
  checkingSession?: boolean
  view: WorkspaceView
  onView: (view: WorkspaceView) => void
  newTasks: boolean
  busy: boolean
  health: Health
  onRecheck: () => void
  onOpenAuth: () => void
  onOpenSettings: () => void
  onLogout: () => void
  supportEmail: unknown
  children: ReactNode
}) {
  const [menuOpen, setMenuOpen] = useState(false)
  const accountWrapRef = useRef<HTMLDivElement>(null)
  const admin = user?.role === 'ADMIN'

  useEffect(() => {
    if (!user) setMenuOpen(false)
  }, [user])

  useEffect(() => {
    if (!menuOpen) return
    const onPointerDown = (event: MouseEvent) => {
      if (accountWrapRef.current && !accountWrapRef.current.contains(event.target as Node)) {
        setMenuOpen(false)
      }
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

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand"><BrandMark /><span>Video Summary</span></div>
        <nav className="side-nav" aria-label="工作区导航">
          <span className="side-nav-label">工作区</span>
          <button type="button" className="nav-item" aria-current={view === 'import' ? 'page' : undefined} onClick={() => onView('import')}>
            <Upload size={16} aria-hidden="true" />导入视频
          </button>
          <button type="button" className="nav-item" aria-current={view === 'tasks' ? 'page' : undefined} onClick={() => onView('tasks')} title={newTasks ? '有新创建的任务' : undefined}>
            <ListChecks size={16} aria-hidden="true" />我的任务{newTasks && <span className="nav-badge" aria-hidden="true" />}
          </button>
          {admin && <>
            <span className="side-nav-label">管理</span>
            <button type="button" className="nav-item" aria-current={view === 'metadata' ? 'page' : undefined} onClick={() => onView('metadata')}>
              <Database size={16} aria-hidden="true" />任务元数据
            </button>
          </>}
        </nav>
        <div className="sidebar-footer">
          <HealthStatus health={health} busy={busy} onRecheck={onRecheck} />
          <FeedbackFooter configured={supportEmail} />
          <div className="account-wrap" ref={accountWrapRef}>
            {user ? (
              <>
                {menuOpen && (
                  <div className="account-popover" role="menu" aria-label="账户菜单">
                    <div className="account-popover-head">
                      <strong title={displayName}>{displayName}</strong>
                      <span title={user.email}>{user.email}</span>
                    </div>
                    <button
                      type="button"
                      role="menuitem"
                      className="account-popover-item"
                      onClick={() => { setMenuOpen(false); onLogout() }}
                      disabled={busy}
                    >
                      <LogOut size={15} aria-hidden="true" />
                      <span>{busy ? '正在退出…' : '退出登录'}</span>
                    </button>
                  </div>
                )}
                <div className="account">
                  <button
                    type="button"
                    className="account-trigger"
                    aria-expanded={menuOpen}
                    aria-haspopup="menu"
                    onClick={() => setMenuOpen(value => !value)}
                  >
                    <div className="account-avatar" aria-hidden="true">{displayName.slice(0, 1).toUpperCase()}</div>
                    <div className="account-details">
                      <strong title={displayName}>{displayName}</strong>
                      <span>{admin ? '管理员账户' : '个人账户'}</span>
                    </div>
                  </button>
                  <button
                    type="button"
                    className="icon-button"
                    onClick={() => { setMenuOpen(false); onOpenSettings() }}
                    disabled={busy}
                    aria-label="设置"
                    title="设置"
                  >
                    <Settings size={16} aria-hidden="true" />
                    <span className="logout-text">设置</span>
                  </button>
                </div>
              </>
            ) : (
              <button
                type="button"
                className="account-guest-button"
                onClick={onOpenAuth}
                disabled={busy}
              >
                <LogIn size={16} aria-hidden="true" />
                <span>{checkingSession ? '正在确认登录状态…' : '登录 / 注册'}</span>
              </button>
            )}
          </div>
        </div>
      </aside>
      <main className="main">{children}</main>
    </div>
  )
}
