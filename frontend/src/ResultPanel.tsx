import { useEffect, useRef, useState } from 'react'
import { apiFetch } from './api'
import { formatChapterStamp, formatTimestampHMS } from './format'

type Result = {
  evidence?: string
  language: 'zh' | 'en'
  export: { summary: string }
  presentation: { chapters: { timestamp_seconds: number; title: string }[] }
}

export default function ResultPanel({
  taskId,
  playback,
  onExpired,
}: {
  taskId: string
  playback: boolean
  onExpired: () => void
}) {
  const [language, setLanguage] = useState<'zh' | 'en'>('zh')
  const [result, setResult] = useState<Result | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [downloading, setDownloading] = useState(false)
  const [failed, setFailed] = useState(false)

  const video = useRef<HTMLVideoElement>(null)
  const generation = useRef(0)
  const downloads = useRef(new Set<AbortController>())
  const urls = useRef(new Set<string>())
  const base = `/api/tasks/${taskId}`

  useEffect(() => {
    const current = ++generation.current
    const controller = new AbortController()
    const valid = () => current === generation.current && !controller.signal.aborted
    setResult(null)
    setError('')
    setFailed(false)
    setLoading(true)

    void (async () => {
      try {
        const response = await apiFetch(`${base}/result?language=${language}`, { signal: controller.signal })
        if (!valid()) return
        if (response.status === 401) {
          onExpired()
          return
        }
        if (!response.ok) throw Error()
        const payload = await response.json()
        if (!valid()) return
        if (
          payload.language !== language ||
          typeof payload.export?.summary !== 'string' ||
          !Array.isArray(payload.presentation?.chapters)
        ) {
          throw Error()
        }
        setResult(payload)
      } catch {
        if (valid()) {
          setResult(null)
          setError('暂时无法读取有效结果，请重新确认访问权限后打开。')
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
      setDownloading(false)
    }
  }, [base, language, onExpired])

  useEffect(() => {
    const element = video.current
    return () => {
      if (element) {
        element.pause()
        element.removeAttribute('src')
        element.load()
      }
    }
  }, [base, failed])

  async function download() {
    if (!result || downloading) return
    const current = generation.current
    const controller = new AbortController()
    downloads.current.add(controller)
    setDownloading(true)
    const valid = () => current === generation.current && !controller.signal.aborted

    try {
      const response = await apiFetch(`${base}/export?language=${language}`, { signal: controller.signal })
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
      link.download = `video-summary-${language}.md`
      link.click()
      setTimeout(() => {
        URL.revokeObjectURL(url)
        urls.current.delete(url)
      }, 1000)
    } catch {
      if (valid()) setError('无法下载 Markdown，请刷新状态后再试。')
    } finally {
      downloads.current.delete(controller)
      if (valid()) setDownloading(false)
    }
  }

  const showVideo = playback && !failed
  return (
    <section className="result-panel" aria-label="视频总结结果">
      <div className="result-toolbar">
        <label>
          输出语言{' '}
          <select value={language} onChange={(e) => setLanguage(e.target.value as 'zh' | 'en')}>
            <option value="zh">中文</option>
            <option value="en">English</option>
          </select>
        </label>
        <button type="button" className="secondary" disabled={!result || loading || downloading} onClick={() => void download()}>
          下载 Markdown
        </button>
      </div>
      {error && (
        <p className="message error" role="alert">
          {error}
        </p>
      )}
      {loading && <p role="status">正在读取结果…</p>}
      {showVideo && (
        <video
          ref={video}
          controls
          preload="metadata"
          src={base + '/video'}
          aria-label="原始视频播放器"
          onError={() => {
            setFailed(true)
            setError('视频暂不可播放，请刷新访问状态后重试。')
          }}
        />
      )}
      {result && (
        <div lang={language === 'zh' ? 'zh-CN' : 'en'}>
          <h3>摘要</h3>
          {result.evidence && <p className="result-evidence">{result.evidence}</p>}
          <p className="summary-text">{result.export.summary}</p>
          <h3>章节</h3>
          <ol className="timeline">
            {result.presentation.chapters.map((chapter, index) => (
              <li key={index}>
                {playback ? (
                  <button
                    type="button"
                    className="timestamp"
                    disabled={!showVideo}
                    onClick={() => {
                      if (video.current) video.current.currentTime = chapter.timestamp_seconds
                    }}
                  >
                    {formatChapterStamp(chapter.timestamp_seconds)}
                  </button>
                ) : (
                  <span>{formatTimestampHMS(chapter.timestamp_seconds)}</span>
                )}{' '}
                {chapter.title}
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  )
}
