import { useCallback, useEffect, useRef, useState } from 'react'
import type { DragEvent, FormEvent, KeyboardEvent } from 'react'
import { ArrowRight, CheckCircle2, FileVideo, Link2, UploadCloud } from 'lucide-react'
import { submitUrlImport, uploadLocalVideo } from '../api/inputs'
import type { TransferResult } from '../api/inputs'
import { MESSAGES, useI18n } from '../i18n'
import type { NoteLanguage, NoteStyle, UILanguage } from '../types/auth'
import type { AvailableModelGroup, ModelSelectionRef } from '../types/models'
import type { PlatformInfo } from '../types/result'
import type { ImportedTask } from '../types/task'
import { DEFAULT_SUPPORTED_EXTENSIONS, formatFileSize, formatModelName } from '../utils/format'
import { validImportedTask } from '../utils/validation'

const COMPOSITE_SEP = '::'
function encodeChoice(providerId: string, modelId: string): string {
  return `${providerId}${COMPOSITE_SEP}${modelId}`
}
function decodeChoice(value: string): { providerId?: string; modelId: string } {
  const idx = value.indexOf(COMPOSITE_SEP)
  if (idx <= 0) return { modelId: value }
  return { providerId: value.slice(0, idx), modelId: value.slice(idx + COMPOSITE_SEP.length) }
}

type Source = 'local' | 'url'
const MAX_EXTRA_PROMPT = 500

function hasDraggedFiles(dataTransfer: DataTransfer | null): boolean {
  if (!dataTransfer) return false
  return Array.from(dataTransfer.types).includes('Files')
}

