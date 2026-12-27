import { useCallback, useEffect, useRef, useState } from 'react'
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
import type { DraftForm, InlineFeedback, ModelSaveStatus } from './models/types'

type ModelSaveQueueEntry = {
  inFlight: boolean
  pending: { discovered: string[]; selected: string[] } | null
  wasEnabled: boolean
  savingTimer: number | null
  fadeTimer: number | null
}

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
  const [modelSaveStatuses, setModelSaveStatuses] = useState<Record<string, ModelSaveStatus>>({})

  const providersRef = useRef(providers)
  providersRef.current = providers
  const selectedIdRef = useRef(selectedId)
  selectedIdRef.current = selectedId
  const saveQueueRef = useRef<Record<string, ModelSaveQueueEntry>>({})

  const clearSaveTimers = useCallback((providerId: string) => {
    const entry = saveQueueRef.current[providerId]
    if (!entry) return
    if (entry.savingTimer !== null) {
      window.clearTimeout(entry.savingTimer)
      entry.savingTimer = null
    }
    if (entry.fadeTimer !== null) {
      window.clearTimeout(entry.fadeTimer)
      entry.fadeTimer = null
    }
  }, [])

  useEffect(() => {
    const queue = saveQueueRef.current
    return () => {
      for (const id of Object.keys(queue)) {
        const entry = queue[id]
        if (entry.savingTimer !== null) window.clearTimeout(entry.savingTimer)
        if (entry.fadeTimer !== null) window.clearTimeout(entry.fadeTimer)
      }
    }
  }, [])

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

  async function persistModels(providerId: string, nextDiscovered: string[], nextSelected: string[]) {
    updateDraft(providerId, {
      discovered_models: nextDiscovered,
      selected_models: nextSelected,
    })

    let entry = saveQueueRef.current[providerId]
    if (!entry) {
      entry = { inFlight: false, pending: null, wasEnabled: false, savingTimer: null, fadeTimer: null }
      saveQueueRef.current[providerId] = entry
    }

    if (entry.fadeTimer !== null) {
      window.clearTimeout(entry.fadeTimer)
      entry.fadeTimer = null
    }

    if (entry.inFlight) {
      entry.pending = { discovered: nextDiscovered, selected: nextSelected }
      return
    }

    entry.inFlight = true
    entry.wasEnabled = Boolean(providersRef.current.find(p => p.id === providerId)?.enabled)
    entry.savingTimer = window.setTimeout(() => {
      if (saveQueueRef.current[providerId] === entry) {
        entry.savingTimer = null
        setModelSaveStatuses(curr => ({ ...curr, [providerId]: 'saving' }))
      }
    }, 180)

    const rollbackModels = () => {
      const confirmed = providersRef.current.find(p => p.id === providerId)
      if (!confirmed) return
      setDrafts(curr => {
        const existing = curr[providerId]
        if (!existing) return curr
        return {
          ...curr,
          [providerId]: {
            ...existing,
            discovered_models: [...(confirmed.discovered_models ?? [])],
            selected_models: [...(confirmed.selected_models ?? [])],
          },
        }
      })
    }

    let batch = { discovered: nextDiscovered, selected: nextSelected }
    while (true) {
      try {
        const res = await updateProvider(csrfToken, providerId, {
          discovered_models: batch.discovered,
          selected_models: batch.selected,
        })
        if (saveQueueRef.current[providerId] !== entry) return
        if (!res.ok) {
          clearSaveTimers(providerId)
          entry.inFlight = false
          entry.pending = null
          if (res.status === 401) {
            setModelSaveStatuses(curr => ({ ...curr, [providerId]: 'idle' }))
            onExpired()
            return
          }
          rollbackModels()
          setModelSaveStatuses(curr => ({ ...curr, [providerId]: 'idle' }))
          if (selectedIdRef.current === providerId) {
            setModelsFeedback({ type: 'error', text: res.detail || tm.genericError })
          }
          return
        }

        const updated = res.data
        setProviders(curr => curr.map(item => (item.id === updated.id ? updated : item)))
        providersRef.current = providersRef.current.map(item => (item.id === updated.id ? updated : item))

        if (entry.pending) {
          batch = entry.pending
          entry.pending = null
          continue
        }

        setDrafts(curr => {
          const existing = curr[providerId]
          if (!existing) return curr
          return {
            ...curr,
            [providerId]: {
              ...existing,
              discovered_models: [...(updated.discovered_models ?? [])],
              selected_models: [...(updated.selected_models ?? [])],
            },
          }
        })
        if (entry.savingTimer !== null) {
          window.clearTimeout(entry.savingTimer)
          entry.savingTimer = null
        }
        entry.inFlight = false
        setModelSaveStatuses(curr => ({ ...curr, [providerId]: 'saved' }))
        entry.fadeTimer = window.setTimeout(() => {
          if (saveQueueRef.current[providerId] === entry) {
            entry.fadeTimer = null
            setModelSaveStatuses(curr => ({ ...curr, [providerId]: 'idle' }))
          }
        }, 1800)
        onModelsChanged?.()
        if (
          entry.wasEnabled &&
          !updated.enabled &&
          (updated.selected_models?.length ?? 0) === 0 &&
          selectedIdRef.current === providerId
        ) {
          setModelsFeedback({ type: 'warning', text: tm.autoDisabledByEmptyModels })
        }
        return
      } catch {
        if (saveQueueRef.current[providerId] !== entry) return
        clearSaveTimers(providerId)
        entry.inFlight = false
        entry.pending = null
        rollbackModels()
        setModelSaveStatuses(curr => ({ ...curr, [providerId]: 'idle' }))
        if (selectedIdRef.current === providerId) {
          setModelsFeedback({ type: 'error', text: tm.genericError })
        }
        return
      }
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
      clearSaveTimers(provider.id)
      delete saveQueueRef.current[provider.id]
      setModelSaveStatuses(curr => {
        const next = { ...curr }
        delete next[provider.id]
        return next
      })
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
    const nextDiscovered = [...draft.discovered_models, id]
    const nextSelected = draft.selected_models.includes(id) ? draft.selected_models : [...draft.selected_models, id]
    updateDraft(providerId, { manual_model: '' })
    void persistModels(providerId, nextDiscovered, nextSelected)
  }

  function handleDeleteModel(providerId: string, modelId: string) {
    const draft = drafts[providerId]
    if (!draft) return
    setModelsFeedback(null)
    const nextDiscovered = draft.discovered_models.filter(m => m !== modelId)
    const nextSelected = draft.selected_models.filter(m => m !== modelId)
    void persistModels(providerId, nextDiscovered, nextSelected)
  }

  function toggleModelSelection(providerId: string, modelId: string) {
    const draft = drafts[providerId]
    if (!draft) return
    setModelsFeedback(null)
    const exists = draft.selected_models.includes(modelId)
    const nextSelected = exists ? draft.selected_models.filter(m => m !== modelId) : [...draft.selected_models, modelId]
    void persistModels(providerId, draft.discovered_models, nextSelected)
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
                modelSaveStatus={modelSaveStatuses[activeProvider.id] ?? 'idle'}
                onToggle={p => void handleToggle(p)}
                onSave={p => void handleSave(p)}
                onTest={(p, source) => void handleTest(p, source)}
                onDelete={p => void handleDelete(p)}
                onAddManualModel={handleAddManualModel}
                onDeleteModel={handleDeleteModel}
                onToggleModel={toggleModelSelection}
              />
            )}
          </div>
        </div>
      )}
    </section>
  )
}
