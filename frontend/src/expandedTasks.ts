const STORAGE_KEY_PREFIX = 'vsa_expanded_task_results:'

function storageKey(userId: string): string {
  return `${STORAGE_KEY_PREFIX}${userId}`
}

function normalizeTaskIds(taskIds: readonly string[]): string[] {
  const seen = new Set<string>()
  const next: string[] = []
  for (const id of taskIds) {
    if (typeof id === 'string' && id.length > 0 && !seen.has(id)) {
      seen.add(id)
      next.push(id)
    }
  }
  return next
}

export function readExpandedTaskIds(userId: string): string[] {
  if (!userId) return []
  try {
    const raw = window.localStorage.getItem(storageKey(userId))
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return normalizeTaskIds(parsed.filter((item): item is string => typeof item === 'string'))
  } catch {
    return []
  }
}

export function writeExpandedTaskIds(userId: string, taskIds: readonly string[]): string[] {
  const next = normalizeTaskIds(taskIds)
  if (!userId) return next
  try {
    if (next.length === 0) {
      window.localStorage.removeItem(storageKey(userId))
    } else {
      window.localStorage.setItem(storageKey(userId), JSON.stringify(next))
    }
  } catch {
    /* Ignore storage quota or private-mode failures. */
  }
  return next
}

export function clearExpandedTaskIds(userId: string): void {
  if (!userId) return
  try {
    window.localStorage.removeItem(storageKey(userId))
  } catch {
    /* Ignore storage quota or private-mode failures. */
  }
}
