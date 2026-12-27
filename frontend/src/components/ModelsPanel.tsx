import { useCallback, useEffect, useState } from 'react'
import { Cpu } from 'lucide-react'
import {
  createProvider,
  deleteProvider,
  listProviders,
  testProvider,
  toggleProvider,
  updateProvider,
} from '../api/models'
import { useI18n } from '../i18n'
import type { ModelProvider, ProviderCreatePayload } from '../types/models'
import ProviderCreateForm from './models/ProviderCreateForm'
import ProviderDetailEditor from './models/ProviderDetailEditor'
import ProviderSidebar from './models/ProviderSidebar'
import { toDraft } from './models/types'
import type { DraftForm, InlineFeedback } from './models/types'

const MODEL_ID_REGEX = /^[A-Za-z0-9_.:/-]{1,128}$/

export default function ModelsPanel({
  csrfToken,
  isAdmin = false,
  onExpired,
  onModelsChanged,
}: {
  csrfToken: string
  isAdmin?: boolean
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

  function updateDraft(id: string, patch: Partial<DraftForm>) {
    setDrafts(curr => {
      const existing = curr[id]
      if (!existing) return curr
      return { ...curr, [id]: { ...existing, ...patch } }
    })
  }

  async function handleCreate(payload: ProviderCreatePayload): Promise<boolean> {
    setCreateFeedback(null)
    if (!payload.name) {
      setCreateFeedback({ type: 'error', text: tm.namePlaceholder })
      return false
    }
    setBusy(true)
    try {
      const res = await createProvider(csrfToken, payload)
      if (!res.ok) {
        if (res.status === 401) { onExpired(); return false }
        setCreateFeedback({ type: 'error', text: res.detail || tm.genericError })
        return false
      }
      const created = res.data
      setProviders(curr => [...curr, created])
      setDrafts(curr => ({ ...curr, [created.id]: toDraft(created) }))
      setCreating(false)
      setSelectedId(created.id)
      setConfigFeedback({ type: 'success', text: tm.createSuccess })
      setModelsFeedback(null)
      return true
    } catch {
      setCreateFeedback({ type: 'error', text: tm.genericError })
      return false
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
        const msg = res.code === 'PROVIDER_DISABLED_BY_ADMIN' ? tm.disabledByAdmin : (res.detail || tm.toggleFailed)
        setConfigFeedback({ type: 'error', text: msg })
        return
      }
      syncProvider(res.data)
      if (selectedId === provider.id) {
        setConfigFeedback({ type: 'success', text: res.data.enabled ? tm.statusEnabled : tm.statusDisabled })
      }
      onModelsChanged?.()
    } catch {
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
      setTargetFeedback(
        res.data.ok
          ? { type: 'success', text: tm.testSuccess }
          : { type: 'error', text: tm.testFailed(res.data.error || tm.genericError) },
      )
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
      selected_models: exists ? draft.selected_models.filter(m => m !== modelId) : [...draft.selected_models, modelId],
    })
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
          <ProviderSidebar
            providers={providers}
            creating={creating}
            selectedId={selectedId}
            busy={busy}
            testingId={testingId}
            onStartCreate={() => { setCreating(true); setConfigFeedback(null); setModelsFeedback(null); setCreateFeedback(null) }}
            onSelect={selectProvider}
            onToggle={p => void handleToggle(p)}
          />

          <div className="models-detail-pane">
            {creating ? (
              <ProviderCreateForm
                isAdmin={isAdmin}
                busy={busy}
                feedback={createFeedback}
                onClearFeedback={() => setCreateFeedback(null)}
                onCreate={handleCreate}
                onCancel={() => { setCreating(false); setCreateFeedback(null) }}
              />
            ) : !activeProvider ? (
              <div className="empty-tasks models-empty-detail">
                <Cpu size={32} aria-hidden="true" />
                <p>{tm.emptySelection}</p>
              </div>
            ) : (
              <ProviderDetailEditor
                provider={activeProvider}
                draft={drafts[activeProvider.id] ?? toDraft(activeProvider)}
                busy={busy}
                isTesting={testingId === activeProvider.id}
                configFeedback={configFeedback}
                modelsFeedback={modelsFeedback}
                onClearConfigFeedback={() => setConfigFeedback(null)}
                onUpdateDraft={patch => updateDraft(activeProvider.id, patch)}
                onToggle={p => void handleToggle(p)}
                onSave={p => void handleSave(p)}
                onSaveModels={p => void handleSaveModels(p)}
                onTest={(p, source) => void handleTest(p, source)}
                onDelete={p => void handleDelete(p)}
                onAddManualModel={handleAddManualModel}
                onToggleModel={toggleModelSelection}
              />
            )}
          </div>
        </div>
      )}
    </section>
  )
}
