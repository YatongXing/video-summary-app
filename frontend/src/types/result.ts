import type { NoteLanguage, NoteStyle } from './auth'

export type SubtitleCue = {
  start_seconds: number
  end_seconds: number
  text: string
}

export type MarkdownResult = {
  format: 'markdown'
  language: NoteLanguage
  note_style: NoteStyle
  markdown: string
  evidence?: string
  subtitles: SubtitleCue[]
}

export type PlatformInfo = {
  id: string
  name: string
}

export type PublicConfig = {
  support_email?: string | null
  url_import_enabled?: boolean
  enabled_platforms?: PlatformInfo[]
  bilibili_import_enabled?: boolean
  youtube_import_enabled?: boolean
  supported_extensions?: string[]
  max_upload_bytes?: number
  turnstile_enabled?: boolean
  turnstile_site_key?: string
  email_verification_required?: boolean
  trial_credits_on_verify?: number
  trial_max_duration_seconds?: number
  trial_max_upload_bytes?: number
  presigned_upload_enabled?: boolean
  legacy_direct_upload_enabled?: boolean
}
