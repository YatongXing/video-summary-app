import type { SignedOutAccount } from '../types/auth'

export const MAX_SIGNED_IN_ACCOUNTS = 3
export const SIGNED_OUT_STORAGE_KEY = 'vsa_signed_out_accounts'

function isSignedOutAccount(value: unknown): value is SignedOutAccount {
  if (!value || typeof value !== 'object') return false
  const c = value as Partial<SignedOutAccount>
  return typeof c.id === 'string' && typeof c.email === 'string' && typeof c.username === 'string' && typeof c.role === 'string'
}

export function readSignedOutAccounts(): SignedOutAccount[] {
  try {
    const raw = window.localStorage.getItem(SIGNED_OUT_STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed.filter(isSignedOutAccount) : []
  } catch {
    return []
  }
}

export function writeSignedOutAccounts(accounts: SignedOutAccount[]): SignedOutAccount[] {
  try {
    window.localStorage.setItem(SIGNED_OUT_STORAGE_KEY, JSON.stringify(accounts))
  } catch { /* ignore */ }
  return accounts
}

export function rememberSignedOutAccount(current: SignedOutAccount[], account: SignedOutAccount): SignedOutAccount[] {
  const email = account.email.trim().toLowerCase()
  const filtered = current.filter(item => item.id !== account.id && item.email.trim().toLowerCase() !== email)
  return writeSignedOutAccounts([{ ...account, email }, ...filtered])
}

export function forgetSignedOutAccount(current: SignedOutAccount[], idOrEmail: string): SignedOutAccount[] {
  const norm = idOrEmail.trim().toLowerCase()
  return writeSignedOutAccounts(current.filter(item => item.id !== idOrEmail && item.email.trim().toLowerCase() !== norm))
}
