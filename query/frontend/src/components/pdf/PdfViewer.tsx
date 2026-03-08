/**
 * PdfViewer — virtual-scrolling PDF viewer built on react-pdf.
 *
 * The root cause of Chrome crashing is rendering hundreds of PDF canvases
 * simultaneously — each page is several MB of GPU/RAM. The fix: create
 * lightweight placeholder <div>s for every page (gives the correct total
 * scroll height) but only render actual <Page> canvases for the small window
 * near the current viewport (RENDER_BUFFER pages above and below).
 *
 * As the user scrolls, the render window shifts: old canvases unmount, new
 * ones mount. At most ~2×RENDER_BUFFER+1 canvases exist at any time.
 */
import { useRef, useState, useEffect, useCallback, useMemo } from 'react'
import { Document, Page, pdfjs } from 'react-pdf'
import 'react-pdf/dist/Page/TextLayer.css'
import { usePdfViewer } from '@/context/PdfViewerContext'
import { getPdfBlobUrl } from '@/utils/pdfCache'

pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  'pdfjs-dist/build/pdf.worker.min.mjs',
  import.meta.url,
).toString()

/** Pages above and below the visible area to keep rendered (avoids blank flash on fast scroll). */
const RENDER_BUFFER = 4
/** Top/bottom padding inside the scroll container (px). */
const CONTAINER_PAD = 8
/** Gap between page slots (px). Matches gap-3 = 12px in Tailwind. */
const PAGE_GAP = 12

