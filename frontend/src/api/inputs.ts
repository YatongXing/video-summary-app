import type { NoteLanguage, NoteStyle } from '../types/auth'
import { apiFetch, parseJsonSafe } from './client'

export type TransferResult = { status: number; body: unknown }

export type ImportParams = {
  csrfToken: string
  combineVisual: boolean
  model: string
  modelProviderId?: string
  asrModel: string
  asrProviderId?: string
  outputLanguage: NoteLanguage
  noteStyle: NoteStyle
  extraPrompt: string
}

export type PresignResponse = {
  intent_id: string
  upload_url: string
  method?: string
  headers?: Record<string, string>
  expires_at?: string
}

export function uploadLocalVideo(
  file: File,
  params: ImportParams,
  onProgress: (percent: number) => void,
  onHandle: (handle: { abort: () => void }) => void,
): Promise<TransferResult> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    onHandle(request)
    request.open('POST', '/api/inputs/upload')
    request.withCredentials = true
    request.setRequestHeader('Content-Type', 'application/octet-stream')
    request.setRequestHeader('X-Video-Filename', encodeURIComponent(file.name))
    request.setRequestHeader('X-Upload-Authorized', 'true')
    request.setRequestHeader('X-Combine-Visual', params.combineVisual ? 'true' : 'false')
    request.setRequestHeader('X-Note-Language', params.outputLanguage)
    request.setRequestHeader('X-Note-Style', params.noteStyle)
    if (params.extraPrompt) request.setRequestHeader('X-Note-Extra-Prompt', encodeURIComponent(params.extraPrompt))
    if (params.model) request.setRequestHeader('X-Video-Model', params.model)
    if (params.modelProviderId) request.setRequestHeader('X-Video-Model-Provider', params.modelProviderId)
    if (params.asrModel) request.setRequestHeader('X-ASR-Model', params.asrModel)
    if (params.asrProviderId) request.setRequestHeader('X-ASR-Model-Provider', params.asrProviderId)
    request.setRequestHeader('X-CSRF-Token', params.csrfToken)
    request.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(100, Math.floor((event.loaded / event.total) * 100)))
      }
    }
    request.onload = () => resolve({ status: request.status, body: parseJsonSafe(request.responseText) })
    request.onerror = () => reject(new Error('Network unavailable'))
    request.onabort = () => reject(new DOMException('Request stopped', 'AbortError'))
    request.send(file)
  })
}

function putFileToPresignedUrl(
  uploadUrl: string,
  method: string,
  headers: Record<string, string>,
  file: File,
  onProgress: (percent: number) => void,
  onHandle: (handle: { abort: () => void }) => void,
): Promise<{ status: number }> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    onHandle(request)
    request.open(method || 'PUT', uploadUrl)
    // IMPORTANT: never send credentials on presigned R2/S3 PUT requests (breaks CORS `*`).
    request.withCredentials = false
    for (const [key, value] of Object.entries(headers)) {
      if (typeof value === 'string' && value.length > 0) {
        request.setRequestHeader(key, value)
      }
    }
    request.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(99, Math.floor((event.loaded / event.total) * 100)))
      }
    }
    request.onload = () => resolve({ status: request.status })
    request.onerror = () => reject(new Error('Network unavailable'))
    request.onabort = () => reject(new DOMException('Request stopped', 'AbortError'))
    request.send(file)
  })
}

export async function uploadLocalVideoPresigned(
  file: File,
  params: ImportParams,
  onProgress: (percent: number) => void,
  onHandle: (handle: { abort: () => void }) => void,
): Promise<TransferResult> {
  const controller = new AbortController()
  let aborted = false
  let innerHandle: { abort: () => void } | null = null
  onHandle({
    abort: () => {
      aborted = true
      controller.abort()
      innerHandle?.abort()
    },
  })

  const presignResp = await apiFetch('/api/inputs/local/presign', {
    method: 'POST',
    csrfToken: params.csrfToken,
    signal: controller.signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      filename: file.name,
      declared_bytes: file.size,
      ...(file.type ? { content_type: file.type } : {}),
      rights_confirmed: true,
    }),
  })
  const presignBody: unknown = await presignResp.json().catch(() => null)
  if (!presignResp.ok) {
    return { status: presignResp.status, body: presignBody }
  }
  const presign = presignBody as Partial<PresignResponse> | null
  if (!presign || typeof presign.intent_id !== 'string' || typeof presign.upload_url !== 'string') {
    return { status: 502, body: { code: 'PRESIGN_INVALID_RESPONSE', detail: 'Invalid presign response' } }
  }

  if (aborted) throw new DOMException('Request stopped', 'AbortError')

  const putResult = await putFileToPresignedUrl(
    presign.upload_url,
    typeof presign.method === 'string' && presign.method ? presign.method : 'PUT',
    presign.headers && typeof presign.headers === 'object' ? presign.headers : {},
    file,
    onProgress,
    (handle) => {
      innerHandle = handle
      if (aborted) handle.abort()
    },
  )
  if (putResult.status < 200 || putResult.status >= 300) {
    return { status: putResult.status || 502, body: { code: 'OBJECT_UPLOAD_FAILED', detail: 'Direct upload failed' } }
  }

  onProgress(100)
  const completeResp = await apiFetch('/api/inputs/local/complete', {
    method: 'POST',
    csrfToken: params.csrfToken,
    signal: controller.signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      intent_id: presign.intent_id,
      combine_visual: params.combineVisual,
      output_language: params.outputLanguage,
      note_style: params.noteStyle,
      extra_prompt: params.extraPrompt,
      ...(params.model && { model: params.model }),
      ...(params.modelProviderId && { model_provider_id: params.modelProviderId }),
      ...(params.asrModel && { asr_model: params.asrModel }),
      ...(params.asrProviderId && { asr_provider_id: params.asrProviderId }),
    }),
  })
  return { status: completeResp.status, body: await completeResp.json().catch(() => null) }
}

export async function submitUrlImport(
  params: ImportParams & { url: string },
  signal?: AbortSignal,
): Promise<TransferResult> {
  const response = await apiFetch('/api/inputs/url', {
    method: 'POST',
    csrfToken: params.csrfToken,
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      url: params.url.trim(),
      rights_confirmed: true,
      output_language: params.outputLanguage,
      note_style: params.noteStyle,
      ...(params.extraPrompt && { extra_prompt: params.extraPrompt }),
      ...(params.combineVisual && { combine_visual: true }),
      ...(params.model && { model: params.model }),
      ...(params.modelProviderId && { model_provider_id: params.modelProviderId }),
      ...(params.asrModel && { asr_model: params.asrModel }),
      ...(params.asrProviderId && { asr_provider_id: params.asrProviderId }),
    }),
  })
  return { status: response.status, body: await response.json().catch(() => null) }
}
