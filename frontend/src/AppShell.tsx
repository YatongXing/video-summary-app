import type { ReactNode } from 'react'
import { Database, ListChecks, LogOut, RefreshCw, Upload } from 'lucide-react'
import FeedbackFooter from './FeedbackFooter'

export type WorkspaceView = 'import' | 'tasks' | 'metadata'
export type Health = 'checking' | 'healthy' | 'unavailable'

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
  email, admin, view, onView, newTasks, busy, health, onRecheck, onLogout, supportEmail, children,
}: {
  email: string; admin: boolean; view: WorkspaceView; onView: (view: WorkspaceView) => void; newTasks: boolean
  busy: boolean; health: Health; onRecheck: () => void; onLogout: () => void; supportEmail: unknown; children: ReactNode
}) {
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
          <div className="account">
            <div className="account-avatar" aria-hidden="true">{email.slice(0, 1).toUpperCase()}</div>
            <div className="account-details"><strong title={email}>{email}</strong><span>{admin ? '管理员账户' : '个人账户'}</span></div>
            <button type="button" className="icon-button" onClick={onLogout} disabled={busy} aria-label="退出登录" title="退出登录">
              <LogOut size={16} aria-hidden="true" /><span className="logout-text">{busy ? '正在退出…' : '退出登录'}</span>
            </button>
          </div>
        </div>
      </aside>
      <main className="main">{children}</main>
    </div>
  )
}