export function PdfViewer() {
  const { viewerState, closeViewer } = usePdfViewer()
  const { documentId, documentName, pageNumber, instanceKey, highlightText } = viewerState

  const [numPages, setNumPages] = useState(0)
  const [pageInput, setPageInput] = useState(String(pageNumber))

  const containerRef = useRef<HTMLDivElement>(null)
  const [containerWidth, setContainerWidth] = useState(0)

  /**
   * Slot height = height of one page placeholder div.
   * Initialised from the letter-size aspect ratio (8.5 × 11 in = 11/8.5 ≈ 1.294).
   * Updated once the first page actually renders so subsequent calculations
   * (scroll position, render range) are accurate for this specific document.
   */
  const [slotH, setSlotH] = useState<number>(0)

  // Callback ref: fires when the first page's wrapper div mounts so we can
  // measure its actual rendered height and calibrate all other slots.
  const [firstPageEl, setFirstPageEl] = useState<HTMLDivElement | null>(null)
  const firstPageCallbackRef = useCallback((el: HTMLDivElement | null) => {
    setFirstPageEl(el)
  }, [])

  /** Which pages currently get a real <Page> canvas (vs an empty placeholder). */
  const [renderRange, setRenderRange] = useState<[number, number]>([1, RENDER_BUFFER * 2 + 1])

  // ── Container width ─────────────────────────────────────────────────────────

  useEffect(() => {
    const el = containerRef.current
    if (!el) return
    const ro = new ResizeObserver((entries) => {
      setContainerWidth(entries[0].contentRect.width)
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // Recalculate estimated slot height whenever container width is known/changes.
  useEffect(() => {
    if (containerWidth <= 0) return
    const pageWidth = containerWidth
    setSlotH(pageWidth * (11 / 8.5) + PAGE_GAP)
  }, [containerWidth])

  // ── First-page height calibration ───────────────────────────────────────────

  useEffect(() => {
    if (!firstPageEl) return
    const ro = new ResizeObserver(() => {
      const h = firstPageEl.offsetHeight
      if (h > 0) setSlotH(h + PAGE_GAP)
    })
    ro.observe(firstPageEl)
    return () => ro.disconnect()
  }, [firstPageEl])

  // ── Document / citation change ──────────────────────────────────────────────

  // Reset state when the document changes.
  useEffect(() => {
    setNumPages(0)
    setFirstPageEl(null)
    setRenderRange([1, RENDER_BUFFER * 2 + 1])
  }, [documentId])

  // Jump to the cited page once the document is loaded (numPages known) or
  // when a new citation is clicked (instanceKey increments).
  useEffect(() => {
    if (numPages === 0 || slotH === 0) return

    const targetPage = Math.max(1, Math.min(numPages, pageNumber))
    setRenderRange([
      Math.max(1, targetPage - RENDER_BUFFER),
      Math.min(numPages, targetPage + RENDER_BUFFER),
    ])
    setPageInput(String(targetPage))

    // Defer scroll one frame so React has flushed the new render range.
    const raf = requestAnimationFrame(() => {
      if (containerRef.current) {
        containerRef.current.scrollTop = CONTAINER_PAD + (targetPage - 1) * slotH
      }
    })
    return () => cancelAnimationFrame(raf)
  }, [numPages, pageNumber, instanceKey, slotH])

  // ── Scroll handler ──────────────────────────────────────────────────────────

  const handleScroll = useCallback(
    (e: React.UIEvent<HTMLDivElement>) => {
      if (slotH === 0 || numPages === 0) return
      const { scrollTop, clientHeight } = e.currentTarget
      const firstVisible = Math.floor((scrollTop - CONTAINER_PAD) / slotH)
      const lastVisible = Math.floor((scrollTop + clientHeight - CONTAINER_PAD) / slotH)
      setRenderRange([
        Math.max(1, firstVisible - RENDER_BUFFER + 1),
        Math.min(numPages, lastVisible + RENDER_BUFFER + 1),
      ])
    },
    [numPages, slotH],
  )

  // ── Page navigation ─────────────────────────────────────────────────────────

  const scrollToPage = useCallback(
    (n: number, behavior: ScrollBehavior = 'smooth') => {
      if (slotH === 0 || numPages === 0) return
      const clamped = Math.max(1, Math.min(numPages, n))
      setPageInput(String(clamped))
      setRenderRange([
        Math.max(1, clamped - RENDER_BUFFER),
        Math.min(numPages, clamped + RENDER_BUFFER),
      ])
      containerRef.current?.scrollTo({
        top: CONTAINER_PAD + (clamped - 1) * slotH,
        behavior,
      })
    },
    [numPages, slotH],
  )

  function commitPageInput() {
    const n = parseInt(pageInput, 10)
    if (!isNaN(n)) scrollToPage(n)
    else setPageInput(String(pageNumber))
  }

  // ── Citation highlight ──────────────────────────────────────────────────────

  /**
   * Returns a stateful customTextRenderer that highlights the full chunk passage.
   *
   * PDF text layers deliver text as many small items (often word-by-word or even
   * character-by-character). A single-item approach only highlights the first
   * matched word. Instead we use mutable closure state that persists across all
   * text-item calls in one render sequence:
   *
   *   1. Scan items until we find the start of the passage (first 30 chars match).
   *   2. Once found, mark every subsequent item until we have covered
   *      fullText.length characters.
   *
   * useMemo with [instanceKey] guarantees a fresh closure (reset state) on every
   * new citation click, while reusing the same function within a single render.
   */
  const textHighlighter = useMemo(() => {
    if (!highlightText) return undefined

    const fullText = highlightText.trim().replace(/\s+/g, ' ')
    const fullTextLower = fullText.toLowerCase()
    const searchLen = Math.min(fullTextLower.length, 30)
    const MARK = (s: string) =>
      `<mark style="background:#fef08a;border-radius:2px;padding:0 1px;">${s}</mark>`

    // Mutable state — safe because useMemo creates a new closure per citation click.
    let charsHighlighted = 0
    let isHighlighting = false

    return ({ str }: { str: string }): string => {
      if (!str.trim()) return str

      const trimmed = str.trim()
      const strLower = str.toLowerCase()

      // ── Active: we're inside the passage ────────────────────────────────────
      // When charsHighlighted is depleted it means we finished a previous render
      // pass of this page (page remounted, text layer refreshed, etc.).
      // Fall through to the "find start" logic below so re-renders stay correct.
      if (isHighlighting && charsHighlighted < fullText.length) {
        charsHighlighted += trimmed.length
        return MARK(str)
      }

      // ── Find start: either first render or after a depleted re-render ────────
      // Case 1: the start of the passage falls inside this text item.
      const idx = strLower.indexOf(fullTextLower.slice(0, searchLen))
      if (idx !== -1) {
        isHighlighting = true
        charsHighlighted = trimmed.length - idx
        return str.slice(0, idx) + MARK(str.slice(idx))
      }

      // Case 2: this item is a leading fragment of the passage (≥3 chars).
      if (trimmed.length >= 3 && fullTextLower.startsWith(trimmed.toLowerCase())) {
        isHighlighting = true
        charsHighlighted = trimmed.length
        return MARK(str)
      }

      return str
    }
    // instanceKey increments on every citation click → fresh closure, fresh state.
    // containerWidth is included so that when the pane is resized (pageWidth changes),
    // the closure resets and re-finds the highlight in the new text-item layout.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instanceKey, highlightText, containerWidth])

  // Blob URL for the current document — fetched once per document and cached
  // in pdfCache. Passing a blob URL (rather than an HTTP URL) means react-pdf
  // reads from memory on cache hits, with no network round trip.
  const [pdfBlobUrl, setPdfBlobUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!documentId) return
    setPdfBlobUrl(null) // show loading state immediately on document switch
    let cancelled = false
    getPdfBlobUrl(documentId)
      .then((url) => { if (!cancelled) setPdfBlobUrl(url) })
      .catch(() => { if (!cancelled) setPdfBlobUrl('error') })
    return () => { cancelled = true }
  }, [documentId])

  const pageInputNum = parseInt(pageInput, 10) || 1
  const pageWidth = Math.max(0, containerWidth)
  // The total scroll height of all page slots plus padding.
  const totalScrollH = numPages > 0 ? numPages * slotH + CONTAINER_PAD * 2 : 0

  return (
    <div data-tutorial-id="pdf-viewer" className="flex h-full flex-col bg-white">

      {/* ── Header ── */}
      <div className="flex shrink-0 items-center gap-2 border-b border-slate-200 bg-white px-3 py-2">
        <span
          className="min-w-0 flex-1 truncate text-sm font-medium text-slate-700"
          title={documentName ?? ''}
        >
          {documentName}
        </span>

        {numPages > 0 && (
          <div className="flex items-center gap-1 text-xs text-slate-600">
            <button
              onClick={() => scrollToPage(pageInputNum - 1)}
              disabled={pageInputNum <= 1}
              title="Previous page"
              className="rounded px-1.5 py-0.5 hover:bg-slate-100 disabled:opacity-30"
            >
              ‹
            </button>
            <span className="select-none text-slate-400">PDF p.</span>
            <input
              type="text"
              value={pageInput}
              onChange={(e) => setPageInput(e.target.value)}
              onBlur={commitPageInput}
              onKeyDown={(e) => e.key === 'Enter' && commitPageInput()}
              className="w-10 rounded border border-slate-300 px-1 py-0.5 text-center text-xs"
            />
            <span className="select-none text-slate-400">/ {numPages}</span>
            <button
              onClick={() => scrollToPage(pageInputNum + 1)}
              disabled={pageInputNum >= numPages}
              title="Next page"
              className="rounded px-1.5 py-0.5 hover:bg-slate-100 disabled:opacity-30"
            >
              ›
            </button>
          </div>
        )}

        <button
          onClick={closeViewer}
          title="Close PDF viewer"
          className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
        >
          <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>

      {/* ── Virtual scroll container ── */}
      {/*
        The outer div scrolls. Inside it we place a single full-height spacer
        div (totalScrollH) that gives the scrollbar its correct proportions for
        the entire document. Page canvases are absolutely positioned within it.
        Only pages in renderRange get a real <Page>; the rest are empty divs.
      */}
      <div
        ref={containerRef}
        onScroll={handleScroll}
        className="relative flex-1 overflow-y-auto bg-slate-200"
      >
        {containerWidth > 0 && pdfBlobUrl === 'error' && (
          <div className="flex justify-center pt-8 text-sm text-red-500">
            Failed to load PDF.
          </div>
        )}
        {containerWidth > 0 && !pdfBlobUrl && (
          <div className="flex justify-center pt-8 text-sm text-slate-500">
            Loading PDF…
          </div>
        )}
        {containerWidth > 0 && pdfBlobUrl && pdfBlobUrl !== 'error' && (
          <Document
            key={documentId}
            file={pdfBlobUrl}
            onLoadSuccess={({ numPages }) => setNumPages(numPages)}
            loading={
              <div className="flex justify-center pt-8 text-sm text-slate-500">
                Parsing PDF…
              </div>
            }
            error={
              <div className="flex justify-center pt-8 text-sm text-red-500">
                Failed to load PDF.
              </div>
            }
          >
            {/* Spacer that makes the scrollbar represent the full document */}
            <div style={{ height: totalScrollH }} />

            {numPages > 0 && slotH > 0 &&
              Array.from({ length: numPages }, (_, i) => {
                const pageNum = i + 1
                const inRange = pageNum >= renderRange[0] && pageNum <= renderRange[1]
                const top = CONTAINER_PAD + i * slotH

                return (
                  <div
                    key={pageNum}
                    ref={pageNum === 1 ? firstPageCallbackRef : undefined}
                    style={{
                      position: 'absolute',
                      top,
                      left: '50%',
                      transform: 'translateX(-50%)',
                      width: pageWidth,
                      // Height matches slotH minus the gap so pages don't overlap.
                      height: slotH - PAGE_GAP,
                    }}
                    className="overflow-hidden bg-white shadow-lg"
                  >
                    {inRange && (
                      <Page
                        pageNumber={pageNum}
                        width={pageWidth}
                        renderAnnotationLayer={false}
                        renderTextLayer
                        customTextRenderer={
                          pageNum === pageNumber ? textHighlighter : undefined
                        }
                      />
                    )}
                  </div>
                )
              })}
          </Document>
        )}
      </div>

    </div>
  )
}
