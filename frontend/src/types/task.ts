import type { NoteLanguage, NoteStyle } from './auth'

export type TaskStatus = 'QUEUED' | 'PROCESSING' | 'SUCCEEDED' | 'FAILED' | 'CANCELLED'
export type TaskStage = 'QUEUED' | 'DOWNLOADING' | 'PREPARING' | 'TRANSCRIBING' | 'SUMMARIZING' | 'COMPLETED'
export type SourceType = 'LOCAL' | 'URL'
export type EvidenceMode = 'FULL_MEDIA' | 'PLATFORM_SUBTITLES' | 'AUDIO_ONLY'

export type Quota = {
  credits: number | null
  unlimited: boolean
  recovery_seconds: number | null
}

export type Task = {
  id: string
  source_type?: SourceType
  source_platform?: string | null
  evidence_mode?: EvidenceMode
  status: string
  stage?: TaskStage | string
  filename: string | null
  submitted_at: string
  started_at: string | null
  finished_at: string | null
  retry_count: number
  cooldown_seconds: number
  retry_allowed: boolean
  retry_reason: string | null
  failure_category: string | null
  failure_code?: string | null
  refund_status: string
  output_language?: NoteLanguage
  note_style?: NoteStyle
  requested_model?: string | null
  requested_asr_model?: string | null
  asr_used?: boolean
  duration_seconds?: number | null
  queue_seconds?: number | null
  processing_seconds?: number | null
}

export type ImportedTask = {
  id: string
  status: 'QUEUED'
  stage?: string
  source_type: SourceType
  source_platform?: string | null
  filename: string
  duration_seconds?: number | null
  has_audio?: boolean
  combine_visual?: boolean
  output_language?: NoteLanguage
  note_style?: NoteStyle
}

export type AdminTaskRow = {
  id: string
  user_id: string
  source_type?: string
  source_platform?: string | null
  status: string
  stage?: string
  submitted_at: string
  started_at: string | null
  finished_at: string | null
  failure_category: string | null
  failure_code: string | null
  retry_count: number
  credits_available: number | null
  quota_unlimited: boolean
  queue_seconds?: number | null
  processing_seconds?: number | null
  retry_records?: unknown[]
  quota_events?: unknown[]
  model_calls?: unknown[]
}
