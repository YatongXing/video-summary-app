export type ApiFetchOptions = {
  method?: string
  csrfToken?: string
  headers?: Record<string, string>
  body?: BodyInit
  signal?: AbortSignal
}

export function apiFetch(path: string, options: ApiFetchOptions = {}): Promise<Response> {
  const { method, csrfToken, headers, body, signal } = options
  const mergedHeaders: Record<string, string> = { ...headers }
  if (csrfToken) {
    mergedHeaders['X-CSRF-Token'] = csrfToken
  }
  return fetch(path, {
    ...(method ? { method } : {}),
    credentials: 'same-origin',
    cache: 'no-store',
    ...(Object.keys(mergedHeaders).length > 0 ? { headers: mergedHeaders } : {}),
    ...(body !== undefined ? { body } : {}),
    ...(signal ? { signal } : {}),
  })
}
