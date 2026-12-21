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
  default_model?: string
  available_models?: string[]
  default_asr_model?: string
  available_asr_models?: string[]
  url_import_enabled?: boolean
  enabled_platforms?: PlatformInfo[]
  bilibili_import_enabled?: boolean
  youtube_import_enabled?: boolean
  supported_extensions?: string[]
  max_upload_bytes?: number
}
