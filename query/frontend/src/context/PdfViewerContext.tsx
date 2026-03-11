/**
 * PdfViewerContext — shared state for the PDF viewer panel.
 *
 * Using a context avoids prop-drilling from App → ConversationThread →
 * MessageBubble → SourcePanel → SourceCard. Any component can call
 * openViewer() to open the PDF at a specific page.
 *
 * Excel sources are handled separately (download) and never open this panel.
 */
import { createContext, useContext, useState } from 'react'
import type { ReactNode } from 'react'
import type { SourceChunk } from '@/types/api'
import { useTutorial } from '@/context/TutorialContext'

interface ViewerState {
  isOpen: boolean
  documentId: string | null
  documentName: string | null
  /** PDF page number (1-indexed) — used in the #page=N URL fragment. */
  pageNumber: number
  /**
   * Incremented every time openViewer() is called so that the iframe key
   * changes, forcing a reload even when viewing the same document at a
   * different page (changing only the fragment does not trigger a reload).
   */
  instanceKey: number
  /**
   * First ~8 words of the cited passage, used to highlight the passage start
   * in the PDF text layer so the user can quickly locate it on the page.
   */
  highlightText: string | null
}

interface PdfViewerContextValue {
  viewerState: ViewerState
  openViewer: (source: Pick<SourceChunk, 'document_id' | 'document_name' | 'page_numbers' | 'text' | 'chunk_type'>) => void
  closeViewer: () => void
}

const PdfViewerContext = createContext<PdfViewerContextValue | null>(null)

export function PdfViewerProvider({ children }: { children: ReactNode }) {
  const [viewerState, setViewerState] = useState<ViewerState>({
    isOpen: false,
    documentId: null,
    documentName: null,
    pageNumber: 1,
    instanceKey: 0,
    highlightText: null,
  })
  const { notifyCitationClicked } = useTutorial()

  function openViewer(
    source: Pick<SourceChunk, 'document_id' | 'document_name' | 'page_numbers' | 'text' | 'chunk_type'>,
  ) {
    notifyCitationClicked()
    // Only highlight for plain text chunks. Table text is markdown pipe syntax
    // and figure text is AI-generated — neither will match the PDF text layer.
    const highlightText = source.chunk_type === 'text'
      ? (source.text.trim().replace(/\s+/g, ' ') || null)
      : null

    setViewerState((prev) => ({
      isOpen: true,
      documentId: source.document_id,
      documentName: source.document_name,
      // page_numbers[0] is the PDF page number; fall back to 1 for safety.
      pageNumber: source.page_numbers[0] ?? 1,
      instanceKey: prev.instanceKey + 1,
      highlightText,
    }))
  }

  function closeViewer() {
    setViewerState((prev) => ({ ...prev, isOpen: false }))
  }

  return (
    <PdfViewerContext.Provider value={{ viewerState, openViewer, closeViewer }}>
      {children}
    </PdfViewerContext.Provider>
  )
}

export function usePdfViewer(): PdfViewerContextValue {
  const ctx = useContext(PdfViewerContext)
  if (!ctx) throw new Error('usePdfViewer must be used within <PdfViewerProvider>')
  return ctx
}
