import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowRight, CheckCircle2, FileVideo, Link2, UploadCloud } from 'lucide-react'
import { submitUrlImport, uploadLocalVideo } from '../api/inputs'
import type { TransferResult } from '../api/inputs'
import { MESSAGES, useI18n } from '../i18n'
import type { NoteLanguage, NoteStyle, UILanguage } from '../types/auth'
import type { PlatformInfo } from '../types/result'
import type { ImportedTask } from '../types/task'
import { DEFAULT_SUPPORTED_EXTENSIONS, formatModelName } from '../utils/format'
import { validImportedTask } from '../utils/validation'

type Source = 'local' | 'url'
const MAX_EXTRA_PROMPT = 500

function mapImportError(status: number, body: unknown, language: UILanguage): string {
  const m = MESSAGES[language].importForm
  const code = body && typeof body === 'object' && 'code' in body ? String((body as { code: unknown }).code) : ''
  if (code && m.apiErrors[code]) return m.apiErrors[code]
  if (status === 401) return m.errStatus401
  if (status === 403) return m.errStatus403
  if (status === 413) return m.errStatus413
  if (status === 400 || status === 422) return m.errStatus400
  if (status === 429) return m.errStatus429
  if (status === 408 || status === 504) return m.errStatus408
  return m.errStatusDefault
}

