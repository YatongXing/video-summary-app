import type { NoteLanguage, NoteStyle } from './auth'

export type TaskStatus = 'QUEUED' | 'PROCESSING' | 'SUCCEEDED' | 'FAILED' | 'CANCELLED'
export type TaskStage = 'QUEUED' | 'DOWNLOADING' | 'PREPARING' | 'TRANSCRIBING' | 'SUMMARIZING' | 'COMPLETED'
export type SourceType = 'LOCAL' | 'URL'
export type EvidenceMode = 'FULL_MEDIA' | 'PLATFORM_SUBTITLES' | 'AUDIO_ONLY'

export type BillingBucket = 'NONE' | 'TRIAL' | 'PAID'

export type Quota = {
  credits: number | null
  unlimited: boolean
  recovery_seconds: number | null
  trial_credits?: number
  paid_credits?: number
  email_verified?: boolean
}

export type Task = {
  id: string
  source_type?: SourceType
  source_platform?: string | null
  evidence_mode?: EvidenceMode
  combine_visual?: boolean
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
  billing_bucket?: BillingBucket | string
  billing_amount?: number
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
  trial_credits?: number
  paid_credits?: number
  billing_bucket?: BillingBucket | string
  billing_amount?: number
  queue_seconds?: number | null
  processing_seconds?: number | null
  quota_events?: unknown[]
  credit_events?: unknown[]
  model_calls?: unknown[]
}

export type CreditLedgerEntry = {
  id: string
  task_id: string | null
  event_type: string
  delta: number
  bucket: 'TRIAL' | 'PAID' | string
  meta?: Record<string, unknown>
  created_at: string | null
}

export type AccountCreditsResponse = {
  trial_credits: number
  paid_credits: number
  email_verified: boolean
  trial_max_duration_seconds?: number
  ledger: CreditLedgerEntry[]
  total?: number
  limit: number
  offset: number
}

export type RedeemResponse = {
  credits_granted: number
  paid_credits: number
  trial_credits: number
  code_prefix: string
}

export type AdminCodeRow = {
  id: string
  code?: string
  code_prefix: string
  credits: number
  max_uses: number
  used_count: number
  expires_at: string | null
  disabled_at: string | null
  note: string
  created_by_user_id?: string | null
  created_at: string | null
}

export type AdminCodeListResponse = {
  codes: AdminCodeRow[]
  total: number
  limit: number
  offset: number
}

export type AdminUserRow = {
  id: string
  email: string
  username: string
  role: string
  email_verified: boolean
  trial_credits: number
  paid_credits: number
  disabled_at: string | null
  created_at: string | null
}

export type AdminUserListResponse = {
  users: AdminUserRow[]
  total: number
  limit: number
  offset: number
}

export type AdminGrantResponse = {
  user_id: string
  email: string
  bucket: 'PAID' | 'TRIAL'
  delta: number
  trial_credits: number
  paid_credits: number
  event_key: string
  applied: boolean
}
