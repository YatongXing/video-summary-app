import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowRight, CheckCircle2, FileVideo, Link2, UploadCloud } from 'lucide-react'
import { validTaskId } from './TaskIdentifier'
import { apiFetch } from './api'
import { DEEPSEEK_MODEL, DEFAULT_ASR_MODEL, QWEN_MODEL, formatModelName } from './format'
import type { NoteLanguage, NoteStyle } from './format'
import { MESSAGES, useI18n } from './i18n'
import type { UILanguage } from './i18n'

export { DEEPSEEK_MODEL, QWEN_MODEL }

type Imported = { id: string; status: 'QUEUED'; filename: string; duration_seconds: number; has_audio: boolean; has_subtitles?: boolean; evidence?: 'PLATFORM_SUBTITLES' | 'AUDIO_ONLY' | 'FULL_MEDIA'; output_language?: NoteLanguage; note_style?: NoteStyle }
type Model = string
type Source = 'local' | 'bilibili'
type TransferResult = { status: number; body: unknown }
const MAX_EXTRA_PROMPT = 500

function imported(value: unknown): value is Imported {
  if (!value || typeof value !== 'object') return false
  const v = value as Partial<Imported>
  return typeof v.id === 'string' && validTaskId(v.id) && v.status === 'QUEUED' && typeof v.filename === 'string'
    && typeof v.duration_seconds === 'number' && Number.isFinite(v.duration_seconds)
    && v.duration_seconds > 0 && typeof v.has_audio === 'boolean'
}

function importError(status: number, body: unknown, language: UILanguage): string {
  const m = MESSAGES[language].importForm
  const code = body && typeof body === 'object' && 'code' in body ? String(body.code) : ''
  if (m.apiErrors[code]) return m.apiErrors[code]
  if (status === 401) return m.errStatus401
  if (status === 403) return m.errStatus403
  if (status === 413) return m.errStatus413
  if (status === 415) return m.errStatus415
  if (status === 400 || status === 422) return m.errStatus400
  if (status === 429) return m.errStatus429
  if (status === 408 || status === 504) return m.errStatus408
  return m.errStatusDefault
}

function parseBody(text: string): unknown {
  try { return JSON.parse(text) as unknown } catch { return null }
}

