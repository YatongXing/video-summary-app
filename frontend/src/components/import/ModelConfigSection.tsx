import { useI18n } from '../../i18n'
import type { NoteLanguage, NoteStyle } from '../../types/auth'
import type { AvailableModelGroup } from '../../types/models'

const MAX_EXTRA_PROMPT = 500
const COMPOSITE_SEP = '::'

export function encodeModelChoice(providerId: string, modelId: string): string {
  return `${providerId}${COMPOSITE_SEP}${modelId}`
}

export function decodeModelChoice(value: string): { providerId?: string; modelId: string } {
  const idx = value.indexOf(COMPOSITE_SEP)
  if (idx <= 0) return { modelId: value }
  return { providerId: value.slice(0, idx), modelId: value.slice(idx + COMPOSITE_SEP.length) }
}

export { MAX_EXTRA_PROMPT }

export default function ModelConfigSection({
  authenticated,
  modelsLoaded,
  busy,
  videoGroups,
  asrGroups,
  selectedVideoKey,
  defaultVideoKey,
  selectedAsrKey,
  defaultAsrKey,
  outputLanguage,
  noteStyle,
  extraPrompt,
  onVideoChange,
  onAsrChange,
  onLanguageChange,
  onStyleChange,
  onExtraPromptChange,
  onOpenModelSettings,
}: {
  authenticated: boolean
  modelsLoaded: boolean
  busy: boolean
  videoGroups: AvailableModelGroup[]
  asrGroups: AvailableModelGroup[]
  selectedVideoKey: string
  defaultVideoKey: string
  selectedAsrKey: string
  defaultAsrKey: string
  outputLanguage: NoteLanguage
  noteStyle: NoteStyle
  extraPrompt: string
  onVideoChange: (val: string) => void
  onAsrChange: (val: string) => void
  onLanguageChange: (val: NoteLanguage) => void
  onStyleChange: (val: NoteStyle) => void
  onExtraPromptChange: (val: string) => void
  onOpenModelSettings?: () => void
}) {
  const { language, t } = useI18n()
  const hasVideo = videoGroups.some(g => g.models.length > 0)
  const hasAsr = asrGroups.some(g => g.models.length > 0)

  return (
    <div className="form-card">
      <div className="card-step-header">
        <span className="step-badge">{t.importForm.step2}</span>
        <h3>{t.importForm.noteSettingsHeading}</h3>
      </div>

      <div className="field">
        <label htmlFor="processing-model">{t.importForm.processingModelLabel}</label>
        {!authenticated ? (
          <p className="field-help">{t.importForm.signInToConfigureModels}</p>
        ) : modelsLoaded && !hasVideo ? (
          <div className="message error" role="alert">
            <span>{t.importForm.noVideoModelWarning}</span>
            {onOpenModelSettings && (
              <button type="button" className="secondary" style={{ marginLeft: 8 }} onClick={onOpenModelSettings}>
                {t.importForm.openModelSettingsBtn}
              </button>
            )}
          </div>
        ) : (
          <select id="processing-model" value={selectedVideoKey} disabled={busy || !hasVideo} onChange={e => onVideoChange(e.target.value)}>
            {videoGroups.map(group => (
              <optgroup key={group.provider_id} label={group.provider_name}>
                {group.models.map(id => {
                  const val = encodeModelChoice(group.provider_id, id)
                  return (
                    <option key={val} value={val}>
                      {id}{val === defaultVideoKey ? t.importForm.defaultSuffix : ''}
                    </option>
                  )
                })}
              </optgroup>
            ))}
          </select>
        )}
        <span className="field-help">{t.importForm.modelHelp}</span>
      </div>

      <div className="field">
        <label htmlFor="asr-model">{t.importForm.asrModelLabel}</label>
        {!authenticated ? (
          <p className="field-help">{t.importForm.asrOptionalHint}</p>
        ) : modelsLoaded && !hasAsr ? (
          <div className="message notice" role="status">
            <span>{t.importForm.noAsrModelOptionalWarning}</span>
            {onOpenModelSettings && (
              <button type="button" className="secondary" style={{ marginLeft: 8 }} onClick={onOpenModelSettings}>
                {t.importForm.openModelSettingsBtn}
              </button>
            )}
          </div>
        ) : (
          <select id="asr-model" value={selectedAsrKey} disabled={busy || !hasAsr} onChange={e => onAsrChange(e.target.value)}>
            {asrGroups.map(group => (
              <optgroup key={group.provider_id} label={group.provider_name}>
                {group.models.map(id => {
                  const val = encodeModelChoice(group.provider_id, id)
                  return (
                    <option key={val} value={val}>
                      {id}{val === defaultAsrKey ? t.importForm.defaultSuffix : ''}
                    </option>
                  )
                })}
              </optgroup>
            ))}
          </select>
        )}
        <span className="field-help">{t.importForm.asrModelHelp}</span>
      </div>

      <div className="field-row">
        <div className="field">
          <label htmlFor="note-language">{t.importForm.outputLanguageLabel}</label>
          <select id="note-language" value={outputLanguage} disabled={busy} onChange={e => onLanguageChange(e.target.value === 'en' ? 'en' : 'zh')}>
            <option value="zh">{t.format.noteLanguages.zh}{language === 'zh' ? t.importForm.defaultSuffix : ''}</option>
            <option value="en">{t.format.noteLanguages.en}{language === 'en' ? t.importForm.defaultSuffix : ''}</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="note-style">{t.importForm.noteStyleLabel}</label>
          <select id="note-style" value={noteStyle} disabled={busy} onChange={e => onStyleChange(e.target.value as NoteStyle)}>
            <option value="detailed">{t.format.noteStyles.detailed}{t.importForm.defaultSuffix}</option>
            <option value="minimal">{t.format.noteStyles.minimal}</option>
            <option value="tutorial">{t.format.noteStyles.tutorial}</option>
            <option value="meeting_minutes">{t.format.noteStyles.meeting_minutes}</option>
          </select>
        </div>
      </div>

      <div className="field field-last">
        <label htmlFor="extra-prompt">{t.importForm.extraPromptLabel}</label>
        <textarea
          id="extra-prompt"
          rows={3}
          maxLength={MAX_EXTRA_PROMPT}
          value={extraPrompt}
          disabled={busy}
          placeholder={t.importForm.extraPromptPlaceholder}
          onChange={e => onExtraPromptChange(e.target.value)}
          aria-describedby="extra-prompt-help"
        />
        <span className="field-help" id="extra-prompt-help">{t.importForm.extraPromptHelp(extraPrompt.length, MAX_EXTRA_PROMPT)}</span>
      </div>
    </div>
  )
}
