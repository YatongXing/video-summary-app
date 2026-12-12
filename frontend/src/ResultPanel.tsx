import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, ChevronUp, Copy, Download } from 'lucide-react'
import MarkdownNote from './MarkdownNote'
import { apiFetch } from './api'
import { NOTE_STYLE_LABELS, formatTimestampHMS } from './format'
import type { NoteLanguage, NoteStyle } from './format'
import { MESSAGES, useI18n } from './i18n'
import type { UILanguage } from './i18n'

type SubtitleCue = {
  start_seconds: number
  end_seconds: number
  text: string
}

type MarkdownResult = {
  format: 'markdown'
  language: NoteLanguage
  note_style: NoteStyle
  markdown: string
  evidence?: string
  subtitles: SubtitleCue[]
}

type LegacyPlainResult = {
  format: 'legacy_plain'
  language: NoteLanguage
  summary: string
  evidence?: string
  subtitles: SubtitleCue[]
}

type Result = MarkdownResult | LegacyPlainResult

function validSubtitleCue(value: unknown): value is SubtitleCue {
  if (!value || typeof value !== 'object') return false
  const cue = value as Partial<SubtitleCue>
  return (
    typeof cue.start_seconds === 'number' &&
    Number.isFinite(cue.start_seconds) &&
    typeof cue.end_seconds === 'number' &&
    Number.isFinite(cue.end_seconds) &&
    typeof cue.text === 'string' &&
    cue.text.trim().length > 0
  )
}

function validLanguage(value: unknown): value is NoteLanguage {
  return value === 'zh' || value === 'en'
}

function validStyle(value: unknown): value is NoteStyle {
  return typeof value === 'string' && value in NOTE_STYLE_LABELS
}