export default function ImportForm({ csrfToken, authenticated = true, deepseekAvailable = false, availableModels, defaultModel, availableAsrModels, defaultAsrModel, bilibiliAvailable, onRequireAuth, onExpired, onImported, onViewTasks }: {
  csrfToken: string; authenticated?: boolean; deepseekAvailable?: boolean; availableModels?: string[]; defaultModel?: string; availableAsrModels?: string[]; defaultAsrModel?: string; bilibiliAvailable: boolean; onRequireAuth?: () => void; onExpired: () => void; onImported?: () => void; onViewTasks?: () => void
}) {
  const { language, t } = useI18n()
  const languageRef = useRef<UILanguage>(language)
  languageRef.current = language
  const models = availableModels && availableModels.length > 0
    ? availableModels
    : deepseekAvailable
      ? [QWEN_MODEL, DEEPSEEK_MODEL]
      : [QWEN_MODEL]
  const resolvedDefaultModel = defaultModel && models.includes(defaultModel) ? defaultModel : models[0]
  const asrModels = availableAsrModels && availableAsrModels.length > 0
    ? availableAsrModels
    : [DEFAULT_ASR_MODEL]
  const resolvedDefaultAsrModel = defaultAsrModel && asrModels.includes(defaultAsrModel) ? defaultAsrModel : asrModels[0]
  const [source, setSource] = useState<Source>('local')
  const [model, setModel] = useState<Model>(resolvedDefaultModel)
  const [asrModel, setAsrModel] = useState<Model>(resolvedDefaultAsrModel)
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
  const [result, setResult] = useState<Imported | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const active = useRef<{ abort: () => void } | null>(null)
  const running = useRef(false)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; active.current?.abort() }
  }, [])

  useEffect(() => {
    if (!languageManuallySet.current) {
      setOutputLanguage(language)
    }
  }, [language])

  function switchSource(next: Source) {
    if (running.current) return
    setSource(next)
    setCombineVisual(false)
    setRights(false)
    setError('')
    setMessage('')
  }

  function upload(
    selected: File,
    selectedModel: Model,
    selectedAsrModel: Model,
    selectedLanguage: NoteLanguage,
    selectedStyle: NoteStyle,
    extra: string,
  ): Promise<TransferResult> {
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest()
      active.current = request
      request.open('POST', '/api/inputs/upload')
      request.withCredentials = true
      request.setRequestHeader('Content-Type', 'application/octet-stream')
      request.setRequestHeader('X-Video-Filename', encodeURIComponent(selected.name))
      request.setRequestHeader('X-Upload-Authorized', 'true')
      request.setRequestHeader('X-Note-Language', selectedLanguage)
      request.setRequestHeader('X-Note-Style', selectedStyle)
      if (extra) request.setRequestHeader('X-Note-Extra-Prompt', encodeURIComponent(extra))
      if (selectedModel !== resolvedDefaultModel) request.setRequestHeader('X-Video-Model', selectedModel)
      if (selectedAsrModel !== resolvedDefaultAsrModel) request.setRequestHeader('X-ASR-Model', selectedAsrModel)
      request.setRequestHeader('X-CSRF-Token', csrfToken)
      request.upload.onprogress = (event) => {
        if (mounted.current && event.lengthComputable && event.total > 0) {
          setProgress(Math.min(100, Math.floor(event.loaded / event.total * 100)))
        }
      }
      request.onload = () => resolve({ status: request.status, body: parseBody(request.responseText) })
      request.onerror = () => reject(new Error('Network unavailable'))
      request.onabort = () => reject(new DOMException('Request stopped', 'AbortError'))
      request.send(selected)
    })
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!authenticated) {
      onRequireAuth?.()
      return
    }
    if (running.current) return
    setError('')
    setMessage('')
    setResult(null)
    if (!rights) { setError(t.importForm.errRightsRequired); return }
    if (source === 'local' && (!file || file.size === 0 || file.size > 2_000_000_000)) {
      setError(file && file.size > 2_000_000_000 ? t.importForm.errFileTooLarge : t.importForm.errEmptyFile)
      return
    }
    if (source === 'bilibili') {
      if (!bilibiliAvailable) { setError(t.importForm.errBilibiliDisabled); return }
      try {
        const parsed = new URL(url.trim())
        if (parsed.protocol !== 'https:' || !['bilibili.com', 'www.bilibili.com'].includes(parsed.host) || parsed.username || parsed.password) throw new Error('Invalid URL')
      } catch { setError(t.importForm.errBilibiliUrl); return }
    }
    const cleanedExtra = extraPrompt.trim()
    if (cleanedExtra.length > MAX_EXTRA_PROMPT) {
      setError(t.importForm.errExtraPromptLength(MAX_EXTRA_PROMPT))
      return
    }
    const selectedModel = models.includes(model) ? model : resolvedDefaultModel
    const selectedAsrModel = asrModels.includes(asrModel) ? asrModel : resolvedDefaultAsrModel
    running.current = true
    setBusy(true)
    setProgress(source === 'local' ? 0 : null)
    try {
      let response: TransferResult
      if (source === 'local' && file) {
        response = await upload(file, selectedModel, selectedAsrModel, outputLanguage, noteStyle, cleanedExtra)
      } else {
        const controller = new AbortController()
        active.current = controller
        const fetched = await apiFetch('/api/inputs/bilibili', {
          method: 'POST',
          csrfToken,
          signal: controller.signal,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            url: url.trim(),
            rights_confirmed: true,
            output_language: outputLanguage,
            note_style: noteStyle,
            ...(cleanedExtra && { extra_prompt: cleanedExtra }),
            ...(combineVisual && { combine_visual: true }),
            ...(selectedModel !== resolvedDefaultModel && { model: selectedModel }),
            ...(selectedAsrModel !== resolvedDefaultAsrModel && { asr_model: selectedAsrModel }),
          }),
        })
        response = { status: fetched.status, body: await fetched.json().catch(() => null) }
      }
      if (!mounted.current) return
      if (response.status === 401) { onExpired(); return }
      if (response.status !== 201) { setError(importError(response.status, response.body, languageRef.current)); return }
      if (!imported(response.body)) { setError(MESSAGES[languageRef.current].importForm.errUnconfirmedResponse); return }
      setResult(response.body)
      onImported?.()
      setFile(null)
      setUrl('')
      setCombineVisual(false)
      setExtraPrompt('')
      setRights(false)
      if (input.current) input.current.value = ''
    } catch (caught) {
      if (!mounted.current) return
      if (caught instanceof DOMException && caught.name === 'AbortError') {
        setMessage(MESSAGES[languageRef.current].importForm.errAborted)
      } else {
        setError(MESSAGES[languageRef.current].importForm.errNetworkInterrupted)
      }
    } finally {
      running.current = false
      active.current = null
      if (mounted.current) { setBusy(false); setProgress(null) }
    }
  }

  const selectedModel = models.includes(model) ? model : resolvedDefaultModel
  const selectedAsrModel = asrModels.includes(asrModel) ? asrModel : resolvedDefaultAsrModel
  const modelLabel = formatModelName(selectedModel, language)
  const asrModelLabel = formatModelName(selectedAsrModel, language)

  return (
    <section className="import-section" aria-labelledby="import-title">
      <div className="page-header">
        <div>
          <h2 id="import-title">{t.importForm.title}</h2>
          <p className="import-description">{t.importForm.description}</p>
        </div>
      </div>
      <form className="import-layout" noValidate={!authenticated} onSubmit={(event) => void submit(event)} aria-busy={busy}>
        <div className="import-main">
          <div className="form-card">
            <div className="card-step-header">
              <span className="step-badge">{t.importForm.step1}</span>
              <h3>{t.importForm.sourceHeading}</h3>
            </div>
            <div className="mode-switch" aria-label={t.importForm.sourceAria}>
              <button type="button" aria-pressed={source === 'local'} onClick={() => switchSource('local')} disabled={busy}><FileVideo size={15} aria-hidden="true" />{t.importForm.sourceLocal}</button>
              {bilibiliAvailable && <button type="button" aria-pressed={source === 'bilibili'} onClick={() => switchSource('bilibili')} disabled={busy}><Link2 size={15} aria-hidden="true" />{t.importForm.sourceBilibili}</button>}
            </div>
            {source === 'local' ? (
              <div className="field">
                <label htmlFor="video-file">{t.importForm.chooseVideo}</label>
                <div className={`file-dropzone${file ? ' has-file' : ''}`}>
                  <UploadCloud size={26} className="dropzone-icon" aria-hidden="true" />
                  <p className="dropzone-title">{file ? file.name : t.importForm.dropzonePrompt}</p>
                  <input ref={input} id="video-file" name="video" type="file" accept=".mp4,.mov" required disabled={busy} onChange={(event) => { setFile(event.target.files?.[0] ?? null); setRights(false) }} aria-describedby="file-help" />
                </div>
                <span className="field-help" id="file-help">{t.importForm.fileHelp}</span>
              </div>
            ) : (
              <>
                <div className="field">
                  <label htmlFor="video-url">{t.importForm.bilibiliUrlLabel}</label>
                  <input id="video-url" name="video-url" type="url" placeholder="https://www.bilibili.com/video/BVxxxxxxxxxx/" required maxLength={4096} autoComplete="off" spellCheck={false} value={url} onChange={(event) => { setUrl(event.target.value); setRights(false) }} disabled={busy} aria-describedby="url-help" />
                  <span className="field-help" id="url-help">{t.importForm.bilibiliUrlHelp}</span>
                </div>
                <label className="rights-confirmation combine-visual-option"><input type="checkbox" id="combine-visual" checked={combineVisual} disabled={busy} onChange={event => setCombineVisual(event.target.checked)} /><span>{t.importForm.combineVisualLabel}</span></label>
              </>
            )}
          </div>

          <div className="form-card">
            <div className="card-step-header">
              <span className="step-badge">{t.importForm.step2}</span>
              <h3>{t.importForm.noteSettingsHeading}</h3>
            </div>
            {models.length > 1 && <div className="field">
              <label htmlFor="processing-model">{t.importForm.processingModelLabel}</label>
              <select id="processing-model" value={selectedModel} disabled={busy} onChange={event => setModel(event.target.value)}>
                {models.map(id => (
                  <option key={id} value={id}>
                    {formatModelName(id, language)}{id === resolvedDefaultModel ? t.importForm.defaultSuffix : ''}
                  </option>
                ))}
              </select>
              <span className="field-help">{t.importForm.modelHelp}</span>
            </div>}
            {asrModels.length > 1 && <div className="field">
              <label htmlFor="asr-model">{t.importForm.asrModelLabel}</label>
              <select id="asr-model" value={selectedAsrModel} disabled={busy} onChange={event => setAsrModel(event.target.value)}>
                {asrModels.map(id => (
                  <option key={id} value={id}>
                    {formatModelName(id, language)}{id === resolvedDefaultAsrModel ? t.importForm.defaultSuffix : ''}
                  </option>
                ))}
              </select>
              <span className="field-help">{t.importForm.asrModelHelp}</span>
            </div>}
            <div className="field-row">
              <div className="field">
                <label htmlFor="note-language">{t.importForm.outputLanguageLabel}</label>
                <select
                  id="note-language"
                  value={outputLanguage}
                  disabled={busy}
                  onChange={event => {
                    languageManuallySet.current = true
                    setOutputLanguage(event.target.value === 'en' ? 'en' : 'zh')
                  }}
                >
                  <option value="zh">{t.format.noteLanguages.zh}{language === 'zh' ? t.importForm.defaultSuffix : ''}</option>
                  <option value="en">{t.format.noteLanguages.en}{language === 'en' ? t.importForm.defaultSuffix : ''}</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="note-style">{t.importForm.noteStyleLabel}</label>
                <select id="note-style" value={noteStyle} disabled={busy} onChange={event => setNoteStyle(event.target.value as NoteStyle)}>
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
                onChange={(event) => setExtraPrompt(event.target.value)}
                aria-describedby="extra-prompt-help"
              />
              <span className="field-help" id="extra-prompt-help">{t.importForm.extraPromptHelp(extraPrompt.length, MAX_EXTRA_PROMPT)}</span>
            </div>
          </div>
        </div>

        <aside className="import-aside">
          <div className="form-card import-summary-card">
            <h3>{t.importForm.summaryHeading}</h3>
            <dl className="import-summary-list">
              <div><dt>{t.importForm.summarySource}</dt><dd>{source === 'local' ? t.importForm.sourceLocal : t.importForm.sourceBilibili}</dd></div>
              <div><dt>{t.importForm.summaryLanguage}</dt><dd>{t.format.noteLanguages[outputLanguage]}</dd></div>
              <div><dt>{t.importForm.summaryStyle}</dt><dd>{t.format.noteStyles[noteStyle]}</dd></div>
              {models.length > 1 && <div><dt>{t.importForm.summaryModel}</dt><dd>{modelLabel}</dd></div>}
              {asrModels.length > 1 && <div><dt>{t.importForm.summaryAsrModel}</dt><dd>{asrModelLabel}</dd></div>}
            </dl>
            <label className="rights-confirmation"><input type="checkbox" checked={rights} onChange={(event) => setRights(event.target.checked)} disabled={busy} required /><span>{t.importForm.rightsLabel}</span></label>
            {error && <p className="message error" role="alert">{error}</p>}
            {message && <p className="message notice" role="status">{message}</p>}
            {busy && <div className="transfer-status" role="status"><span>{source === 'local' ? progress === 100 ? t.importForm.uploadVerifying : t.importForm.uploadUploading : t.importForm.bilibiliImporting}</span>{source === 'local' && progress !== null && progress < 100 ? <><progress value={progress} max={100} aria-label={t.importForm.uploadProgressAria} /><span className="tabular">{progress}%</span></> : <progress aria-label={t.importForm.waitVerifyAria} />}<span className="field-help">{t.importForm.transferHint}</span></div>}
            <div className="import-actions"><button type="submit" className="primary" disabled={busy}>{busy ? t.importForm.submitting : t.importForm.submitBtn}</button>{busy && <button type="button" className="secondary" onClick={() => active.current?.abort()}>{t.importForm.abortBtn}</button>}</div>
            {result && <div className="import-success" role="status">
              <div className="import-success-head"><CheckCircle2 size={16} aria-hidden="true" /><strong>{t.importForm.successTitle}</strong></div>
              <p>{result.filename}</p>
              <span>{t.importForm.successMeta(Math.ceil(result.duration_seconds))}</span>
              {!result.has_audio && !result.has_subtitles && result.evidence !== 'PLATFORM_SUBTITLES' && <p>{t.importForm.noAudioNotice}</p>}
              {onViewTasks && <button type="button" className="secondary view-tasks-btn" onClick={onViewTasks}>{t.importForm.viewTasksBtn}<ArrowRight size={14} aria-hidden="true" /></button>}
            </div>}
          </div>
        </aside>
      </form>
    </section>
  )
}
