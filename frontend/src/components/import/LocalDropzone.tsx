import type { DragEvent, KeyboardEvent, RefObject } from 'react'
import { FileVideo, UploadCloud } from 'lucide-react'
import { useI18n } from '../../i18n'
import { formatFileSize } from '../../utils/format'

export default function LocalDropzone({
  file,
  fileError,
  busy,
  dropzoneDragOver,
  acceptAttr,
  extsLabel,
  combineVisual,
  presignedUploadEnabled = false,
  trialUploadCapMb = null,
  inputRef,
  onOpenPicker,
  onClearFile,
  onFilesSelected,
  onCombineVisualChange,
  onKeyDown,
  onDragEnter,
  onDragOver,
  onDragLeave,
  onDrop,
}: {
  file: File | null
  fileError: string
  busy: boolean
  dropzoneDragOver: boolean
  acceptAttr: string
  extsLabel: string
  combineVisual: boolean
  presignedUploadEnabled?: boolean
  trialUploadCapMb?: number | null
  inputRef: RefObject<HTMLInputElement | null>
  onOpenPicker: () => void
  onClearFile: () => void
  onFilesSelected: (files: FileList | null) => void
  onCombineVisualChange: (value: boolean) => void
  onKeyDown: (event: KeyboardEvent<HTMLDivElement>) => void
  onDragEnter: (event: DragEvent<HTMLDivElement>) => void
  onDragOver: (event: DragEvent<HTMLDivElement>) => void
  onDragLeave: (event: DragEvent<HTMLDivElement>) => void
  onDrop: (event: DragEvent<HTMLDivElement>) => void
}) {
  const { t } = useI18n()

  return (
    <>
      <div className="field">
        <label htmlFor="video-file">{t.importForm.chooseVideo}</label>
        <div
          className={`file-dropzone${file ? ' has-file' : ''}${dropzoneDragOver ? ' is-dragging' : ''}${fileError ? ' has-error' : ''}${busy ? ' is-disabled' : ''}`}
          role="button"
          tabIndex={busy ? -1 : 0}
          aria-disabled={busy}
          aria-describedby={fileError ? 'file-help file-error' : 'file-help'}
          onClick={onOpenPicker}
          onKeyDown={onKeyDown}
          onDragEnter={onDragEnter}
          onDragOver={onDragOver}
          onDragLeave={onDragLeave}
          onDrop={onDrop}
        >
          {file ? (
            <>
              <FileVideo size={28} className="dropzone-icon" aria-hidden="true" />
              <p className="dropzone-title">{file.name}</p>
              <span className="dropzone-meta tabular">{formatFileSize(file.size)}</span>
              <div className="dropzone-actions">
                <button type="button" className="dropzone-btn" disabled={busy} onClick={e => { e.stopPropagation(); onOpenPicker() }}>
                  {t.importForm.replaceFileBtn}
                </button>
                <button type="button" className="dropzone-btn dropzone-clear-btn" disabled={busy} onClick={e => { e.stopPropagation(); onClearFile() }}>
                  {t.importForm.clearFileBtn}
                </button>
              </div>
            </>
          ) : (
            <>
              <UploadCloud size={28} className="dropzone-icon" aria-hidden="true" />
              <p className="dropzone-title">{dropzoneDragOver ? t.importForm.dropzoneActive : t.importForm.dropzonePrompt}</p>
              <div className="dropzone-actions">
                <button type="button" className="dropzone-btn" disabled={busy} onClick={e => { e.stopPropagation(); onOpenPicker() }}>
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
            onClick={e => e.stopPropagation()}
            onChange={e => {
              onFilesSelected(e.target.files)
              e.target.value = ''
            }}
            aria-describedby={fileError ? 'file-help file-error' : 'file-help'}
          />
        </div>
        {fileError && <p className="message error dropzone-error" id="file-error" role="alert">{fileError}</p>}
        <span className="field-help" id="file-help">
          {t.importForm.fileHelp(extsLabel)}
          {presignedUploadEnabled ? ` ${t.importForm.presignedUploadHint}` : ''}
          {typeof trialUploadCapMb === 'number' ? ` ${t.importForm.trialUploadCapHint(trialUploadCapMb)}` : ''}
        </span>
      </div>
      <label className="rights-confirmation combine-visual-option">
        <input
          type="checkbox"
          id="local-combine-visual"
          checked={combineVisual}
          disabled={busy}
          onChange={e => onCombineVisualChange(e.target.checked)}
        />
        <span>{t.importForm.localCombineVisualLabel}</span>
      </label>
    </>
  )
}
