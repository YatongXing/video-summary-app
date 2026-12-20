export type ApiFetchOptions = {
  method?: string
  csrfToken?: string
  headers?: Record<string, string>
  body?: BodyInit
  signal?: AbortSignal
}

export type ApiErrorBody = {
  code?: string
  detail?: string
}

export function apiFetch(path: string, options: ApiFetchOptions = {}): Promise<Response> {
  const { method, csrfToken, headers, body, signal } = options
  const mergedHeaders: Record<string, string> = { ...headers }
  if (csrfToken) mergedHeaders['X-CSRF-Token'] = csrfToken
  return fetch(path, {
    ...(method ? { method } : {}),
    credentials: 'same-origin',
    cache: 'no-store',
    ...(Object.keys(mergedHeaders).length > 0 ? { headers: mergedHeaders } : {}),
    ...(body !== undefined ? { body } : {}),
    ...(signal ? { signal } : {}),
  })
}

export async function readApiError(response: Response): Promise<ApiErrorBody> {
  try {
    const data: unknown = await response.json()
    if (data && typeof data === 'object') {
      const record = data as Record<string, unknown>
      return {
        code: typeof record.code === 'string' ? record.code : undefined,
        detail: typeof record.detail === 'string' ? record.detail : undefined,
      }
    }
  } catch { /* ignore */ }
  return {}
}

export function parseJsonSafe(text: string): unknown {
  try {
    return JSON.parse(text) as unknown
  } catch {
    return null
  }
}
