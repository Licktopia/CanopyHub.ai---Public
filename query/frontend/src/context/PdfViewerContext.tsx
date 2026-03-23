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
  /** All PDF page numbers for this citation (for multi-page highlighting). */
  pageNumbers: number[]
  /**
   * Incremented every time openViewer() is called so that the iframe key
   * changes, forcing a reload even when viewing the same document at a
   * different page (changing only the fragment does not trigger a reload).
   */
  instanceKey: number
  /**
   * Text to highlight in the PDF — either the focused verbatim quote (preferred)
   * or the full chunk text (fallback). Used by the textHighlighter in PdfViewer.
   */
  highlightText: string | null
  /** Chunk type — used to choose overlay style (table vs figure). */
  chunkType: string | null
  /** Per-page bounding boxes for table/figure overlay: { "page_num": [x0, y0, x1, y1] }. */
  pageBboxes: Record<string, [number, number, number, number]> | null
}

interface PdfViewerContextValue {
  viewerState: ViewerState
  openViewer: (source: Pick<SourceChunk, 'document_id' | 'document_name' | 'page_numbers' | 'text' | 'chunk_type' | 'quoted_text' | 'page_bboxes'>) => void
  closeViewer: () => void
}

const PdfViewerContext = createContext<PdfViewerContextValue | null>(null)

export function PdfViewerProvider({ children }: { children: ReactNode }) {
  const [viewerState, setViewerState] = useState<ViewerState>({
    isOpen: false,
    documentId: null,
    documentName: null,
    pageNumber: 1,
    pageNumbers: [],
    instanceKey: 0,
    highlightText: null,
    chunkType: null,
    pageBboxes: null,
  })
  const { notifyCitationClicked } = useTutorial()

  function openViewer(
    source: Pick<SourceChunk, 'document_id' | 'document_name' | 'page_numbers' | 'text' | 'chunk_type' | 'quoted_text' | 'page_bboxes'>,
  ) {
    notifyCitationClicked()
    // Only highlight for plain text chunks. Table text is markdown pipe syntax
    // and figure text is AI-generated — neither will match the PDF text layer.
    // Prefer quoted_text (focused 1–3 sentence quote) over the full chunk text.
    const rawHighlight = source.chunk_type === 'text'
      ? (source.quoted_text ?? source.text)
      : null
    const highlightText = rawHighlight
      ? (rawHighlight.trim().replace(/\s+/g, ' ') || null)
      : null

    setViewerState((prev) => ({
      isOpen: true,
      documentId: source.document_id,
      documentName: source.document_name,
      pageNumber: source.page_numbers[0] ?? 1,
      pageNumbers: source.page_numbers ?? [],
      instanceKey: prev.instanceKey + 1,
      highlightText,
      chunkType: source.chunk_type,
      pageBboxes: source.page_bboxes ?? null,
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
