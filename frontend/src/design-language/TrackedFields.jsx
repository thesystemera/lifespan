export function provClass(provenance, field) {
  const source = (provenance || {})[field]
  if (!source || source === 'extracted' || source === 'user') return ''
  if (source === 'inferred') return 'prov-inferred'
  if (source === 'default') return 'prov-default'
  if (source === 'researched') return 'prov-researched'
  return ''
}

export function provLabel(provenance, field) {
  const source = (provenance || {})[field]
  if (source === 'inferred') return '~'
  return ''
}

const BASE_FIELDS = {
  brand: { defaultValue: '', input: 'text', placeholder: 'Brand', blank: true },
  form: { defaultValue: '', input: 'text', placeholder: 'Form', blank: true },
  delivery_format: { defaultValue: '', input: 'text', placeholder: 'Delivery (e.g. capsule, softgel)', blank: true },
  dose_mg: { defaultValue: '', input: 'number', placeholder: 'Dose mg', parse: 'number' },
  frequency: { defaultValue: '', input: 'text', placeholder: 'Frequency', blank: true },
  quantity: { defaultValue: '', input: 'number', placeholder: 'Quantity', parse: 'number' },
  purchase_date: { defaultValue: '', input: 'date', parse: 'date' },
  started_at: { defaultValue: '', input: 'date', parse: 'date' },
  prescriber: { defaultValue: '', input: 'text', placeholder: 'Prescriber', blank: true },
  prescribed_dose: { defaultValue: '', input: 'text', placeholder: 'Prescribed dose (e.g. 10mg once daily)', blank: true },
  reason: { defaultValue: '', input: 'text', placeholder: 'Reason (e.g. Type 2 Diabetes)', blank: true },
  notes: { defaultValue: '', input: 'text', placeholder: 'Notes', blank: true },
}

export const PRODUCT_FIELD_KEYS = ['brand', 'form', 'dose_mg', 'frequency', 'quantity', 'purchase_date', 'started_at']

export function normaliseKey(value) {
  return String(value || '').toLowerCase().replace(/[^a-z0-9\s]/g, '').replace(/\s+/g, ' ').trim()
}

export function makeTrackedKey(nameField) {
  return (item) => {
    if (typeof item === 'string') return normaliseKey(item)
    return item?.canonical_key || normaliseKey(item?.canonical_name || item?.[nameField])
  }
}

export function buildTrackedFormDefaults(nameField, fieldKeys, overrides = {}) {
  return {
    [nameField]: '',
    ...Object.fromEntries(fieldKeys.map((key) => {
      const config = { ...BASE_FIELDS[key], ...(overrides[key] || {}) }
      return [key, config.defaultValue ?? '']
    })),
  }
}

export function trackedFormToPayload(nameField, form, fieldKeys) {
  const payload = { [nameField]: form[nameField] }
  for (const key of fieldKeys) {
    const config = BASE_FIELDS[key]
    const value = form[key]
    if (config?.parse === 'number') payload[key] = value ? Number(value) : null
    else if (config?.parse === 'date') payload[key] = value ? new Date(value).toISOString() : null
    else payload[key] = value || null
  }
  return payload
}

export function trackedItemToForm(nameField, item, fieldKeys, fallbackNameField = nameField, overrides = {}) {
  const form = { [nameField]: item[nameField] || item[fallbackNameField] || '' }
  for (const key of fieldKeys) {
    const config = { ...BASE_FIELDS[key], ...(overrides[key] || {}) }
    const value = item[key]
    if (config.parse === 'date') form[key] = value ? value.slice(0, 10) : ''
    else form[key] = value ?? config.defaultValue ?? ''
  }
  return form
}

export function renderTrackedFields({ form, setForm, fieldKeys, overrides = {} }) {
  return fieldKeys.map((key) => {
    const config = { ...BASE_FIELDS[key], ...(overrides[key] || {}) }
    if (config.input === 'select') {
      return (
        <select key={key} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })}>
          {(config.options || []).map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
        </select>
      )
    }
    return (
      <input
        key={key}
        type={config.input}
        placeholder={config.placeholder}
        value={form[key]}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
      />
    )
  })
}
