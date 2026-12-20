import type { NoteLanguage, NoteStyle, UILanguage } from '../types/auth'

export const QWEN_MODEL = 'qwen3.8-omni-flash'
export const QWEN_FLASH_MODEL = 'qwen3.8-flash'
export const DEEPSEEK_MODEL = 'deepseek-v4.1-flash-1214'
export const LEGACY_DEEPSEEK_MODEL = 'deepseek-v4.1-flash'
export const DEFAULT_ASR_MODEL = 'qwen-audio-3.1-asr-flash-filetrans'
export const DEFAULT_SUPPORTED_EXTENSIONS = ['.mp4', '.mov', '.mkv', '.webm', '.avi', '.flv', '.ts', '.m4v']
export const DEFAULT_MAX_UPLOAD_BYTES = 2_000_000_000

export const MODEL_DISPLAY_NAMES: Record<string, string> = {
  [QWEN_MODEL]: 'Qwen3.8-Omni-Flash',
  [QWEN_FLASH_MODEL]: 'Qwen3.8-Flash',
  [DEEPSEEK_MODEL]: 'DeepSeek-V4.1-Flash-1214',
  [LEGACY_DEEPSEEK_MODEL]: 'DeepSeek-V4.1-Flash',
  'qwen-audio-3.1-asr-flash-filetrans': 'Qwen-Audio-3.1-ASR',
  'qwen-audio-3.0-asr-flash-filetrans': 'Qwen-Audio-3.0-ASR',
  'fun-asr': 'Fun-ASR',
  'fun-asr-flash-2026-06-15': 'Fun-ASR-Flash',
}

export function formatModelName(modelId: string | null | undefined, language: UILanguage = 'zh'): string {
  if (!modelId) return language === 'en' ? 'The model' : '所选模型'
  return MODEL_DISPLAY_NAMES[modelId] ?? modelId
}

export const NOTE_LANGUAGE_LABELS: Record<NoteLanguage, string> = {
  zh: '中文',
  en: 'English',
}

export const NOTE_STYLE_LABELS: Record<NoteStyle, string> = {
  detailed: '详细解析',
  minimal: '精简速览',
  tutorial: '教程步骤',
  meeting_minutes: '会议纪要',
}

export const TASK_STATUS_LABELS: Record<string, string> = {
  QUEUED: '排队中',
  PROCESSING: '处理中',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
}

export function formatDuration(value: number, language: UILanguage = 'zh'): string {
  const total = Math.max(0, Math.ceil(value))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  return language === 'en' ? `${h}h ${m}m ${s}s` : `${h} 小时 ${m} 分 ${s} 秒`
}

export function formatTimestampHMS(seconds: number): string {
  return new Date(Math.floor(seconds) * 1000).toISOString().slice(11, 19)
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${Math.round(bytes)} B`
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let unitIndex = 0
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024
    unitIndex += 1
  }
  return `${value.toFixed(1)} ${units[unitIndex]}`
}

export function maskEmail(email: string): string {
  const at = email.indexOf('@')
  if (at <= 0) return email
  const local = email.slice(0, at)
  const domain = email.slice(at)
  const prefix = local.slice(0, Math.min(2, local.length))
  return `${prefix}****${domain}`
}
