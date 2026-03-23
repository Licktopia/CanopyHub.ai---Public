/**
 * Full document list with management actions.
 *
 * Shows bundles (collapsible) and ungrouped documents.
 * Each document has inline edit for name + role label, and a delete button.
 * Bundle headers have inline edit for the bundle title.
 * Bundle members also have an "Ungroup" button to remove them from the bundle.
 */
import { useState, useRef, useEffect, useMemo } from 'react'
import { cn } from '@/lib/utils'
import type { AssignDocumentRequest, BundleRecord, BundleRole, CitationMetadata, CitationType, DocumentRecord, DocumentSection, QualitySignalDismissal } from '@/types/api'
import { getDocumentSections } from '@/api/documents'

// ── Quality signal definitions ─────────────────────────────────────────────────

interface QualitySignal {
  key: string
  label: string
  description: string
  severity: 'error' | 'warning' | 'info'
}

function computeActiveSignals(doc: DocumentRecord): QualitySignal[] {
  const signals: QualitySignal[] = []

  if (doc.has_toc === false) {
    signals.push({
      key: 'no_toc',
      label: 'No table of contents detected',
      description: 'TOC not found; section-level chunking may be less accurate.',
      severity: 'warning',
    })
  }
  if (doc.table_count === 0 && doc.page_count > 20) {
    signals.push({
      key: 'no_table',
      label: 'No tables detected',
      description: 'No tables found in a long document — may indicate a parsing issue.',
      severity: 'info',
    })
  }
  if (doc.avg_chars_per_chunk != null && doc.avg_chars_per_chunk < 200) {
    signals.push({
      key: 'short_chunks',
      label: 'Short average chunk length',
      description: `Chunks average ${doc.avg_chars_per_chunk} chars — may indicate sparse text or scan artifacts.`,
      severity: 'warning',
    })
  }
  if (doc.section_title_coverage != null && doc.section_title_coverage < 0.5) {
    signals.push({
      key: 'low_section_coverage',
      label: 'Low section title coverage',
      description: `Only ${Math.round(doc.section_title_coverage * 100)}% of chunks have section titles — citations may lack section context.`,
      severity: 'warning',
    })
  }
  if (doc.vision_chunk_count === 0 && doc.page_count > 5) {
    signals.push({
      key: 'no_vision',
      label: 'No vision-extracted content',
      description: 'No figures or complex tables were extracted — image-only content may not be searchable.',
      severity: 'info',
    })
  }
  if (doc.figure_extraction_error_count != null && doc.figure_extraction_error_count > 0) {
    signals.push({
      key: 'vision_errors',
      label: 'Vision extraction errors',
      description: `${doc.figure_extraction_error_count} page(s) failed during vision extraction and were skipped.`,
      severity: 'error',
    })
  }
  if (doc.entity_count === 0) {
    signals.push({
      key: 'no_entities',
      label: 'No entities extracted',
      description: 'Entity extraction found nothing — "list all facilities" queries may not work for this document.',
      severity: 'warning',
    })
  }
  if (doc.entity_count != null && doc.entity_count > 0 && doc.page_count > 0 && doc.entity_count / doc.page_count < 1) {
    signals.push({
      key: 'low_entity_density',
      label: 'Low entity density',
      description: `Only ${doc.entity_count} entities across ${doc.page_count} pages — entity search may have limited coverage.`,
      severity: 'info',
    })
  }

  return signals
}

const SEVERITY_ICON: Record<QualitySignal['severity'], string> = {
  error: '🔴',
  warning: '🟡',
  info: 'ℹ️',
}

const BUNDLE_ROLE_BADGES: Record<string, string> = {
  master:     'MASTER',
  appendix:   'APPENDIX',
  supporting: 'SUPPORTING',
}
const BUNDLE_ROLE_COLORS: Record<string, string> = {
  master:     'bg-amber-100 text-amber-700',
  appendix:   'bg-teal-100 text-teal-700',
  supporting: 'bg-purple-100 text-purple-700',
}
const PROGRAM_LABELS: Record<string, string> = {
  regional_haze: 'Regional Haze',
  naaqs:         'NAAQS',
}
const PROGRAM_COLORS: Record<string, string> = {
  regional_haze: 'bg-blue-100 text-blue-700',
  naaqs:         'bg-emerald-100 text-emerald-700',
}

// ── Citation metadata editor ──────────────────────────────────────────────────

const CITATION_TYPE_LABELS: Record<CitationType, string> = {
  federal_register: 'Federal Register',
  cfr: 'Code of Federal Regulations',
  state_sip: 'State SIP',
  report: 'Report / Guidance',
  unknown: 'Unknown',
}

interface CitationEditorProps {
  metadata: CitationMetadata | null
  saving: boolean
  saved?: boolean
  onSave: (metadata: CitationMetadata) => Promise<void>
}

