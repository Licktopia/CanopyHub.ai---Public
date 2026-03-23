/**
 * Observation tree — renders Langfuse spans, generations, and events
 * as a collapsible nested tree with token counts, costs, and I/O previews.
 *
 * Fetches from the backend on mount (which proxies to Langfuse Cloud API).
 * Caches results client-side per trace_id so re-selecting a trace is instant.
 */
import { useEffect, useRef, useState } from 'react'
import {
  fetchTraceObservations,
  fetchObservationDetail,
} from '@/api/analytics'
import type { ObservationNode, TraceObservations } from '@/api/analytics'

// ── Type styling ─────────────────────────────────────────────────────────────

const TYPE_STYLE: Record<string, { bg: string; text: string; border: string }> = {
  SPAN:       { bg: 'bg-purple-50',  text: 'text-purple-700', border: 'border-l-purple-400' },
  GENERATION: { bg: 'bg-blue-50',    text: 'text-blue-700',   border: 'border-l-blue-400' },
  EVENT:      { bg: 'bg-yellow-50',  text: 'text-yellow-700', border: 'border-l-yellow-400' },
}

function TypeBadge({ type }: { type: string }) {
  const s = TYPE_STYLE[type] ?? TYPE_STYLE.SPAN
  return (
    <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${s.bg} ${s.text}`}>
      {type}
    </span>
  )
}

// ── Duration formatting ──────────────────────────────────────────────────────

function formatDuration(ms: number | null): string {
  if (ms == null) return '—'
  if (ms < 1000) return `${ms}ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`
  return `${(ms / 60_000).toFixed(1)}m`
}

function formatCost(usd: number): string {
  if (usd === 0) return '$0'
  if (usd < 0.0001) return `$${usd.toExponential(1)}`
  if (usd < 0.01) return `$${usd.toFixed(4)}`
  return `$${usd.toFixed(3)}`
}

// ── Collapsible I/O panel ────────────────────────────────────────────────────

function IOPanel({
  label,
  preview,
  hasFull,
  observationId,
}: {
  label: string
  preview: string | null
  hasFull: boolean
  observationId: string
}) {
  const [fullText, setFullText] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  if (!preview && !hasFull) return null

  async function loadFull() {
    if (fullText || loading) return
    setLoading(true)
    try {
      const detail = await fetchObservationDetail(observationId)
      const raw = label === 'Input' ? detail.input : detail.output
      setFullText(typeof raw === 'string' ? raw : JSON.stringify(raw, null, 2))
    } catch {
      setFullText('[Failed to load full content]')
    } finally {
      setLoading(false)
    }
  }

  const displayText = fullText ?? preview

  return (
    <div className="mt-1">
      <span className="text-[10px] font-medium text-gray-400 uppercase">{label}</span>
      <pre className="mt-0.5 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded bg-gray-50 p-2 text-[11px] text-gray-600 border border-gray-100">
        {displayText}
      </pre>
      {hasFull && !fullText && (
        <button
          onClick={loadFull}
          className="mt-0.5 text-[10px] text-blue-600 hover:underline"
          disabled={loading}
        >
          {loading ? 'Loading…' : 'Show full'}
        </button>
      )}
    </div>
  )
}

// ── Token/cost summary for generations ───────────────────────────────────────

function UsageSummary({ node }: { node: ObservationNode }) {
  const u = node.usage
  if (!u) return null

  return (
    <div className="flex flex-wrap gap-x-4 gap-y-0.5 text-[10px] text-gray-500 mt-1">
      <span>
        <span className="text-gray-400">In:</span> {(u.input_tokens + u.cache_read_tokens).toLocaleString()}
        {u.cache_read_tokens > 0 && (
          <span className="text-green-600 ml-0.5">({u.cache_read_tokens.toLocaleString()} cached)</span>
        )}
      </span>
      <span>
        <span className="text-gray-400">Out:</span> {u.output_tokens.toLocaleString()}
      </span>
      {u.cache_write_tokens > 0 && (
        <span>
          <span className="text-gray-400">Cache write:</span> {u.cache_write_tokens.toLocaleString()}
        </span>
      )}
      {u.total_cost > 0 && (
        <span className="font-medium text-gray-600">
          {formatCost(u.total_cost)}
        </span>
      )}
    </div>
  )
}

// ── Tool result panel (collapsed by default — results can be large) ──────────

function ToolResultPanel({ node }: { node: ObservationNode }) {
  const [open, setOpen] = useState(false)
  const [fullText, setFullText] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  async function loadFull() {
    if (fullText || loading) return
    setLoading(true)
    try {
      const detail = await fetchObservationDetail(node.id)
      const raw = detail.output
      setFullText(typeof raw === 'string' ? raw : JSON.stringify(raw, null, 2))
    } catch {
      setFullText('[Failed to load full result]')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="mt-1">
      <button
        onClick={(e) => { e.stopPropagation(); setOpen(!open) }}
        className="text-[10px] font-medium text-gray-400 uppercase hover:text-gray-600"
      >
        Result {open ? '▾' : '▸'}
      </button>
      {open && (
        <>
          <pre className="mt-0.5 whitespace-pre-wrap break-words rounded bg-amber-50 p-2 text-[11px] text-gray-600 border border-amber-100 max-h-64 overflow-auto">
            {fullText ?? node.output_preview}
          </pre>
          {node.has_full_output && !fullText && (
            <button
              onClick={(e) => { e.stopPropagation(); loadFull() }}
              className="mt-0.5 text-[10px] text-blue-600 hover:underline"
              disabled={loading}
            >
              {loading ? 'Loading…' : 'Show full result'}
            </button>
          )}
        </>
      )}
    </div>
  )
}

// ── Single observation row (recursive) ───────────────────────────────────────

function ObservationRow({ node, depth }: { node: ObservationNode; depth: number }) {
  const [expanded, setExpanded] = useState(depth < 2) // agent_query + turns open, internals collapsed
  const [showIO, setShowIO] = useState(false)
  const hasChildren = node.children.length > 0
  const hasIO = !!(node.input_preview || node.output_preview || node.has_full_input || node.has_full_output)
  const isToolCall = node.type === 'SPAN' && node.name.startsWith('tool_')
  const isExpandable = hasChildren || hasIO
  const style = TYPE_STYLE[node.type] ?? TYPE_STYLE.SPAN

  return (
    <div className={`${depth > 0 ? 'ml-4' : ''}`}>
      {/* Row header */}
      <div
        className={`flex items-center gap-2 py-1.5 px-2 rounded-sm border-l-2 ${style.border} ${
          isExpandable ? 'cursor-pointer hover:bg-gray-50' : ''
        }`}
        onClick={() => isExpandable && setExpanded(!expanded)}
      >
        {/* Expand chevron */}
        {isExpandable ? (
          <svg
            className={`h-3 w-3 shrink-0 text-gray-400 transition-transform ${expanded ? 'rotate-90' : ''}`}
            fill="none" viewBox="0 0 24 24" stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
          </svg>
        ) : (
          <span className="w-3 shrink-0" />
        )}

        <TypeBadge type={node.type} />

        <span className="text-xs font-medium text-gray-700 truncate min-w-0">
          {node.name || '(unnamed)'}
        </span>

        {node.model && (
          <span className="text-[10px] text-gray-400 shrink-0">
            {node.model}
          </span>
        )}

        {/* Token counts inline for generations */}
        {node.usage && (
          <span className="text-[10px] text-gray-400 shrink-0 hidden sm:inline">
            {(node.usage.input_tokens + node.usage.cache_read_tokens).toLocaleString()} → {node.usage.output_tokens.toLocaleString()} tokens
          </span>
        )}

        {node.usage && node.usage.total_cost > 0 && (
          <span className="text-[10px] font-medium text-gray-500 shrink-0">
            {formatCost(node.usage.total_cost)}
          </span>
        )}

        {/* Duration — right aligned */}
        <span className="ml-auto text-[10px] text-gray-400 shrink-0">
          {formatDuration(node.duration_ms)}
        </span>
      </div>

      {/* Expanded content */}
      {expanded && (
        <div className="ml-5">
          {/* Metadata tags */}
          {node.type === 'GENERATION' && <UsageSummary node={node} />}

          {/* Tool call arguments and result — shown inline, no toggle needed */}
          {isToolCall && node.input_preview && (
            <div className="mt-1">
              <span className="text-[10px] font-medium text-gray-400 uppercase">Arguments</span>
              <pre className="mt-0.5 whitespace-pre-wrap break-words rounded bg-slate-50 p-2 text-[11px] text-gray-600 border border-slate-100 max-h-48 overflow-auto">
                {node.input_preview}
              </pre>
            </div>
          )}
          {isToolCall && node.name !== 'tool_query_documents' && (node.output_preview || node.has_full_output) && (
            <ToolResultPanel node={node} />
          )}

          {Object.keys(node.metadata).length > 0 && (
            <div className="flex flex-wrap gap-1 mt-1">
              {Object.entries(node.metadata).map(([k, v]) => (
                <span key={k} className="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 text-gray-500">
                  {k}: {typeof v === 'object' ? JSON.stringify(v) : String(v)}
                </span>
              ))}
            </div>
          )}

          {/* I/O toggle */}
          {hasIO && (
            <div className="mt-1">
              <button
                onClick={(e) => { e.stopPropagation(); setShowIO(!showIO) }}
                className="text-[10px] text-blue-600 hover:underline"
              >
                {showIO ? 'Hide I/O' : 'Show I/O'}
              </button>
              {showIO && (
                <div className="mt-1 space-y-1">
                  <IOPanel
                    label="Input"
                    preview={node.input_preview}
                    hasFull={node.has_full_input}
                    observationId={node.id}
                  />
                  <IOPanel
                    label="Output"
                    preview={node.output_preview}
                    hasFull={node.has_full_output}
                    observationId={node.id}
                  />
                </div>
              )}
            </div>
          )}

          {/* Error / warning */}
          {node.status_message && (
            <div className={`text-[10px] mt-1 px-2 py-1 rounded ${
              node.level === 'ERROR' ? 'bg-red-50 text-red-600' : 'bg-yellow-50 text-yellow-600'
            }`}>
              {node.status_message}
            </div>
          )}

          {/* Children */}
          {hasChildren && node.children.map((child) => (
            <ObservationRow key={child.id} node={child} depth={depth + 1} />
          ))}
        </div>
      )}
    </div>
  )
}

// ── Main component ───────────────────────────────────────────────────────────

export function ObservationTree({ traceId }: { traceId: string }) {
  const [data, setData] = useState<TraceObservations | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const cache = useRef(new Map<string, TraceObservations>())

  useEffect(() => {
    const cached = cache.current.get(traceId)
    if (cached) {
      setData(cached)
      setError(null)
      return
    }

    setLoading(true)
    setError(null)
    fetchTraceObservations(traceId)
      .then((result) => {
        cache.current.set(traceId, result)
        setData(result)
        if (result.error) setError(result.error)
      })
      .catch((e) => setError(e.message ?? 'Failed to load'))
      .finally(() => setLoading(false))
  }, [traceId])

  // Don't render the section at all while loading the first time
  if (loading) {
    return (
      <div className="bg-white rounded-lg border border-gray-200 p-5">
        <h3 className="text-sm font-medium text-gray-700 mb-3">Trace Timeline</h3>
        <div className="text-xs text-gray-400 animate-pulse">Loading observations from Langfuse…</div>
      </div>
    )
  }

  if (data?.langfuse_disabled) {
    return (
      <div className="bg-white rounded-lg border border-gray-200 p-5">
        <h3 className="text-sm font-medium text-gray-700 mb-3">Trace Timeline</h3>
        <p className="text-xs text-gray-400">Enable Langfuse tracing to view observation details.</p>
      </div>
    )
  }

  if (error || !data || data.observations.length === 0) {
    return (
      <div className="bg-white rounded-lg border border-gray-200 p-5">
        <h3 className="text-sm font-medium text-gray-700 mb-3">Trace Timeline</h3>
        <p className="text-xs text-gray-400">
          {error ?? 'No Langfuse data available for this trace.'}
        </p>
      </div>
    )
  }

  // Compute totals for the header
  const allNodes = flattenNodes(data.observations)
  const generations = allNodes.filter((n) => n.type === 'GENERATION')
  const totalTokensIn = generations.reduce((s, n) => s + (n.usage?.input_tokens ?? 0) + (n.usage?.cache_read_tokens ?? 0), 0)
  const totalTokensOut = generations.reduce((s, n) => s + (n.usage?.output_tokens ?? 0), 0)
  const totalCacheRead = generations.reduce((s, n) => s + (n.usage?.cache_read_tokens ?? 0), 0)
  const totalCost = generations.reduce((s, n) => s + (n.usage?.total_cost ?? 0), 0)

  return (
    <div className="bg-white rounded-lg border border-gray-200 p-5">
      <div className="flex items-center justify-between mb-3">
        <h3 className="text-sm font-medium text-gray-700">
          Trace Timeline
          <span className="ml-2 text-xs font-normal text-gray-400">
            {allNodes.length} observations · {generations.length} generations
          </span>
        </h3>
        <div className="flex gap-4 text-[10px] text-gray-500">
          <span>In: {totalTokensIn.toLocaleString()}</span>
          <span>Out: {totalTokensOut.toLocaleString()}</span>
          {totalCacheRead > 0 && <span className="text-green-600">Cached: {totalCacheRead.toLocaleString()}</span>}
          {totalCost > 0 && <span className="font-medium">{formatCost(totalCost)}</span>}
        </div>
      </div>

      <div className="space-y-0.5">
        {data.observations.map((node) => (
          <ObservationRow key={node.id} node={node} depth={0} />
        ))}
      </div>
    </div>
  )
}

/** Flatten a tree of nodes into a flat array for aggregate stats. */
function flattenNodes(nodes: ObservationNode[]): ObservationNode[] {
  const result: ObservationNode[] = []
  for (const n of nodes) {
    result.push(n)
    if (n.children.length > 0) {
      result.push(...flattenNodes(n.children))
    }
  }
  return result
}
