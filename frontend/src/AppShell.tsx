import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ChevronDown, ChevronUp, Database, ListChecks, LogIn, LogOut, Plus, RefreshCw, Settings, Upload, User } from 'lucide-react'
import FeedbackFooter from './FeedbackFooter'
import { MAX_SIGNED_IN_ACCOUNTS } from './accounts'
import type { SignedInAccount, SignedOutAccount } from './accounts'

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
  signedInAccounts,
  signedOutAccounts,
  view,
  onView,
  newTasks,
  busy,
  health,
  onRecheck,
  onOpenAuth,
  onOpenSettings,
  onSwitchAccount,
  onLogoutAccount,
  onAddAccount,
  onSignInKnownAccount,
  onRemoveSignedOutAccount,
  onLogout,
  supportEmail,
  children,
}: {
  user: ShellUser | null
  checkingSession?: boolean
  signedInAccounts: SignedInAccount[]
  signedOutAccounts: SignedOutAccount[]
  view: WorkspaceView
  onView: (view: WorkspaceView) => void
  newTasks: boolean
  busy: boolean
  health: Health
  onRecheck: () => void
  onOpenAuth: () => void
  onOpenSettings: () => void
  onSwitchAccount: (userId: string) => void
  onLogoutAccount: (userId: string) => void
  onAddAccount: () => void
  onSignInKnownAccount: (email: string) => void
  onRemoveSignedOutAccount: (userId: string) => void
  onLogout: () => void
  supportEmail: unknown
  children: ReactNode
}) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [listExpanded, setListExpanded] = useState(true)
  const [menuNotice, setMenuNotice] = useState('')
  const accountWrapRef = useRef<HTMLDivElement>(null)
  const admin = user?.role === 'ADMIN'

  const otherSignedIn = signedInAccounts.filter(account => account.id !== user?.id)
  const visibleSignedOut = signedOutAccounts.filter(
    account => !signedInAccounts.some(
      signed => signed.id === account.id || signed.email.toLowerCase() === account.email.toLowerCase(),
    ),
  )
  const hasKnownAccounts = signedInAccounts.length > 0 || visibleSignedOut.length > 0
  const atAccountLimit = signedInAccounts.length >= MAX_SIGNED_IN_ACCOUNTS

  useEffect(() => {
    if (!menuOpen) setMenuNotice('')
  }, [menuOpen])

  useEffect(() => {
    if (!atAccountLimit) setMenuNotice('')
  }, [atAccountLimit])

  useEffect(() => {
    if (!hasKnownAccounts && !user) setMenuOpen(false)
  }, [hasKnownAccounts, user])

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

  function handleLimitAction(action: () => void) {
    if (atAccountLimit) {
      setMenuNotice(`最多同时登录 ${MAX_SIGNED_IN_ACCOUNTS} 个账户，请先退出其中一个账户。`)
      return
    }
    setMenuNotice('')
    setMenuOpen(false)
    action()
  }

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
            {menuOpen && (user || hasKnownAccounts) && (
              <div className="account-popover" role="dialog" aria-label="账户菜单">
                <div className="account-popover-current">
                  {user ? (
                    <>
                      <div className="account-avatar account-avatar-lg" aria-hidden="true">
                        {displayName.slice(0, 1).toUpperCase()}
                      </div>
                      <div className="account-popover-head">
                        <strong title={displayName}>{displayName}</strong>
                        <span title={user.email}>{user.email}</span>
                        <span className="account-role-pill">{admin ? '管理员账户' : '个人账户'}</span>
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="account-avatar account-avatar-lg account-avatar-muted" aria-hidden="true">
                        <User size={16} aria-hidden="true" />
                      </div>
                      <div className="account-popover-head">
                        <strong>未登录（访客）</strong>
                        <span>可切入已登录账户或重新登录</span>
                      </div>
                    </>
                  )}
                  <button
                    type="button"
                    className="account-collapse-btn"
                    aria-expanded={listExpanded}
                    aria-label={listExpanded ? '折叠账户列表' : '展开账户列表'}
                    onClick={() => setListExpanded(value => !value)}
                  >
                    {listExpanded ? <ChevronUp size={16} aria-hidden="true" /> : <ChevronDown size={16} aria-hidden="true" />}
                  </button>
                </div>

                {menuNotice && (
                  <p className="account-popover-notice" role="alert">{menuNotice}</p>
                )}

                {listExpanded && (otherSignedIn.length > 0 || visibleSignedOut.length > 0) && (
                  <div className="account-popover-list">
                    {otherSignedIn.map(account => {
                      const accountName = account.username || account.email
                      return (
                        <div key={account.id} className="account-list-row">
                          <button
                            type="button"
                            className="account-switch-btn"
                            disabled={busy}
                            onClick={() => { setMenuNotice(''); setMenuOpen(false); onSwitchAccount(account.id) }}
                          >
                            <span className="account-avatar" aria-hidden="true">{accountName.slice(0, 1).toUpperCase()}</span>
                            <span className="account-list-meta">
                              <strong title={accountName}>{accountName}</strong>
                              <span title={account.email}>{account.email}</span>
                            </span>
                          </button>
                          <button
                            type="button"
                            className="account-row-action"
                            disabled={busy}
                            aria-label={`退出 ${accountName}`}
                            onClick={() => { setMenuNotice(''); onLogoutAccount(account.id) }}
                          >
                            退出
                          </button>
                        </div>
                      )
                    })}

                    {visibleSignedOut.map(account => {
                      const accountName = account.username || account.email
                      return (
                        <div key={account.id} className="account-signedout-card">
                          <div className="account-signedout-head">
                            <span className="account-avatar account-avatar-muted" aria-hidden="true">{accountName.slice(0, 1).toUpperCase()}</span>
                            <span className="account-list-meta">
                              <strong title={accountName}>{accountName}</strong>
                              <span title={account.email}>{account.email}</span>
                            </span>
                            <span className="account-status-pill">已退出</span>
                          </div>
                          <div className="account-signedout-actions">
                            <button
                              type="button"
                              className="account-pill-btn account-pill-primary"
                              disabled={busy}
                              onClick={() => handleLimitAction(() => onSignInKnownAccount(account.email))}
                            >
                              登录
                            </button>
                            <button
                              type="button"
                              className="account-pill-btn"
                              disabled={busy}
                              onClick={() => { setMenuNotice(''); onRemoveSignedOutAccount(account.id) }}
                            >
                              移除
                            </button>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                )}

                <div className="account-popover-footer">
                  <button
                    type="button"
                    className="account-footer-action"
                    disabled={busy}
                    onClick={() => handleLimitAction(onAddAccount)}
                  >
                    <Plus size={15} aria-hidden="true" />
                    <span>添加其他账户</span>
                  </button>
                  {user && (
                    <button
                      type="button"
                      className="account-footer-action account-footer-logout"
                      onClick={() => { setMenuOpen(false); onLogout() }}
                      disabled={busy}
                    >
                      <LogOut size={15} aria-hidden="true" />
                      <span>{busy ? '正在退出…' : '退出登录'}</span>
                    </button>
                  )}
                </div>
              </div>
            )}

            {user ? (
              <div className="account">
                <button
                  type="button"
                  className="account-trigger"
                  aria-expanded={menuOpen}
                  aria-haspopup="dialog"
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
            ) : (
              <button
                type="button"
                className="account-guest-button"
                aria-expanded={hasKnownAccounts ? menuOpen : undefined}
                aria-haspopup={hasKnownAccounts ? 'dialog' : undefined}
                onClick={() => {
                  if (hasKnownAccounts) {
                    setMenuOpen(value => !value)
                  } else {
                    onOpenAuth()
                  }
                }}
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
