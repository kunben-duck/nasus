import { createContext, useContext } from 'react'
import type { LogTarget } from './modelLogData'

export const ModelLogContext = createContext<(scope: LogTarget) => void>(() => {})

export function useModelLogs() {
  return useContext(ModelLogContext)
}
