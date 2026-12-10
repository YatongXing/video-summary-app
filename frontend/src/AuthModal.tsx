import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { X } from 'lucide-react'

export type AuthMode = 'login' | 'register'

export default function AuthModal({
  open,
  prefillEmail = '',
  busy,
  error,
  notice,
  onClose,
  onClearMessages,
  onSubmitLogin,
  onSubmitRegister,
}: {
  open: boolean
  prefillEmail?: string
  busy: boolean
  error: string
  notice: string
  onClose: () => void
  onClearMessages: () => void
  onSubmitLogin: (email: string, password: string) => Promise<void>
  onSubmitRegister: (email: string, password: string, username: string) => Promise<void>
}) {
  const [mode, setMode] = useState<AuthMode>('login')
  const [email, setEmail] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')

  useEffect(() => {
    if (!open) {
      setMode('login')
      setEmail('')
      setUsername('')
      setPassword('')
      return
    }
    if (prefillEmail) {
      setMode('login')
      setEmail(prefillEmail)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, prefillEmail, busy, onClose])

  if (!open) return null

  function switchMode(next: AuthMode) {
    setMode(next)
    setPassword('')
    onClearMessages()
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    if (mode === 'login') {
      await onSubmitLogin(email, password)
    } else {
      await onSubmitRegister(email, password, username)
    }
    setPassword('')
  }

  return (
    <div
      className="modal-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onClose()
      }}
    >
      <section
        className="modal-card auth-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="auth-modal-title"
      >
        <div className="modal-header">
          <h2 id="auth-modal-title">{mode === 'register' ? '创建你的账户' : '登录你的工作区'}</h2>
          <button
            type="button"
            className="modal-close"
            onClick={onClose}
            disabled={busy}
            aria-label="关闭登录窗口"
          >
            <X size={18} aria-hidden="true" />
          </button>
        </div>
        <p className="intro">
          {mode === 'register' ? '用邮箱注册，即可私密地管理你的视频与笔记。' : '用邮箱和密码登录，继续整理你的视频笔记。'}
        </p>
        {error && <p className="message error" role="alert">{error}</p>}
        {notice && <p className="message notice" role="status">{notice}</p>}
        <div className="mode-switch" aria-label="账户操作">
          <button type="button" aria-pressed={mode === 'login'} onClick={() => switchMode('login')} disabled={busy}>
            登录
          </button>
          <button type="button" aria-pressed={mode === 'register'} onClick={() => switchMode('register')} disabled={busy}>
            注册账户
          </button>
        </div>
        <form onSubmit={(event) => void handleSubmit(event)} aria-busy={busy}>
          <div className="field">
            <label htmlFor="auth-email">邮箱</label>
            <input
              id="auth-email"
              name="email"
              type="email"
              autoComplete="email"
              placeholder="you@example.com"
              required
              maxLength={254}
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              disabled={busy}
            />
          </div>
          {mode === 'register' && (
            <div className="field">
              <label htmlFor="auth-username">用户名（选填）</label>
              <input
                id="auth-username"
                name="username"
                type="text"
                autoComplete="nickname"
                maxLength={32}
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                disabled={busy}
              />
            </div>
          )}
          <div className="field">
            <label htmlFor="auth-password">密码</label>
            <input
              id="auth-password"
              name="password"
              type="password"
              autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
              required
              minLength={mode === 'register' ? 8 : 1}
              maxLength={128}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={busy}
            />
          </div>
          <button className="primary" type="submit" disabled={busy}>
            {busy ? '正在处理…' : mode === 'register' ? '创建个人账户' : '登录'}
          </button>
        </form>
      </section>
    </div>
  )
}
