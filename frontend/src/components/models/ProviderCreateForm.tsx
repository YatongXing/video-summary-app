import { useState } from 'react'
import { AlertTriangle, CheckCircle2 } from 'lucide-react'
import { useI18n } from '../../i18n'
import type { ModelCategory, ProviderCreatePayload, ProviderProtocol, ProviderScope } from '../../types/models'
import type { InlineFeedback } from './types'

export default function ProviderCreateForm({
  isAdmin,
  busy,
  feedback,
  onClearFeedback,
  onCreate,
  onCancel,
}: {
  isAdmin: boolean
  busy: boolean
  feedback: InlineFeedback | null
  onClearFeedback: () => void
  onCreate: (payload: ProviderCreatePayload) => Promise<boolean>
  onCancel: () => void
}) {
  const { t } = useI18n()
  const tm = t.settings.models

  const [scope, setScope] = useState<ProviderScope>('personal')
  const [category, setCategory] = useState<ModelCategory>('video')
  const [name, setName] = useState('')
  const [protocol, setProtocol] = useState<ProviderProtocol>('openai_compat')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [supportsVision, setSupportsVision] = useState(true)

  async function submit() {
    const ok = await onCreate({
      scope: isAdmin ? scope : 'personal',
      category,
      name: name.trim(),
      protocol: category === 'asr' ? protocol : 'openai_compat',
      base_url: baseUrl.trim(),
      ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
      supports_vision: category === 'video' ? supportsVision : false,
    })
    if (ok) {
      setName('')
      setBaseUrl('')
      setApiKey('')
      setProtocol('openai_compat')
      setSupportsVision(true)
    }
  }

  return (
    <div className="form-card models-detail-card">
      <div className="models-detail-head">
        <h3>{tm.createHeading}</h3>
      </div>
      <div className="model-form-grid">
        {isAdmin && (
          <div className="field model-field-full">
            <label htmlFor="new-mp-scope">{tm.scopeLabel}</label>
            <select
              id="new-mp-scope"
              value={scope}
              disabled={busy}
              onChange={e => setScope(e.target.value as ProviderScope)}
            >
              <option value="personal">{tm.scopePersonal}</option>
              <option value="global">{tm.scopeGlobal}</option>
            </select>
          </div>
        )}
        <div className="field">
          <label htmlFor="new-mp-category">{tm.categoryLabel}</label>
          <select
            id="new-mp-category"
            value={category}
            disabled={busy}
            onChange={e => {
              setCategory(e.target.value as ModelCategory)
              setProtocol('openai_compat')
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
            value={name}
            disabled={busy}
            onChange={e => { setName(e.target.value); onClearFeedback() }}
          />
        </div>
        {category === 'asr' && (
          <div className="field model-field-full">
            <label htmlFor="new-mp-proto">{tm.protocolLabel}</label>
            <select
              id="new-mp-proto"
              value={protocol}
              disabled={busy}
              onChange={e => setProtocol(e.target.value as ProviderProtocol)}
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
            value={baseUrl}
            disabled={busy}
            onChange={e => setBaseUrl(e.target.value)}
          />
        </div>
        <div className="field model-field-full">
          <label htmlFor="new-mp-key">{tm.apiKeyLabel}</label>
          <input
            id="new-mp-key"
            type="password"
            autoComplete="off"
            placeholder={tm.apiKeyPlaceholder}
            value={apiKey}
            disabled={busy}
            onChange={e => setApiKey(e.target.value)}
          />
        </div>
        {category === 'video' && (
          <div className="field model-field-full">
            <div className="model-vision-row">
              <div>
                <span className="settings-row-value">{tm.visionLabel}</span>
                <p className="settings-row-desc">{tm.visionDesc}</p>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={supportsVision}
                disabled={busy}
                className="theme-switch"
                onClick={() => setSupportsVision(v => !v)}
              >
                <span className="theme-switch-thumb" aria-hidden="true" />
              </button>
            </div>
          </div>
        )}
      </div>
      <div className="model-form-actions">
        <div className="model-form-actions-left">
          <button type="button" className="primary" disabled={busy} onClick={() => void submit()}>
            {tm.createSaveBtn}
          </button>
          <button type="button" className="secondary" disabled={busy} onClick={onCancel}>
            {t.settings.cancel}
          </button>
        </div>
      </div>
      {feedback && (
        <div
          className={`model-inline-feedback ${feedback.type === 'success' ? 'is-success' : 'is-error'}`}
          role={feedback.type === 'error' ? 'alert' : 'status'}
        >
          {feedback.type === 'success' ? <CheckCircle2 size={15} aria-hidden="true" /> : <AlertTriangle size={15} aria-hidden="true" />}
          <span>{feedback.text}</span>
        </div>
      )}
    </div>
  )
}
