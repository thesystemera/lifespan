import { memo } from 'react'
import DocThumbnail from '../design-language/DocThumbnail'
import { createCSSInjector, getCategory as getCategoryMeta } from '../design-language/theme'
import NormsIndicator from '../design-language/NormsIndicator'
import Tooltip from '../design-language/Tooltip'
import MetaStrip from '../design-language/MetaStrip'
import SignalBadge from '../design-language/SignalBadge'
import { getComparableNorm, getDisplayValue, getDisplayName, FLAG_RANK } from '../utils/metrics'

const CSS = `
.document-card{cursor:pointer}
.document-card .tile-inner{height:100%}
.document-card-body{display:flex;gap:.75rem;align-items:stretch;height:100%;min-height:112px;padding:.75rem}
.document-card-body .doc-thumb{width:88px!important;height:88px!important;margin-top:0}
.document-card-text{flex:1;min-width:0;overflow:hidden;display:flex;flex-direction:column}
.document-card .doc-header{display:flex;justify-content:space-between;align-items:flex-start;gap:.5rem;margin-bottom:.5rem;min-width:0}
.document-card .doc-type{display:inline-flex;align-items:center;gap:.35rem;min-width:0;max-width:100%;font-size:.75rem;font-weight:700;text-transform:uppercase;letter-spacing:.03em;color:var(--accent);background:var(--accent-dim);padding:.2rem .5rem;border-radius:var(--radius-sm);line-height:1.25}
.document-card .doc-date{font-size:.8rem;color:var(--text-muted);white-space:nowrap;line-height:1.6}
.document-card .doc-summary{font-size:.9rem;color:var(--text-secondary);margin-bottom:0;line-height:1.4;overflow:hidden;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical}
`

const inject = createCSSInjector(CSS)


export function NuggetTile({ nuggets }) {
  return (
    <>
      <div className="tile-header"><h4>At a Glance</h4></div>
      <div className="nugget-rows">
        {nuggets.map((n, i) => {
          const cat = n.icon ? getCategoryMeta(n.icon) : null
          const Icon = cat?.icon
          return (
          <div key={i} className="nugget-row">
            {Icon && <span className="nugget-icon" style={{ color: cat.color }}><Icon size={14} /></span>}
            <span className="nugget-text">
              <span className="nugget-key">{n.key || n.text}</span>
              {n.detail && <span className="nugget-detail"> {n.detail}</span>}
            </span>
          </div>
        )})}
      </div>
    </>
  )
}

export function DataSourcesSummary({ sources, kinds, documentTypes = {} }) {
  if (!sources) return null
  const allowed = kinds ? new Set(kinds) : null
  const chips = []
  const m = sources.metrics || {}
  if (!allowed || allowed.has('metrics')) {
    if (m.count) chips.push({ category: 'metrics', label: 'Metrics', count: m.count, detail: m.types?.join(', ') })
  }
  const d = sources.documents || {}
  if (!allowed || allowed.has('documents')) {
    if (d.count) {
      const catList = Object.entries(d.by_category || {}).map(([c, n]) => `${documentTypes[c]?.label || getCategoryMeta(c).label} (${n})`).join(', ')
      chips.push({ category: 'documents', label: 'Documents', count: d.count, detail: catList })
    }
  }
  const s = sources.supplements || {}
  if (!allowed || allowed.has('supplements')) {
    if (s.count) chips.push({ category: 'supplements', label: 'Supplements', count: s.count, detail: s.all?.map((x) => x.name).join(', ') })
  }
  const e = sources.emails || {}
  if (!allowed || allowed.has('emails')) {
    if (e.count) chips.push({ category: 'gmail', label: 'Emails', count: e.count, detail: Object.keys(e.extracted_categories || {}).join(', ') })
  }
  const c = sources.calendar || {}
  if (!allowed || allowed.has('calendar')) {
    if (c.count) chips.push({ category: 'calendar', label: 'Calendar', count: c.count, detail: `${c.health_events || 0} health events` })
  }
  if (chips.length === 0) return null
  return (
    <MetaStrip
      nowrap
      items={chips.map((chip) => {
        const meta = getCategoryMeta(chip.category)
        return {
          key: chip.label,
          icon: meta.icon,
          category: chip.category,
          content: chip.count.toLocaleString(),
          tooltip: [chip.label, chip.detail].filter(Boolean).join(': '),
        }
      })}
    />
  )
}

