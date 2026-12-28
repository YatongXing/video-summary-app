import { useCallback, useEffect, useRef, useState } from 'react'
import type { DragEvent, FormEvent, KeyboardEvent } from 'react'
import { ArrowRight, CheckCircle2, FileVideo, Link2, UploadCloud } from 'lucide-react'
import { submitUrlImport, uploadLocalVideo, uploadLocalVideoPresigned } from '../api/inputs'
import type { TransferResult } from '../api/inputs'
import { MESSAGES, useI18n } from '../i18n'
import type { NoteLanguage, NoteStyle, UILanguage } from '../types/auth'
import type { AvailableModelGroup, ModelSelectionRef } from '../types/models'
import type { PlatformInfo } from '../types/result'
import type { ImportedTask } from '../types/task'
import { DEFAULT_SUPPORTED_EXTENSIONS } from '../utils/format'
import { validImportedTask } from '../utils/validation'
import LocalDropzone from './import/LocalDropzone'
import ModelConfigSection, {
  MAX_EXTRA_PROMPT,
  decodeModelChoice,
  encodeModelChoice,
} from './import/ModelConfigSection'

type Source = 'local' | 'url'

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
  if (status === 402) return m.errStatus402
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
  isAdmin = false,
  emailVerified = true,
  emailVerificationRequired = false,
  trialCredits = 0,
  paidCredits = 0,
  trialMaxDurationSeconds = 900,
  trialMaxUploadBytes = 200_000_000,
  presignedUploadEnabled = false,
  legacyDirectUploadEnabled = true,
  videoModelGroups = [],
  videoModelDefault = null,
  asrModelGroups = [],
  asrModelDefault = null,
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
  isAdmin?: boolean
  emailVerified?: boolean
  emailVerificationRequired?: boolean
  trialCredits?: number
  paidCredits?: number
  trialMaxDurationSeconds?: number
  trialMaxUploadBytes?: number
  presignedUploadEnabled?: boolean
  legacyDirectUploadEnabled?: boolean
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
  const [asrModelChoice, setAsrModelChoice] = useState<string | null>(null)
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

  const allVideoOptions = videoModelGroups.flatMap(g =>
    g.models.map(m => ({ key: encodeModelChoice(g.provider_id, m), modelId: m })),
  )
  const allAsrOptions = asrModelGroups.flatMap(g =>
    g.models.map(m => ({ key: encodeModelChoice(g.provider_id, m), modelId: m })),
  )
  const personalAsrOptions = asrModelGroups
    .filter(g => g.scope === 'personal')
    .flatMap(g => g.models.map(m => ({ key: encodeModelChoice(g.provider_id, m), modelId: m })))

  const defaultVideoKey = videoModelDefault
    ? encodeModelChoice(videoModelDefault.provider_id, videoModelDefault.model_id)
    : (allVideoOptions[0]?.key ?? '')
  const defaultAsrKey = asrModelDefault
    ? encodeModelChoice(asrModelDefault.provider_id, asrModelDefault.model_id)
    : (allAsrOptions[0]?.key ?? '')

  const selectedVideoKey = allVideoOptions.some(o => o.key === modelChoice) ? modelChoice : defaultVideoKey
  const selectedVideo = decodeModelChoice(selectedVideoKey)
  const selectedVideoGroup = videoModelGroups.find(g => g.provider_id === selectedVideo.providerId)
  const isPersonalVideo = selectedVideoGroup?.scope === 'personal'
  const allowNoAsrOption = isPersonalVideo && personalAsrOptions.length === 0 && allAsrOptions.length > 0
  const effectiveDefaultAsrKey = isPersonalVideo
    ? (personalAsrOptions.length > 0
      ? (personalAsrOptions.some(o => o.key === defaultAsrKey) ? defaultAsrKey : personalAsrOptions[0].key)
      : '')
    : defaultAsrKey
  const selectedAsrKey = asrModelChoice === '' && allowNoAsrOption
    ? ''
    : (asrModelChoice && allAsrOptions.some(o => o.key === asrModelChoice) ? asrModelChoice : effectiveDefaultAsrKey)
  const selectedAsr = decodeModelChoice(selectedAsrKey)

  const trialUploadCapApplies = authenticated && !isAdmin && paidCredits <= 0 && trialMaxUploadBytes < maxUploadBytes
  const effectiveMaxUploadBytes = trialUploadCapApplies ? trialMaxUploadBytes : maxUploadBytes
  const trialUploadCapMb = trialUploadCapApplies ? Math.max(1, Math.floor(effectiveMaxUploadBytes / 1_000_000)) : null

  const handleVideoChange = useCallback((nextVideoKey: string) => {
    setModelChoice(nextVideoKey)
    const nextVideoPid = decodeModelChoice(nextVideoKey).providerId
    const nextVideoGroup = videoModelGroups.find(g => g.provider_id === nextVideoPid)
    if (nextVideoGroup?.scope === 'personal' && asrModelChoice) {
      const currentAsrPid = decodeModelChoice(asrModelChoice).providerId
      const currentAsrGroup = asrModelGroups.find(g => g.provider_id === currentAsrPid)
      if (currentAsrGroup?.scope === 'global') {
        setAsrModelChoice(null)
      }
    }
  }, [asrModelChoice, asrModelGroups, videoModelGroups])

  const missingVideoModels = authenticated && modelsLoaded && allVideoOptions.length === 0
  const acceptAttr = supportedExtensions.join(',')
  const extsLabel = supportedExtensions.map(e => e.replace('.', '').toUpperCase()).join(' / ')
  const platformsLabel = enabledPlatforms.length > 0 ? enabledPlatforms.map(p => p.name).join(' / ') : 'Bilibili / YouTube'
  const isDragActive = active && source === 'local' && !busy

  const handleSelectedFiles = useCallback((files: FileList | null, items?: DataTransferItemList | null) => {
    const m = MESSAGES[languageRef.current].importForm
    if (items && Array.from(items).some(item => item.webkitGetAsEntry?.()?.isDirectory)) {
      setFileError(m.errFolderNotSupported); return
    }
    if (!files || files.length === 0) return
    if (files.length > 1) { setFileError(m.errMultipleFiles); return }
    const candidate = files[0]
    if (candidate.size === 0) { setFileError(m.errEmptyFile); return }
    if (candidate.size > effectiveMaxUploadBytes) {
      setFileError(trialUploadCapApplies && candidate.size <= maxUploadBytes
        ? m.errTrialFileTooLarge(trialUploadCapMb!)
        : m.errFileTooLarge)
      return
    }
    const ext = getFileExtension(candidate.name)
    if (!ext || !supportedExtensions.map(item => item.toLowerCase()).includes(ext)) {
      setFileError(m.errUnsupportedExtension(extsLabel)); return
    }
    setFile(candidate)
    setRights(false)
    setFileError('')
    setError('')
    setMessage('')
  }, [effectiveMaxUploadBytes, extsLabel, maxUploadBytes, supportedExtensions, trialUploadCapApplies, trialUploadCapMb])

  const handleSelectedFilesRef = useRef(handleSelectedFiles)
  handleSelectedFilesRef.current = handleSelectedFiles

  const resetDragState = useCallback(() => {
    pageDragDepthRef.current = 0
    dropzoneDragDepthRef.current = 0
    setPageDragOver(false)
    setDropzoneDragOver(false)
  }, [])

  useEffect(() => {
    if (!isDragActive) { resetDragState(); return }
    const onEnter = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      event.preventDefault()
      pageDragDepthRef.current += 1
      setPageDragOver(true)
    }
    const onOver = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      event.preventDefault()
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
    }
    const onLeave = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      pageDragDepthRef.current = Math.max(0, pageDragDepthRef.current - 1)
      if (pageDragDepthRef.current === 0) setPageDragOver(false)
    }
    const onDrop = (event: globalThis.DragEvent) => {
      if (!hasDraggedFiles(event.dataTransfer)) return
      event.preventDefault()
      resetDragState()
      handleSelectedFilesRef.current(event.dataTransfer?.files ?? null, event.dataTransfer?.items ?? null)
    }
    window.addEventListener('dragenter', onEnter)
    window.addEventListener('dragover', onOver)
    window.addEventListener('dragleave', onLeave)
    window.addEventListener('drop', onDrop)
    window.addEventListener('dragend', resetDragState)
    window.addEventListener('blur', resetDragState)
    return () => {
      window.removeEventListener('dragenter', onEnter)
      window.removeEventListener('dragover', onOver)
      window.removeEventListener('dragleave', onLeave)
      window.removeEventListener('drop', onDrop)
      window.removeEventListener('dragend', resetDragState)
      window.removeEventListener('blur', resetDragState)
    }
  }, [isDragActive, resetDragState])

  function handleDropzoneKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (busy || event.target !== event.currentTarget) return
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); inputRef.current?.click() }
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
    if (dropzoneDragDepthRef.current === 0) setDropzoneDragOver(false)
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
    if (missingVideoModels) { setError(t.importForm.noVideoModelWarning); return }
    if (!rights) { setError(t.importForm.errRightsRequired); return }
    if (source === 'local') {
      if (!file || file.size === 0 || file.size > effectiveMaxUploadBytes) {
        setError(file && file.size > effectiveMaxUploadBytes
          ? (trialUploadCapApplies && file.size <= maxUploadBytes
            ? t.importForm.errTrialFileTooLarge(trialUploadCapMb!)
            : t.importForm.errFileTooLarge)
          : t.importForm.errEmptyFile)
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

    const commonParams = {
      csrfToken,
      combineVisual,
      model: selectedVideo.modelId,
      modelProviderId: selectedVideo.providerId,
      asrModel: selectedAsr.modelId,
      asrProviderId: selectedAsr.providerId,
      outputLanguage,
      noteStyle,
      extraPrompt: cleanedExtra,
    }

    runningRef.current = true
    setBusy(true)
    setProgress(source === 'local' ? 0 : null)
    try {
      let response: TransferResult
      if (source === 'local' && file) {
        if (presignedUploadEnabled) {
          response = await uploadLocalVideoPresigned(
            file,
            commonParams,
            (percent) => { if (mountedRef.current) setProgress(percent) },
            (handle) => { activeRef.current = handle },
          )
        } else if (legacyDirectUploadEnabled) {
          response = await uploadLocalVideo(
            file,
            commonParams,
            (percent) => { if (mountedRef.current) setProgress(percent) },
            (handle) => { activeRef.current = handle },
          )
        } else {
          setError(MESSAGES[languageRef.current].importForm.uploadDisabledError)
          return
        }
      } else {
        const controller = new AbortController()
        activeRef.current = controller
        response = await submitUrlImport({ ...commonParams, url }, controller.signal)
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
      <form className="import-layout" noValidate={!authenticated} onSubmit={e => void submit(e)} aria-busy={busy}>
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
                  <Link2 size={15} aria-hidden="true" />
                  {t.importForm.sourceUrl}
                  <span className="beta-badge">{t.importForm.betaBadge}</span>
                </button>
              )}
            </div>
            {source === 'local' ? (
              <LocalDropzone
                file={file}
                fileError={fileError}
                busy={busy}
                dropzoneDragOver={dropzoneDragOver}
                acceptAttr={acceptAttr}
                extsLabel={extsLabel}
                combineVisual={combineVisual}
                presignedUploadEnabled={presignedUploadEnabled}
                trialUploadCapMb={trialUploadCapMb}
                inputRef={inputRef}
                onOpenPicker={() => { if (!busy) inputRef.current?.click() }}
                onClearFile={() => { setFile(null); setRights(false); setFileError(''); if (inputRef.current) inputRef.current.value = '' }}
                onFilesSelected={files => handleSelectedFiles(files)}
                onCombineVisualChange={setCombineVisual}
                onKeyDown={handleDropzoneKeyDown}
                onDragEnter={handleDropzoneDragEnter}
                onDragOver={handleDropzoneDragOver}
                onDragLeave={handleDropzoneDragLeave}
                onDrop={handleDropzoneDrop}
              />
            ) : (
              <>
                <div className="field">
                  <label htmlFor="video-url">{t.importForm.urlLabel}</label>
                  <input id="video-url" name="video-url" type="url" placeholder={t.importForm.urlPlaceholder} required maxLength={4096} autoComplete="off" spellCheck={false} value={url} onChange={e => { setUrl(e.target.value); setRights(false) }} disabled={busy} aria-describedby="url-help" />
                  <span className="field-help" id="url-help">{t.importForm.urlHelp(platformsLabel)}</span>
                </div>
                <label className="rights-confirmation combine-visual-option">
                  <input type="checkbox" id="combine-visual" checked={combineVisual} disabled={busy} onChange={e => setCombineVisual(e.target.checked)} />
                  <span>{t.importForm.combineVisualLabel}</span>
                </label>
              </>
            )}
          </div>

          <ModelConfigSection
            authenticated={authenticated}
            isAdmin={isAdmin}
            emailVerified={emailVerified}
            emailVerificationRequired={emailVerificationRequired}
            trialCredits={trialCredits}
            paidCredits={paidCredits}
            trialMaxDurationSeconds={trialMaxDurationSeconds}
            modelsLoaded={modelsLoaded}
            busy={busy}
            videoGroups={videoModelGroups}
            asrGroups={asrModelGroups}
            selectedVideoKey={selectedVideoKey}
            defaultVideoKey={defaultVideoKey}
            selectedAsrKey={selectedAsrKey}
            defaultAsrKey={defaultAsrKey}
            allowNoAsrOption={allowNoAsrOption}
            outputLanguage={outputLanguage}
            noteStyle={noteStyle}
            extraPrompt={extraPrompt}
            onVideoChange={handleVideoChange}
            onAsrChange={val => setAsrModelChoice(val)}
            onLanguageChange={val => { languageManuallySet.current = true; setOutputLanguage(val) }}
            onStyleChange={setNoteStyle}
            onExtraPromptChange={setExtraPrompt}
            onOpenModelSettings={onOpenModelSettings}
          />
        </div>

        <aside className="import-aside">
          <div className="form-card import-summary-card">
            <h3>{t.importForm.summaryHeading}</h3>
            <dl className="import-summary-list">
              <div><dt>{t.importForm.summarySource}</dt><dd>{source === 'local' ? t.importForm.sourceLocal : t.importForm.sourceUrl}</dd></div>
              <div><dt>{t.importForm.summaryLanguage}</dt><dd>{t.format.noteLanguages[outputLanguage]}</dd></div>
              <div><dt>{t.importForm.summaryStyle}</dt><dd>{t.format.noteStyles[noteStyle]}</dd></div>
              {allVideoOptions.length > 0 && <div><dt>{t.importForm.summaryModel}</dt><dd>{selectedVideo.modelId}</dd></div>}
              {selectedAsr.modelId
                ? <div><dt>{t.importForm.summaryAsrModel}</dt><dd>{selectedAsr.modelId}</dd></div>
                : allowNoAsrOption && <div><dt>{t.importForm.summaryAsrModel}</dt><dd>{t.importForm.asrNoneForByokOption}</dd></div>}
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
              <button type="submit" className="primary" disabled={busy || missingVideoModels}>{busy ? t.importForm.submitting : t.importForm.submitBtn}</button>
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
