import type { AccountUser, Session, ThemePreference, UILanguage } from '../types/auth'
import type { ImportedTask, Quota, Task } from '../types/task'
import type { SubtitleCue } from '../types/result'
import { NOTE_STYLE_LABELS, TASK_STATUS_LABELS } from './format'

export const validTaskId = (value: string) =>
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)

export function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || value === 'light' || value === 'gray' || value === 'black'
}

export function isUILanguage(value: unknown): value is UILanguage {
  return value === 'zh' || value === 'en'
}

export function isNoteLanguage(value: unknown): value is 'zh' | 'en' {
  return value === 'zh' || value === 'en'
}

export function isNoteStyle(value: unknown): value is keyof typeof NOTE_STYLE_LABELS {
  return typeof value === 'string' && value in NOTE_STYLE_LABELS
}

export function isAccountUser(value: unknown): value is AccountUser {
  if (!value || typeof value !== 'object') return false
  const user = value as Partial<AccountUser>
  return (
    typeof user.id === 'string'
    && typeof user.email === 'string'
    && typeof user.username === 'string'
    && typeof user.role === 'string'
    && isThemePreference(user.theme_preference)
    && isUILanguage(user.language_preference)
    && (user.email_verified === undefined || typeof user.email_verified === 'boolean')
    && (user.email_verified_at === undefined || user.email_verified_at === null || typeof user.email_verified_at === 'string')
    && (user.trial_credits === undefined || typeof user.trial_credits === 'number')
    && (user.paid_credits === undefined || typeof user.paid_credits === 'number')
  )
}

export function isSession(value: unknown): value is Session {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<Session>
  return isAccountUser(candidate.user) && typeof candidate.csrf_token === 'string' && Boolean(candidate.csrf_token)
}

export function validTask(value: unknown): value is Task {
  if (!value || typeof value !== 'object') return false
  const t = value as Partial<Task>
  return (
    typeof t.id === 'string'
    && typeof t.status === 'string'
    && t.status in TASK_STATUS_LABELS
    && typeof t.retry_count === 'number'
    && typeof t.retry_allowed === 'boolean'
    && typeof t.cooldown_seconds === 'number'
    && Number.isFinite(t.cooldown_seconds)
  )
}

export function validQuota(value: unknown): value is Quota {
  if (!value || typeof value !== 'object') return false
  const q = value as Partial<Quota>
  return (
    typeof q.unlimited === 'boolean'
    && (q.credits === null || typeof q.credits === 'number')
    && (q.recovery_seconds === null || (typeof q.recovery_seconds === 'number' && Number.isFinite(q.recovery_seconds)))
    && (q.trial_credits === undefined || typeof q.trial_credits === 'number')
    && (q.paid_credits === undefined || typeof q.paid_credits === 'number')
    && (q.email_verified === undefined || typeof q.email_verified === 'boolean')
  )
}

export function validImportedTask(value: unknown): value is ImportedTask {
  if (!value || typeof value !== 'object') return false
  const v = value as Partial<ImportedTask>
  return typeof v.id === 'string' && validTaskId(v.id) && v.status === 'QUEUED' && typeof v.filename === 'string'
}

export function validSubtitleCue(value: unknown): value is SubtitleCue {
  if (!value || typeof value !== 'object') return false
  const cue = value as Partial<SubtitleCue>
  return (
    typeof cue.start_seconds === 'number'
    && Number.isFinite(cue.start_seconds)
    && typeof cue.end_seconds === 'number'
    && Number.isFinite(cue.end_seconds)
    && typeof cue.text === 'string'
    && cue.text.trim().length > 0
  )
}
