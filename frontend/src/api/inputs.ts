import type { NoteLanguage, NoteStyle } from '../types/auth'
import { apiFetch, parseJsonSafe } from './client'

export type TransferResult = { status: number; body: unknown }

export function uploadLocalVideo(
  file: File,
  params: {
    csrfToken: string
    model: string
    modelProviderId?: string
    defaultModel: string
    asrModel: string
    asrProviderId?: string
    defaultAsrModel: string
    outputLanguage: NoteLanguage
    noteStyle: NoteStyle
    extraPrompt: string
  },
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

export async function submitUrlImport(
  params: {
    csrfToken: string
    url: string
    combineVisual: boolean
    model: string
    modelProviderId?: string
    defaultModel: string
    asrModel: string
    asrProviderId?: string
    defaultAsrModel: string
    outputLanguage: NoteLanguage
    noteStyle: NoteStyle
    extraPrompt: string
  },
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