export default function ImportForm({
  csrfToken,
  authenticated = true,
  availableModels,
  defaultModel,
  availableAsrModels,
  defaultAsrModel,
  urlImportEnabled,
  enabledPlatforms,
  supportedExtensions = DEFAULT_SUPPORTED_EXTENSIONS,
  maxUploadBytes = 2_000_000_000,
  onRequireAuth,
  onExpired,
  onImported,
  onViewTasks,
}: {
  csrfToken: string
  authenticated?: boolean
  availableModels: string[]
  defaultModel: string
  availableAsrModels: string[]
  defaultAsrModel: string
  urlImportEnabled: boolean
  enabledPlatforms: PlatformInfo[]
  supportedExtensions?: string[]
  maxUploadBytes?: number
  onRequireAuth?: () => void
  onExpired: () => void
  onImported?: () => void
  onViewTasks?: () => void
}) {
  const { language, t } = useI18n()
  const languageRef = useRef<UILanguage>(language)
  languageRef.current = language

  const [source, setSource] = useState<Source>('local')
  const [model, setModel] = useState(defaultModel)
  const [asrModel, setAsrModel] = useState(defaultAsrModel)
  const [outputLanguage, setOutputLanguage] = useState<NoteLanguage>(() => language)
  const languageManuallySet = useRef(false)
  const [noteStyle, setNoteStyle] = useState<NoteStyle>('detailed')
  const [extraPrompt, setExtraPrompt] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [url, setUrl] = useState('')
  const [rights, setRights] = useState(false)
  const [combineVisual, setCombineVisual] = useState(false)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<number | null>(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [result, setResult] = useState<ImportedTask | null>(null)

  const inputRef = useRef<HTMLInputElement>(null)
  const activeRef = useRef<{ abort: () => void } | null>(null)
  const runningRef = useRef(false)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      activeRef.current?.abort()
    }
  }, [])

  useEffect(() => {
    if (!languageManuallySet.current) setOutputLanguage(language)
  }, [language])

  const selectedModel = availableModels.includes(model) ? model : defaultModel
  const selectedAsrModel = availableAsrModels.includes(asrModel) ? asrModel : defaultAsrModel
  const acceptAttr = supportedExtensions.join(',')
  const extsLabel = supportedExtensions.map(e => e.replace('.', '').toUpperCase()).join(' / ')
  const platformsLabel = enabledPlatforms.length > 0 ? enabledPlatforms.map(p => p.name).join(' / ') : 'Bilibili'

  function switchSource(next: Source) {
    if (runningRef.current) return
    setSource(next)
    setCombineVisual(false)
    setRights(false)
    setError('')
    setMessage('')
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!authenticated) { onRequireAuth?.(); return }
    if (runningRef.current) return
    setError('')
    setMessage('')
    setResult(null)
    if (!rights) { setError(t.importForm.errRightsRequired); return }
    if (source === 'local') {
      if (!file || file.size === 0 || file.size > maxUploadBytes) {
        setError(file && file.size > maxUploadBytes ? t.importForm.errFileTooLarge : t.importForm.errEmptyFile)
        return
      }
    } else {
      if (!urlImportEnabled) { setError(t.importForm.errUrlDisabled); return }
      try {
        const parsed = new URL(url.trim())
        if (parsed.protocol !== 'https:' || parsed.username || parsed.password) throw new Error()
      } catch {
        setError(t.importForm.errInvalidUrl)
        return
      }
    }
    const cleanedExtra = extraPrompt.trim()
    if (cleanedExtra.length > MAX_EXTRA_PROMPT) {
      setError(t.importForm.errExtraPromptLength(MAX_EXTRA_PROMPT))
      return
    }

    runningRef.current = true
    setBusy(true)
    setProgress(source === 'local' ? 0 : null)
    try {
      let response: TransferResult
      if (source === 'local' && file) {
        response = await uploadLocalVideo(
          file,
          {
            csrfToken,
            model: selectedModel,
            defaultModel,
            asrModel: selectedAsrModel,
            defaultAsrModel,
            outputLanguage,
            noteStyle,
            extraPrompt: cleanedExtra,
          },
          (percent) => { if (mountedRef.current) setProgress(percent) },
          (handle) => { activeRef.current = handle },
        )
      } else {
        const controller = new AbortController()
        activeRef.current = controller
        response = await submitUrlImport(
          {
            csrfToken,
            url,
            combineVisual,
            model: selectedModel,
            defaultModel,
            asrModel: selectedAsrModel,
            defaultAsrModel,
            outputLanguage,
            noteStyle,
            extraPrompt: cleanedExtra,
          },
          controller.signal,
        )
      }
      if (!mountedRef.current) return
      if (response.status === 401) { onExpired(); return }
      if (response.status !== 201) { setError(mapImportError(response.status, response.body, languageRef.current)); return }
      if (!validImportedTask(response.body)) { setError(MESSAGES[languageRef.current].importForm.errUnconfirmedResponse); return }
      setResult(response.body)
      onImported?.()
      setFile(null)
      setUrl('')
      setCombineVisual(false)
      setExtraPrompt('')
      setRights(false)
      if (inputRef.current) inputRef.current.value = ''
    } catch (caught) {
      if (!mountedRef.current) return
      if (caught instanceof DOMException && caught.name === 'AbortError') setMessage(MESSAGES[languageRef.current].importForm.errAborted)
      else setError(MESSAGES[languageRef.current].importForm.errNetworkInterrupted)
    } finally {
      runningRef.current = false
      activeRef.current = null
      if (mountedRef.current) { setBusy(false); setProgress(null) }
    }
  }

  return (
    <section className="import-section" aria-labelledby="import-title">
      <div className="page-header">
        <div>
          <h2 id="import-title">{t.importForm.title}</h2>
          <p className="import-description">{t.importForm.description}</p>
        </div>
      </div>
      <form className="import-layout" noValidate={!authenticated} onSubmit={(e) => void submit(e)} aria-busy={busy}>
        <div className="import-main">
          <div className="form-card">
            <div className="card-step-header">
              <span className="step-badge">{t.importForm.step1}</span>
              <h3>{t.importForm.sourceHeading}</h3>
            </div>
            <div className="mode-switch" aria-label={t.importForm.sourceAria}>
              <button type="button" aria-pressed={source === 'local'} onClick={() => switchSource('local')} disabled={busy}>
                <FileVideo size={15} aria-hidden="true" />{t.importForm.sourceLocal}
              </button>
              {urlImportEnabled && (
                <button type="button" aria-pressed={source === 'url'} onClick={() => switchSource('url')} disabled={busy}>
                  <Link2 size={15} aria-hidden="true" />{t.importForm.sourceUrl}
                </button>
              )}
            </div>
            {source === 'local' ? (
              <div className="field">
                <label htmlFor="video-file">{t.importForm.chooseVideo}</label>
                <div className={`file-dropzone${file ? ' has-file' : ''}`}>
                  <UploadCloud size={26} className="dropzone-icon" aria-hidden="true" />
                  <p className="dropzone-title">{file ? file.name : t.importForm.dropzonePrompt}</p>
                  <input ref={inputRef} id="video-file" name="video" type="file" accept={acceptAttr} required disabled={busy} onChange={(e) => { setFile(e.target.files?.[0] ?? null); setRights(false) }} aria-describedby="file-help" />
                </div>
                <span className="field-help" id="file-help">{t.importForm.fileHelp(extsLabel)}</span>
              </div>
            ) : (
              <>
                <div className="field">
                  <label htmlFor="video-url">{t.importForm.urlLabel}</label>
                  <input id="video-url" name="video-url" type="url" placeholder="https://www.bilibili.com/video/BVxxxxxxxxxx/" required maxLength={4096} autoComplete="off" spellCheck={false} value={url} onChange={(e) => { setUrl(e.target.value); setRights(false) }} disabled={busy} aria-describedby="url-help" />
                  <span className="field-help" id="url-help">{t.importForm.urlHelp(platformsLabel)}</span>
                </div>
                <label className="rights-confirmation combine-visual-option">
                  <input type="checkbox" id="combine-visual" checked={combineVisual} disabled={busy} onChange={e => setCombineVisual(e.target.checked)} />
                  <span>{t.importForm.combineVisualLabel}</span>
                </label>
              </>
            )}
          </div>

          <div className="form-card">
            <div className="card-step-header">
              <span className="step-badge">{t.importForm.step2}</span>
              <h3>{t.importForm.noteSettingsHeading}</h3>
            </div>
            {availableModels.length > 1 && (
              <div className="field">
                <label htmlFor="processing-model">{t.importForm.processingModelLabel}</label>
                <select id="processing-model" value={selectedModel} disabled={busy} onChange={e => setModel(e.target.value)}>
                  {availableModels.map(id => (
                    <option key={id} value={id}>{formatModelName(id, language)}{id === defaultModel ? t.importForm.defaultSuffix : ''}</option>
                  ))}
                </select>
                <span className="field-help">{t.importForm.modelHelp}</span>
              </div>
            )}
            {availableAsrModels.length > 1 && (
              <div className="field">
                <label htmlFor="asr-model">{t.importForm.asrModelLabel}</label>
                <select id="asr-model" value={selectedAsrModel} disabled={busy} onChange={e => setAsrModel(e.target.value)}>
                  {availableAsrModels.map(id => (
                    <option key={id} value={id}>{formatModelName(id, language)}{id === defaultAsrModel ? t.importForm.defaultSuffix : ''}</option>
                  ))}
                </select>
                <span className="field-help">{t.importForm.asrModelHelp}</span>
              </div>
            )}
            <div className="field-row">
              <div className="field">
                <label htmlFor="note-language">{t.importForm.outputLanguageLabel}</label>
                <select id="note-language" value={outputLanguage} disabled={busy} onChange={e => { languageManuallySet.current = true; setOutputLanguage(e.target.value === 'en' ? 'en' : 'zh') }}>
                  <option value="zh">{t.format.noteLanguages.zh}{language === 'zh' ? t.importForm.defaultSuffix : ''}</option>
                  <option value="en">{t.format.noteLanguages.en}{language === 'en' ? t.importForm.defaultSuffix : ''}</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="note-style">{t.importForm.noteStyleLabel}</label>
                <select id="note-style" value={noteStyle} disabled={busy} onChange={e => setNoteStyle(e.target.value as NoteStyle)}>
                  <option value="detailed">{t.format.noteStyles.detailed}{t.importForm.defaultSuffix}</option>
                  <option value="minimal">{t.format.noteStyles.minimal}</option>
                  <option value="tutorial">{t.format.noteStyles.tutorial}</option>
                  <option value="meeting_minutes">{t.format.noteStyles.meeting_minutes}</option>
                </select>
              </div>
            </div>
            <div className="field field-last">
              <label htmlFor="extra-prompt">{t.importForm.extraPromptLabel}</label>
              <textarea id="extra-prompt" rows={3} maxLength={MAX_EXTRA_PROMPT} value={extraPrompt} disabled={busy} placeholder={t.importForm.extraPromptPlaceholder} onChange={e => setExtraPrompt(e.target.value)} aria-describedby="extra-prompt-help" />
              <span className="field-help" id="extra-prompt-help">{t.importForm.extraPromptHelp(extraPrompt.length, MAX_EXTRA_PROMPT)}</span>
            </div>
          </div>
        </div>

        <aside className="import-aside">
          <div className="form-card import-summary-card">
            <h3>{t.importForm.summaryHeading}</h3>
            <dl className="import-summary-list">
              <div><dt>{t.importForm.summarySource}</dt><dd>{source === 'local' ? t.importForm.sourceLocal : t.importForm.sourceUrl}</dd></div>
              <div><dt>{t.importForm.summaryLanguage}</dt><dd>{t.format.noteLanguages[outputLanguage]}</dd></div>
              <div><dt>{t.importForm.summaryStyle}</dt><dd>{t.format.noteStyles[noteStyle]}</dd></div>
              {availableModels.length > 1 && <div><dt>{t.importForm.summaryModel}</dt><dd>{formatModelName(selectedModel, language)}</dd></div>}
              {availableAsrModels.length > 1 && <div><dt>{t.importForm.summaryAsrModel}</dt><dd>{formatModelName(selectedAsrModel, language)}</dd></div>}
            </dl>
            <label className="rights-confirmation">
              <input type="checkbox" checked={rights} onChange={e => setRights(e.target.checked)} disabled={busy} required />
              <span>{t.importForm.rightsLabel}</span>
            </label>
            {error && <p className="message error" role="alert">{error}</p>}
            {message && <p className="message notice" role="status">{message}</p>}
            {busy && (
              <div className="transfer-status" role="status">
                <span>{source === 'local' ? (progress === 100 ? t.importForm.uploadVerifying : t.importForm.uploadUploading) : t.importForm.urlSubmitting}</span>
                {source === 'local' && progress !== null && progress < 100
                  ? <><progress value={progress} max={100} aria-label={t.importForm.uploadProgressAria} /><span className="tabular">{progress}%</span></>
                  : <progress aria-label={t.importForm.waitVerifyAria} />}
                <span className="field-help">{t.importForm.transferHint}</span>
              </div>
            )}
            <div className="import-actions">
              <button type="submit" className="primary" disabled={busy}>{busy ? t.importForm.submitting : t.importForm.submitBtn}</button>
              {busy && source === 'local' && <button type="button" className="secondary" onClick={() => activeRef.current?.abort()}>{t.importForm.abortBtn}</button>}
            </div>
            {result && (
              <div className="import-success" role="status">
                <div className="import-success-head"><CheckCircle2 size={16} aria-hidden="true" /><strong>{t.importForm.successTitle}</strong></div>
                <p>{result.filename}</p>
                <span>
                  {result.source_type === 'LOCAL' && typeof result.duration_seconds === 'number'
                    ? t.importForm.successMetaLocal(Math.ceil(result.duration_seconds))
                    : t.importForm.successMetaUrl}
                </span>
                {result.source_type === 'LOCAL' && result.has_audio === false && <p>{t.importForm.noAudioNotice}</p>}
                {onViewTasks && <button type="button" className="secondary view-tasks-btn" onClick={onViewTasks}>{t.importForm.viewTasksBtn}<ArrowRight size={14} aria-hidden="true" /></button>}
              </div>
            )}
          </div>
        </aside>
      </form>
    </section>
  )
}
