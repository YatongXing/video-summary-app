import { apiFetch, readApiError } from './client'
import type {
  AvailableModelsResponse,
  ModelProvider,
  ProviderCreatePayload,
  ProviderTestResult,
  ProviderUpdatePayload,
} from '../types/models'

export type ModelApiResult<T> =
  | { ok: true; data: T }
  | { ok: false; status: number; code?: string; detail?: string }

async function parseResult<T>(response: Response): Promise<ModelApiResult<T>> {
  if (!response.ok) {
    const err = await readApiError(response)
    return { ok: false, status: response.status, code: err.code, detail: err.detail }
  }
  if (response.status === 204) {
    return { ok: true, data: undefined as T }
  }
  const data = (await response.json()) as T
  return { ok: true, data }
}

export async function listProviders(signal?: AbortSignal): Promise<ModelApiResult<{ providers: ModelProvider[] }>> {
  const res = await apiFetch('/api/models/providers', { signal })
  return parseResult(res)
}

export async function createProvider(
  csrfToken: string,
  payload: ProviderCreatePayload,
): Promise<ModelApiResult<ModelProvider>> {
  const res = await apiFetch('/api/models/providers', {
    method: 'POST',
    csrfToken,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return parseResult(res)
}

export async function updateProvider(
  csrfToken: string,
  providerId: string,
  payload: ProviderUpdatePayload,
): Promise<ModelApiResult<ModelProvider>> {
  const res = await apiFetch(`/api/models/providers/${encodeURIComponent(providerId)}`, {
    method: 'PATCH',
    csrfToken,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return parseResult(res)
}

export async function toggleProvider(
  csrfToken: string,
  providerId: string,
  enabled: boolean,
): Promise<ModelApiResult<ModelProvider>> {
  const res = await apiFetch(`/api/models/providers/${encodeURIComponent(providerId)}/toggle`, {
    method: 'POST',
    csrfToken,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  })
  return parseResult(res)
}

export async function testProvider(
  csrfToken: string,
  providerId: string,
  payload?: ProviderUpdatePayload,
): Promise<ModelApiResult<ProviderTestResult>> {
  const res = await apiFetch(`/api/models/providers/${encodeURIComponent(providerId)}/test`, {
    method: 'POST',
    csrfToken,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  })
  return parseResult(res)
}

export async function deleteProvider(
  csrfToken: string,
  providerId: string,
): Promise<ModelApiResult<void>> {
  const res = await apiFetch(`/api/models/providers/${encodeURIComponent(providerId)}`, {
    method: 'DELETE',
    csrfToken,
  })
  return parseResult(res)
}

export async function fetchAvailableModels(signal?: AbortSignal): Promise<ModelApiResult<AvailableModelsResponse>> {
  const res = await apiFetch('/api/models/available', { signal })
  return parseResult(res)
}
