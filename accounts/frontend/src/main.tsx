import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { configureCognito } from '@/auth/cognitoConfig'
import App from './App.tsx'

configureCognito()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
