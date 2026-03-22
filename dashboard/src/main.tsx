import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { configureCognito } from '@/auth/cognitoConfig'
import { receiveTokensFromUrl } from '@/auth/tokenBridge'
import App from './App'

receiveTokensFromUrl()
configureCognito()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
