import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, Cpu, Plus, RefreshCw, ShieldCheck, Trash2 } from 'lucide-react'
import {
  createProvider,
  deleteProvider,
  listProviders,
  testProvider,
  toggleProvider,
  updateProvider,
} from '../api/models'
import { useI18n } from '../i18n'
import type { ModelCategory, ModelProvider, ProviderProtocol } from '../types/models'

const MODEL_ID_REGEX = /^[A-Za-z0-9_.:/-]{1,128}$/

type InlineFeedback = { type: 'success' | 'error'; text: string }

type DraftForm = {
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

function toDraft(p: ModelProvider): DraftForm {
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

export default function ModelsPanel({
  csrfToken,
  onExpired,
  onModelsChanged,
}: {
  csrfToken: string
  onExpired: () => void
  onModelsChanged?: () => void
}) {
  const { t } = useI18n()
  const tm = t.settings.models

  const [providers, setProviders] = useState<ModelProvider[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [busy, setBusy] = useState(false)
  const [testingId, setTestingId] = useState<string | null>(null)

  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [drafts, setDrafts] = useState<Record<string, DraftForm>>({})

  const [configFeedback, setConfigFeedback] = useState<InlineFeedback | null>(null)
  const [modelsFeedback, setModelsFeedback] = useState<InlineFeedback | null>(null)
  const [createFeedback, setCreateFeedback] = useState<InlineFeedback | null>(null)

  const [newCategory, setNewCategory] = useState<ModelCategory>('video')
  const [newName, setNewName] = useState('')
  const [newProtocol, setNewProtocol] = useState<ProviderProtocol>('openai_compat')
  const [newBaseUrl, setNewBaseUrl] = useState('')
  const [newApiKey, setNewApiKey] = useState('')
  const [newSupportsVision, setNewSupportsVision] = useState(true)

  const syncProvider = useCallback((updated: ModelProvider) => {
    setProviders(curr => curr.map(item => (item.id === updated.id ? updated : item)))
    setDrafts(curr => ({ ...curr, [updated.id]: toDraft(updated) }))
  }, [])

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const res = await listProviders(signal)
      if (signal?.aborted) return
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return }
        setLoadError(res.detail || tm.loadFailed)
        return
      }
      const list = Array.isArray(res.data.providers) ? res.data.providers : []
      setProviders(list)
      setLoadError('')
      setDrafts(prev => {
        const next: Record<string, DraftForm> = {}
        for (const p of list) {
          if (p.can_edit) next[p.id] = prev[p.id] ?? toDraft(p)
        }
        return next
      })
      setSelectedId(curr => (curr && list.some(p => p.id === curr) ? curr : (list[0]?.id ?? null)))
    } catch {
      if (!signal?.aborted) setLoadError(tm.loadFailed)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [onExpired, tm.loadFailed])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  function selectProvider(id: string) {
    setCreating(false)
    setSelectedId(id)
    setConfigFeedback(null)
    setModelsFeedback(null)
    setCreateFeedback(null)
    const found = providers.find(p => p.id === id)
    if (found && found.can_edit) {
      setDrafts(curr => (curr[id] ? curr : { ...curr, [id]: toDraft(found) }))
    }
  }

  function startCreate() {
    setCreating(true)
    setConfigFeedback(null)
    setModelsFeedback(null)
    setCreateFeedback(null)
  }

  function updateDraft(id: string, patch: Partial<DraftForm>) {
    setDrafts(curr => {
      const existing = curr[id]
      if (!existing) return curr
      return { ...curr, [id]: { ...existing, ...patch } }
    })
  }

  async function handleCreate() {
    setCreateFeedback(null)
    const trimmedName = newName.trim()
    if (!trimmedName) {
      setCreateFeedback({ type: 'error', text: tm.namePlaceholder })
      return
    }
    setBusy(true)
    try {
      const res = await createProvider(csrfToken, {
        category: newCategory,
        name: trimmedName,
        protocol: newCategory === 'asr' ? newProtocol : 'openai_compat',
        base_url: newBaseUrl.trim(),
        ...(newApiKey.trim() ? { api_key: newApiKey.trim() } : {}),
        supports_vision: newCategory === 'video' ? newSupportsVision : false,
      })
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return }
        setCreateFeedback({ type: 'error', text: res.detail || tm.genericError })
        return
      }
      const created = res.data
      setProviders(curr => [...curr, created])
      setDrafts(curr => ({ ...curr, [created.id]: toDraft(created) }))
      setCreating(false)
      setSelectedId(created.id)
      setNewName('')
      setNewBaseUrl('')
      setNewApiKey('')
      setNewProtocol('openai_compat')
      setNewSupportsVision(true)
      setConfigFeedback({ type: 'success', text: tm.createSuccess })
      setModelsFeedback(null)
    } catch {
      setCreateFeedback({ type: 'error', text: tm.genericError })
    } finally {
      setBusy(false)
    }
  }

  async function handleToggle(provider: ModelProvider) {
    if (busy || testingId !== null) return
    setConfigFeedback(null)
    setBusy(true)
    try {
      const res = await toggleProvider(csrfToken, provider.id, !provider.enabled)
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return }
        setCreating(false)
        setSelectedId(provider.id)
        const msg = res.code === 'PROVIDER_DISABLED_BY_ADMIN'
          ? tm.disabledByAdmin
          : (res.detail || tm.toggleFailed)
        setConfigFeedback({ type: 'error', text: msg })
        return
      }
      syncProvider(res.data)
      if (selectedId === provider.id) {
        setConfigFeedback({
          type: 'success',
          text: res.data.enabled ? tm.statusEnabled : tm.statusDisabled,
        })
      }
      onModelsChanged?.()
    } catch {
      setCreating(false)
      setSelectedId(provider.id)
      setConfigFeedback({ type: 'error', text: tm.genericError })
    } finally {
      setBusy(false)
    }
  }

  async function handleSave(provider: ModelProvider) {
    const draft = drafts[provider.id]
    if (!draft) return
    setConfigFeedback(null)
    setBusy(true)
    try {
      const res = await updateProvider(csrfToken, provider.id, {
        name: draft.name.trim() || provider.name,
        protocol: provider.category === 'asr' ? draft.protocol : 'openai_compat',
        base_url: draft.base_url.trim(),
        ...(draft.api_key.trim() ? { api_key: draft.api_key.trim() } : {}),
        ...(provider.category === 'video' ? { supports_vision: draft.supports_vision } : {}),
        discovered_models: draft.discovered_models,
        selected_models: draft.selected_models,
      })
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return }
        setConfigFeedback({ type: 'error', text: res.detail || tm.genericError })
        return
      }
      syncProvider(res.data)
      setConfigFeedback({ type: 'success', text: tm.saveSuccess })
      onModelsChanged?.()
    } catch {
      setConfigFeedback({ type: 'error', text: tm.genericError })
    } finally {
      setBusy(false)
    }
  }

  async function handleSaveModels(provider: ModelProvider) {
    const draft = drafts[provider.id]
    if (!draft) return
    setModelsFeedback(null)
    setBusy(true)
    try {
      const res = await updateProvider(csrfToken, provider.id, {
        discovered_models: draft.discovered_models,
        selected_models: draft.selected_models,
      })
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return }
        setModelsFeedback({ type: 'error', text: res.detail || tm.genericError })
        return
      }
      syncProvider(res.data)
      setModelsFeedback({ type: 'success', text: tm.modelsSaved })
      onModelsChanged?.()
    } catch {
      setModelsFeedback({ type: 'error', text: tm.genericError })
    } finally {
      setBusy(false)
    }
  }

  async function handleTest(provider: ModelProvider, source: 'config' | 'models' = 'config') {
    const draft = drafts[provider.id]
    if (!draft) return
    setConfigFeedback(null)
    setModelsFeedback(null)
    setTestingId(provider.id)
    setBusy(true)
    const setTargetFeedback = source === 'models' ? setModelsFeedback : setConfigFeedback
    try {
      const res = await testProvider(csrfToken, provider.id, {
        name: draft.name.trim() || provider.name,
        protocol: provider.category === 'asr' ? draft.protocol : 'openai_compat',
        base_url: draft.base_url.trim(),
        ...(draft.api_key.trim() ? { api_key: draft.api_key.trim() } : {}),
        ...(provider.category === 'video' ? { supports_vision: draft.supports_vision } : {}),
        discovered_models: draft.discovered_models,
        selected_models: draft.selected_models,
      })
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return }
        setTargetFeedback({ type: 'error', text: res.detail || tm.genericError })
        return
      }
      syncProvider(res.data.provider)
      if (res.data.ok) {
        setTargetFeedback({ type: 'success', text: tm.testSuccess })
      } else {
        setTargetFeedback({ type: 'error', text: tm.testFailed(res.data.error || tm.genericError) })
      }
      onModelsChanged?.()
    } catch {
      setTargetFeedback({ type: 'error', text: tm.genericError })
    } finally {
      setTestingId(null)
      setBusy(false)
    }
  }

  async function handleDelete(provider: ModelProvider) {
    if (!provider.can_delete || !window.confirm(tm.deleteConfirm(provider.name))) return
    setConfigFeedback(null)
    setModelsFeedback(null)
    setBusy(true)
    try {
      const res = await deleteProvider(csrfToken, provider.id)
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return }
        setConfigFeedback({ type: 'error', text: res.detail || tm.genericError })
        return
      }
      setProviders(curr => {
        const next = curr.filter(item => item.id !== provider.id)
        setSelectedId(prev => (prev === provider.id ? (next[0]?.id ?? null) : prev))
        return next
      })
      setDrafts(curr => {
        const next = { ...curr }
        delete next[provider.id]
        return next
      })
      onModelsChanged?.()
    } catch {
      setConfigFeedback({ type: 'error', text: tm.genericError })
    } finally {
      setBusy(false)
    }
  }

  function handleAddManualModel(providerId: string) {
    const draft = drafts[providerId]
    if (!draft) return
    const id = draft.manual_model.trim()
    if (!id || !MODEL_ID_REGEX.test(id) || draft.discovered_models.includes(id)) {
      setModelsFeedback({ type: 'error', text: tm.modelExistsOrInvalid })
      return
    }
    setModelsFeedback(null)
    updateDraft(providerId, {
      discovered_models: [...draft.discovered_models, id],
      selected_models: draft.selected_models.includes(id) ? draft.selected_models : [...draft.selected_models, id],
      manual_model: '',
    })
  }

  function toggleModelSelection(providerId: string, modelId: string) {
    const draft = drafts[providerId]
    if (!draft) return
    setModelsFeedback(null)
    const exists = draft.selected_models.includes(modelId)
    updateDraft(providerId, {
      selected_models: exists
        ? draft.selected_models.filter(m => m !== modelId)
        : [...draft.selected_models, modelId],
    })
  }

  function statusInfo(p: ModelProvider): { label: string; className: string } {
    if (p.enabled) return { label: tm.statusEnabled, className: 'model-status is-enabled' }
    if (p.provider_type === 'built-in' && !p.global_enabled) {
      return { label: tm.statusDisabledByAdmin, className: 'model-status is-warn' }
    }
    if (p.can_edit && !p.verified) {
      return { label: p.base_url ? tm.statusUnverified : tm.statusDraft, className: 'model-status is-warn' }
    }
    return { label: tm.statusDisabled, className: 'model-status is-muted' }
  }

  function renderFeedback(fb: InlineFeedback | null) {
    if (!fb) return null
    return (
      <div
        className={`model-inline-feedback ${fb.type === 'success' ? 'is-success' : 'is-error'}`}
        role={fb.type === 'error' ? 'alert' : 'status'}
      >
        {fb.type === 'success' ? <CheckCircle2 size={15} aria-hidden="true" /> : <AlertTriangle size={15} aria-hidden="true" />}
        <span>{fb.text}</span>
      </div>
    )
  }

  function renderSidebarGroup(category: ModelCategory, title: string) {
    const items = providers.filter(p => p.category === category)
    return (
      <section className="models-sidebar-group" key={category}>
        <header className="models-sidebar-group-head">
          <h3>{title}</h3>
          <span className="tabular">{items.length}</span>
        </header>
        {items.length === 0 ? (
          <p className="model-empty-hint">{tm.emptyCategory}</p>
        ) : (
          <ul className="model-sidebar-list">
            {items.map(p => {
              const isActive = !creating && selectedId === p.id
              const status = statusInfo(p)
              const count = p.can_edit ? (p.selected_models?.length ?? 0) : (p.selected_model_count ?? 0)
              return (
                <li key={p.id}>
                  <div
                    className={`model-list-row${isActive ? ' is-active' : ''}`}
                    role="button"
                    tabIndex={0}
                    aria-current={isActive ? 'true' : undefined}
                    onClick={() => selectProvider(p.id)}
                    onKeyDown={e => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        selectProvider(p.id)
                      }
                    }}
                  >
                    <div className="model-list-row-main">
                      <div className="model-list-row-title">
                        <strong className="model-provider-name">{p.name}</strong>
                        <span className={`model-type-badge${p.provider_type === 'built-in' ? ' is-builtin' : ''}`}>
                          {p.provider_type === 'built-in' ? tm.builtinBadge : tm.customBadge}
                        </span>
                      </div>
                      <div className="model-list-row-meta">
                        <span className={status.className}>{status.label}</span>
                        {count > 0 && <span className="model-count-sub tabular">{tm.selectedCount(count)}</span>}
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={p.enabled}
                      aria-label={p.name}
                      disabled={busy || testingId === p.id || (p.provider_type === 'built-in' && !p.can_edit && !p.global_enabled)}
                      className="theme-switch"
                      onClick={e => {
                        e.stopPropagation()
                        void handleToggle(p)
                      }}
                    >
                      <span className="theme-switch-thumb" aria-hidden="true" />
                    </button>
                  </div>
                </li>
              )
            })}
          </ul>
        )}
      </section>
    )
  }

  const activeProvider = !creating && selectedId ? (providers.find(p => p.id === selectedId) ?? null) : null

  return (
    <section className="task-section models-section" aria-labelledby="models-page-title">
      <div className="page-header">
        <div>
          <h2 id="models-page-title">{tm.pageTitle}</h2>
          <p className="page-subtitle">{tm.pageSubtitle}</p>
        </div>
      </div>

      {loadError && <p className="message error" role="alert">{loadError}</p>}

      {loading ? (
        <p className="loading-state" role="status">{tm.loading}</p>
      ) : (
        <div className="models-workspace">
          <aside className="models-sidebar-pane" aria-label={tm.pageTitle}>
            <button type="button" className="primary models-add-btn" disabled={busy} onClick={startCreate}>
              <Plus size={16} aria-hidden="true" />{tm.addBtn}
            </button>
            {renderSidebarGroup('video', tm.categoryVideo)}
            {renderSidebarGroup('asr', tm.categoryAsr)}
          </aside>

          <div className="models-detail-pane">
            {creating ? (
              <div className="form-card models-detail-card">
                <div className="models-detail-head">
                  <h3>{tm.createHeading}</h3>
                </div>
                <div className="model-form-grid">
                  <div className="field">
                    <label htmlFor="new-mp-category">{tm.categoryLabel}</label>
                    <select
                      id="new-mp-category"
                      value={newCategory}
                      disabled={busy}
                      onChange={e => {
                        setNewCategory(e.target.value as ModelCategory)
                        setNewProtocol('openai_compat')
                      }}
                    >
                      <option value="video">{tm.categoryVideo}</option>
                      <option value="asr">{tm.categoryAsr}</option>
                    </select>
                  </div>
                  <div className="field">
                    <label htmlFor="new-mp-name">{tm.nameLabel}</label>
                    <input
                      id="new-mp-name"
                      type="text"
                      maxLength={64}
                      placeholder={tm.namePlaceholder}
                      value={newName}
                      disabled={busy}
                      onChange={e => { setNewName(e.target.value); setCreateFeedback(null) }}
                    />
                  </div>
                  {newCategory === 'asr' && (
                    <div className="field model-field-full">
                      <label htmlFor="new-mp-proto">{tm.protocolLabel}</label>
                      <select
                        id="new-mp-proto"
                        value={newProtocol}
                        disabled={busy}
                        onChange={e => setNewProtocol(e.target.value as ProviderProtocol)}
                      >
                        <option value="openai_compat">{tm.protocolOpenaiAsr}</option>
                        <option value="dashscope_filetrans">{tm.protocolDashscopeAsr}</option>
                      </select>
                    </div>
                  )}
                  <div className="field model-field-full">
                    <label htmlFor="new-mp-url">{tm.baseUrlLabel}</label>
                    <input
                      id="new-mp-url"
                      type="url"
                      placeholder={tm.baseUrlPlaceholder}
                      value={newBaseUrl}
                      disabled={busy}
                      onChange={e => setNewBaseUrl(e.target.value)}
                    />
                  </div>
                  <div className="field model-field-full">
                    <label htmlFor="new-mp-key">{tm.apiKeyLabel}</label>
                    <input
                      id="new-mp-key"
                      type="password"
                      autoComplete="off"
                      placeholder={tm.apiKeyPlaceholder}
                      value={newApiKey}
                      disabled={busy}
                      onChange={e => setNewApiKey(e.target.value)}
                    />
                  </div>
                  {newCategory === 'video' && (
                    <div className="field model-field-full">
                      <div className="model-vision-row">
                        <div>
                          <span className="settings-row-value">{tm.visionLabel}</span>
                          <p className="settings-row-desc">{tm.visionDesc}</p>
                        </div>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={newSupportsVision}
                          disabled={busy}
                          className="theme-switch"
                          onClick={() => setNewSupportsVision(v => !v)}
                        >
                          <span className="theme-switch-thumb" aria-hidden="true" />
                        </button>
                      </div>
                    </div>
                  )}
                </div>
                <div className="model-form-actions">
                  <div className="model-form-actions-left">
                    <button type="button" className="primary" disabled={busy} onClick={() => void handleCreate()}>
                      {tm.createSaveBtn}
                    </button>
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => {
                        setCreating(false)
                        setCreateFeedback(null)
                      }}
                    >
                      {t.settings.cancel}
                    </button>
                  </div>
                </div>
                {renderFeedback(createFeedback)}
              </div>
            ) : !activeProvider ? (
              <div className="empty-tasks models-empty-detail">
                <Cpu size={32} aria-hidden="true" />
                <p>{tm.emptySelection}</p>
              </div>
            ) : !activeProvider.can_edit ? (
              <div className="form-card models-detail-card">
                <div className="models-detail-head">
                  <div className="models-detail-title">
                    <h3>{activeProvider.name}</h3>
                    <span className="model-type-badge is-builtin">{tm.builtinBadge}</span>
                    <span className={statusInfo(activeProvider).className}>{statusInfo(activeProvider).label}</span>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={activeProvider.enabled}
                    aria-label={activeProvider.name}
                    disabled={busy || !activeProvider.global_enabled}
                    className="theme-switch"
                    onClick={() => void handleToggle(activeProvider)}
                  >
                    <span className="theme-switch-thumb" aria-hidden="true" />
                  </button>
                </div>
                <div className="models-readonly-box">
                  <ShieldCheck size={18} aria-hidden="true" />
                  <div>
                    <p>{tm.builtinReadonlyHint}</p>
                    <span className="model-count-sub tabular">
                      {activeProvider.category === 'video' ? tm.categoryVideo : tm.categoryAsr} · {tm.selectedCount(activeProvider.selected_model_count ?? 0)}
                    </span>
                  </div>
                </div>
                {renderFeedback(configFeedback)}
              </div>
            ) : (() => {
              const p = activeProvider
              const draft = drafts[p.id] ?? toDraft(p)
              const status = statusInfo(p)
              const isTesting = testingId === p.id
              const filter = draft.model_filter.trim().toLowerCase()
              const visibleModels = draft.discovered_models.filter(m => !filter || m.toLowerCase().includes(filter))
              const apiKeyPlaceholder = p.provider_type === 'built-in' && !p.api_key_hint
                ? tm.apiKeyBuiltinFallbackPlaceholder
                : p.has_api_key
                  ? tm.apiKeyKeepPlaceholder(p.api_key_hint ?? '')
                  : tm.apiKeyPlaceholder

              return (
                <>
                  <div className="form-card models-detail-card">
                    <div className="models-detail-head">
                      <div className="models-detail-title">
                        <h3>{p.name}</h3>
                        <span className={`model-type-badge${p.provider_type === 'built-in' ? ' is-builtin' : ''}`}>
                          {p.provider_type === 'built-in' ? tm.builtinBadge : tm.customBadge}
                        </span>
                        <span className="model-category-pill">
                          {p.category === 'video' ? tm.categoryVideo : tm.categoryAsr}
                        </span>
                        <span className={status.className}>{status.label}</span>
                      </div>
                      <button
                        type="button"
                        role="switch"
                        aria-checked={p.enabled}
                        aria-label={p.name}
                        disabled={busy || isTesting}
                        className="theme-switch"
                        onClick={() => void handleToggle(p)}
                      >
                        <span className="theme-switch-thumb" aria-hidden="true" />
                      </button>
                    </div>

                    <div className="model-form-grid">
                      <div className="field">
                        <label htmlFor={`mp-name-${p.id}`}>{tm.nameLabel}</label>
                        <input
                          id={`mp-name-${p.id}`}
                          type="text"
                          maxLength={64}
                          value={draft.name}
                          disabled={busy}
                          onChange={e => { updateDraft(p.id, { name: e.target.value }); setConfigFeedback(null) }}
                        />
                      </div>
                      <div className="field">
                        <label htmlFor={`mp-type-${p.id}`}>{tm.typeLabel}</label>
                        <input
                          id={`mp-type-${p.id}`}
                          type="text"
                          readOnly
                          value={p.provider_type === 'built-in' ? tm.builtinBadge : tm.customBadge}
                        />
                      </div>
                      <div className="field model-field-full">
                        <label htmlFor={`mp-key-${p.id}`}>{tm.apiKeyLabel}</label>
                        <input
                          id={`mp-key-${p.id}`}
                          type="password"
                          autoComplete="off"
                          placeholder={apiKeyPlaceholder}
                          value={draft.api_key}
                          disabled={busy}
                          onChange={e => { updateDraft(p.id, { api_key: e.target.value }); setConfigFeedback(null) }}
                        />
                      </div>
                      <div className="field model-field-full">
                        <label htmlFor={`mp-url-${p.id}`}>{tm.baseUrlLabel}</label>
                        <div className="model-url-row">
                          <input
                            id={`mp-url-${p.id}`}
                            type="url"
                            placeholder={tm.baseUrlPlaceholder}
                            value={draft.base_url}
                            disabled={busy}
                            onChange={e => { updateDraft(p.id, { base_url: e.target.value }); setConfigFeedback(null) }}
                          />
                          <button
                            type="button"
                            className="secondary"
                            disabled={busy || isTesting}
                            onClick={() => void handleTest(p, 'config')}
                          >
                            {isTesting ? tm.testingBtn : tm.testBtn}
                          </button>
                        </div>
                      </div>
                      {p.category === 'asr' && (
                        <div className="field model-field-full">
                          <label htmlFor={`mp-proto-${p.id}`}>{tm.protocolLabel}</label>
                          <select
                            id={`mp-proto-${p.id}`}
                            value={draft.protocol}
                            disabled={busy || p.provider_type === 'built-in'}
                            onChange={e => { updateDraft(p.id, { protocol: e.target.value as ProviderProtocol }); setConfigFeedback(null) }}
                          >
                            <option value="openai_compat">{tm.protocolOpenaiAsr}</option>
                            <option value="dashscope_filetrans">{tm.protocolDashscopeAsr}</option>
                          </select>
                        </div>
                      )}
                      {p.category === 'video' && p.provider_type === 'custom' && (
                        <div className="field model-field-full">
                          <div className="model-vision-row">
                            <div>
                              <span className="settings-row-value">{tm.visionLabel}</span>
                              <p className="settings-row-desc">{tm.visionDesc}</p>
                            </div>
                            <button
                              type="button"
                              role="switch"
                              aria-checked={draft.supports_vision}
                              disabled={busy}
                              className="theme-switch"
                              onClick={() => { updateDraft(p.id, { supports_vision: !draft.supports_vision }); setConfigFeedback(null) }}
                            >
                              <span className="theme-switch-thumb" aria-hidden="true" />
                            </button>
                          </div>
                        </div>
                      )}
                    </div>

                    <div className="model-form-actions">
                      <button type="button" className="primary" disabled={busy} onClick={() => void handleSave(p)}>
                        {tm.saveBtn}
                      </button>
                      {p.can_delete && (
                        <button type="button" className="secondary danger-outline" disabled={busy} onClick={() => void handleDelete(p)}>
                          <Trash2 size={14} aria-hidden="true" />{tm.deleteBtn}
                        </button>
                      )}
                    </div>

                    {renderFeedback(configFeedback)}
                  </div>

                  <div className="form-card models-detail-card">
                    <div className="model-sublist-head">
                      <h3>{tm.modelListHeading}</h3>
                      <button
                        type="button"
                        className="secondary model-refresh-btn"
                        disabled={busy || isTesting}
                        onClick={() => void handleTest(p, 'models')}
                      >
                        <RefreshCw size={13} aria-hidden="true" />{tm.refreshModelsBtn}
                      </button>
                    </div>

                    {(!p.verified || p.last_test_error) && (
                      <div className="model-alert-box" role="status">
                        <AlertTriangle size={15} aria-hidden="true" />
                        <div>
                          <strong>{tm.unverifiedTitle}</strong>
                          <p>{p.last_test_error || (p.verified_at ? tm.retestRequiredDesc : tm.unverifiedDesc)}</p>
                        </div>
                      </div>
                    )}

                    <div className="model-manual-add">
                      <input
                        type="text"
                        placeholder={tm.manualModelPlaceholder}
                        value={draft.manual_model}
                        disabled={busy}
                        onChange={e => updateDraft(p.id, { manual_model: e.target.value })}
                        onKeyDown={e => {
                          if (e.key === 'Enter') {
                            e.preventDefault()
                            handleAddManualModel(p.id)
                          }
                        }}
                      />
                      <button type="button" className="secondary" disabled={busy} onClick={() => handleAddManualModel(p.id)}>
                        {tm.addModelBtn}
                      </button>
                    </div>

                    {draft.discovered_models.length > 6 && (
                      <input
                        type="search"
                        className="model-filter-input"
                        placeholder={tm.searchModelsPlaceholder}
                        value={draft.model_filter}
                        onChange={e => updateDraft(p.id, { model_filter: e.target.value })}
                      />
                    )}

                    {draft.discovered_models.length === 0 ? (
                      <p className="model-empty-hint">{tm.noModelsYet}</p>
                    ) : (
                      <div className="model-checkbox-list models-page-checkbox-list" role="group" aria-label={tm.selectModelLabel}>
                        {visibleModels.map(modelId => {
                          const checked = draft.selected_models.includes(modelId)
                          return (
                            <label className="model-checkbox-item" key={modelId}>
                              <code>{modelId}</code>
                              <input
                                type="checkbox"
                                checked={checked}
                                disabled={busy}
                                onChange={() => toggleModelSelection(p.id, modelId)}
                              />
                            </label>
                          )
                        })}
                      </div>
                    )}

                    <div className="model-sublist-actions">
                      <button type="button" className="primary" disabled={busy} onClick={() => void handleSaveModels(p)}>
                        {tm.saveModelsBtn}
                      </button>
                    </div>

                    {renderFeedback(modelsFeedback)}
                  </div>
                </>
              )
            })()}
          </div>
        </div>
      )}
    </section>
  )
}