function getFileExtension(name: string): string {
  const dot = name.lastIndexOf('.')
  if (dot <= 0 || dot === name.length - 1) return ''
  return name.slice(dot).toLowerCase()
}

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
  active = true,
  csrfToken,
  authenticated = true,
  availableModels,
  defaultModel,
  availableAsrModels,
  defaultAsrModel,
  videoModelGroups,
  videoModelDefault,
  asrModelGroups,
  asrModelDefault,
  modelsLoaded = false,
  urlImportEnabled,
  enabledPlatforms,
  supportedExtensions = DEFAULT_SUPPORTED_EXTENSIONS,
  maxUploadBytes = 2_000_000_000,
  onRequireAuth,
  onOpenModelSettings,
  onExpired,
  onImported,
  onViewTasks,
}: {
  active?: boolean
  csrfToken: string
  authenticated?: boolean
  availableModels: string[]
  defaultModel: string
  availableAsrModels: string[]
  defaultAsrModel: string
  videoModelGroups?: AvailableModelGroup[]
  videoModelDefault?: ModelSelectionRef | null
  asrModelGroups?: AvailableModelGroup[]
  asrModelDefault?: ModelSelectionRef | null
  modelsLoaded?: boolean
  urlImportEnabled: boolean
  enabledPlatforms: PlatformInfo[]
  supportedExtensions?: string[]
  maxUploadBytes?: number
  onRequireAuth?: () => void
  onOpenModelSettings?: () => void
  onExpired: () => void
  onImported?: () => void
  onViewTasks?: () => void
}) {
  const { language, t } = useI18n()
  const languageRef = useRef<UILanguage>(language)
  languageRef.current = language

  const [source, setSource] = useState<Source>('local')
  const [modelChoice, setModelChoice] = useState('')
  const [asrModelChoice, setAsrModelChoice] = useState('')
  const [outputLanguage, setOutputLanguage] = useState<NoteLanguage>(() => language)
  const languageManuallySet = useRef(false)
  const [noteStyle, setNoteStyle] = useState<NoteStyle>('detailed')
  const [extraPrompt, setExtraPrompt] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState('')
  const [pageDragOver, setPageDragOver] = useState(false)
  const [dropzoneDragOver, setDropzoneDragOver] = useState(false)
  const [url, setUrl] = useState('')
  const [rights, setRights] = useState(false)
  const [combineVisual, setCombineVisual] = useState(false)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<number | null>(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [result, setResult] = useState<ImportedTask | null>(null)

  const inputRef = useRef<HTMLInputElement>(null)
  const pageDragDepthRef = useRef(0)
  const dropzoneDragDepthRef = useRef(0)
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

  const useDynamicModels = authenticated && modelsLoaded
  const effectiveVideoGroups: AvailableModelGroup[] = useDynamicModels
    ? (videoModelGroups ?? [])
    : availableModels.length > 0
      ? [{ provider_id: '', provider_name: '', provider_type: 'built-in', models: availableModels }]
      : []
  const effectiveAsrGroups: AvailableModelGroup[] = useDynamicModels
    ? (asrModelGroups ?? [])
    : availableAsrModels.length > 0
      ? [{ provider_id: '', provider_name: '', provider_type: 'built-in', models: availableAsrModels }]
      : []

  const allVideoOptions = effectiveVideoGroups.flatMap(g =>
    g.models.map(m => ({ key: g.provider_id ? encodeChoice(g.provider_id, m) : m, providerId: g.provider_id || undefined, providerName: g.provider_name, modelId: m }))
  )
  const allAsrOptions = effectiveAsrGroups.flatMap(g =>
    g.models.map(m => ({ key: g.provider_id ? encodeChoice(g.provider_id, m) : m, providerId: g.provider_id || undefined, providerName: g.provider_name, modelId: m }))
  )

  const defaultVideoKey = useDynamicModels && videoModelDefault
    ? encodeChoice(videoModelDefault.provider_id, videoModelDefault.model_id)
    : (allVideoOptions.find(o => o.modelId === defaultModel)?.key ?? allVideoOptions[0]?.key ?? '')
  const defaultAsrKey = useDynamicModels && asrModelDefault
    ? encodeChoice(asrModelDefault.provider_id, asrModelDefault.model_id)
    : (allAsrOptions.find(o => o.modelId === defaultAsrModel)?.key ?? allAsrOptions[0]?.key ?? '')

  const selectedVideoKey = allVideoOptions.some(o => o.key === modelChoice) ? modelChoice : defaultVideoKey
  const selectedAsrKey = allAsrOptions.some(o => o.key === asrModelChoice) ? asrModelChoice : defaultAsrKey
  const selectedVideo = decodeChoice(selectedVideoKey)
  const selectedAsr = decodeChoice(selectedAsrKey)
  const selectedModel = selectedVideo.modelId
  const selectedAsrModel = selectedAsr.modelId

  const missingVideoModels = useDynamicModels && allVideoOptions.length === 0
  const missingAsrModels = useDynamicModels && allAsrOptions.length === 0
  const missingRequiredModels = missingVideoModels || missingAsrModels
  const acceptAttr = supportedExtensions.join(',')
  const extsLabel = supportedExtensions.map(e => e.replace('.', '').toUpperCase()).join(' / ')
  const platformsLabel = enabledPlatforms.length > 0 ? enabledPlatforms.map(p => p.name).join(' / ') : 'Bilibili'
  const isDragActive = active && source === 'local' && !busy

  const handleSelectedFiles = useCallback((files: FileList | null, items?: DataTransferItemList | null) => {
    const m = MESSAGES[languageRef.current].importForm
    if (items && Array.from(items).some(item => item.webkitGetAsEntry?.()?.isDirectory)) {
      setFileError(m.errFolderNotSupported)
      return
    }
    if (!files || files.length === 0) return
    if (files.length > 1) {
      setFileError(m.errMultipleFiles)
      return
    }
    const candidate = files[0]
    if (candidate.size === 0) {
      setFileError(m.errEmptyFile)
      return
    }
    if (candidate.size > maxUploadBytes) {
      setFileError(m.errFileTooLarge)
      return
    }
    const ext = getFileExtension(candidate.name)
    const normalizedExts = supportedExtensions.map(item => item.toLowerCase())
    if (!ext || !normalizedExts.includes(ext)) {
      setFileError(m.errUnsupportedExtension(extsLabel))
      return
    }
    setFile(candidate)
    setRights(false)
    setFileError('')
    setError('')
    setMessage('')
  }, [extsLabel, maxUploadBytes, supportedExtensions])

  const handleSelectedFilesRef = useRef(handleSelectedFiles)
  handleSelectedFilesRef.current = handleSelectedFiles

  const resetDragState = useCallback(() => {
    pageDragDepthRef.current = 0
    dropzoneDragDepthRef.current = 0
    setPageDragOver(false)
    setDropzoneDragOver(false)
  }, [])

  useEffect(() => {
    if (!isDragActive) {
      resetDragState()
      return
    }

    const onWindowDragEnter = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      event.preventDefault()
      pageDragDepthRef.current += 1
      setPageDragOver(true)
    }

    const onWindowDragOver = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      event.preventDefault()
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
    }

    const onWindowDragLeave = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      pageDragDepthRef.current = Math.max(0, pageDragDepthRef.current - 1)
      if (pageDragDepthRef.current === 0) {
        setPageDragOver(false)
      }
    }

    const onWindowDrop = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      event.preventDefault()
      resetDragState()
      handleSelectedFilesRef.current(event.dataTransfer?.files ?? null, event.dataTransfer?.items ?? null)
    }

    const onWindowReset = () => {
      resetDragState()
    }

    window.addEventListener('dragenter', onWindowDragEnter)
    window.addEventListener('dragover', onWindowDragOver)
    window.addEventListener('dragleave', onWindowDragLeave)
    window.addEventListener('drop', onWindowDrop)
    window.addEventListener('dragend', onWindowReset)
    window.addEventListener('blur', onWindowReset)

    return () => {
      window.removeEventListener('dragenter', onWindowDragEnter)
      window.removeEventListener('dragover', onWindowDragOver)
      window.removeEventListener('dragleave', onWindowDragLeave)
      window.removeEventListener('drop', onWindowDrop)
      window.removeEventListener('dragend', onWindowReset)
      window.removeEventListener('blur', onWindowReset)
    }
  }, [isDragActive, resetDragState])

  function openFilePicker() {
    if (busy) return
    inputRef.current?.click()
  }

  function clearFile() {
    setFile(null)
    setRights(false)
    setFileError('')
    if (inputRef.current) inputRef.current.value = ''
  }

  function handleDropzoneKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (busy || event.target !== event.currentTarget) return
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      openFilePicker()
    }
  }

  function handleDropzoneDragEnter(event: DragEvent<HTMLDivElement>) {
    if (!isDragActive || !hasDraggedFiles(event.dataTransfer)) return
    event.preventDefault()
    dropzoneDragDepthRef.current += 1
    setDropzoneDragOver(true)
  }

  function handleDropzoneDragOver(event: DragEvent<HTMLDivElement>) {
    if (!isDragActive || !hasDraggedFiles(event.dataTransfer)) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'copy'
  }

  function handleDropzoneDragLeave(event: DragEvent<HTMLDivElement>) {
    if (!isDragActive || !hasDraggedFiles(event.dataTransfer)) return
    dropzoneDragDepthRef.current = Math.max(0, dropzoneDragDepthRef.current - 1)
    if (dropzoneDragDepthRef.current === 0) {
      setDropzoneDragOver(false)
    }
  }

  function handleDropzoneDrop(event: DragEvent<HTMLDivElement>) {
    if (!isDragActive || !hasDraggedFiles(event.dataTransfer)) return
    event.preventDefault()
    event.stopPropagation()
    resetDragState()
    handleSelectedFiles(event.dataTransfer.files, event.dataTransfer.items)
  }

  function switchSource(next: Source) {
    if (runningRef.current) return
    setSource(next)
    setCombineVisual(false)
    setRights(false)
    setFileError('')
    setError('')
    setMessage('')
    resetDragState()
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!authenticated) { onRequireAuth?.(); return }
    if (runningRef.current) return
    setError('')
    setMessage('')
    setResult(null)
    if (missingRequiredModels) {
      setError(missingVideoModels ? t.importForm.noVideoModelWarning : t.importForm.noAsrModelWarning)
      return
    }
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
            modelProviderId: selectedVideo.providerId,
            defaultModel,
            asrModel: selectedAsrModel,
            asrProviderId: selectedAsr.providerId,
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
            modelProviderId: selectedVideo.providerId,
            defaultModel,
            asrModel: selectedAsrModel,
            asrProviderId: selectedAsr.providerId,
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
      setFileError('')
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
                <div
                  className={`file-dropzone${file ? ' has-file' : ''}${dropzoneDragOver ? ' is-dragging' : ''}${fileError ? ' has-error' : ''}${busy ? ' is-disabled' : ''}`}
                  role="button"
                  tabIndex={busy ? -1 : 0}
                  aria-disabled={busy}
                  aria-describedby={fileError ? 'file-help file-error' : 'file-help'}
                  onClick={openFilePicker}
                  onKeyDown={handleDropzoneKeyDown}
                  onDragEnter={handleDropzoneDragEnter}
                  onDragOver={handleDropzoneDragOver}
                  onDragLeave={handleDropzoneDragLeave}
                  onDrop={handleDropzoneDrop}
                >
                  {file ? (
                    <>
                      <FileVideo size={28} className="dropzone-icon" aria-hidden="true" />
                      <p className="dropzone-title">{file.name}</p>
                      <span className="dropzone-meta tabular">{formatFileSize(file.size)}</span>
                      <div className="dropzone-actions">
                        <button
                          type="button"
                          className="dropzone-btn"
                          disabled={busy}
                          onClick={(e) => { e.stopPropagation(); openFilePicker() }}
                        >
                          {t.importForm.replaceFileBtn}
                        </button>
                        <button
                          type="button"
                          className="dropzone-btn dropzone-clear-btn"
                          disabled={busy}
                          onClick={(e) => { e.stopPropagation(); clearFile() }}
                        >
                          {t.importForm.clearFileBtn}
                        </button>
                      </div>
                    </>
                  ) : (
                    <>
                      <UploadCloud size={28} className="dropzone-icon" aria-hidden="true" />
                      <p className="dropzone-title">
                        {dropzoneDragOver ? t.importForm.dropzoneActive : t.importForm.dropzonePrompt}
                      </p>
                      <div className="dropzone-actions">
                        <button
                          type="button"
                          className="dropzone-btn"
                          disabled={busy}
                          onClick={(e) => { e.stopPropagation(); openFilePicker() }}
                        >
                          {t.importForm.chooseFileBtn}
                        </button>
                      </div>
                    </>
                  )}
                  <input
                    ref={inputRef}
                    id="video-file"
                    name="video"
                    type="file"
                    className="sr-only"
                    tabIndex={-1}
                    accept={acceptAttr}
                    disabled={busy}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => {
                      handleSelectedFiles(e.target.files)
                      e.target.value = ''
                    }}
                    aria-describedby={fileError ? 'file-help file-error' : 'file-help'}
                  />
                </div>
                {fileError && <p className="message error dropzone-error" id="file-error" role="alert">{fileError}</p>}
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
            <div className="field">
              <label htmlFor="processing-model">{t.importForm.processingModelLabel}</label>
              {missingVideoModels ? (
                <div className="message error" role="alert">
                  <span>{t.importForm.noVideoModelWarning}</span>
                  {onOpenModelSettings && (
                    <button type="button" className="secondary" style={{ marginLeft: 8 }} onClick={onOpenModelSettings}>
                      {t.importForm.openModelSettingsBtn}
                    </button>
                  )}
                </div>
              ) : (
                <select id="processing-model" value={selectedVideoKey} disabled={busy || allVideoOptions.length === 0} onChange={e => setModelChoice(e.target.value)}>
                  {effectiveVideoGroups.map(group =>
                    group.provider_name ? (
                      <optgroup key={group.provider_id || group.provider_name} label={group.provider_name}>
                        {group.models.map(id => {
                          const val = group.provider_id ? encodeChoice(group.provider_id, id) : id
                          return (
                            <option key={val} value={val}>
                              {formatModelName(id, language)}{val === defaultVideoKey ? t.importForm.defaultSuffix : ''}
                            </option>
                          )
                        })}
                      </optgroup>
                    ) : (
                      group.models.map(id => (
                        <option key={id} value={id}>
                          {formatModelName(id, language)}{id === defaultModel ? t.importForm.defaultSuffix : ''}
                        </option>
                      ))
                    )
                  )}
                </select>
              )}
              <span className="field-help">{t.importForm.modelHelp}</span>
            </div>
            <div className="field">
              <label htmlFor="asr-model">{t.importForm.asrModelLabel}</label>
              {missingAsrModels ? (
                <div className="message error" role="alert">
                  <span>{t.importForm.noAsrModelWarning}</span>
                  {onOpenModelSettings && (
                    <button type="button" className="secondary" style={{ marginLeft: 8 }} onClick={onOpenModelSettings}>
                      {t.importForm.openModelSettingsBtn}
                    </button>
                  )}
                </div>
              ) : (
                <select id="asr-model" value={selectedAsrKey} disabled={busy || allAsrOptions.length === 0} onChange={e => setAsrModelChoice(e.target.value)}>
                  {effectiveAsrGroups.map(group =>
                    group.provider_name ? (
                      <optgroup key={group.provider_id || group.provider_name} label={group.provider_name}>
                        {group.models.map(id => {
                          const val = group.provider_id ? encodeChoice(group.provider_id, id) : id
                          return (
                            <option key={val} value={val}>
                              {formatModelName(id, language)}{val === defaultAsrKey ? t.importForm.defaultSuffix : ''}
                            </option>
                          )
                        })}
                      </optgroup>
                    ) : (
                      group.models.map(id => (
                        <option key={id} value={id}>
                          {formatModelName(id, language)}{id === defaultAsrModel ? t.importForm.defaultSuffix : ''}
                        </option>
                      ))
                    )
                  )}
                </select>
              )}
              <span className="field-help">{t.importForm.asrModelHelp}</span>
            </div>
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
              {allVideoOptions.length > 0 && <div><dt>{t.importForm.summaryModel}</dt><dd>{formatModelName(selectedModel, language)}</dd></div>}
              {allAsrOptions.length > 0 && <div><dt>{t.importForm.summaryAsrModel}</dt><dd>{formatModelName(selectedAsrModel, language)}</dd></div>}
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
              <button type="submit" className="primary" disabled={busy || missingRequiredModels}>{busy ? t.importForm.submitting : t.importForm.submitBtn}</button>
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
      {pageDragOver && isDragActive && (
        <div className="page-drop-overlay" aria-hidden="true">
          <div className="page-drop-card">
            <UploadCloud size={44} className="page-drop-icon" />
            <p className="page-drop-title">{t.importForm.dropOverlayTitle}</p>
            <span className="page-drop-hint">{t.importForm.dropOverlayHint(extsLabel)}</span>
          </div>
        </div>
      )}
    </section>
  )
}
