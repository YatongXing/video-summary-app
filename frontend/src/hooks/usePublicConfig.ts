import { useEffect, useState } from 'react'
import { apiFetch } from '../api/client'
import type { PublicConfig } from '../types/result'
import { DEFAULT_MAX_UPLOAD_BYTES, DEFAULT_SUPPORTED_EXTENSIONS } from '../utils/format'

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

  const enabledPlatforms = Array.isArray(config.enabled_platforms) ? config.enabled_platforms : []
  const urlImportEnabled = Boolean(
    config.url_import_enabled ?? config.bilibili_import_enabled ?? config.youtube_import_enabled,
  )
  const supportedExtensions = Array.isArray(config.supported_extensions) && config.supported_extensions.length > 0
    ? config.supported_extensions
    : DEFAULT_SUPPORTED_EXTENSIONS
  const maxUploadBytes = typeof config.max_upload_bytes === 'number' && config.max_upload_bytes > 0
    ? config.max_upload_bytes
    : DEFAULT_MAX_UPLOAD_BYTES

  const turnstileSiteKey = typeof config.turnstile_site_key === 'string' ? config.turnstile_site_key.trim() : ''
  const turnstileEnabled = Boolean(config.turnstile_enabled && turnstileSiteKey)
  const emailVerificationRequired = Boolean(config.email_verification_required)
  const trialCreditsOnVerify = typeof config.trial_credits_on_verify === 'number' && config.trial_credits_on_verify >= 0
    ? config.trial_credits_on_verify
    : 0
  const trialMaxDurationSeconds = typeof config.trial_max_duration_seconds === 'number' && config.trial_max_duration_seconds > 0
    ? config.trial_max_duration_seconds
    : 900
  const trialMaxUploadBytes = typeof config.trial_max_upload_bytes === 'number' && config.trial_max_upload_bytes > 0
    ? config.trial_max_upload_bytes
    : 200_000_000
  const presignedUploadEnabled = Boolean(config.presigned_upload_enabled)
  const legacyDirectUploadEnabled = config.legacy_direct_upload_enabled !== false

  return {
    config,
    enabledPlatforms,
    urlImportEnabled,
    supportedExtensions,
    maxUploadBytes,
    supportEmail: config.support_email ?? null,
    turnstileEnabled,
    turnstileSiteKey,
    emailVerificationRequired,
    trialCreditsOnVerify,
    trialMaxDurationSeconds,
    trialMaxUploadBytes,
    presignedUploadEnabled,
    legacyDirectUploadEnabled,
  }
}
