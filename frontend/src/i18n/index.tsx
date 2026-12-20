import { createContext, useContext } from 'react'
import type { ReactNode } from 'react'
import type { UILanguage } from '../types/auth'
import { isUILanguage } from '../utils/validation'
import { enMessages } from './en'
import { zhMessages } from './zh'

export const LANGUAGE_STORAGE_KEY = 'vsa_language_preference'
export const MESSAGES = { zh: zhMessages, en: enMessages } as const
export type Messages = (typeof MESSAGES)['zh'] | (typeof MESSAGES)['en']

export function readStoredLanguage(): UILanguage {
  try {
    const raw = window.localStorage.getItem(LANGUAGE_STORAGE_KEY)
    return isUILanguage(raw) ? raw : 'zh'
  } catch {
    return 'zh'
  }
}

export function applyLanguage(language: UILanguage, persist = true): UILanguage {
  if (typeof document !== 'undefined') {
    document.documentElement.lang = language === 'en' ? 'en' : 'zh-CN'
  }
  if (persist) {
    try {
      window.localStorage.setItem(LANGUAGE_STORAGE_KEY, language)
    } catch { /* ignore */ }
  }
  return language
}

type I18nContextValue = {
  language: UILanguage
  locale: 'zh-CN' | 'en-US'
  t: Messages
}

const I18nContext = createContext<I18nContextValue>({
  language: 'zh',
  locale: 'zh-CN',
  t: MESSAGES.zh,
})

export function I18nProvider({ language, children }: { language: UILanguage; children: ReactNode }) {
  const value: I18nContextValue = {
    language,
    locale: language === 'en' ? 'en-US' : 'zh-CN',
    t: MESSAGES[language],
  }
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
}

export function useI18n(): I18nContextValue {
  return useContext(I18nContext)
}
