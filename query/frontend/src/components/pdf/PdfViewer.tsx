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
import { getAccessToken } from '@/auth/getAccessToken'

pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  'pdfjs-dist/build/pdf.worker.min.mjs',
  import.meta.url,
).toString()

/**
 * PDF.js needs external CMap (character-map) files to decode certain font
 * encodings, and standard font metrics for PDFs that reference the base-14
 * fonts without embedding them.  Without these, pages using non-standard
 * encodings render partially — typically only simple ASCII text (like footers)
 * shows while the body content is blank.
 */
const PDF_JS_OPTIONS = {
  cMapUrl: `https://unpkg.com/pdfjs-dist@${pdfjs.version}/cmaps/`,
  cMapPacked: true,
  standardFontDataUrl: `https://unpkg.com/pdfjs-dist@${pdfjs.version}/standard_fonts/`,
}

/** Pages above and below the visible area to keep rendered (avoids blank flash on fast scroll). */
const RENDER_BUFFER = 4
/** Top/bottom padding inside the scroll container (px). */
const CONTAINER_PAD = 8
/** Gap between page slots (px). Matches gap-3 = 12px in Tailwind. */
const PAGE_GAP = 12

export function PdfViewer() {
  const { viewerState, closeViewer } = usePdfViewer()
  const { documentId, documentName, pageNumber, pageNumbers, instanceKey, highlightText, chunkType, pageBboxes } = viewerState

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

  // ── Blank-page fallback ──────────────────────────────────────────────────────
  // PDF.js silently fails on certain pages (e.g. JPEG 2000 images with indexed
  // colorspace). After each page renders, we sample the canvas — if it is almost
  // entirely blank we swap in a server-rendered PNG from the backend.
  const [fallbackPages, setFallbackPages] = useState<Set<number>>(new Set())
  const [fallbackUrls, setFallbackUrls] = useState<Map<number, string>>(new Map())

  // Reset fallback state when the document changes.
  useEffect(() => {
    setFallbackPages(new Set())
    setFallbackUrls(new Map())
  }, [documentId])

  const handlePageRenderSuccess = useCallback((page: { pageNumber: number }) => {
    const pageNum = page.pageNumber
    // Find the canvas that react-pdf just rendered for this page.
    const slot = containerRef.current?.querySelector<HTMLDivElement>(
      `[data-page-number="${pageNum}"]`,
    )
    const canvas = slot?.querySelector('canvas')
    if (!canvas) return

    // Sample a grid of pixels across the canvas interior (skip outer 15%
    // margins where headers/footers live). If every sampled pixel is white
    // the body content didn't render — flag for fallback.
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) return

    const w = canvas.width
    const h = canvas.height
    if (w === 0 || h === 0) return

    const margin = 0.15
    const x0 = Math.round(w * margin)
    const x1 = Math.round(w * (1 - margin))
    const y0 = Math.round(h * margin)
    const y1 = Math.round(h * (1 - margin))
    const step = 40 // sample every 40 px
    let nonWhite = 0

    for (let y = y0; y < y1; y += step) {
      for (let x = x0; x < x1; x += step) {
        const px = ctx.getImageData(x, y, 1, 1).data
        // Treat pixels with all channels > 250 as white.
        if (px[0] <= 250 || px[1] <= 250 || px[2] <= 250) {
          nonWhite++
          if (nonWhite >= 3) return // page has real content — no fallback needed
        }
      }
    }

    // Page is blank — fetch server-rendered image.
    setFallbackPages((prev) => {
      if (prev.has(pageNum)) return prev
      const next = new Set(prev)
      next.add(pageNum)
      return next
    })

    if (!documentId) return
    const docId = documentId
    getAccessToken().then((token) =>
      fetch(`/api/documents/${docId}/pages/${pageNum}/image`, {
        headers: { Authorization: `Bearer ${token ?? ''}` },
      }),
    ).then((resp) => {
      if (!resp.ok) throw new Error(`Page image fetch failed: ${resp.status}`)
      return resp.blob()
    }).then((blob) => {
      const url = URL.createObjectURL(blob)
      setFallbackUrls((prev) => {
        const next = new Map(prev)
        next.set(pageNum, url)
        return next
      })
    }).catch(() => {
      // Fallback fetch failed — leave the blank PDF.js canvas in place
    })
  }, [documentId])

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
    setPdfPageDimsMap(new Map())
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
   * Normalize text for fuzzy matching between chunk text and PDF text layer.
   *
   * The chunker normalizes whitespace at ingestion time, but the PDF text layer
   * delivers raw text with embedded newlines, smart quotes, and encoding
   * artifacts. This function brings both sides to a common form.
   */
  function normalizeForMatch(s: string): string {
    return s
      .replace(/[\u2018\u2019\u201A\u2039\u203A]/g, "'")   // smart single quotes → straight
      .replace(/[\u201C\u201D\u201E\u00AB\u00BB]/g, '"')    // smart double quotes → straight
      .replace(/[\u2010\u2011\u2012\u2013\u2014\u2015]/g, '-') // all dash/hyphen variants → ASCII hyphen
      .replace(/\u2026/g, '...')                             // ellipsis → three dots
      // PDF ligatures — PDF.js returns these as single Unicode code points.
      // PyMuPDF substitutes them during extraction, so the stored chunk text
      // has ASCII ("fi", "fl") while the PDF text layer delivers the ligature
      // character. Normalize both sides to ASCII to allow indexOf() to match.
      .replace(/\uFB00/g, 'ff')
      .replace(/\uFB01/g, 'fi')
      .replace(/\uFB02/g, 'fl')
      .replace(/\uFB03/g, 'ffi')
      .replace(/\uFB04/g, 'ffl')
      .replace(/\uFB05/g, 'st')
      .replace(/\uFB06/g, 'st')
      .replace(/\s+/g, ' ')                                  // collapse whitespace
      .trim()
      .toLowerCase()
  }

  /**
   * More aggressive normalization for the indexOf search target and accumulation buffer.
   *
   * PDF text layer items sometimes omit spaces around punctuation — e.g., a PDF
   * that visually renders "Twenty-five (25) year" may deliver the text item as
   * "Twenty-five(25)" (no space before the parenthesis). The chunk text extracted
   * by PyMuPDF sees the same content but with the space, so searchWords built from
   * it ("twenty-five (25) year") never matches "twenty-five(25) year" via indexOf.
   *
   * Stripping all non-alphanumeric characters from BOTH the search target and the
   * accumulation buffer collapses this difference:
   *   "twenty-five (25) year" → "twenty five 25 year"
   *   "twenty-five(25) year"  → "twenty five 25 year"  ← identical, indexOf succeeds
   */
  function normalizeForSearch(s: string): string {
    return normalizeForMatch(s)
      .replace(/[^a-z0-9\s]/g, ' ')   // strip all punctuation
      .replace(/\s+/g, ' ')
      .trim()
  }

  /**
   * Returns a stateful customTextRenderer that highlights the cited passage.
   *
   * PDF text layers deliver text as many small items (often word-by-word or even
   * character-by-character). A single-item approach only highlights the first
   * matched word. Instead we use mutable closure state that persists across all
   * text-item calls in one render sequence:
   *
   *   1. Accumulate normalized PDF text and scan for a sliding-window word match
   *      against the start of the highlight text.
   *   2. Once found, mark every subsequent item until we have covered
   *      highlightText.length characters.
   *
   * useMemo with [instanceKey] guarantees a fresh closure (reset state) on every
   * new citation click, while reusing the same function within a single render.
   */
  /**
   * Page number where the text highlighter found the cited passage.
   *
   * Using state (not a ref) so that when PDF.js's async text-layer callback
   * fires and sets this value, React re-renders and the scroll-correction
   * effect below fires at the correct time — not one rAF too early.
   */
  const [highlightFoundPage, setHighlightFoundPage] = useState(-1)
  // Reset to -1 whenever a new citation is opened (instanceKey increments).
  // Must be an effect, not inside useMemo, because setState during render
  // is not allowed.
  useEffect(() => { setHighlightFoundPage(-1) }, [instanceKey])

  const textHighlighter = useMemo(() => {

    if (!highlightText) return null

    const fullText = normalizeForMatch(highlightText)
    // Build a punctuation-stripped search target from the first ~5 words.
    // Using normalizeForSearch (not normalizeForMatch) so that differences in
    // how PDF text items render punctuation (e.g. "twenty-five(25)" vs
    // "twenty-five (25)") don't prevent the indexOf match.
    const searchWords = normalizeForSearch(highlightText).split(' ').slice(0, 5).join(' ')
    const MARK = (s: string) =>
      `<mark style="background:#fef08a;border-radius:2px;padding:0 1px;">${s}</mark>`

    // Mutable state — safe because useMemo creates a new closure per citation click.
    let charsHighlighted = 0
    let isHighlighting = false
    // Accumulate normalized text from PDF items to find the passage start across
    // item boundaries (e.g. the passage start spans two text items).
    let accumulatedText = ''
    // Track which page we're currently rendering — set via setPage() before
    // each page's text items are processed.
    let currentPage = 0
    // Only scroll to the first match; subsequent occurrences are also highlighted
    // but don't steal the scroll position.
    let highlightPageSet = false

    return {
      /**
       * Call before passing items from a specific page so the renderer knows
       * which page it's operating on (for scroll-correction on multi-page chunks).
       */
      setPage: (p: number) => { currentPage = p },

      /** The actual customTextRenderer function passed to react-pdf <Page>. */
      render: ({ str }: { str: string }): string => {
        if (!str.trim()) return str
        const trimmed = str.trim()

        // ── Active: we're inside a passage ────────────────────────────────────
        if (isHighlighting) {
          // +1 approximates the inter-word space that PDF.js omits from each
          // text item. Without it charsHighlighted (word chars only) never reaches
          // fullText.length (which includes spaces), causing the highlight to
          // overshoot past the intended passage end.
          charsHighlighted += trimmed.length + 1
          if (charsHighlighted >= fullText.length) {
            // End of this passage — reset to scan for the next occurrence.
            // Chunks are short (~600 tokens) so continuing to scan is cheap,
            // and duplicate sentences within a chunk should all be highlighted.
            isHighlighting = false
            charsHighlighted = 0
            accumulatedText = ''
          }
          return MARK(str)
        }

        // ── Find start: scan accumulated text for the word-based search target
        // Use normalizeForSearch (punctuation stripped) to match how searchWords
        // was built — both sides strip punctuation so spacing differences in
        // how PDF.js emits text items don't prevent a match.
        //
        // IMPORTANT: skip empty-normalized items (e.g. isolated "-" hyphens that
        // PDF.js emits as separate text items for compound words like "DOH-CAB").
        // Adding " " + "" would create double-spaces in accumulatedText, causing
        // indexOf to fail even when the text is present (e.g. "hawaii doh  cab"
        // doesn't contain "hawaii doh cab").
        const normalizedItem = normalizeForSearch(str)
        if (normalizedItem) {
          accumulatedText += (accumulatedText ? ' ' : '') + normalizedItem
        }

        // Check if the search words appear in the accumulated text.
        const matchIdx = accumulatedText.indexOf(searchWords)
        if (matchIdx !== -1) {
          isHighlighting = true
          // Scroll to the first match only — subsequent occurrences are highlighted
          // but don't override the scroll position.
          if (!highlightPageSet) {
            setHighlightFoundPage(currentPage)
            highlightPageSet = true
          }
          // The match may have started in a previous text item. Calculate how
          // much of the current item falls within the match.
          const preMatchLen = accumulatedText.length - normalizedItem.length
          if (matchIdx >= preMatchLen) {
            // Match starts within this item.
            const offsetInItem = matchIdx - preMatchLen
            const approxOffset = Math.min(offsetInItem, str.length)
            charsHighlighted = (trimmed.length - approxOffset) + 1
            if (charsHighlighted >= fullText.length) {
              isHighlighting = false
              charsHighlighted = 0
              accumulatedText = ''
            }
            return str.slice(0, approxOffset) + MARK(str.slice(approxOffset))
          } else {
            // Match started in a prior item — this entire item is inside the passage.
            charsHighlighted = trimmed.length + 1
            if (charsHighlighted >= fullText.length) {
              isHighlighting = false
              charsHighlighted = 0
              accumulatedText = ''
            }
            return MARK(str)
          }
        }

        // Keep the accumulated buffer from growing unboundedly — only retain
        // enough trailing text to detect a match that spans items.
        if (accumulatedText.length > searchWords.length * 3) {
          accumulatedText = accumulatedText.slice(-searchWords.length * 2)
        }

        return str
      },
    }
    // instanceKey increments on every citation click → fresh closure, fresh state.
    // containerWidth is included so that when the pane is resized (pageWidth changes),
    // the closure resets and re-finds the highlight in the new text-item layout.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instanceKey, highlightText, containerWidth])

  // ── Scroll correction for multi-page chunks ────────────────────────────────
  // When a chunk spans multiple pages and the highlighted text is on a later
  // page (e.g., page 377 of a [376, 377] chunk), the initial scroll targets
  // page 376. Once PDF.js's async text-layer callback finds the match and
  // calls setHighlightFoundPage(), this effect fires and scrolls to the right page.
  useEffect(() => {
    if (highlightFoundPage <= 0 || highlightFoundPage === pageNumber) return
    scrollToPage(highlightFoundPage, 'smooth')
  }, [highlightFoundPage, pageNumber, scrollToPage])

  /**
   * Stable customTextRenderer callbacks, one per page in pageNumbers.
   *
   * The callbacks are created once per citation click (when textHighlighter or
   * pageNumbers change) and reused across all subsequent re-renders triggered
   * by setHighlightFoundPage() or scrollToPage(). Stable references are critical:
   * if customTextRenderer is a new function on each render, PDF.js re-runs the
   * text layer, which calls render() with isDone=true and erases the <mark> tags.
   */
  const textRenderers = useMemo(() => {
    if (!textHighlighter) return null
    const map = new Map<number, (item: { str: string }) => string>()
    for (const pn of pageNumbers) {
      map.set(pn, (item) => {
        textHighlighter.setPage(pn)
        return textHighlighter.render(item)
      })
    }
    return map
  }, [textHighlighter, pageNumbers])

  // Blob URL for the current document — fetched once per document and cached
  // in pdfCache. Passing a blob URL (rather than an HTTP URL) means react-pdf
  // reads from memory on cache hits, with no network round trip.
  // ── Bbox overlay for tables/figures ────────────────────────────────────────
  // PDF native page dimensions (in points) per page — needed for coordinate
  // conversion since landscape pages have different dimensions than portrait.
  const [pdfPageDimsMap, setPdfPageDimsMap] = useState<Map<number, { w: number; h: number; rotate: number }>>(new Map())

  // Track whether the bbox pulse animation has played (auto-clears after animation).
  const [bboxAnimating, setBboxAnimating] = useState(false)
  useEffect(() => { setBboxAnimating(true) }, [instanceKey])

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

  // Capture PDF native page dimensions for each page that loads.
  // Stored per-page because landscape pages have different dimensions.
  const handlePageLoadSuccess = useCallback((page: { pageNumber: number; originalWidth: number; originalHeight: number; rotate: number }) => {
    if (page.originalWidth > 0) {
      setPdfPageDimsMap((prev) => {
        if (prev.has(page.pageNumber)) return prev
        const next = new Map(prev)
        next.set(page.pageNumber, { w: page.originalWidth, h: page.originalHeight, rotate: page.rotate ?? 0 })
        return next
      })
    }
  }, [])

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

        {pdfBlobUrl && pdfBlobUrl !== 'error' && (
          <button
            onClick={() => window.open(pdfBlobUrl, '_blank')}
            title="Open PDF in new tab"
            className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14" />
            </svg>
          </button>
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
            options={PDF_JS_OPTIONS}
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

                // Check if this page has a bbox overlay to show (table/figure).
                const bbox = pageBboxes?.[String(pageNum)]
                const pageDims = pdfPageDimsMap.get(pageNum)
                // Skip precise bbox overlay on rotated pages — the coordinate
                // transform is unreliable. Fall through to the page-level border.
                const isRotated = pageDims?.rotate && pageDims.rotate !== 0
                const showBboxOverlay = !highlightText && bbox && pageDims && !isRotated && inRange
                // Fallback: no bbox, rotated page, or non-text chunk — show page border.
                const showPageFallback = !highlightText && !showBboxOverlay && chunkType && chunkType !== 'text'
                  && pageNumbers.includes(pageNum) && inRange
                const isTable = chunkType === 'table' || chunkType === 'table_description'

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
                    {inRange && !fallbackPages.has(pageNum) && (
                      <Page
                        pageNumber={pageNum}
                        width={pageWidth}
                        renderAnnotationLayer={false}
                        renderTextLayer
                        customTextRenderer={textRenderers?.get(pageNum)}
                        onLoadSuccess={handlePageLoadSuccess}
                        onRenderSuccess={() => handlePageRenderSuccess({ pageNumber: pageNum })}
                      />
                    )}
                    {inRange && fallbackPages.has(pageNum) && (
                      fallbackUrls.has(pageNum)
                        ? <img
                            src={fallbackUrls.get(pageNum)}
                            alt={`Page ${pageNum}`}
                            style={{ width: pageWidth, height: 'auto', display: 'block' }}
                          />
                        : <div className="flex items-center justify-center h-full text-sm text-slate-400">
                            Rendering page…
                          </div>
                    )}
                    {/* Bbox overlay — positioned exactly over the table/figure */}
                    {showBboxOverlay && (() => {
                      // Bbox is in pre-rotation coordinates (top-left origin).
                      // Only rendered for non-rotated pages (rotated pages use fallback).
                      const scale = pageWidth / pageDims!.w
                      const left = bbox[0] * scale
                      const top = bbox[1] * scale
                      const width = (bbox[2] - bbox[0]) * scale
                      const height = (bbox[3] - bbox[1]) * scale
                      return (
                        <div
                          style={{
                            position: 'absolute',
                            left, top, width, height,
                            border: `3px solid ${isTable ? '#f59e0b' : '#a855f7'}`,
                            borderRadius: 4,
                            backgroundColor: isTable ? 'rgba(245, 158, 11, 0.08)' : 'rgba(168, 85, 247, 0.08)',
                            pointerEvents: 'none',
                            animation: bboxAnimating ? 'bbox-pulse 1.5s ease-out' : undefined,
                          }}
                          onAnimationEnd={() => setBboxAnimating(false)}
                        />
                      )
                    })()}
                    {/* Fallback page border when no bbox data is available */}
                    {showPageFallback && (
                      <div
                        style={{
                          position: 'absolute',
                          inset: 0,
                          border: `3px solid ${isTable ? '#f59e0b' : '#a855f7'}`,
                          borderRadius: 4,
                          pointerEvents: 'none',
                          animation: bboxAnimating ? 'bbox-pulse 1.5s ease-out' : undefined,
                        }}
                        onAnimationEnd={() => setBboxAnimating(false)}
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