export default function ResultPanel({
  taskId,
  onExpired,
}: {
  taskId: string
  onExpired: () => void
}) {
  const { language, t } = useI18n()
  const languageRef = useRef<UILanguage>(language)
  languageRef.current = language
  const [result, setResult] = useState<Result | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [downloading, setDownloading] = useState(false)
  const [copied, setCopied] = useState(false)
  const [subtitlesOpen, setSubtitlesOpen] = useState(false)

  const generation = useRef(0)
  const downloads = useRef(new Set<AbortController>())
  const urls = useRef(new Set<string>())
  const copyTimer = useRef<number | null>(null)
  const base = `/api/tasks/${taskId}`

  useEffect(() => {
    setSubtitlesOpen(false)
    setCopied(false)
  }, [taskId])

  useEffect(() => {
    const current = ++generation.current
    const controller = new AbortController()
    const valid = () => current === generation.current && !controller.signal.aborted
    setResult(null)
    setError('')
    setLoading(true)

    void (async () => {
      try {
        const response = await apiFetch(`${base}/result`, { signal: controller.signal })
        if (!valid()) return
        if (response.status === 401) {
          onExpired()
          return
        }
        if (!response.ok) throw Error()
        const payload = await response.json()
        if (!valid()) return
        if (
          !payload ||
          typeof payload !== 'object' ||
          !validLanguage(payload.language) ||
          (payload.subtitles !== undefined &&
            (!Array.isArray(payload.subtitles) || !payload.subtitles.every(validSubtitleCue)))
        ) {
          throw Error()
        }
        const subtitles = Array.isArray(payload.subtitles) ? payload.subtitles : []
        const evidence = typeof payload.evidence === 'string' ? payload.evidence : undefined
        if (payload.format === 'markdown') {
          if (!validStyle(payload.note_style) || typeof payload.markdown !== 'string') throw Error()
          setResult({
            format: 'markdown',
            language: payload.language,
            note_style: payload.note_style,
            markdown: payload.markdown,
            evidence,
            subtitles,
          })
        } else if (payload.format === 'legacy_plain') {
          if (typeof payload.summary !== 'string') throw Error()
          setResult({
            format: 'legacy_plain',
            language: payload.language,
            summary: payload.summary,
            evidence,
            subtitles,
          })
        } else {
          throw Error()
        }
      } catch {
        if (valid()) {
          setResult(null)
          setError(MESSAGES[languageRef.current].result.readError)
        }
      } finally {
        if (valid()) setLoading(false)
      }
    })()

    return () => {
      ++generation.current
      controller.abort()
      for (const item of downloads.current) item.abort()
      downloads.current.clear()
      for (const url of urls.current) URL.revokeObjectURL(url)
      urls.current.clear()
      if (copyTimer.current !== null) {
        window.clearTimeout(copyTimer.current)
        copyTimer.current = null
      }
      setDownloading(false)
    }
  }, [base, onExpired])

  async function copyNote() {
    if (!result) return
    const text = result.format === 'markdown' ? result.markdown : result.summary
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current)
      copyTimer.current = window.setTimeout(() => setCopied(false), 1800)
    } catch {
      setError(t.result.copyError)
    }
  }

  async function download() {
    if (!result || downloading) return
    const current = generation.current
    const controller = new AbortController()
    downloads.current.add(controller)
    setDownloading(true)
    const valid = () => current === generation.current && !controller.signal.aborted

    try {
      const response = await apiFetch(`${base}/export`, { signal: controller.signal })
      if (!valid()) return
      if (response.status === 401) {
        onExpired()
        return
      }
      if (!response.ok) {
        setResult(null)
        throw Error()
      }
      const blob = await response.blob()
      if (!valid()) return
      const url = URL.createObjectURL(blob)
      urls.current.add(url)
      const link = document.createElement('a')
      link.href = url
      link.download =
        result.format === 'markdown'
          ? `video-note-${result.language}.md`
          : `video-summary-${result.language}.md`
      link.click()
      setTimeout(() => {
        URL.revokeObjectURL(url)
        urls.current.delete(url)
      }, 1000)
    } catch {
      if (valid()) setError(MESSAGES[languageRef.current].result.downloadError)
    } finally {
      downloads.current.delete(controller)
      if (valid()) setDownloading(false)
    }
  }

  const subtitles = result?.subtitles ?? []
  const hasSubtitles = subtitles.length > 0

  return (
    <section className="result-panel" aria-label={t.result.sectionAria}>
      <div className="result-toolbar">
        <span className="result-meta">
          {!result
            ? t.result.defaultMeta
            : result.format === 'markdown'
              ? `MARKDOWN · ${t.format.noteLanguages[result.language]} · ${t.format.noteStyles[result.note_style]}`
              : `${t.result.legacyMetaPrefix} · ${t.format.noteLanguages[result.language]}`}
        </span>
        <div className="result-actions">
          <button
            type="button"
            className="secondary"
            disabled={!result || loading}
            onClick={() => void copyNote()}
          >
            {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
            {copied ? t.result.copied : t.result.copyFull}
          </button>
          <button
            type="button"
            className="secondary"
            disabled={!result || loading || downloading}
            onClick={() => void download()}
          >
            <Download size={14} aria-hidden="true" />
            {t.result.exportMd}
          </button>
        </div>
      </div>
      {error && (
        <p className="message error" role="alert">
          {error}
        </p>
      )}
      {loading && <p role="status">{t.result.loading}</p>}
      {result && (
        <div lang={result.language === 'zh' ? 'zh-CN' : 'en'}>
          {result.evidence && <p className="result-evidence">{result.evidence}</p>}
          {result.format === 'markdown' ? (
            <MarkdownNote content={result.markdown} />
          ) : (
            <p className="summary-text">{result.summary}</p>
          )}
          <div className="subtitle-section">
            <div className="subtitle-header">
              <h3>{t.result.subtitlesHeading}</h3>
              {hasSubtitles && (
                <button
                  type="button"
                  className="secondary subtitle-toggle"
                  aria-expanded={subtitlesOpen}
                  onClick={() => setSubtitlesOpen((open) => !open)}
                >
                  {subtitlesOpen ? <ChevronUp size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}
                  {subtitlesOpen ? t.result.collapseSubtitles : t.result.expandSubtitles(subtitles.length)}
                </button>
              )}
            </div>
            {!hasSubtitles ? (
              <p className="subtitle-empty">{t.result.noSubtitles}</p>
            ) : (
              subtitlesOpen && (
                <ol className="subtitle-list" aria-label={t.result.subtitlesAria}>
                  {subtitles.map((cue, index) => (
                    <li key={index} className="subtitle-item">
                      <span className="subtitle-time">{formatTimestampHMS(cue.start_seconds)}</span>{' '}
                      <span className="subtitle-text">{cue.text}</span>
                    </li>
                  ))}
                </ol>
              )
            )}
          </div>
        </div>
      )}
    </section>
  )
}
