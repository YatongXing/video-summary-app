export type ModelCategory = 'video' | 'asr'
export type ProviderScope = 'global' | 'personal'
export type ProviderProtocol = 'openai_compat' | 'dashscope_filetrans'

export type ModelProvider = {
  id: string
  scope: ProviderScope
  category: ModelCategory
  name: string
  enabled: boolean
  global_enabled: boolean
  can_edit: boolean
  can_delete: boolean
  // Present for regular users on global shared providers:
  selected_model_count?: number
  // Present for editable providers (owner personal or admin global):
  protocol?: ProviderProtocol
  base_url?: string
  api_key_hint?: string
  has_api_key?: boolean
  supports_vision?: boolean
  discovered_models?: string[]
  selected_models?: string[]
  verified?: boolean
  verified_at?: string | null
  last_test_error?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export type ProviderCreatePayload = {
  scope?: ProviderScope
  category: ModelCategory
  name: string
  protocol?: ProviderProtocol
  base_url?: string
  api_key?: string
  supports_vision?: boolean
  discovered_models?: string[]
  selected_models?: string[]
}

export type ProviderUpdatePayload = {
  name?: string
  protocol?: ProviderProtocol
  base_url?: string
  api_key?: string
  supports_vision?: boolean
  discovered_models?: string[]
  selected_models?: string[]
}

export type ProviderTestResult = {
  ok: boolean
  error: string | null
  provider: ModelProvider
}

export type AvailableModelGroup = {
  provider_id: string
  provider_name: string
  scope: ProviderScope
  models: string[]
}

export type ModelSelectionRef = {
  provider_id: string
  model_id: string
}

export type AvailableModelsResponse = {
  video: {
    providers: AvailableModelGroup[]
    default: ModelSelectionRef | null
  }
  asr: {
    providers: AvailableModelGroup[]
    default: ModelSelectionRef | null
  }
}
