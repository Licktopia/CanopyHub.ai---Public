/**
 * A single source chunk card shown below each assistant answer.
 *
 * Displays: document name, page number(s), section title, chunk type badge,
 * and the quoted source text (truncated with "Show more" toggle).
 *
 * Table chunks render as a proper <table> instead of raw markdown pipe syntax.
 */
import { useCallback, useState } from 'react'
import type { SourceChunk } from '@/types/api'
import { usePdfViewer } from '@/context/PdfViewerContext'
import { formatBluebookCitation } from '@/lib/bluebookFormat'
import client from '@/api/client'

/** Download an Excel file — the OS opens it in the user's default spreadsheet app. */
async function openExcelFile(documentId: string, documentName: string) {
  const res = await client.get(`/documents/${documentId}/file`, { responseType: 'blob' })
  const url = URL.createObjectURL(res.data as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = documentName.endsWith('.xlsx') ? documentName : `${documentName}.xlsx`
  a.click()
  URL.revokeObjectURL(url)
}

const PREVIEW_LENGTH = 280

const TableIcon = () => (
  <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
    <path d="M0 2a2 2 0 012-2h12a2 2 0 012 2v12a2 2 0 01-2 2H2a2 2 0 01-2-2V2zm2-1a1 1 0 00-1 1v3h4V1H2zm4 0v4h4V1H6zm5 0v4h3V2a1 1 0 00-1-1h-2zM1 6v3h4V6H1zm4 4H1v3a1 1 0 001 1h3v-4zm1 0v4h4v-4H6zm5 4h2a1 1 0 001-1v-3h-3v4zm3-5V6h-3v3h3zm-9 0V6H6v3H6z"/>
  </svg>
)

const FigureIcon = () => (
  <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
    <path d="M6.002 5.5a1.5 1.5 0 11-3 0 1.5 1.5 0 013 0z"/>
    <path d="M2.002 1a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V3a2 2 0 00-2-2h-12zm12 1a1 1 0 011 1v6.5l-3.777-1.947a.5.5 0 00-.577.093l-3.71 3.71-2.66-1.772a.5.5 0 00-.63.062L1.002 12V3a1 1 0 011-1h12z"/>
  </svg>
)

// ── Markdown table rendering ──────────────────────────────────────────────────

interface ParsedTable {
  caption: string | null
  headers: string[]
  rows: string[][]
}

function parseMarkdownTable(text: string): ParsedTable | null {
  const lines = text
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => l.startsWith('|') && l.endsWith('|'))

  if (lines.length < 2) return null

  const parseRow = (line: string): string[] =>
    line.split('|').slice(1, -1).map((c) => c.trim())

  // Identify the separator row (cells like ---, :---:, etc.)
  const sepIdx = lines.findIndex((l) => parseRow(l).every((c) => /^:?-+:?$/.test(c)))
  if (sepIdx < 1) return null

  const rawHeaders = parseRow(lines[0])
  const rawRows = lines.slice(sepIdx + 1).map(parseRow)

  // pdfplumber always uses the first PDF table row as the markdown header row.
  // For tables with a title row (merged across all columns), this means the
  // markdown "header" contains only the table title, and the real column labels
  // are in the first data row. Detect this by counting non-empty cells.
  //
  // We also handle the merged-cell column-offset problem: empty padding columns
  // push header text and data text into different column positions. The fix is
  // to extract non-empty cells from each row in order, ignoring blank columns.
  const countNonEmpty = (row: string[]) => row.filter((c) => c.length > 0).length

  // Find the effective column count: the most common non-empty-cell count
  // across all rows. This is the true number of semantic columns.
  const freq: Record<number, number> = {}
  for (const row of [rawHeaders, ...rawRows]) {
    const n = countNonEmpty(row)
    if (n > 0) freq[n] = (freq[n] ?? 0) + 1
  }
  const effectiveCols = parseInt(
    Object.entries(freq).sort((a, b) => Number(b[1]) - Number(a[1]))[0]?.[0] ?? '2',
  )

  // Extract exactly `effectiveCols` cells from a row by pulling non-empty
  // cells in document order and padding with '' if fewer are found.
  const extract = (row: string[]): string[] => {
    const cells = row.filter((c) => c.length > 0).slice(0, effectiveCols)
    while (cells.length < effectiveCols) cells.push('')
    return cells
  }

  const headerCells = extract(rawHeaders)
  const headerNonEmpty = countNonEmpty(headerCells)

  // If the markdown header row has only one non-empty cell it is a table title,
  // not column labels. Promote the first data row to be the actual <thead> and
  // surface the title as a visible caption above the table.
  let caption: string | null = null
  let headers: string[]
  let rows: string[][]

  if (headerNonEmpty <= 1 && rawRows.length > 1) {
    caption = headerCells.find((c) => c.length > 0) ?? null
    headers = extract(rawRows[0])
    rows = rawRows.slice(1).map(extract)
  } else {
    headers = headerCells
    rows = rawRows.map(extract)
  }

  if (rows.length === 0) return null

  return { caption, headers, rows }
}

