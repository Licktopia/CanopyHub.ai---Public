import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { PdfViewerProvider } from '@/context/PdfViewerContext'
import { TutorialProvider } from '@/context/TutorialContext'
import { ConfigProvider } from '@/context/ConfigContext'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ConfigProvider>
      <TutorialProvider>
        <PdfViewerProvider>
          <App />
        </PdfViewerProvider>
      </TutorialProvider>
    </ConfigProvider>
  </StrictMode>,
)
