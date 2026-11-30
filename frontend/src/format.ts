export const QWEN_MODEL = 'qwen3.8-omni-flash'
export const DEEPSEEK_MODEL = 'deepseek-v4.1-flash'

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
