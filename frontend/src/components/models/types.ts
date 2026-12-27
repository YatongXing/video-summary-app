import type { ModelProvider, ProviderProtocol } from '../../types/models'

export type InlineFeedback = { type: 'success' | 'warning' | 'error'; text: string }

export type ModelSaveStatus = 'idle' | 'saving' | 'saved'

export type DraftForm = {
  name: string
  protocol: ProviderProtocol
  base_url: string
  api_key: string
  supports_vision: boolean
  discovered_models: string[]
  selected_models: string[]
  manual_model: string
  model_filter: string
}

export function toDraft(p: ModelProvider): DraftForm {
  return {
    name: p.name,
    protocol: p.protocol ?? 'openai_compat',
    base_url: p.base_url ?? '',
    api_key: '',
    supports_vision: p.supports_vision ?? true,
    discovered_models: [...(p.discovered_models ?? [])],
    selected_models: [...(p.selected_models ?? [])],
    manual_model: '',
    model_filter: '',
  }
}

export function getProviderStatus(
  p: ModelProvider,
  tm: {
    statusEnabled: string
    statusDisabledByAdmin: string
    statusUnverified: string
    statusDraft: string
    statusDisabled: string
  },
): { label: string; className: string } {
  if (p.enabled) return { label: tm.statusEnabled, className: 'model-status is-enabled' }
  if (p.scope === 'global' && !p.global_enabled) {
    return { label: tm.statusDisabledByAdmin, className: 'model-status is-warn' }
  }
  if (p.can_edit && !p.verified) {
    return { label: p.base_url ? tm.statusUnverified : tm.statusDraft, className: 'model-status is-warn' }
  }
  return { label: tm.statusDisabled, className: 'model-status is-muted' }
}
