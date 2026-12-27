import { AlertTriangle, CheckCircle2, RefreshCw, ShieldCheck, Trash2 } from 'lucide-react'
import { useI18n } from '../../i18n'
import type { ModelProvider, ProviderProtocol } from '../../types/models'
import { getProviderStatus } from './types'
import type { DraftForm, InlineFeedback, ModelSaveStatus } from './types'

function FeedbackBanner({ feedback }: { feedback: InlineFeedback | null }) {
  if (!feedback) return null
  const statusClass =
    feedback.type === 'success' ? 'is-success' : feedback.type === 'warning' ? 'is-warning' : 'is-error'
  return (
    <div
      className={`model-inline-feedback ${statusClass}`}
      role={feedback.type === 'error' ? 'alert' : 'status'}
    >
      {feedback.type === 'success' ? <CheckCircle2 size={15} aria-hidden="true" /> : <AlertTriangle size={15} aria-hidden="true" />}
      <span>{feedback.text}</span>
    </div>
  )
}

export default function ProviderDetailEditor({
  provider,
  draft,
  busy,
  isTesting,
  configFeedback,
  modelsFeedback,
  modelSaveStatus,
  onClearConfigFeedback,
  onUpdateDraft,
  onToggle,
  onSave,
  onTest,
  onDelete,
  onAddManualModel,
  onDeleteModel,
  onToggleModel,
}: {
  provider: ModelProvider
  draft: DraftForm
  busy: boolean
  isTesting: boolean
  configFeedback: InlineFeedback | null
  modelsFeedback: InlineFeedback | null
  modelSaveStatus: ModelSaveStatus
  onClearConfigFeedback: () => void
  onUpdateDraft: (patch: Partial<DraftForm>) => void
  onToggle: (provider: ModelProvider) => void
  onSave: (provider: ModelProvider) => void
  onTest: (provider: ModelProvider, source: 'config' | 'models') => void
  onDelete: (provider: ModelProvider) => void
  onAddManualModel: (providerId: string) => void
  onDeleteModel: (providerId: string, modelId: string) => void
  onToggleModel: (providerId: string, modelId: string) => void
}) {
  const { t } = useI18n()
  const tm = t.settings.models
  const status = getProviderStatus(provider, tm)

  if (!provider.can_edit) {
    return (
      <div className="form-card models-detail-card">
        <div className="models-detail-head">
          <div className="models-detail-title">
            <h3>{provider.name}</h3>
            <span className="model-type-badge is-builtin">{tm.globalBadge}</span>
            <span className={status.className}>{status.label}</span>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={provider.enabled}
            aria-label={provider.name}
            disabled={busy || !provider.global_enabled}
            className="theme-switch"
            onClick={() => onToggle(provider)}
          >
            <span className="theme-switch-thumb" aria-hidden="true" />
          </button>
        </div>
        <div className="models-readonly-box">
          <ShieldCheck size={18} aria-hidden="true" />
          <div>
            <p>{tm.globalReadonlyHint}</p>
            <span className="model-count-sub tabular">
              {provider.category === 'video' ? tm.categoryVideo : tm.categoryAsr} · {tm.selectedCount(provider.selected_model_count ?? 0)}
            </span>
          </div>
        </div>
        <FeedbackBanner feedback={configFeedback} />
      </div>
    )
  }

  const filter = draft.model_filter.trim().toLowerCase()
  const visibleModels = draft.discovered_models.filter(m => !filter || m.toLowerCase().includes(filter))
  const apiKeyPlaceholder = provider.has_api_key
    ? tm.apiKeyKeepPlaceholder(provider.api_key_hint ?? '')
    : tm.apiKeyPlaceholder

  return (
    <>
      <div className="form-card models-detail-card">
        <div className="models-detail-head">
          <div className="models-detail-title">
            <h3>{provider.name}</h3>
            <span className={`model-type-badge${provider.scope === 'global' ? ' is-builtin' : ''}`}>
              {provider.scope === 'global' ? tm.globalBadge : tm.personalBadge}
            </span>
            <span className="model-category-pill">
              {provider.category === 'video' ? tm.categoryVideo : tm.categoryAsr}
            </span>
            <span className={status.className}>{status.label}</span>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={provider.enabled}
            aria-label={provider.name}
            disabled={busy || isTesting}
            className="theme-switch"
            onClick={() => onToggle(provider)}
          >
            <span className="theme-switch-thumb" aria-hidden="true" />
          </button>
        </div>

        <div className="model-form-grid">
          <div className="field">
            <label htmlFor={`mp-name-${provider.id}`}>{tm.nameLabel}</label>
            <input
              id={`mp-name-${provider.id}`}
              type="text"
              maxLength={64}
              value={draft.name}
              disabled={busy}
              onChange={e => { onUpdateDraft({ name: e.target.value }); onClearConfigFeedback() }}
            />
          </div>
          <div className="field">
            <label htmlFor={`mp-type-${provider.id}`}>{tm.scopeLabel}</label>
            <input
              id={`mp-type-${provider.id}`}
              type="text"
              readOnly
              value={provider.scope === 'global' ? tm.scopeGlobal : tm.scopePersonal}
            />
          </div>
          <div className="field model-field-full">
            <label htmlFor={`mp-key-${provider.id}`}>{tm.apiKeyLabel}</label>
            <input
              id={`mp-key-${provider.id}`}
              type="password"
              autoComplete="off"
              placeholder={apiKeyPlaceholder}
              value={draft.api_key}
              disabled={busy}
              onChange={e => { onUpdateDraft({ api_key: e.target.value }); onClearConfigFeedback() }}
            />
          </div>
          <div className="field model-field-full">
            <label htmlFor={`mp-url-${provider.id}`}>{tm.baseUrlLabel}</label>
            <div className="model-url-row">
              <input
                id={`mp-url-${provider.id}`}
                type="url"
                placeholder={tm.baseUrlPlaceholder}
                value={draft.base_url}
                disabled={busy}
                onChange={e => { onUpdateDraft({ base_url: e.target.value }); onClearConfigFeedback() }}
              />
              <button type="button" className="secondary" disabled={busy || isTesting} onClick={() => onTest(provider, 'config')}>
                {isTesting ? tm.testingBtn : tm.testBtn}
              </button>
            </div>
          </div>
          {provider.category === 'asr' && (
            <div className="field model-field-full">
              <label htmlFor={`mp-proto-${provider.id}`}>{tm.protocolLabel}</label>
              <select
                id={`mp-proto-${provider.id}`}
                value={draft.protocol}
                disabled={busy}
                onChange={e => { onUpdateDraft({ protocol: e.target.value as ProviderProtocol }); onClearConfigFeedback() }}
              >
                <option value="openai_compat">{tm.protocolOpenaiAsr}</option>
                <option value="dashscope_filetrans">{tm.protocolDashscopeAsr}</option>
              </select>
            </div>
          )}
          {provider.category === 'video' && (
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
                  onClick={() => { onUpdateDraft({ supports_vision: !draft.supports_vision }); onClearConfigFeedback() }}
                >
                  <span className="theme-switch-thumb" aria-hidden="true" />
                </button>
              </div>
            </div>
          )}
        </div>

        <div className="model-form-actions">
          <button type="button" className="primary" disabled={busy} onClick={() => onSave(provider)}>
            {tm.saveBtn}
          </button>
          {provider.can_delete && (
            <button type="button" className="secondary danger-outline" disabled={busy} onClick={() => onDelete(provider)}>
              <Trash2 size={14} aria-hidden="true" />{tm.deleteBtn}
            </button>
          )}
        </div>
        <FeedbackBanner feedback={configFeedback} />
      </div>

      <div className="form-card models-detail-card">
        <div className="model-sublist-head">
          <div className="model-sublist-title-group">
            <h3>{tm.modelListHeading}</h3>
            {draft.discovered_models.length > 0 && (
              <span className="model-count-badge tabular">
                {tm.selectedRatio(draft.selected_models.length, draft.discovered_models.length)}
              </span>
            )}
            <span
              className={`model-save-indicator${modelSaveStatus !== 'idle' ? ' is-visible' : ''}${modelSaveStatus === 'saved' ? ' is-saved' : ''}`}
              role="status"
              aria-live="polite"
            >
              {modelSaveStatus === 'saving' && tm.autoSaving}
              {modelSaveStatus === 'saved' && (
                <>
                  <CheckCircle2 size={13} aria-hidden="true" />
                  {tm.autoSaved}
                </>
              )}
            </span>
          </div>
          <button type="button" className="secondary model-refresh-btn" disabled={busy || isTesting} onClick={() => onTest(provider, 'models')}>
            <RefreshCw size={13} aria-hidden="true" />{tm.refreshModelsBtn}
          </button>
        </div>

        {(!provider.verified || provider.last_test_error) && (
          <div className="model-alert-box" role="status">
            <AlertTriangle size={15} aria-hidden="true" />
            <div>
              <strong>{tm.unverifiedTitle}</strong>
              <p>{provider.last_test_error || (provider.verified_at ? tm.retestRequiredDesc : tm.unverifiedDesc)}</p>
            </div>
          </div>
        )}

        <div className="model-manual-add">
          <input
            type="text"
            placeholder={tm.manualModelPlaceholder}
            value={draft.manual_model}
            disabled={busy}
            onChange={e => onUpdateDraft({ manual_model: e.target.value })}
            onKeyDown={e => {
              if (e.key === 'Enter') {
                e.preventDefault()
                onAddManualModel(provider.id)
              }
            }}
          />
          <button type="button" className="secondary" disabled={busy} onClick={() => onAddManualModel(provider.id)}>
            {tm.addModelBtn}
          </button>
        </div>

        {draft.discovered_models.length > 6 && (
          <input
            type="search"
            className="model-filter-input"
            placeholder={tm.searchModelsPlaceholder}
            value={draft.model_filter}
            onChange={e => onUpdateDraft({ model_filter: e.target.value })}
          />
        )}

        {draft.discovered_models.length === 0 ? (
          <p className="model-empty-hint">{tm.noModelsYet}</p>
        ) : (
          <div className="model-checkbox-list models-page-checkbox-list" role="group" aria-label={tm.selectModelLabel}>
            {visibleModels.map(modelId => {
              const checked = draft.selected_models.includes(modelId)
              return (
                <div className="model-checkbox-item" key={modelId}>
                  <label className="model-checkbox-main">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={busy || isTesting}
                      onChange={() => onToggleModel(provider.id, modelId)}
                    />
                    <code>{modelId}</code>
                  </label>
                  <button
                    type="button"
                    className="model-item-delete-btn"
                    disabled={busy || isTesting}
                    aria-label={tm.deleteModelAria(modelId)}
                    title={tm.deleteModelAria(modelId)}
                    onClick={() => onDeleteModel(provider.id, modelId)}
                  >
                    <Trash2 size={14} aria-hidden="true" />
                  </button>
                </div>
              )
            })}
          </div>
        )}

        <FeedbackBanner feedback={modelsFeedback} />
      </div>
    </>
  )
}
