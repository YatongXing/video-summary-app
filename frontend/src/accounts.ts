import type { AccountUser } from './SettingsModal'

export const MAX_SIGNED_IN_ACCOUNTS = 3
export const SIGNED_OUT_STORAGE_KEY = 'vsa_signed_out_accounts'

export type SignedInAccount = AccountUser & { active: boolean }
export type SignedOutAccount = {
  id: string
  email: string
  username: string
  role: string
}

function isSignedOutAccount(value: unknown): value is SignedOutAccount {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<SignedOutAccount>
  return (
    typeof candidate.id === 'string'
    && typeof candidate.email === 'string'
    && typeof candidate.username === 'string'
    && typeof candidate.role === 'string'
  )
}

export function readSignedOutAccounts(): SignedOutAccount[] {
  try {
    const raw = window.localStorage.getItem(SIGNED_OUT_STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed.filter(isSignedOutAccount)
  } catch {
    return []
  }
}

export function writeSignedOutAccounts(accounts: SignedOutAccount[]): SignedOutAccount[] {
  try {
    window.localStorage.setItem(SIGNED_OUT_STORAGE_KEY, JSON.stringify(accounts))
  } catch {
    /* Ignore storage quota or private-mode failures. */
  }
  return accounts
}

export function rememberSignedOutAccount(
  current: SignedOutAccount[],
  account: SignedOutAccount,
): SignedOutAccount[] {
  const normalizedEmail = account.email.trim().toLowerCase()
  const filtered = current.filter(
    item => item.id !== account.id && item.email.trim().toLowerCase() !== normalizedEmail,
  )
  return writeSignedOutAccounts([{ ...account, email: normalizedEmail }, ...filtered])
}

export function forgetSignedOutAccount(
  current: SignedOutAccount[],
  idOrEmail: string,
): SignedOutAccount[] {
  const normalized = idOrEmail.trim().toLowerCase()
  const next = current.filter(
    item => item.id !== idOrEmail && item.email.trim().toLowerCase() !== normalized,
  )
  return writeSignedOutAccounts(next)
}
