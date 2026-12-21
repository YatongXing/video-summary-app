import { useEffect, useState } from 'react'
import { apiFetch } from '../api/client'
import type { PublicConfig } from '../types/result'
import {
  DEFAULT_ASR_MODEL,
  DEFAULT_MAX_UPLOAD_BYTES,
  DEFAULT_SUPPORTED_EXTENSIONS,
  QWEN_MODEL,
} from '../utils/format'

export function usePublicConfig() {
  const [config, setConfig] = useState<PublicConfig>({})

  useEffect(() => {
    const controller = new AbortController()
    void (async () => {
      try {
        const response = await apiFetch('/api/config/public', { signal: controller.signal })
        if (!response.ok) return
        const value: unknown = await response.json()
        if (!controller.signal.aborted && value && typeof value === 'object') {
          setConfig(value as PublicConfig)
        }
      } catch { /* fall back to defaults */ }
    })()
    return () => controller.abort()
  }, [])

  const availableModels = Array.isArray(config.available_models) && config.available_models.length > 0
    ? config.available_models.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : [QWEN_MODEL]
  const defaultModel = typeof config.default_model === 'string' && availableModels.includes(config.default_model)
    ? config.default_model
    : availableModels[0]

  const availableAsrModels = Array.isArray(config.available_asr_models) && config.available_asr_models.length > 0
    ? config.available_asr_models.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : [DEFAULT_ASR_MODEL]
  const defaultAsrModel = typeof config.default_asr_model === 'string' && availableAsrModels.includes(config.default_asr_model)
    ? config.default_asr_model
    : availableAsrModels[0]

  const enabledPlatforms = Array.isArray(config.enabled_platforms) ? config.enabled_platforms : []
  const urlImportEnabled = Boolean(
    config.url_import_enabled ?? config.bilibili_import_enabled ?? config.youtube_import_enabled
  )
  const supportedExtensions = Array.isArray(config.supported_extensions) && config.supported_extensions.length > 0
    ? config.supported_extensions
    : DEFAULT_SUPPORTED_EXTENSIONS
  const maxUploadBytes = typeof config.max_upload_bytes === 'number' && config.max_upload_bytes > 0
    ? config.max_upload_bytes
    : DEFAULT_MAX_UPLOAD_BYTES

  return {
    config,
    availableModels,
    defaultModel,
    availableAsrModels,
    defaultAsrModel,
    enabledPlatforms,
    urlImportEnabled,
    supportedExtensions,
    maxUploadBytes,
    supportEmail: config.support_email ?? null,
  }
}