function getDocPreview(doc) {
  const extracted = doc.extracted_data || {}
  const scratch = extracted.scratchpad_visual || extracted._scratchpad_visual
  if (doc.document_type === 'scratchpad' && scratch) {
    const kind = scratch.type ? scratch.type.replace(/_/g, ' ') : 'item'
    return `Temporary ${kind}${extracted._expires_at ? ` until ${new Date(extracted._expires_at).toLocaleDateString()}` : ''}`
  }
  const inner = extracted.extracted || {}
  const supplements = inner.supplements || extracted.supplements || []
  if (supplements.length) return supplements.map((s) => s.name).join(', ')
  const medications = inner.medications || extracted.medications || []
  if (medications.length) return medications.map((m) => m.name || m).join(', ')
  const metrics = inner.metrics || extracted.metrics || []
  if (metrics.length) return metrics.map((m) => m.name).filter(Boolean).join(', ')
  const diagnoses = inner.diagnoses || extracted.diagnoses || []
  if (diagnoses.length) return diagnoses.map((d) => d.condition).filter(Boolean).join(', ')
  const appointments = inner.appointments || extracted.appointments || []
  if (appointments.length) {
    const a = appointments[0]
    return [a.type, a.provider].filter(Boolean).join(' — ') || 'Appointment'
  }
  if (extracted.platform) {
    const n = extracted.records_imported || extracted.aggregated_records || 0
    return `${extracted.platform} — ${n.toLocaleString()} records`
  }
  if (doc.document_type === 'memory_note') return (extracted.raw_summary || '').slice(0, 100)
  if (doc.document_type === 'analysis_insight') {
    const firstObs = extracted.observations?.[0] || ''
    if (firstObs) return firstObs.slice(0, 120)
    return extracted.raw_summary || ''
  }
  if (doc.document_type === 'analysis_report') return extracted.title || extracted.raw_summary || ''
  return extracted.raw_summary || ''
}

export const DocumentCard = memo(function DocumentCard({ doc, documentTypes = {} }) {
  inject()
  const extracted = doc.extracted_data || {}
  const rawType = doc.document_type === 'auto' ? (extracted.document_category || 'other') : doc.document_type
  let title
  if (rawType === 'analysis_insight') {
    title = getCategoryMeta('insight_' + extracted._insight_type).label || 'Analysis Insight'
  } else if (rawType === 'analysis_report') {
    title = extracted.title || 'Report'
  } else if (rawType === 'scratchpad') {
    title = extracted.title || getCategoryMeta('scratchpad').label
  } else {
    title = documentTypes[rawType]?.label || getCategoryMeta(rawType).label
  }
  const summary = getDocPreview(doc) || `${title} uploaded`

  return (
    <div className="document-card-body">
      <DocThumbnail document={doc} size="md" />
      <div className="document-card-text">
        <div className="doc-header">
          <span className="doc-type">{title}{extracted._other_flag && <SignalBadge tone="warning" variant="status" size="sm">other</SignalBadge>}</span>
          <span className="doc-date">{new Date(doc.recorded_at).toLocaleDateString()}</span>
        </div>
        {summary && <p className="doc-summary">{summary}</p>}
      </div>
    </div>
  )
})

