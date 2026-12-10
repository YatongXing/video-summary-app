import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Check, Palette, User, X } from 'lucide-react'
import { apiFetch } from './api'
import type { ThemePreference } from './theme'
import { systemDarkPreferred } from './theme'

export type SettingsTab = 'account' | 'appearance'

export type AccountUser = {
  id: string
  email: string
  username: string
  role: string
  theme_preference: ThemePreference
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
  onClose,
  onUserUpdated,
  onThemeChange,
  onAccountDeleted,
  onExpired,
}: {
  open: boolean
  user: AccountUser
  csrfToken: string
  themePreference: ThemePreference
  onClose: () => void
  onUserUpdated: (next: AccountUser) => void
  onThemeChange: (next: ThemePreference) => void
  onAccountDeleted: () => void
  onExpired: () => void
}) {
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
      setError('用户名长度需在 1 到 32 个字符之间。')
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
        setError(response.status === 422 ? '用户名格式无效，请检查后重试。' : '暂时无法更新用户名，请稍后重试。')
        return
      }
      const data = await response.json() as { user: AccountUser }
      onUserUpdated(data.user)
      closeEditor()
      setNotice('用户名已更新。')
    } catch {
      setError('无法连接服务，请稍后重试。')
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
        setError('当前密码不正确。')
        return
      }
      if (response.status === 409) {
        setError('该邮箱已被其他账户使用。')
        return
      }
      if (response.status === 429) {
        setError('尝试过于频繁，请稍后再试。')
        return
      }
      if (!response.ok) {
        setError('请检查邮箱格式后重试。')
        return
      }
      const data = await response.json() as { user: AccountUser }
      onUserUpdated(data.user)
      closeEditor()
      setNotice('邮箱已更新，下次登录请使用新邮箱。')
    } catch {
      setError('无法连接服务，请稍后重试。')
    } finally {
      setCurrentPassword('')
      setBusy(false)
    }
  }

  async function savePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    if (newPassword.length < 8 || newPassword.length > 128) {
      setError('新密码长度需在 8 到 128 个字符之间。')
      return
    }
    if (newPassword !== confirmPassword) {
      setError('两次输入的新密码不一致。')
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
        setError('当前密码不正确。')
        return
      }
      if (response.status === 429) {
        setError('尝试过于频繁，请稍后再试。')
        return
      }
      if (!response.ok) {
        setError('无法修改密码，请检查密码长度后重试。')
        return
      }
      closeEditor()
      setNotice('密码已修改，其他设备上的旧会话已退出，下次登录请使用新密码。')
    } catch {
      setError('无法连接服务，请稍后重试。')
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
        setError('当前密码不正确，无法删除账户。')
        return
      }
      if (response.status === 409) {
        if (body.code === 'LAST_ADMIN_PROTECTED') {
          setError('无法删除最后一个管理员账户。')
        } else if (body.code === 'ACTIVE_TASKS_EXIST') {
          setError('存在正在处理中的任务，请先取消或等待完成后再删除账户。')
        } else {
          setError('当前账户状态暂不允许删除。')
        }
        return
      }
      if (response.status === 429) {
        setError('尝试过于频繁，请稍后再试。')
        return
      }
      if (!response.ok) {
        setError('暂时无法删除账户，请稍后重试。')
        return
      }
      onAccountDeleted()
    } catch {
      setError('无法连接服务，请稍后重试。')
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

  const swatches: Array<{ id: 'light' | 'gray' | 'black'; label: string; className: string }> = [
    { id: 'light', label: '浅色（白）', className: 'theme-swatch-light' },
    { id: 'gray', label: '灰色', className: 'theme-swatch-gray' },
    { id: 'black', label: '深色（黑）', className: 'theme-swatch-black' },
  ]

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
          <span className="settings-sidebar-label">设置</span>
          <nav className="settings-nav" aria-label="设置目录">
            <button
              type="button"
              className="settings-nav-item"
              aria-current={tab === 'account' ? 'page' : undefined}
              onClick={() => { setTab('account'); setError(''); setNotice('') }}
            >
              <User size={16} aria-hidden="true" />账户
            </button>
            <button
              type="button"
              className="settings-nav-item"
              aria-current={tab === 'appearance' ? 'page' : undefined}
              onClick={() => { setTab('appearance'); setError(''); setNotice('') }}
            >
              <Palette size={16} aria-hidden="true" />外观
            </button>
          </nav>
        </aside>

        <div className="settings-detail">
          <header className="settings-detail-header">
            <h2 id="settings-modal-title">{tab === 'account' ? '账户' : '外观'}</h2>
            <button
              type="button"
              className="modal-close"
              onClick={onClose}
              disabled={busy}
              aria-label="关闭设置"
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
                  <h3 id="account-info-heading" className="settings-section-title">账户信息</h3>
                  <div className="settings-card">
                    <div className="settings-row">
                      <div className="settings-row-meta">
                        <span className="settings-row-label">用户名</span>
                        <span className="settings-row-value">{user.username}</span>
                      </div>
                      <div className="settings-row-actions">
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openEditor('username')}
                          disabled={busy}
                          aria-label="编辑用户名"
                        >
                          编辑
                        </button>
                      </div>
                    </div>
                    {editingField === 'username' && (
                      <form className="settings-inline-form" onSubmit={(event) => void saveUsername(event)}>
                        <div className="field field-last">
                          <label htmlFor="settings-username">新用户名</label>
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
                          <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>取消</button>
                          <button type="submit" className="primary" disabled={busy}>{busy ? '正在保存…' : '保存'}</button>
                        </div>
                      </form>
                    )}

                    <div className="settings-row">
                      <div className="settings-row-meta">
                        <span className="settings-row-label">邮箱</span>
                        <span className="settings-row-value">
                          <span>{revealEmail ? user.email : maskEmail(user.email)}</span>
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => setRevealEmail(value => !value)}
                          >
                            {revealEmail ? '隐藏' : '显示'}
                          </button>
                        </span>
                      </div>
                      <div className="settings-row-actions">
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openEditor('email')}
                          disabled={busy}
                          aria-label="编辑邮箱"
                        >
                          编辑
                        </button>
                      </div>
                    </div>
                    {editingField === 'email' && (
                      <form className="settings-inline-form" onSubmit={(event) => void saveEmail(event)}>
                        <div className="field">
                          <label htmlFor="settings-email">新邮箱</label>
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
                          <label htmlFor="settings-email-password">当前密码</label>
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
                          <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>取消</button>
                          <button type="submit" className="primary" disabled={busy}>{busy ? '正在保存…' : '保存'}</button>
                        </div>
                      </form>
                    )}
                  </div>
                </section>

                <hr className="settings-divider" />

                <section className="settings-section" aria-labelledby="password-security-heading">
                  <h3 id="password-security-heading" className="settings-section-title">密码与安全</h3>
                  <div className="settings-card">
                    <div className="settings-row">
                      <div className="settings-row-meta">
                        <span className="settings-row-label">账户密码</span>
                        <span className="settings-row-desc">修改密码后当前页面保持登录，其他设备上的旧会话将立即失效。</span>
                      </div>
                      <div className="settings-row-actions">
                        <button
                          type="button"
                          className="secondary"
                          onClick={() => openEditor('password')}
                          disabled={busy}
                        >
                          修改密码
                        </button>
                      </div>
                    </div>
                    {editingField === 'password' && (
                      <form className="settings-inline-form" onSubmit={(event) => void savePassword(event)}>
                        <div className="field">
                          <label htmlFor="settings-current-password">当前密码</label>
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
                          <label htmlFor="settings-new-password">新密码（至少 8 位）</label>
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
                          <label htmlFor="settings-confirm-password">确认新密码</label>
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
                          <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>取消</button>
                          <button type="submit" className="primary" disabled={busy}>{busy ? '正在保存…' : '保存新密码'}</button>
                        </div>
                      </form>
                    )}
                  </div>
                </section>

                <hr className="settings-divider" />

                <section className="settings-section" aria-labelledby="delete-account-heading">
                  <div className="settings-row" style={{ padding: 0, borderBottom: 0 }}>
                    <div className="settings-row-meta">
                      <h3 id="delete-account-heading" className="settings-section-title">删除账户</h3>
                      <span className="settings-row-desc">永久删除账户及所有任务、笔记和媒体文件，数据库不保留任何记录。</span>
                    </div>
                    <div className="settings-row-actions">
                      <button
                        type="button"
                        className="danger-button"
                        onClick={() => openEditor('delete')}
                        disabled={busy}
                      >
                        删除账户
                      </button>
                    </div>
                  </div>
                  {editingField === 'delete' && (
                    <form className="danger-confirm-box" onSubmit={(event) => void confirmDelete(event)}>
                      <p>此操作不可恢复。请输入当前密码确认永久删除该账户。</p>
                      <div className="field field-last">
                        <label htmlFor="settings-delete-password">当前密码</label>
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
                        <button type="button" className="secondary" onClick={closeEditor} disabled={busy}>取消</button>
                        <button type="submit" className="danger-button" disabled={busy}>
                          {busy ? '正在删除…' : '确认永久删除'}
                        </button>
                      </div>
                    </form>
                  )}
                </section>
              </>
            ) : (
              <section className="settings-section" aria-labelledby="appearance-theme-heading">
                <h3 id="appearance-theme-heading" className="settings-section-title">主题</h3>
                <div className="settings-card">
                  <div className="settings-row">
                    <div className="settings-row-meta">
                      <span className="settings-row-label">跟随系统</span>
                      <span className="settings-row-desc">自动匹配设备的浅色或深色模式（系统深色默认使用灰色主题）。</span>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-label="跟随系统"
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
                    <span className="settings-row-label">默认主题</span>
                    <div className="theme-swatches" role="group" aria-label="默认主题">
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
            )}
          </div>
        </div>
      </section>
    </div>
  )
}