function CitationEditor({ metadata, saving, saved, onSave }: CitationEditorProps) {
  const [citationType, setCitationType] = useState<CitationType>(metadata?.citation_type ?? 'unknown')
  const [verified, setVerified] = useState(metadata?.verified ?? false)
  const [pageOffset, setPageOffset] = useState(metadata?.page_offset?.toString() ?? '')

  // FR fields
  const fr = metadata?.federal_register
  const [frVolume, setFrVolume] = useState(fr?.volume?.toString() ?? '')
  const [frStartPage, setFrStartPage] = useState(fr?.start_page?.toString() ?? '')
  const [frEndPage, setFrEndPage] = useState(fr?.end_page?.toString() ?? '')
  const [frDate, setFrDate] = useState(fr?.date ?? '')
  const [frTitle, setFrTitle] = useState(fr?.title ?? '')
  const [frPageOffset, setFrPageOffset] = useState(fr?.fr_page_offset?.toString() ?? '')

  // CFR fields
  const cfr = metadata?.cfr
  const [cfrTitleNum, setCfrTitleNum] = useState(cfr?.title_number?.toString() ?? '')
  const [cfrPart, setCfrPart] = useState(cfr?.part ?? '')
  const [cfrSection, setCfrSection] = useState(cfr?.section ?? '')
  const [cfrYear, setCfrYear] = useState(cfr?.year?.toString() ?? '')

  // State SIP fields
  const sip = metadata?.state_sip
  const [sipState, setSipState] = useState(sip?.state ?? '')
  const [sipAgency, setSipAgency] = useState(sip?.agency ?? '')
  const [sipTitle, setSipTitle] = useState(sip?.title ?? '')
  const [sipDate, setSipDate] = useState(sip?.date ?? '')
  const [sipFrApproval, setSipFrApproval] = useState(sip?.fr_approval_cite ?? '')

  // Report fields
  const rpt = metadata?.report
  const [rptAuthor, setRptAuthor] = useState(rpt?.author ?? '')
  const [rptTitle, setRptTitle] = useState(rpt?.title ?? '')
  const [rptDate, setRptDate] = useState(rpt?.date ?? '')
  const [rptUrl, setRptUrl] = useState(rpt?.url ?? '')

  function buildMetadata(): CitationMetadata {
    const base: CitationMetadata = {
      citation_type: citationType,
      federal_register: null,
      cfr: null,
      state_sip: null,
      report: null,
      verified,
      page_offset: pageOffset ? parseInt(pageOffset) : null,
    }
    switch (citationType) {
      case 'federal_register':
        base.federal_register = {
          volume: parseInt(frVolume) || 0,
          start_page: parseInt(frStartPage) || 0,
          end_page: frEndPage ? parseInt(frEndPage) : null,
          date: frDate,
          title: frTitle,
          fr_page_offset: frPageOffset ? parseInt(frPageOffset) : null,
        }
        break
      case 'cfr':
        base.cfr = {
          title_number: parseInt(cfrTitleNum) || 0,
          part: cfrPart,
          section: cfrSection || null,
          year: parseInt(cfrYear) || new Date().getFullYear(),
        }
        break
      case 'state_sip':
        base.state_sip = {
          state: sipState,
          agency: sipAgency,
          title: sipTitle,
          date: sipDate,
          fr_approval_cite: sipFrApproval || null,
        }
        break
      case 'report':
        base.report = {
          author: rptAuthor,
          title: rptTitle,
          date: rptDate,
          url: rptUrl || null,
        }
        break
    }
    return base
  }

  const inputCls = 'w-full rounded border border-slate-200 px-2 py-1 text-xs text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-400'
  const labelCls = 'text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-0.5'

  return (
    <div className="border-t border-blue-200 bg-blue-50/40 px-3 py-2.5 space-y-2">
      <p className="text-[10px] font-semibold uppercase tracking-wider text-blue-700">
        Citation Metadata
      </p>

      {/* Type selector */}
      <div>
        <label className={labelCls}>Document Type</label>
        <select
          value={citationType}
          onChange={(e) => setCitationType(e.target.value as CitationType)}
          className={inputCls}
        >
          {Object.entries(CITATION_TYPE_LABELS).map(([k, v]) => (
            <option key={k} value={k}>{v}</option>
          ))}
        </select>
      </div>

      {/* Type-specific fields */}
      {citationType === 'federal_register' && (
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className={labelCls}>Volume</label>
            <input value={frVolume} onChange={(e) => setFrVolume(e.target.value)} className={inputCls} placeholder="88" />
          </div>
          <div>
            <label className={labelCls}>Start Page</label>
            <input value={frStartPage} onChange={(e) => setFrStartPage(e.target.value)} className={inputCls} placeholder="36654" />
          </div>
          <div>
            <label className={labelCls}>End Page</label>
            <input value={frEndPage} onChange={(e) => setFrEndPage(e.target.value)} className={inputCls} placeholder="Optional" />
          </div>
          <div>
            <label className={labelCls}>Date</label>
            <input type="date" value={frDate} onChange={(e) => setFrDate(e.target.value)} className={inputCls} />
          </div>
          <div className="col-span-2">
            <label className={labelCls}>Title</label>
            <input value={frTitle} onChange={(e) => setFrTitle(e.target.value)} className={inputCls} placeholder="Rule title" />
          </div>
          <div>
            <label className={labelCls}>FR Page Offset</label>
            <input value={frPageOffset} onChange={(e) => setFrPageOffset(e.target.value)} className={inputCls} placeholder="Auto-detected" />
          </div>
        </div>
      )}

      {citationType === 'cfr' && (
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className={labelCls}>Title Number</label>
            <input value={cfrTitleNum} onChange={(e) => setCfrTitleNum(e.target.value)} className={inputCls} placeholder="40" />
          </div>
          <div>
            <label className={labelCls}>Part</label>
            <input value={cfrPart} onChange={(e) => setCfrPart(e.target.value)} className={inputCls} placeholder="51" />
          </div>
          <div>
            <label className={labelCls}>Section</label>
            <input value={cfrSection} onChange={(e) => setCfrSection(e.target.value)} className={inputCls} placeholder="308(d)(2)" />
          </div>
          <div>
            <label className={labelCls}>Year</label>
            <input value={cfrYear} onChange={(e) => setCfrYear(e.target.value)} className={inputCls} placeholder="2023" />
          </div>
        </div>
      )}

      {citationType === 'state_sip' && (
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className={labelCls}>State</label>
            <input value={sipState} onChange={(e) => setSipState(e.target.value)} className={inputCls} placeholder="Hawaii" />
          </div>
          <div>
            <label className={labelCls}>Agency</label>
            <input value={sipAgency} onChange={(e) => setSipAgency(e.target.value)} className={inputCls} placeholder="Department of Health" />
          </div>
          <div className="col-span-2">
            <label className={labelCls}>Title</label>
            <input value={sipTitle} onChange={(e) => setSipTitle(e.target.value)} className={inputCls} placeholder="Document title" />
          </div>
          <div>
            <label className={labelCls}>Date</label>
            <input type="date" value={sipDate} onChange={(e) => setSipDate(e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className={labelCls}>FR Approval Cite</label>
            <input value={sipFrApproval} onChange={(e) => setSipFrApproval(e.target.value)} className={inputCls} placeholder="Optional" />
          </div>
        </div>
      )}

      {citationType === 'report' && (
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className={labelCls}>Author / Agency</label>
            <input value={rptAuthor} onChange={(e) => setRptAuthor(e.target.value)} className={inputCls} placeholder="U.S. EPA" />
          </div>
          <div>
            <label className={labelCls}>Date</label>
            <input type="date" value={rptDate} onChange={(e) => setRptDate(e.target.value)} className={inputCls} />
          </div>
          <div className="col-span-2">
            <label className={labelCls}>Title</label>
            <input value={rptTitle} onChange={(e) => setRptTitle(e.target.value)} className={inputCls} placeholder="Document title" />
          </div>
          <div className="col-span-2">
            <label className={labelCls}>URL</label>
            <input value={rptUrl} onChange={(e) => setRptUrl(e.target.value)} className={inputCls} placeholder="Optional" />
          </div>
        </div>
      )}

      {/* Generic page offset */}
      {citationType !== 'unknown' && (
        <div className="max-w-[200px]">
          <label className={labelCls}>Page Offset (PDF page - printed page)</label>
          <input value={pageOffset} onChange={(e) => setPageOffset(e.target.value)} className={inputCls} placeholder="Auto-detected" />
        </div>
      )}

      {/* Verified + Save */}
      <div className="flex items-center justify-between pt-1">
        <label className="flex items-center gap-1.5 cursor-pointer">
          <input
            type="checkbox"
            checked={verified}
            onChange={(e) => setVerified(e.target.checked)}
            className="h-3.5 w-3.5 rounded border-slate-300 text-blue-600"
          />
          <span className="text-xs text-slate-600">Verified by lawyer</span>
        </label>
        <button
          onClick={() => void onSave(buildMetadata())}
          disabled={saving || saved}
          className={`rounded px-3 py-1 text-xs font-medium text-white transition-colors ${saved ? 'bg-green-600' : 'bg-blue-600 hover:bg-blue-700 disabled:opacity-50'}`}
        >
          {saving ? 'Saving…' : saved ? 'Saved' : 'Save'}
        </button>
      </div>
    </div>
  )
}

// ── Single document row ────────────────────────────────────────────────────────

interface DocumentRowProps {
  doc: DocumentRecord
  onDelete: (id: string) => void
  onUpdate?: (id: string, fields: { document_name?: string; description?: string }) => Promise<void>
  onRemoveFromBundle?: (id: string) => void
  onUpdateQualityNotes?: (id: string, signals: Record<string, QualitySignalDismissal>) => Promise<void>
  onUpdateCitationMetadata?: (id: string, metadata: CitationMetadata) => Promise<void>
  showBundleActions?: boolean
  /** Role label from the bundle membership entry, for display in bundle context. */
  bundleRoleLabel?: string | null
  /** Called when user clicks the role label to edit it. */
  onEditRoleLabel?: () => void
  editingRoleLabel?: boolean
  roleLabelDraft?: string
  onRoleLabelDraftChange?: (v: string) => void
  onRoleLabelSave?: () => Promise<void>
  onRoleLabelCancel?: () => void
}

export function DocumentRow({ doc, onDelete, onUpdate, onRemoveFromBundle, onUpdateQualityNotes, onUpdateCitationMetadata, showBundleActions, draggable: isDraggable, bundleRoleLabel, onEditRoleLabel, editingRoleLabel, roleLabelDraft, onRoleLabelDraftChange, onRoleLabelSave, onRoleLabelCancel }: DocumentRowProps & { draggable?: boolean }) {
  const [confirming, setConfirming] = useState(false)
  const [editingName, setEditingName] = useState(false)
  const [nameValue, setNameValue] = useState(doc.document_name || doc.filename)
  const [editingDescription, setEditingDescription] = useState(false)
  const [descriptionValue, setDescriptionValue] = useState(doc.description ?? '')
  const [saving, setSaving] = useState(false)
  const [showSignals, setShowSignals] = useState(false)
  const [dismissingAll, setDismissingAll] = useState(false)
  const [showCitation, setShowCitation] = useState(false)
  const [citationSaving, setCitationSaving] = useState(false)
  const [citationSaved, setCitationSaved] = useState(false)
  const [showToc, setShowToc] = useState(false)
  const [tocSections, setTocSections] = useState<DocumentSection[] | null>(null)
  const [tocLoading, setTocLoading] = useState(false)
  const nameInputRef = useRef<HTMLInputElement>(null)

  // Quality signals: compute which are active, then filter by dismissal state.
  const allSignals = useMemo(() => computeActiveSignals(doc), [doc])
  const qualityNotes = doc.quality_notes ?? {}
  const undismissedSignals = allSignals.filter(s => !qualityNotes[s.key]?.dismissed)
  const hasAnySignals = allSignals.length > 0
  const allDismissed = hasAnySignals && undismissedSignals.length === 0

  async function dismissSignal(key: string) {
    if (!onUpdateQualityNotes) return
    await onUpdateQualityNotes(doc.document_id, { [key]: { dismissed: true, note: '' } })
  }

  async function dismissAll() {
    if (!onUpdateQualityNotes || undismissedSignals.length === 0) return
    setDismissingAll(true)
    try {
      const signals = Object.fromEntries(undismissedSignals.map(s => [s.key, { dismissed: true, note: '' }]))
      await onUpdateQualityNotes(doc.document_id, signals)
      setShowSignals(false)
    } finally {
      setDismissingAll(false)
    }
  }

  async function handleTocToggle() {
    if (showToc) { setShowToc(false); return }
    setShowToc(true)
    if (tocSections !== null) return  // already fetched
    setTocLoading(true)
    try {
      const sections = await getDocumentSections(doc.document_id)
      setTocSections(sections)
    } catch {
      setTocSections([])
    } finally {
      setTocLoading(false)
    }
  }

  // Keep local values in sync if the doc prop changes (e.g. after a save refresh)
  useEffect(() => { setNameValue(doc.document_name || doc.filename) }, [doc.document_name, doc.filename])
  useEffect(() => { setDescriptionValue(doc.description ?? '') }, [doc.description])

  useEffect(() => { if (editingName) nameInputRef.current?.focus() }, [editingName])

  async function saveName() {
    const trimmed = nameValue.trim()
    if (!trimmed || !onUpdate) { setEditingName(false); return }
    setSaving(true)
    try { await onUpdate(doc.document_id, { document_name: trimmed }) }
    finally { setSaving(false); setEditingName(false) }
  }

  return (
    <div
      className={cn(
        'group rounded-lg border bg-white hover:border-slate-300 transition-colors',
        undismissedSignals.length > 0 ? 'border-amber-300' : 'border-slate-200',
        isDraggable && 'cursor-grab active:cursor-grabbing active:opacity-60',
      )}
      draggable={isDraggable}
      onDragStart={isDraggable ? e => e.dataTransfer.setData('text/plain', doc.document_id) : undefined}
    >
      {/* Main row */}
      <div className="flex items-start gap-3 px-3 py-2.5">
        {doc.filename.toLowerCase().endsWith('.xlsx') ? (
          <svg className="mt-0.5 h-4 w-4 shrink-0 text-emerald-500" viewBox="0 0 16 16" fill="currentColor">
            <path d="M14 4.5V14a2 2 0 01-2 2H4a2 2 0 01-2-2V2a2 2 0 012-2h5.5L14 4.5zm-3 0A1.5 1.5 0 019.5 3V1H4a1 1 0 00-1 1v12a1 1 0 001 1h8a1 1 0 001-1V4.5h-2z"/>
          </svg>
        ) : (
          <svg className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
          </svg>
        )}

        <div className="min-w-0 flex-1">
          {/* Role label from bundle membership — shown first as the primary descriptor */}
          {editingRoleLabel ? (
            <input
              autoFocus
              value={roleLabelDraft ?? ''}
              onChange={e => onRoleLabelDraftChange?.(e.target.value)}
              onBlur={() => void onRoleLabelSave?.()}
              onKeyDown={e => { if (e.key === 'Enter') void onRoleLabelSave?.(); if (e.key === 'Escape') onRoleLabelCancel?.() }}
              className="w-full rounded border border-blue-300 px-1 py-0.5 text-sm italic text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-400"
              placeholder="e.g. Appendix A — Emissions Inventory"
            />
          ) : bundleRoleLabel ? (
            <p
              className="truncate text-base font-medium text-slate-700 italic cursor-pointer hover:text-blue-500 transition-colors"
              title="Click to edit role label"
              onClick={() => onEditRoleLabel?.()}
            >
              <span className="inline-flex items-center gap-1.5">
                {bundleRoleLabel}
                <span className="not-italic font-normal text-slate-400">({doc.page_count}p)</span>
              </span>
            </p>
          ) : (
            <p
              className="text-xs text-slate-400 cursor-pointer hover:text-blue-500 transition-colors"
              title="Click to add role label"
              onClick={() => onEditRoleLabel?.()}
            >
              {doc.page_count}p · {doc.chunk_count} chunks · <span className="italic">add label</span>
            </p>
          )}
          {/* Document name — click to edit */}
          {editingName ? (
            <input
              ref={nameInputRef}
              value={nameValue}
              onChange={(e) => setNameValue(e.target.value)}
              onBlur={() => void saveName()}
              onKeyDown={(e) => { if (e.key === 'Enter') void saveName(); if (e.key === 'Escape') setEditingName(false) }}
              disabled={saving}
              className="mt-0.5 w-full rounded border border-blue-300 px-1 py-0.5 text-xs text-slate-500 focus:outline-none focus:ring-1 focus:ring-blue-400"
            />
          ) : (
            <p
              className="mt-0.5 truncate text-[10px] text-slate-300 cursor-pointer hover:text-blue-500 transition-colors"
              title={`${doc.document_name || doc.filename} — click to rename`}
              onClick={() => setEditingName(true)}
            >
              {doc.document_name || doc.filename}
            </p>
          )}
          {/* Document description — click to edit */}
          {editingDescription ? (
            <textarea
              autoFocus
              value={descriptionValue}
              onChange={e => setDescriptionValue(e.target.value)}
              onBlur={async () => {
                setEditingDescription(false)
                if (onUpdate) await onUpdate(doc.document_id, { description: descriptionValue.trim() || undefined })
              }}
              onKeyDown={e => { if (e.key === 'Escape') { setEditingDescription(false); setDescriptionValue(doc.description ?? '') } }}
              rows={3}
              className="mt-0.5 w-full rounded border border-blue-300 px-1 py-0.5 text-[10px] text-slate-500 italic focus:outline-none focus:ring-1 focus:ring-blue-400 resize-none"
            />
          ) : (
            <p
              className="mt-0.5 line-clamp-2 text-[10px] text-slate-400 italic leading-relaxed cursor-pointer hover:text-blue-500 transition-colors"
              title="Click to edit description"
              onClick={() => setEditingDescription(true)}
            >
              {doc.description || <span className="not-italic text-slate-300">add description…</span>}
            </p>
          )}
        </div>

        <div onClick={(e) => e.stopPropagation()} className="flex shrink-0 items-center gap-1 mt-0.5">
          {/* Quality signal badge */}
          {hasAnySignals && onUpdateQualityNotes && (
            allDismissed ? (
              <span
                className="text-[10px] text-slate-300 cursor-default select-none"
                title="All quality signals reviewed"
              >
                ✓
              </span>
            ) : (
              <button
                onClick={() => setShowSignals(v => !v)}
                className="rounded px-1.5 py-0.5 text-xs text-amber-600 hover:bg-amber-50 transition-colors"
                title={`${undismissedSignals.length} quality signal(s)`}
              >
                ⚠ {undismissedSignals.length}
              </button>
            )
          )}
          {/* TOC button */}
          <button
            onClick={() => void handleTocToggle()}
            className={cn(
              'flex items-center gap-1 rounded px-1.5 py-0.5 text-xs transition-colors',
              showToc
                ? 'bg-slate-100 text-slate-600'
                : 'text-slate-400 hover:bg-slate-100 hover:text-slate-600',
            )}
            title="View table of contents"
          >
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 6h16M4 10h16M4 14h10" />
            </svg>
            TOC
          </button>
          {/* Citation metadata button */}
          {onUpdateCitationMetadata && (
            <button
              onClick={() => setShowCitation(v => !v)}
              className={cn(
                'flex items-center gap-1 rounded px-1.5 py-0.5 text-xs transition-colors',
                showCitation
                  ? 'bg-slate-100 text-slate-600'
                  : doc.citation_metadata
                    ? doc.citation_metadata.verified
                      ? 'text-green-600 hover:bg-green-50'
                      : 'text-blue-500 hover:bg-blue-50'
                    : 'text-slate-400 hover:bg-slate-100 hover:text-slate-600',
              )}
              title={doc.citation_metadata ? `Citation: ${doc.citation_metadata.citation_type}${doc.citation_metadata.verified ? ' (verified)' : ''}` : 'Add citation metadata'}
            >
              <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
              Cite
            </button>
          )}
          {!confirming ? (
            <>
              {showBundleActions && onRemoveFromBundle && (
                <button
                  onClick={() => onRemoveFromBundle(doc.document_id)}
                  className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-100 hover:text-amber-600 transition-colors"
                  title="Remove from group"
                >
                  Ungroup
                </button>
              )}
              <button
                onClick={() => setConfirming(true)}
                className="rounded p-1 text-slate-300 hover:text-red-400 transition-colors"
                title="Delete document"
              >
                <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                </svg>
              </button>
            </>
          ) : (
            <>
              <button
                onClick={() => onDelete(doc.document_id)}
                className="rounded px-2 py-1 text-xs font-medium text-red-600 hover:bg-red-50"
              >
                Delete
              </button>
              <button
                onClick={() => setConfirming(false)}
                className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-100"
              >
                Cancel
              </button>
            </>
          )}
        </div>
      </div>

      {/* TOC panel */}
      {showToc && (
        <div className="border-t border-slate-200 bg-slate-50/60 px-3 py-2.5">
          <p className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            {doc.has_toc === true ? 'Table of Contents' : 'Detected Sections'}
          </p>
          {doc.has_toc !== true && (
            <p className="mb-1.5 inline-flex items-center gap-1 rounded-md bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-700 ring-1 ring-inset ring-amber-200">
              ⚠ No formal table of contents — sections inferred from document formatting
            </p>
          )}
          {tocLoading ? (
            <div className="flex items-center gap-2 py-1 text-xs text-slate-400">
              <div className="h-3 w-3 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
              Loading…
            </div>
          ) : tocSections && tocSections.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-[10px] text-slate-600">
                <thead>
                  <tr className="border-b border-slate-200 text-[9px] uppercase tracking-wider text-slate-400">
                    <th className="pb-1 pr-3 text-left font-semibold">Section</th>
                    <th className="pb-1 pr-3 text-right font-semibold whitespace-nowrap">
                      {doc.filename.endsWith('.xlsx') ? 'Sheet' : 'Doc Pages'}
                    </th>
                    {!doc.filename.endsWith('.xlsx') && (
                      <th className="pb-1 text-right font-semibold whitespace-nowrap">PDF Pages</th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {tocSections.map((sec, i) => {
                    const docRange = sec.start_doc_page
                      ? sec.start_doc_page === sec.end_doc_page
                        ? sec.start_doc_page
                        : `${sec.start_doc_page}–${sec.end_doc_page}`
                      : '—'
                    const pdfRange = sec.start_page === sec.end_page
                      ? String(sec.start_page)
                      : `${sec.start_page}–${sec.end_page}`
                    return (
                      <tr key={i} className="border-b border-slate-100 last:border-0">
                        <td
                          className="py-1 pr-3 text-left"
                          style={{ paddingLeft: sec.level && sec.level > 1 ? `${(sec.level - 1) * 0.75}rem` : undefined }}
                        >
                          {sec.section_title}
                        </td>
                        <td className="py-1 pr-3 text-right tabular-nums text-slate-400 whitespace-nowrap">{docRange}</td>
                        {!doc.filename.endsWith('.xlsx') && (
                          <td className="py-1 text-right tabular-nums text-slate-400 whitespace-nowrap">{pdfRange}</td>
                        )}
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="text-xs italic text-slate-400">No sections detected.</p>
          )}
        </div>
      )}

      {/* Quality signals panel */}
      {showSignals && undismissedSignals.length > 0 && (
        <div className="border-t border-amber-200 bg-amber-50/60 px-3 py-2.5 space-y-2">
          <div className="flex items-center justify-between">
            <p className="text-[10px] font-semibold uppercase tracking-wider text-amber-700">
              Ingestion Quality Signals
            </p>
            <button
              onClick={() => void dismissAll()}
              disabled={dismissingAll}
              className="text-[10px] text-slate-500 hover:text-amber-700 disabled:opacity-50 transition-colors"
            >
              Dismiss all
            </button>
          </div>
          {undismissedSignals.map(signal => (
            <div key={signal.key} className="flex items-start gap-2">
              <span className="shrink-0 text-xs leading-none mt-0.5">{SEVERITY_ICON[signal.severity]}</span>
              <div className="min-w-0 flex-1">
                <p className="text-xs font-medium text-slate-700">{signal.label}</p>
                <p className="text-[10px] text-slate-500">{signal.description}</p>
              </div>
              <button
                onClick={() => void dismissSignal(signal.key)}
                className="shrink-0 rounded px-1.5 py-0.5 text-[10px] text-slate-400 hover:bg-amber-100 hover:text-amber-700 transition-colors"
                title="Mark as reviewed"
              >
                ✓ Dismiss
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Citation metadata editor panel */}
      {showCitation && onUpdateCitationMetadata && (
        <CitationEditor
          metadata={doc.citation_metadata ?? null}
          saving={citationSaving}
          onSave={async (metadata) => {
            setCitationSaving(true)
            try {
              await onUpdateCitationMetadata(doc.document_id, metadata)
              setCitationSaved(true)
              setTimeout(() => setCitationSaved(false), 2000)
            } finally {
              setCitationSaving(false)
            }
          }}
          saved={citationSaved}
        />
      )}
    </div>
  )
}

// ── Bundle section ─────────────────────────────────────────────────────────────

interface BundleSectionProps {
  bundle: BundleRecord
  documents: DocumentRecord[]
  onDeleteBundle: (bundleId: string) => void
  onDelete: (id: string) => void
  onUpdate?: (id: string, fields: { document_name?: string; description?: string }) => Promise<void>
  onUpdateBundleTitle?: (bundleId: string, title: string) => Promise<void>
  onRemoveFromBundle: (id: string) => void
  onAssignToBundle?: (documentId: string, req: AssignDocumentRequest) => Promise<void>
  onUpdateQualityNotes?: (id: string, signals: Record<string, QualitySignalDismissal>) => Promise<void>
  onUpdateCitationMetadata?: (id: string, metadata: CitationMetadata) => Promise<void>
  onNewVersion?: (bundle: BundleRecord) => void
  onPromoteBundle?: (bundleId: string) => Promise<BundleRecord>
}

type DeleteMode = 'keep' | 'delete-all'

interface PendingAssign {
  documentId: string
  docName: string
  bundleRole: BundleRole
  roleLabel: string
  description: string
}

function BundleSection({ bundle, documents, onDeleteBundle, onDelete, onUpdate, onUpdateBundleTitle, onRemoveFromBundle, onAssignToBundle, onUpdateQualityNotes, onUpdateCitationMetadata, onNewVersion, onPromoteBundle }: BundleSectionProps) {
  const [expanded, setExpanded] = useState(false)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const [deleteMode, setDeleteMode] = useState<DeleteMode>('keep')
  const [editingTitle, setEditingTitle] = useState(false)
  const [titleValue, setTitleValue] = useState(bundle.title)
  const [savingTitle, setSavingTitle] = useState(false)
  const [promoting, setPromoting] = useState(false)
  const [isDragOver, setIsDragOver] = useState(false)
  const [pendingAssign, setPendingAssign] = useState<PendingAssign | null>(null)
  const [assigning, setAssigning] = useState(false)
  const [editingRoleFor, setEditingRoleFor] = useState<string | null>(null)
  const [editingRoleLabelFor, setEditingRoleLabelFor] = useState<string | null>(null)
  const [roleLabelDraft, setRoleLabelDraft] = useState('')
  const titleInputRef = useRef<HTMLInputElement>(null)
  const ROLE_ORDER: Record<string, number> = { master: 0, appendix: 1, supporting: 2 }
  // Build a map from document_id → BundleDocumentEntry for this bundle.
  const bundleEntryMap = new Map(bundle.documents.map((bd) => [bd.document_id, bd]))
  const memberDocIds = new Set(bundleEntryMap.keys())
  const memberDocs = documents
    .filter((d) => memberDocIds.has(d.document_id))
    .sort((a, b) => {
      const entryA = bundleEntryMap.get(a.document_id)
      const entryB = bundleEntryMap.get(b.document_id)
      const ro = (ROLE_ORDER[entryA?.bundle_role ?? ''] ?? 2) - (ROLE_ORDER[entryB?.bundle_role ?? ''] ?? 2)
      if (ro !== 0) return ro
      return (entryA?.role || a.document_name || a.filename).localeCompare(entryB?.role || b.document_name || b.filename)
    })

  useEffect(() => { setTitleValue(bundle.title) }, [bundle.title])
  useEffect(() => { if (editingTitle) titleInputRef.current?.focus() }, [editingTitle])
  useEffect(() => {
    if (!editingRoleFor) return
    function handleClick() { setEditingRoleFor(null) }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [editingRoleFor])

  async function saveTitle() {
    const trimmed = titleValue.trim()
    if (!trimmed || !onUpdateBundleTitle) { setEditingTitle(false); return }
    setSavingTitle(true)
    try { await onUpdateBundleTitle(bundle.bundle_id, trimmed) }
    finally { setSavingTitle(false); setEditingTitle(false) }
  }

  return (
    <div
      className={cn(
        'rounded-xl border transition-colors',
        bundle.is_draft
          ? isDragOver ? 'border-blue-400 bg-blue-50 shadow-sm' : 'border-blue-200 bg-blue-50/40'
          : isDragOver ? 'border-amber-400 bg-amber-100/60 shadow-sm' : 'border-amber-200 bg-amber-50/40',
      )}
      onDragOver={e => { e.preventDefault(); setIsDragOver(true) }}
      onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setIsDragOver(false) }}
      onDrop={e => {
        e.preventDefault()
        setIsDragOver(false)
        const documentId = e.dataTransfer.getData('text/plain')
        if (!documentId || !onAssignToBundle) return
        const doc = documents.find(d => d.document_id === documentId)
        setPendingAssign({
          documentId,
          docName: doc?.document_name || doc?.filename || documentId,
          bundleRole: 'supporting',
          roleLabel: '',
          description: doc?.description ?? '',
        })
      }}
    >
      {/* Bundle header */}
      <div className="flex items-center gap-2 px-3 py-2.5">
        <button
          onClick={() => setExpanded((v) => !v)}
          className="shrink-0 text-slate-400 hover:text-slate-600"
        >
          <svg
            className={`h-3.5 w-3.5 transition-transform ${expanded ? 'rotate-90' : ''}`}
            fill="none" viewBox="0 0 24 24" stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
          </svg>
        </button>

        <svg className="h-4 w-4 shrink-0 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
        </svg>

        {/* Bundle title — click to rename */}
        {editingTitle ? (
          <input
            ref={titleInputRef}
            value={titleValue}
            onChange={(e) => setTitleValue(e.target.value)}
            onBlur={() => void saveTitle()}
            onKeyDown={(e) => { if (e.key === 'Enter') void saveTitle(); if (e.key === 'Escape') setEditingTitle(false) }}
            disabled={savingTitle}
            className="min-w-0 flex-1 rounded border border-blue-300 px-1 py-0.5 text-sm font-semibold text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-400"
          />
        ) : (
          <>
            <span
              className="min-w-0 flex-1 truncate text-sm font-semibold text-slate-700 cursor-pointer hover:text-blue-600 transition-colors"
              title={`${bundle.title} — click to rename`}
              onClick={() => setEditingTitle(true)}
            >
              {bundle.title}
              <span className="ml-1 font-normal text-slate-400">({memberDocs.length})</span>
            </span>
            {bundle.program && PROGRAM_LABELS[bundle.program] && (
              <span className={cn(
                'shrink-0 rounded px-1.5 py-0.5 text-[9px] font-bold tracking-wide',
                PROGRAM_COLORS[bundle.program] ?? 'bg-slate-100 text-slate-500',
              )}>
                {PROGRAM_LABELS[bundle.program]}
              </span>
            )}
            {bundle.version > 1 && (
              <span className="shrink-0 rounded px-1.5 py-0.5 text-[9px] font-bold tracking-wide bg-slate-100 text-slate-500">
                v{bundle.version}
              </span>
            )}
            {bundle.superseded_at && (
              <span className="shrink-0 rounded px-1.5 py-0.5 text-[9px] font-bold tracking-wide bg-slate-200 text-slate-500">
                ARCHIVED
              </span>
            )}
            {bundle.is_draft && (
              <span className="shrink-0 rounded px-1.5 py-0.5 text-[9px] font-bold tracking-wide bg-blue-100 text-blue-600">
                DRAFT
              </span>
            )}
          </>
        )}
        {isDragOver && (
          <span className="shrink-0 rounded-md bg-amber-200 px-2 py-0.5 text-xs font-medium text-amber-700">
            Drop to add
          </span>
        )}

        {bundle.is_draft && onPromoteBundle && (
          <button
            disabled={promoting}
            onClick={async () => {
              setPromoting(true)
              try { await onPromoteBundle(bundle.bundle_id) }
              finally { setPromoting(false) }
            }}
            className="shrink-0 rounded px-2 py-1 text-xs font-medium text-white bg-blue-500 hover:bg-blue-600 disabled:opacity-50 transition-colors"
            title="Promote this draft — archives the previous version and makes this one live"
          >
            {promoting ? 'Promoting…' : 'Go live'}
          </button>
        )}
        {onNewVersion && !bundle.superseded_at && !bundle.is_draft && (
          <button
            onClick={() => onNewVersion(bundle)}
            className="shrink-0 rounded px-2 py-1 text-xs text-blue-400 hover:bg-blue-50 hover:text-blue-600 transition-colors"
            title="Create a new version of this working group"
          >
            New version
          </button>
        )}
        <button
          onClick={() => { setConfirmingDelete(true); setDeleteMode('keep') }}
          className="shrink-0 rounded px-2 py-1 text-xs text-red-400 hover:bg-red-50 hover:text-red-600 transition-colors"
        >
          Delete group
        </button>
      </div>

      {/* Member documents */}
      {expanded && (
        <div className="border-t border-amber-200 px-3 py-2 space-y-1.5">
          {memberDocs.length === 0 ? (
            <p className="py-1 text-xs text-slate-400 italic">No documents in this group yet.</p>
          ) : (
            memberDocs.map((doc) => {
              const entry = bundleEntryMap.get(doc.document_id)
              const roleBadge = entry?.bundle_role ? BUNDLE_ROLE_BADGES[entry.bundle_role] : null
              const roleColor = entry?.bundle_role ? BUNDLE_ROLE_COLORS[entry.bundle_role] : ''
              const isEditingRole = editingRoleFor === doc.document_id
              return (
                <div key={doc.document_id}>
                  {roleBadge && (
                    <div className="relative mb-0.5 inline-flex items-center gap-1">
                      <button
                        onClick={() => setEditingRoleFor(isEditingRole ? null : doc.document_id)}
                        className={cn(
                          'rounded px-1 py-0.5 text-[9px] font-bold tracking-wide transition-opacity hover:opacity-75',
                          roleColor,
                        )}
                        title="Click to change role"
                      >
                        {roleBadge} ▾
                      </button>
                      {isEditingRole && (
                        <div className="absolute left-0 top-full z-20 mt-1 flex flex-col gap-0.5 rounded-lg border border-slate-200 bg-white p-1 shadow-lg">
                          {(['master', 'appendix', 'supporting'] as const).map(r => (
                            <button
                              key={r}
                              onClick={async () => {
                                setEditingRoleFor(null)
                                if (r === entry?.bundle_role || !onAssignToBundle) return
                                await onAssignToBundle(doc.document_id, {
                                  bundle_id: bundle.bundle_id,
                                  bundle_role: r,
                                  role: entry?.role ?? null,
                                  description: entry?.description ?? null,
                                })
                              }}
                              className={cn(
                                'rounded px-2 py-1 text-left text-[9px] font-bold tracking-wide capitalize transition-colors',
                                r === entry?.bundle_role
                                  ? BUNDLE_ROLE_COLORS[r] + ' opacity-50 cursor-default'
                                  : 'text-slate-500 hover:' + BUNDLE_ROLE_COLORS[r],
                              )}
                            >
                              {BUNDLE_ROLE_BADGES[r]}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                  <DocumentRow
                    doc={doc}
                    onDelete={onDelete}
                    onUpdate={onUpdate}
                    onRemoveFromBundle={onRemoveFromBundle}
                    onUpdateQualityNotes={onUpdateQualityNotes}
                    onUpdateCitationMetadata={onUpdateCitationMetadata}
                    showBundleActions
                    bundleRoleLabel={entry?.role ?? null}
                    onEditRoleLabel={entry ? () => {
                      setEditingRoleLabelFor(doc.document_id)
                      setRoleLabelDraft(entry.role ?? '')
                    } : undefined}
                    editingRoleLabel={editingRoleLabelFor === doc.document_id}
                    roleLabelDraft={roleLabelDraft}
                    onRoleLabelDraftChange={setRoleLabelDraft}
                    onRoleLabelSave={async () => {
                      setEditingRoleLabelFor(null)
                      if (!onAssignToBundle || !entry) return
                      await onAssignToBundle(doc.document_id, {
                        bundle_id: bundle.bundle_id,
                        bundle_role: entry.bundle_role,
                        role: roleLabelDraft.trim() || null,
                        description: entry.description ?? null,
                      })
                    }}
                    onRoleLabelCancel={() => setEditingRoleLabelFor(null)}
                  />
                </div>
              )
            })
          )}
        </div>
      )}

      {/* Bundle delete confirmation overlay */}
      {confirmingDelete && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
          <div className="w-full max-w-sm rounded-2xl bg-white p-6 shadow-2xl">
            <h3 className="mb-1 text-base font-semibold text-slate-800">Delete working group?</h3>
            <p className="mb-4 text-sm text-slate-600">
              <strong>{bundle.title}</strong> has {memberDocs.length} document{memberDocs.length !== 1 ? 's' : ''}. What should happen to them?
            </p>
            <div className="mb-4 space-y-2">
              <label className="flex items-start gap-2 cursor-pointer">
                <input type="radio" name="deleteMode" value="keep" checked={deleteMode === 'keep'} onChange={() => setDeleteMode('keep')} className="mt-0.5" />
                <div>
                  <p className="text-sm font-medium text-slate-700">Keep documents (standalone)</p>
                  <p className="text-xs text-slate-500">Documents remain indexed but are no longer grouped.</p>
                </div>
              </label>
              <label className="flex items-start gap-2 cursor-pointer">
                <input type="radio" name="deleteMode" value="delete-all" checked={deleteMode === 'delete-all'} onChange={() => setDeleteMode('delete-all')} className="mt-0.5" />
                <div>
                  <p className="text-sm font-medium text-red-600">Delete group + all documents</p>
                  <p className="text-xs text-slate-500">All documents are permanently removed.</p>
                </div>
              </label>
            </div>
            <div className="flex gap-2">
              <button onClick={() => { onDeleteBundle(bundle.bundle_id + (deleteMode === 'delete-all' ? ':delete' : ':keep')); setConfirmingDelete(false) }}
                className="flex-1 rounded-lg bg-red-600 py-2 text-sm font-medium text-white hover:bg-red-700">
                Confirm Delete
              </button>
              <button onClick={() => setConfirmingDelete(false)}
                className="flex-1 rounded-lg border border-slate-200 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50">
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Assign to group modal */}
      {pendingAssign && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
          <div className="w-full max-w-sm rounded-2xl bg-white p-6 shadow-2xl">
            <h3 className="mb-1 text-base font-semibold text-slate-800">Add to "{bundle.title}"</h3>
            <p className="mb-4 text-sm text-slate-500 truncate">{pendingAssign.docName}</p>

            {/* Role (bundle_role) */}
            <p className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">Role</p>
            <div className="mb-4 flex gap-2">
              {(['master', 'appendix', 'supporting'] as const).map(r => (
                <button
                  key={r}
                  onClick={() => setPendingAssign(p => p ? { ...p, bundleRole: r } : p)}
                  className={cn(
                    'flex-1 rounded-lg border py-1.5 text-xs font-semibold capitalize transition-colors',
                    pendingAssign.bundleRole === r
                      ? r === 'master'   ? 'border-amber-400 bg-amber-100 text-amber-700'
                      : r === 'appendix' ? 'border-teal-400 bg-teal-100 text-teal-700'
                      :                   'border-purple-400 bg-purple-100 text-purple-700'
                      : 'border-slate-200 text-slate-500 hover:border-slate-300 hover:bg-slate-50',
                  )}
                >
                  {r}
                </button>
              ))}
            </div>

            {/* Role label */}
            <p className="mb-1 text-xs font-semibold uppercase tracking-wider text-slate-400">Role label <span className="normal-case font-normal text-slate-400">(optional)</span></p>
            <input
              value={pendingAssign.roleLabel}
              onChange={e => setPendingAssign(p => p ? { ...p, roleLabel: e.target.value } : p)}
              placeholder="e.g. Appendix A — Emissions Inventory"
              className="mb-4 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-400"
            />

            {/* Description */}
            <p className="mb-1 text-xs font-semibold uppercase tracking-wider text-slate-400">Description <span className="normal-case font-normal text-slate-400">(optional)</span></p>
            <textarea
              value={pendingAssign.description}
              onChange={e => setPendingAssign(p => p ? { ...p, description: e.target.value } : p)}
              placeholder="1-2 sentence summary injected into AI context…"
              rows={3}
              className="mb-4 w-full resize-none rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-400"
            />

            <div className="flex gap-2">
              <button
                disabled={assigning}
                onClick={async () => {
                  if (!onAssignToBundle) return
                  setAssigning(true)
                  try {
                    await onAssignToBundle(pendingAssign.documentId, {
                      bundle_id: bundle.bundle_id,
                      bundle_role: pendingAssign.bundleRole,
                      role: pendingAssign.roleLabel || null,
                      description: pendingAssign.description || null,
                    })
                  } finally {
                    setAssigning(false)
                    setPendingAssign(null)
                  }
                }}
                className="flex-1 rounded-lg bg-amber-500 py-2 text-sm font-medium text-white hover:bg-amber-600 disabled:opacity-50 transition-colors"
              >
                {assigning ? 'Adding…' : 'Add to group'}
              </button>
              <button
                onClick={() => setPendingAssign(null)}
                className="flex-1 rounded-lg border border-slate-200 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50"
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ── DocumentList ───────────────────────────────────────────────────────────────

interface DocumentListProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoading: boolean
  onDelete: (id: string) => void
  onDeleteBundle: (bundleId: string, deleteDocuments: boolean) => Promise<void>
  onUpdateDocument?: (id: string, fields: { document_name?: string }) => Promise<void>
  onUpdateBundleTitle?: (bundleId: string, title: string) => Promise<void>
  onAssignToBundle?: (documentId: string, req: AssignDocumentRequest) => Promise<void>
  onRemoveFromBundle: (id: string) => void
  onUpdateQualityNotes?: (id: string, signals: Record<string, QualitySignalDismissal>) => Promise<void>
  onUpdateCitationMetadata?: (id: string, metadata: CitationMetadata) => Promise<void>
  onNewVersion?: (bundle: BundleRecord) => void
  onPromoteBundle?: (bundleId: string) => Promise<BundleRecord>
}

const PAGE_SIZE = 5

export function DocumentList({
  documents,
  bundles,
  isLoading,
  onDelete,
  onDeleteBundle,
  onUpdateDocument,
  onUpdateBundleTitle,
  onAssignToBundle,
  onRemoveFromBundle,
  onUpdateQualityNotes,
  onUpdateCitationMetadata,
  onNewVersion,
  onPromoteBundle,
}: DocumentListProps) {
  const [page, setPage] = useState(0)

  // Bundles sorted A-Z for the left column.
  const sortedBundles = useMemo(
    () => [...bundles].sort((a, b) => a.title.localeCompare(b.title)),
    [bundles],
  )

  const totalPages = Math.ceil(sortedBundles.length / PAGE_SIZE)
  const safePage = Math.min(page, Math.max(0, totalPages - 1))
  const pageBundles = sortedBundles.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE)

  // BundleSection encodes deleteMode in the bundleId string with a suffix —
  // unpack it here to call the real onDeleteBundle callback.
  function handleBundleDelete(encodedId: string) {
    const [bundleId, mode] = encodedId.split(':')
    void onDeleteBundle(bundleId, mode === 'delete')
  }

  if (isLoading && documents.length === 0) {
    return (
      <div className="flex items-center gap-2 py-8 text-sm text-slate-400">
        <div className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
        Loading documents…
      </div>
    )
  }

  if (!isLoading && documents.length === 0) {
    return (
      <p className="py-8 text-center text-sm text-slate-400">
        No documents yet. Upload a PDF or Excel file above to get started.
      </p>
    )
  }

  return (
    <div className="space-y-3">
      <div className="space-y-3">
        {pageBundles.map(bundle => (
          <BundleSection
            key={bundle.bundle_id}
            bundle={bundle}
            documents={documents}
            onDeleteBundle={handleBundleDelete}
            onDelete={onDelete}
            onUpdate={onUpdateDocument}
            onUpdateBundleTitle={onUpdateBundleTitle}
            onRemoveFromBundle={onRemoveFromBundle}
            onAssignToBundle={onAssignToBundle}
            onUpdateQualityNotes={onUpdateQualityNotes}
            onUpdateCitationMetadata={onUpdateCitationMetadata}
            onNewVersion={onNewVersion}
            onPromoteBundle={onPromoteBundle}
          />
        ))}
      </div>
      {totalPages > 1 && (
        <div className="flex items-center justify-between pt-1">
          <button
            onClick={() => setPage(p => Math.max(0, p - 1))}
            disabled={safePage === 0}
            className="flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-500 hover:border-slate-300 hover:bg-slate-50 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
            </svg>
            Prev
          </button>
          <span className="text-xs text-slate-400">{safePage + 1} / {totalPages}</span>
          <button
            onClick={() => setPage(p => Math.min(totalPages - 1, p + 1))}
            disabled={safePage === totalPages - 1}
            className="flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-500 hover:border-slate-300 hover:bg-slate-50 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            Next
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
            </svg>
          </button>
        </div>
      )}
    </div>
  )
}
