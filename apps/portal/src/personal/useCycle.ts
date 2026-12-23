import { useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import { cyclePath, cycleReadDelay, type Action, type Cycle, type CycleSummary } from './cycles'
import type { Batch, BatchSummary } from './batchPlan'

// Poll after each response. Project/cycle changes and writes retire the old reader.
export function useReading<T extends Cycle | CycleSummary[] | Batch | BatchSummary[]>(path: string, inline = false) {
  const [version, setVersion] = useState(0)
  const [state, setState] = useState<{ version: number; value?: T; error?: string }>({ version: -1 })
  useEffect(() => {
    let disposed = false
    let timer: number
    async function read() {
      let delay: number | undefined = 5000
      try {
        const value = await api<T>(path)
        if (disposed) return
        setState({ value, version })
        if (!Array.isArray(value)) {
          if ('items' in value) {
            if (value.status === 'released') delay = undefined
            else if (value.status === 'running') delay = 1500
            else if (inline) delay = 30000
          } else delay = cycleReadDelay(value, inline)
        }
      } catch (e) {
        if (disposed) return
        setState(old => ({ ...old, version, error: errorText(e) }))
      }
      if (delay && !document.hidden) timer = window.setTimeout(read, delay)
    }
    function visible() {
      if (document.hidden) window.clearTimeout(timer)
      else setVersion(v => v + 1)
    }
    document.addEventListener('visibilitychange', visible)
    void read()
    return () => {
      disposed = true
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [path, version, inline])
  return { ...state, refresh: () => setVersion(v => v + 1), refreshing: state.version !== version }
}

export function useCycle(id: string, projectId: string, enabled: boolean, inline = false) {
  const path = cyclePath(projectId) + '/' + encodeURIComponent(id)
  const { value: cycle, error, refresh, refreshing } = useReading<Cycle>(path, inline)
  const [writing, setWriting] = useState(false)
  const [warning, warn] = useState('')
  const pending = useRef(false)
  const keys = useRef(new Map<string, string>())
  const disabled = !enabled || writing || refreshing || !!error

  async function send(command: Omit<Action, 'revision'>) {
    if (!cycle || pending.current || disabled) return false
    const body = { ...command, revision: cycle.revision }
    const input = JSON.stringify(body)
    // An ambiguous POST may already have reached the launcher. Reuse that
    // command's key on explicit resubmission, never auto-repeat a write.
    const key = keys.current.get(input) ?? crypto.randomUUID()
    keys.current.set(input, key)
    pending.current = true
    setWriting(true)
    warn('')
    try {
      await api(path + '/actions', body, key)
      return true
    } catch (e) {
      warn(errorText(e) + (e instanceof TypeError ? ' 操作可能已送达，请先核对最新记录。' : ''))
      return false
    } finally {
      pending.current = false
      setWriting(false)
      refresh()
    }
  }
  return { cycle, path, refresh, refreshing, writing, warning, error, disabled, send }
}
