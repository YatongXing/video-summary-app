const STORAGE_KEY_PREFIX = 'vsa_expanded_task_results:'

function normalizeIds(ids: readonly string[]): string[] {
  return [...new Set(ids.filter(id => typeof id === 'string' && id.length > 0))]
}

export function readExpandedTaskIds(userId: string): string[] {
  if (!userId) return []
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY_PREFIX + userId)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed) ? normalizeIds(parsed.filter((item): item is string => typeof item === 'string')) : []
  } catch {
    return []
  }
}

export function writeExpandedTaskIds(userId: string, ids: readonly string[]): string[] {
  const next = normalizeIds(ids)
  if (!userId) return next
  try {
    if (next.length === 0) window.localStorage.removeItem(STORAGE_KEY_PREFIX + userId)
    else window.localStorage.setItem(STORAGE_KEY_PREFIX + userId, JSON.stringify(next))
  } catch { /* ignore */ }
  return next
}

export function clearExpandedTaskIds(userId: string): void {
  if (!userId) return
  try {
    window.localStorage.removeItem(STORAGE_KEY_PREFIX + userId)
  } catch { /* ignore */ }
}
