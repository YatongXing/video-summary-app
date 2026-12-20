export type ThemePreference = 'system' | 'light' | 'gray' | 'black'
export type ResolvedTheme = 'light' | 'gray' | 'black'
export type UILanguage = 'zh' | 'en'
export type NoteLanguage = 'zh' | 'en'
export type NoteStyle = 'detailed' | 'minimal' | 'tutorial' | 'meeting_minutes'

export type AccountUser = {
  id: string
  email: string
  username: string
  role: string
  theme_preference: ThemePreference
  language_preference: UILanguage
}

export type Session = {
  user: AccountUser
  csrf_token: string
}

export type SignedInAccount = AccountUser & { active: boolean }
export type SignedOutAccount = {
  id: string
  email: string
  username: string
  role: string
}

export type AuthMode = 'login' | 'register'
export type WorkspaceView = 'import' | 'tasks' | 'models' | 'metadata'
export type Health = 'checking' | 'healthy' | 'unavailable'