export const LabPanelTile = memo(function LabPanelTile({ panelSlug, markers, viewSize, isExpanded, norms }) {
  const meta = getCategoryMeta(panelSlug)
  const ordered = [...markers].sort((a, b) => {
    const fa = FLAG_RANK[a.metric.record_metadata?.flag] ?? 3
    const fb = FLAG_RANK[b.metric.record_metadata?.flag] ?? 3
    if (fa !== fb) return fa - fb
    return getDisplayName(a.metricType).localeCompare(getDisplayName(b.metricType))
  })
  const flaggedCount = ordered.filter((m) => {
    const f = m.metric.record_metadata?.flag
    return f === 'high' || f === 'low' || f === 'critical'
  }).length
  const criticalCount = ordered.filter((m) => m.metric.record_metadata?.flag === 'critical').length
  const hasFlagInfo = ordered.some((m) => m.metric.record_metadata?.flag)
  const statusTone = criticalCount > 0 ? 'danger' : flaggedCount > 0 ? 'warning' : hasFlagInfo ? 'success' : 'meta'

  const previewLimit = viewSize === 'full' ? ordered.length : viewSize === 'half' ? 6 : 3
  const preview = ordered.slice(0, previewLimit)
  const remaining = ordered.length - preview.length

  const isFull = viewSize === 'full'

  return (
    <div className={`metric-tile cat-labs lab-panel ${isExpanded ? 'expanded' : ''}`}>
      <div className="tile-header">
        {(() => { const Icon = meta.icon; return <h4><Icon size={18} /> {meta.label}</h4> })()}
        <div className="tile-header-right">
          <SignalBadge tone={statusTone}>
            {ordered.length} {ordered.length === 1 ? 'marker' : 'markers'}
            {flaggedCount > 0 ? ` · ${flaggedCount} flagged` : hasFlagInfo ? ' · all normal' : ''}
          </SignalBadge>
        </div>
      </div>
      {isFull && meta.summary ? (
        <div className="lab-panel-full">
          <div className="lab-marker-list lab-marker-cols">
            {preview.map(({ metricType, metric }) => {
              const display = getDisplayValue(metric)
              const flag = metric.record_metadata?.flag
              const ref = metric.record_metadata?.reference_range
              const norm = getComparableNorm(metricType, display, norms)
              const summary = norm?.summary
              return (
                <div key={metricType} className={`lab-marker ${flag ? `flag-${flag}` : ''}`}>
                  <span className="lab-marker-name">
                    <Tooltip content={summary}>{getDisplayName(metricType)}</Tooltip>
                  </span>
                  <span className="lab-marker-val">
                    {typeof display.value === 'number' ? display.value.toFixed(display.value < 10 ? 2 : 1) : display.value}
                    {display.unit && <span className="lab-marker-unit"> {display.unit}</span>}
                    <NormsIndicator value={display.value} norm={norm} size="sm" />
                  </span>
                  <span className="lab-marker-ref">{ref || ''}</span>
                  {flag && flag !== 'normal' && (
                    <span className={`lab-marker-flag flag-${flag}`}>{flag}</span>
                  )}
                </div>
              )
            })}
          </div>
          <div className="lab-summary-card" style={{ '--panel-color': meta.color }}>
            <p className="lab-summary-text">{meta.summary}</p>
          </div>
        </div>
      ) : (
        <div className="tile-body">
          <div className="lab-marker-list">
            {preview.map(({ metricType, metric }) => {
              const display = getDisplayValue(metric)
              const flag = metric.record_metadata?.flag
              const ref = metric.record_metadata?.reference_range
              const norm = getComparableNorm(metricType, display, norms)
              const summary = norm?.summary
              return (
                <div key={metricType} className={`lab-marker ${flag ? `flag-${flag}` : ''}`}>
                  <span className="lab-marker-name">
                    <Tooltip content={summary}>{getDisplayName(metricType)}</Tooltip>
                  </span>
                  <span className="lab-marker-val">
                    {typeof display.value === 'number' ? display.value.toFixed(display.value < 10 ? 2 : 1) : display.value}
                    {display.unit && <span className="lab-marker-unit"> {display.unit}</span>}
                    <NormsIndicator value={display.value} norm={norm} size="sm" />
                  </span>
                  {viewSize === 'full' && ref && (
                    <span className="lab-marker-ref">ref {ref}</span>
                  )}
                  {flag && flag !== 'normal' && (
                    <span className={`lab-marker-flag flag-${flag}`}>{flag}</span>
                  )}
                </div>
              )
            })}
            {remaining > 0 && (
              <div className="lab-marker more-row">+ {remaining} more — click to expand</div>
            )}
          </div>
        </div>
      )}
    </div>
  )
})
