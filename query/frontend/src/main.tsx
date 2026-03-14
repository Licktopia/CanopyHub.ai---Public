import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { configureCognito } from '@/auth/cognitoConfig'
import { receiveTokensFromUrl } from '@/auth/tokenBridge'
import App from './App.tsx'
import { ConfigProvider } from '@/context/ConfigContext'

// Receive tokens from accounts app redirect (cross-origin local dev).
receiveTokensFromUrl()

// Initialize Amplify before rendering — must happen before any auth calls.
configureCognito()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ConfigProvider>
      <App />
    </ConfigProvider>
  </StrictMode>,
)
