import { useEffect, useRef, useState } from 'react'
import { Copy } from 'lucide-react'
import { useI18n } from '../i18n'
import { validTaskId } from '../utils/validation'

export { validTaskId }

export default function TaskIdentifier({ taskId }: { taskId: string }) {
  const { t } = useI18n()
  const [message, setMessage] = useState('')
  const generation = useRef(0)
  useEffect(() => {
    ++generation.current
    setMessage('')
    return () => { ++generation.current }
  }, [taskId])

  if (!validTaskId(taskId)) return null

  async function copy() {
    const current = generation.current
    try {
      await navigator.clipboard.writeText(taskId)
      if (current === generation.current) setMessage(t.taskId.copied)
    } catch {
      if (current === generation.current) setMessage(t.taskId.copyError)
    }
  }

  return (
    <div className="task-identifier">
      <span>{t.taskId.label}<code className="identifier">{taskId}</code></span>
      <button type="button" className="secondary copy-id-btn" onClick={() => void copy()} aria-label={t.taskId.copyAria(taskId)}>
        <Copy size={13} aria-hidden="true" />{t.taskId.copyBtn}
      </button>
      {message && <span className="field-help" role="status">{message}</span>}
    </div>
  )
}
