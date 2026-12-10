export type ThemePreference = 'system' | 'light' | 'gray' | 'black'
export type ResolvedTheme = 'light' | 'gray' | 'black'

export const THEME_STORAGE_KEY = 'vsa_theme_preference'

export function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'light' || value === 'gray' || value === 'black'
}

export function readStoredTheme(): ThemePreference {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    return isThemePreference(raw) ? raw : 'system'
  } catch {
    return 'system'
  }
}

export function systemDarkPreferred(): boolean {
  try {
    return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-color-scheme: dark)').matches
  } catch {
    return false
  }
}

export function resolveTheme(preference: ThemePreference): ResolvedTheme {
  if (preference === 'system') {
    return systemDarkPreferred() ? 'gray' : 'light'
  }
  return preference
}

export function applyTheme(preference: ThemePreference, persist = true): ResolvedTheme {
  const resolved = resolveTheme(preference)
  if (typeof document !== 'undefined') {
    document.documentElement.dataset.theme = resolved
  }
  if (persist) {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, preference)
    } catch {
      /* Ignore storage quota or private-mode failures. */
    }
  }
  return resolved
}

export function subscribeSystemTheme(preference: ThemePreference, onChange: () => void): () => void {
  if (preference !== 'system' || typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return () => {}
  }
  const media = window.matchMedia('(prefers-color-scheme: dark)')
  const listener = () => onChange()
  media.addEventListener('change', listener)
  return () => media.removeEventListener('change', listener)
}
