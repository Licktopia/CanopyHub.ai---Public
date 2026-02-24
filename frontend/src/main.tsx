import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { PdfViewerProvider } from '@/context/PdfViewerContext'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <PdfViewerProvider>
      <App />
    </PdfViewerProvider>
  </StrictMode>,
)