function TableDisplay({ text }: { text: string }) {
  const parsed = parseMarkdownTable(text)

  // If parsing fails, fall back to a scrollable preformatted block.
  if (!parsed) {
    return (
      <pre className="overflow-x-auto whitespace-pre-wrap break-words text-xs leading-relaxed text-slate-600">
        {text}
      </pre>
    )
  }

  const { caption, headers, rows } = parsed
  const hasHeaders = headers.some((h) => h.length > 0)

  return (
    <div className="overflow-x-auto rounded border border-slate-200">
      {caption && (
        <div className="border-b border-slate-200 bg-slate-100 px-2 py-1.5 text-xs font-semibold text-slate-600">
          {caption}
        </div>
      )}
      <table className="w-full border-collapse text-xs">
        {hasHeaders && (
          <thead>
            <tr className="bg-slate-50">
              {headers.map((h, i) => (
                <th
                  key={i}
                  style={{ textAlign: 'left' }}
                  className="border-b border-slate-200 px-2 py-1.5 font-semibold text-slate-700"
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
        )}
        <tbody>
          {rows.map((row, ri) => (
            <tr key={ri} className="even:bg-slate-50/50">
              {row.map((cell, ci) => (
                <td key={ci} className="border-b border-slate-100 px-2 py-1 text-slate-600 last:border-b-0">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ── Copy citation button ─────────────────────────────────────────────────────

function CopyCiteButton({ source }: { source: SourceChunk }) {
  const [copied, setCopied] = useState(false)
  const citation = formatBluebookCitation(source)

  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(citation)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      // Fallback for older browsers / insecure contexts
      const ta = document.createElement('textarea')
      ta.value = citation
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    }
  }, [citation])

  return (
    <div className="relative">
      <button
        onClick={handleCopy}
        title={citation}
        className="rounded px-1.5 py-0.5 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-700"
      >
        {copied ? (
          <span className="text-green-600">Copied</span>
        ) : (
          'Cite'
        )}
      </button>
    </div>
  )
}

interface SourceCardProps {
  source: SourceChunk
  index: number
}

const ExcelBadgeIcon = () => (
  <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
    <path d="M14 4.5V14a2 2 0 01-2 2H4a2 2 0 01-2-2V2a2 2 0 012-2h5.5L14 4.5zm-3 0A1.5 1.5 0 019.5 3V1H4a1 1 0 00-1 1v12a1 1 0 001 1h8a1 1 0 001-1V4.5h-2z"/>
  </svg>
)

export function SourceCard({ source, index }: SourceCardProps) {
  const [expanded, setExpanded] = useState(false)
  const { openViewer } = usePdfViewer()

  const isExcel = source.file_format === 'excel'
  const isSimpleTable = source.chunk_type === 'table'
  const isTableDescription = source.chunk_type === 'table_description'

  // When a focused quote is available, the full chunk text goes behind a disclosure.
  const hasQuote = !!source.quoted_text
  // Excel chunks: always show full text — the key:value block is the artifact.
  // Simple markdown tables: always shown in full — truncating mid-table is not useful.
  // AI-generated table descriptions: prose, can be truncated normally.
  const isLong = !isExcel && !isSimpleTable && !hasQuote && source.text.length > PREVIEW_LENGTH
  const displayText = expanded || !isLong ? source.text : source.text.slice(0, PREVIEW_LENGTH) + '…'

  // Excel: show sheet name; PDF: show page number(s).
  const pageLabel = isExcel
    ? (source.doc_page_numbers?.[0] ? `Sheet: ${source.doc_page_numbers[0]}` : 'Spreadsheet')
    : `p. ${source.page_numbers.join('–')}`

  // Left border color communicates source type at a glance.
  const borderAccent = isExcel
    ? 'border-l-emerald-500'
    : source.chunk_type === 'table' || source.chunk_type === 'table_description'
    ? 'border-l-amber-400'
    : source.chunk_type === 'figure_description'
    ? 'border-l-purple-400'
    : 'border-l-[#6B7A2A]/50'

  return (
    <div className={`rounded-lg border border-slate-200 border-l-[3px] ${borderAccent} bg-white p-3 text-sm shadow-sm`}>
      {/* Header */}
      <div className="mb-2 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <span className="mr-1.5 text-xs font-semibold text-slate-400">#{index + 1}</span>
          <span className="font-medium text-slate-700">{source.document_name}</span>
          <span className="ml-2 text-xs text-slate-500">{pageLabel}</span>
          {source.section_title && (
            <span className="ml-2 text-xs text-slate-400">§ {source.section_title}</span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {isExcel && (
            <span className="inline-flex items-center rounded bg-emerald-100 px-1.5 py-0.5 text-xs font-medium text-emerald-700">
              <ExcelBadgeIcon />EXCEL
            </span>
          )}
          {!isExcel && (isSimpleTable || isTableDescription) && (
            <span className="inline-flex items-center rounded bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-700">
              <TableIcon />TABLE
            </span>
          )}
          {!isExcel && source.chunk_type === 'figure_description' && (
            <span className="inline-flex items-center rounded bg-purple-100 px-1.5 py-0.5 text-xs font-medium text-purple-700">
              <FigureIcon />FIGURE
            </span>
          )}
          {!isExcel && <CopyCiteButton source={source} />}
          <button
            data-tutorial-id="citation-view-btn"
            onClick={() => isExcel
              ? void openExcelFile(source.document_id, source.document_name)
              : openViewer(source)
            }
            title={isExcel ? 'Open spreadsheet' : 'Open citation in PDF viewer'}
            className="rounded px-1.5 py-0.5 text-xs font-medium text-[#6B7A2A] hover:bg-[#6B7A2A]/8"
          >
            View
          </button>
        </div>
      </div>

      {/* Body — Excel: pre-formatted monospace block; PDF tables: HTML table; prose: blockquote */}
      {isExcel ? (
        <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-slate-600">
          {source.text}
        </pre>
      ) : isSimpleTable ? (
        <TableDisplay text={source.text} />
      ) : hasQuote ? (
        <>
          <blockquote className="rounded border-l-2 border-yellow-400 bg-yellow-50 py-1 pl-3 pr-2 text-xs leading-relaxed text-slate-700 italic">
            &ldquo;{source.quoted_text}&rdquo;
          </blockquote>
          {expanded && (
            <blockquote className="mt-2 border-l-2 border-slate-200 pl-3 text-xs leading-relaxed text-slate-500 italic">
              {source.text}
            </blockquote>
          )}
          <button
            onClick={() => setExpanded(!expanded)}
            className="mt-1 text-xs text-blue-600 hover:underline"
          >
            {expanded ? 'Hide full context' : 'Show full context'}
          </button>
        </>
      ) : (
        <>
          <blockquote className="border-l-2 border-slate-200 pl-3 text-xs leading-relaxed text-slate-600 italic">
            {displayText}
          </blockquote>
          {isTableDescription && (
            <p className="mt-1 text-xs text-slate-400">AI-generated table description — verify against the table in the PDF.</p>
          )}
          {source.chunk_type === 'figure_description' && (
            <p className="mt-1 text-xs text-slate-400">AI-generated description — verify against the figure in the PDF.</p>
          )}
        </>
      )}

      {isLong && (
        <button
          onClick={() => setExpanded(!expanded)}
          className="mt-1 text-xs text-blue-600 hover:underline"
        >
          {expanded ? 'Show less' : 'Show more'}
        </button>
      )}
    </div>
  )
}
