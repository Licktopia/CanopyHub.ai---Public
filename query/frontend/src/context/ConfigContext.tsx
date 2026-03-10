/**
 * Runtime configuration context.
 *
 * Fetches GET /api/config once on mount and exposes feature flags to the
 * component tree. The endpoint is public (no auth required) so config is
 * available before login if needed, but in practice it's only used post-auth.
 *
 * Defaults all flags to false while loading so components render the
 * conservative (feature-off) state before the response arrives.
 */
import { createContext, useContext, useEffect, useState } from 'react'
import type { AppConfig } from '@/types/api'
import axios from 'axios'

interface ConfigContextValue {
  feedbackEnabled: boolean
}

const ConfigContext = createContext<ConfigContextValue>({ feedbackEnabled: false })

export function ConfigProvider({ children }: { children: React.ReactNode }) {
  const [feedbackEnabled, setFeedbackEnabled] = useState(false)

  useEffect(() => {
    axios
      .get<AppConfig>('/api/config')
      .then((res) => {
        setFeedbackEnabled(res.data.enable_feedback)
      })
      .catch(() => {
        // Config fetch failed — keep defaults (all features disabled).
      })
  }, [])

  return (
    <ConfigContext.Provider value={{ feedbackEnabled }}>
      {children}
    </ConfigContext.Provider>
  )
}

export function useConfig(): ConfigContextValue {
  return useContext(ConfigContext)
}
