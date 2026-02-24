/**
 * The query input bar — lives inside a resizable Panel so the user can drag
 * the top handle to give it more or less vertical space.
 *
 * The outer div is `h-full flex flex-col` so the textarea fills whatever
 * height the Panel has been resized to.
 *
 * Template workflow:
 *   1. Select a template → textarea fills with the full template text
 *   2. Fill in params → placeholders replaced live in the textarea
 *   3. Edit freely → send
 *
 * Free-form: just type and send.
 */
import { useState, useRef, useEffect } from 'react'
import type { DocumentRecord } from '@/types/api'
import type { TemplateDefinition } from '@/hooks/useTemplates'
import { TemplateSelector } from './TemplateSelector'
import { TemplateParamForm } from './TemplateParamForm'
import { DocumentScopeSelector } from './DocumentScopeSelector'

interface QueryBarProps {
  documents: DocumentRecord[]
  templates: TemplateDefinition[]
  onSend: (
    query: string,
    templateKey?: string,
    templateParams?: Record<string, string>,
    documentId?: string | null,
  ) => void
  isQuerying: boolean
  isIngesting: boolean
}

function renderTemplate(template: TemplateDefinition, params: Record<string, string>): string {
  return template.params.reduce(
    (text, param) => text.replaceAll(`{${param}}`, params[param]?.trim() || `{${param}}`),
    template.text,
  )
}

export function QueryBar({ documents, templates, onSend, isQuerying, isIngesting }: QueryBarProps) {
  const [query, setQuery] = useState('')
  const [templateId, setTemplateId] = useState('')
  const [templateParams, setTemplateParams] = useState<Record<string, string>>({})
  const [documentId, setDocumentId] = useState<string | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  const selectedTemplate = templates.find((t) => t.template_id === templateId)

  useEffect(() => {
    if (selectedTemplate) {
      setQuery(renderTemplate(selectedTemplate, templateParams))
    }
  }, [templateId, templateParams]) // eslint-disable-line react-hooks/exhaustive-deps

  function handleTemplateChange(id: string) {
    setTemplateId(id)
    setTemplateParams({})
    if (!id) setQuery('')
  }

  function handleParamChange(param: string, value: string) {
    setTemplateParams((prev) => ({ ...prev, [param]: value }))
  }

  function handleSend() {
    const trimmed = query.trim()
    if (!trimmed || isQuerying) return
    onSend(trimmed, templateId || undefined, templateId ? templateParams : undefined, documentId)
    setQuery('')
    setTemplateId('')
    setTemplateParams({})
    textareaRef.current?.focus()
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  const hasRequiredParams = selectedTemplate
    ? selectedTemplate.params.every((p) => templateParams[p]?.trim())
    : true

  const canSend = !!query.trim() && !isQuerying && hasRequiredParams

  return (
    // h-full + flex-col: fills the resizable Panel; textarea gets all leftover space
    <div className="flex h-full flex-col border-t border-slate-200 bg-white px-4 pt-3 pb-2 shadow-sm">

      {/* Ingestion warning — queries will queue behind the current embedding batch */}
      {isIngesting && (
        <div className="mb-2 flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-700">
          <svg className="h-3.5 w-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v2m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z" />
          </svg>
          Document ingestion in progress — queries will wait for the current embedding batch to finish before running.
        </div>
      )}

      {/* Options row: template + scope */}
      <div className="mb-2 flex flex-wrap gap-3">
        <div className="flex-1">
          <TemplateSelector
            templates={templates}
            selectedId={templateId}
            onChange={handleTemplateChange}
            disabled={isQuerying}
          />
        </div>
        <div className="flex-1">
          <DocumentScopeSelector
            documents={documents}
            selectedId={documentId}
            onChange={setDocumentId}
            disabled={isQuerying}
          />
        </div>
      </div>

      {/* Template params */}
      {selectedTemplate && selectedTemplate.params.length > 0 && (
        <div className="mb-2">
          <TemplateParamForm
            params={selectedTemplate.params}
            values={templateParams}
            onChange={handleParamChange}
            disabled={isQuerying}
          />
        </div>
      )}

      {/* Textarea fills remaining panel height; send button sits at bottom-right */}
      <div className="flex min-h-0 flex-1 items-end gap-2">
        <textarea
          ref={textareaRef}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={isQuerying}
          placeholder={
            selectedTemplate
              ? 'Template text will appear here — edit freely before sending…'
              : 'Ask a question about the documents…'
          }
          className="h-full flex-1 resize-none rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-blue-400 focus:bg-white focus:outline-none focus:ring-2 focus:ring-blue-100 disabled:opacity-50"
        />
        <div className="flex flex-col items-end justify-end gap-1 self-end">
          <button
            onClick={handleSend}
            disabled={!canSend}
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-blue-600 text-white transition-colors hover:bg-blue-700 disabled:bg-slate-200 disabled:text-slate-400"
            title="Send (Enter)"
          >
            {isQuerying ? (
              <div className="h-4 w-4 animate-spin rounded-full border-2 border-white border-t-transparent" />
            ) : (
              <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 12h14M12 5l7 7-7 7" />
              </svg>
            )}
          </button>
          <p className="text-xs text-slate-400 whitespace-nowrap">⏎ send · ⇧⏎ newline</p>
        </div>
      </div>
    </div>
  )
}
