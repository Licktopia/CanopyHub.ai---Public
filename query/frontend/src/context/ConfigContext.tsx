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
  voiceInputEnabled: boolean
  showCostInUi: boolean
  version: string
}

const ConfigContext = createContext<ConfigContextValue>({ feedbackEnabled: false, voiceInputEnabled: false, showCostInUi: false, version: '' })

export function ConfigProvider({ children }: { children: React.ReactNode }) {
  const [feedbackEnabled, setFeedbackEnabled] = useState(false)
  const [voiceInputEnabled, setVoiceInputEnabled] = useState(false)
  const [showCostInUi, setShowCostInUi] = useState(false)
  const [version, setVersion] = useState('')

  useEffect(() => {
    axios
      .get<AppConfig>('/api/config')
      .then((res) => {
        setFeedbackEnabled(res.data.enable_feedback)
        setVoiceInputEnabled(res.data.voice_input_enabled)
        setShowCostInUi(res.data.show_cost_in_ui)
        setVersion(res.data.version)
      })
      .catch(() => {
        // Config fetch failed — keep defaults (all features disabled).
      })
  }, [])

  return (
    <ConfigContext.Provider value={{ feedbackEnabled, voiceInputEnabled, showCostInUi, version }}>
      {children}
    </ConfigContext.Provider>
  )
}

// eslint-disable-next-line react-refresh/only-export-components
export function useConfig(): ConfigContextValue {
  return useContext(ConfigContext)
}
