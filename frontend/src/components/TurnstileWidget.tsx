import { useEffect, useRef, useState } from 'react'

declare global {
  interface Window {
    turnstile?: {
      render: (
        container: HTMLElement,
        options: {
          sitekey: string
          theme?: 'light' | 'dark' | 'auto'
          callback?: (token: string) => void
          'expired-callback'?: () => void
          'error-callback'?: () => void
        },
      ) => string
      reset: (widgetId?: string) => void
      remove: (widgetId?: string) => void
    }
  }
}

const TURNSTILE_SCRIPT_SRC = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit'
let scriptPromise: Promise<void> | null = null

function loadTurnstileScript(): Promise<void> {
  if (typeof window === 'undefined') return Promise.resolve()
  if (window.turnstile) return Promise.resolve()
  if (scriptPromise) return scriptPromise

  scriptPromise = new Promise<void>((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>(`script[src="${TURNSTILE_SCRIPT_SRC}"]`)
    if (existing) {
      if (window.turnstile) {
        resolve()
        return
      }
      existing.addEventListener('load', () => resolve(), { once: true })
      existing.addEventListener('error', () => {
        scriptPromise = null
        reject(new Error('Failed to load Turnstile'))
      }, { once: true })
      return
    }
    const script = document.createElement('script')
    script.src = TURNSTILE_SCRIPT_SRC
    script.async = true
    script.defer = true
    script.addEventListener('load', () => resolve(), { once: true })
    script.addEventListener('error', () => {
      scriptPromise = null
      script.remove()
      reject(new Error('Failed to load Turnstile'))
    }, { once: true })
    document.head.appendChild(script)
  })
  return scriptPromise
}

export default function TurnstileWidget({
  enabled,
  siteKey,
  resetKey = 0,
  theme = 'auto',
  onToken,
  errorText,
}: {
  enabled: boolean
  siteKey: string
  resetKey?: number
  theme?: 'light' | 'dark' | 'auto'
  onToken: (token: string) => void
  errorText?: string
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const widgetIdRef = useRef<string | null>(null)
  const onTokenRef = useRef(onToken)
  onTokenRef.current = onToken
  const [loadFailed, setLoadFailed] = useState(false)

  useEffect(() => {
    // Strictly avoid loading any external script when disabled or missing siteKey.
    if (!enabled || !siteKey) {
      setLoadFailed(false)
      onTokenRef.current('')
      return
    }

    let cancelled = false
    setLoadFailed(false)

    void loadTurnstileScript()
      .then(() => {
        if (cancelled || !containerRef.current || !window.turnstile) return
        if (widgetIdRef.current !== null) {
          try { window.turnstile.remove(widgetIdRef.current) } catch { /* ignore */ }
          widgetIdRef.current = null
        }
        onTokenRef.current('')
        widgetIdRef.current = window.turnstile.render(containerRef.current, {
          sitekey: siteKey,
          theme,
          callback: (token: string) => onTokenRef.current(token),
          'expired-callback': () => onTokenRef.current(''),
          'error-callback': () => onTokenRef.current(''),
        })
      })
      .catch(() => {
        if (!cancelled) {
          setLoadFailed(true)
          onTokenRef.current('')
        }
      })

    return () => {
      cancelled = true
      if (widgetIdRef.current !== null && window.turnstile) {
        try { window.turnstile.remove(widgetIdRef.current) } catch { /* ignore */ }
        widgetIdRef.current = null
      }
    }
  }, [enabled, siteKey, theme])

  useEffect(() => {
    if (!enabled || !siteKey || resetKey === 0) return
    onTokenRef.current('')
    if (widgetIdRef.current !== null && window.turnstile) {
      try { window.turnstile.reset(widgetIdRef.current) } catch { /* ignore */ }
    }
  }, [enabled, siteKey, resetKey])

  if (!enabled || !siteKey) return null

  return (
    <div className="turnstile-wrap">
      <div ref={containerRef} />
      {loadFailed && errorText && (
        <p className="field-help saas-text-err" role="alert">{errorText}</p>
      )}
    </div>
  )
}
