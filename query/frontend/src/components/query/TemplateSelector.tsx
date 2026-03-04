/**
 * Dropdown for selecting a pre-built query template.
 * The "None" option means free-form query with no template.
 */
import type { TemplateDefinition } from '@/hooks/useTemplates'

interface TemplateSelectorProps {
  templates: TemplateDefinition[]
  selectedId: string
  onChange: (id: string) => void
  disabled?: boolean
}

export function TemplateSelector({ templates, selectedId, onChange, disabled }: TemplateSelectorProps) {
  return (
    <div className="flex items-center gap-2">
      <label className="shrink-0 text-xs font-medium text-slate-500">Template</label>
      <select
        value={selectedId}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        className="flex-1 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
      >
        <option value="">— Free-form query —</option>
        {templates.map((t) => (
          <option key={t.template_id} value={t.template_id}>
            {t.name}
          </option>
        ))}
      </select>
    </div>
  )
}
