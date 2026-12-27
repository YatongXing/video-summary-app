import { Plus } from 'lucide-react'
import { useI18n } from '../../i18n'
import type { ModelCategory, ModelProvider } from '../../types/models'
import { getProviderStatus } from './types'

export default function ProviderSidebar({
  providers,
  creating,
  selectedId,
  busy,
  testingId,
  onStartCreate,
  onSelect,
  onToggle,
}: {
  providers: ModelProvider[]
  creating: boolean
  selectedId: string | null
  busy: boolean
  testingId: string | null
  onStartCreate: () => void
  onSelect: (id: string) => void
  onToggle: (provider: ModelProvider) => void
}) {
  const { t } = useI18n()
  const tm = t.settings.models

  function renderGroup(category: ModelCategory, title: string) {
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
              const status = getProviderStatus(p, tm)
              const count = p.can_edit ? (p.selected_models?.length ?? 0) : (p.selected_model_count ?? 0)
              return (
                <li key={p.id}>
                  <div
                    className={`model-list-row${isActive ? ' is-active' : ''}`}
                    role="button"
                    tabIndex={0}
                    aria-current={isActive ? 'true' : undefined}
                    onClick={() => onSelect(p.id)}
                    onKeyDown={e => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onSelect(p.id)
                      }
                    }}
                  >
                    <div className="model-list-row-main">
                      <div className="model-list-row-title">
                        <strong className="model-provider-name">{p.name}</strong>
                        <span className={`model-type-badge${p.scope === 'global' ? ' is-builtin' : ''}`}>
                          {p.scope === 'global' ? tm.globalBadge : tm.personalBadge}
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
                      disabled={busy || testingId === p.id || (p.scope === 'global' && !p.can_edit && !p.global_enabled)}
                      className="theme-switch"
                      onClick={e => {
                        e.stopPropagation()
                        onToggle(p)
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

  return (
    <aside className="models-sidebar-pane" aria-label={tm.pageTitle}>
      <button type="button" className="primary models-add-btn" disabled={busy} onClick={onStartCreate}>
        <Plus size={16} aria-hidden="true" />{tm.addBtn}
      </button>
      {renderGroup('video', tm.categoryVideo)}
      {renderGroup('asr', tm.categoryAsr)}
    </aside>
  )
}
