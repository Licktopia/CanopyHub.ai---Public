/**
 * Dynamic form fields for template parameters (e.g. {facility}, {topic}).
 * Only rendered when the selected template has params.
 */
interface TemplateParamFormProps {
  params: string[]
  values: Record<string, string>
  onChange: (param: string, value: string) => void
  disabled?: boolean
}

const PARAM_LABELS: Record<string, string> = {
  facility: 'Facility name',
  topic: 'Topic',
}

export function TemplateParamForm({ params, values, onChange, disabled }: TemplateParamFormProps) {
  if (params.length === 0) return null

  return (
    <div className="flex flex-wrap gap-2">
      {params.map((param) => (
        <div key={param} className="flex items-center gap-1.5">
          <label className="text-xs font-medium text-slate-500">
            {PARAM_LABELS[param] ?? param}
          </label>
          <input
            type="text"
            value={values[param] ?? ''}
            onChange={(e) => onChange(param, e.target.value)}
            disabled={disabled}
            placeholder={`e.g. AES Hawaii`}
            className="rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
          />
        </div>
      ))}
    </div>
  )
}
