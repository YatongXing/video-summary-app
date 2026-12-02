export const QWEN_MODEL = 'qwen3.8-omni-flash'
export const DEEPSEEK_MODEL = 'deepseek-v4.1-flash'

export type NoteLanguage = 'zh' | 'en'
export type NoteStyle = 'detailed' | 'minimal' | 'tutorial' | 'meeting_minutes'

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

export function formatDurationZh(value: number): string {
  const total = Math.max(0, Math.ceil(value))
  return `${Math.floor(total / 3600)} 小时 ${Math.floor((total % 3600) / 60)} 分 ${total % 60} 秒`
}

export function formatChapterStamp(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`
}

export function formatTimestampHMS(seconds: number): string {
  return new Date(Math.floor(seconds) * 1000).toISOString().slice(11, 19)
}
