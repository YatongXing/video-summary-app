import { useCallback, useEffect, useState } from 'react'
import { fetchAvailableModels } from '../api/models'
import type { AvailableModelGroup, ModelSelectionRef } from '../types/models'

const EMPTY_GROUPS: AvailableModelGroup[] = []

export function useUserModels(authenticated: boolean, sessionKey: string) {
  const [videoGroups, setVideoGroups] = useState<AvailableModelGroup[]>(EMPTY_GROUPS)
  const [videoDefault, setVideoDefault] = useState<ModelSelectionRef | null>(null)
  const [asrGroups, setAsrGroups] = useState<AvailableModelGroup[]>(EMPTY_GROUPS)
  const [asrDefault, setAsrDefault] = useState<ModelSelectionRef | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [version, setVersion] = useState(0)

  const refresh = useCallback(() => {
    setVersion(v => v + 1)
  }, [])

  useEffect(() => {
    if (!authenticated) {
      setVideoGroups(EMPTY_GROUPS)
      setVideoDefault(null)
      setAsrGroups(EMPTY_GROUPS)
      setAsrDefault(null)
      setLoaded(false)
      return
    }
    const controller = new AbortController()
    void (async () => {
      try {
        const res = await fetchAvailableModels(controller.signal)
        if (controller.signal.aborted) return
        if (!res.ok) {
          setLoaded(true)
          return
        }
        setVideoGroups(Array.isArray(res.data.video?.providers) ? res.data.video.providers : EMPTY_GROUPS)
        setVideoDefault(res.data.video?.default ?? null)
        setAsrGroups(Array.isArray(res.data.asr?.providers) ? res.data.asr.providers : EMPTY_GROUPS)
        setAsrDefault(res.data.asr?.default ?? null)
        setLoaded(true)
      } catch {
        if (!controller.signal.aborted) setLoaded(true)
      }
    })()
    return () => controller.abort()
  }, [authenticated, sessionKey, version])

  return {
    videoGroups,
    videoDefault,
    asrGroups,
    asrDefault,
    loaded,
    refresh,
  }
}
