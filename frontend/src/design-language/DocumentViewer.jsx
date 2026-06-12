import { lazy, Suspense, useMemo } from 'react'
import { ChartNoAxesColumnIncreasing, Pill, Leaf, Stethoscope, Calendar,
         ClipboardList, ShoppingCart, Hospital, Trash2, Printer,
         TriangleAlert, SearchCheck, Link, Beaker, FlaskConical, ShieldAlert,
         BookOpen, ExternalLink } from 'lucide-react'
import api from '../services/api'
import { mutationKey, useMutationState } from '../context/ProcessingContext'
import { BaseModal } from './BaseModal'
import DocThumbnail from './DocThumbnail'
import MarkdownRenderer from './MarkdownRenderer'
import { ExtractedTable, ExtractedPills, ExtractedList } from './ExtractedViews'
import { getCategory, createCSSInjector } from './theme'
import { ANIM, DURATION, EASING, initMotion } from './motion'
import ErrorState from './ErrorState'
import { ScratchPadVisualDocument, getScratchPadVisual } from './ScratchPadVisual'

const CSS = `
.extracted-section{margin-top:1.25rem;padding-top:1.25rem;border-top:1px solid var(--border)}
.extracted-section h4{font-size:.85rem;text-transform:uppercase;letter-spacing:.03em;color:var(--text-muted);margin-bottom:.75rem;display:flex;align-items:center;gap:.4rem}
.flag{display:inline-block;font-size:.7rem;font-weight:700;text-transform:uppercase;padding:.1rem .45rem;border-radius:var(--radius-sm)}
.flag.normal{color:var(--success);background:rgba(34,197,94,.1)}
.flag.high,.flag.critical{color:var(--danger);background:rgba(239,68,68,.1)}
.flag.low{color:var(--warning);background:rgba(245,158,11,.1)}
.diagnosis-list{list-style:none}
.diagnosis-list li{display:flex;align-items:center;gap:.75rem;padding:.4rem 0;font-size:.9rem}
.diagnosis-list .status{font-size:.7rem;font-weight:700;text-transform:uppercase;padding:.1rem .4rem;border-radius:var(--radius-sm)}
.diagnosis-list .status.active{color:var(--accent);background:var(--accent-dim)}
.diagnosis-list .status.chronic{color:var(--warning);background:rgba(245,158,11,.1)}
.diagnosis-list .status.resolved{color:var(--success);background:rgba(34,197,94,.1)}
.diagnosis-list .date{color:var(--text-muted);font-size:.8rem;margin-left:auto}
.patient-info{display:flex;gap:1rem;flex-wrap:wrap;font-size:.9rem;color:var(--text-secondary)}
.category-badge{display:flex;align-items:center;gap:.5rem}
.category-badge .cat{padding:.25rem .75rem;font-size:.85rem;text-transform:capitalize}
.category-badge .sub{font-size:.8rem;color:var(--text-muted)}
.category-badge .conf{font-size:.75rem;background:var(--surface-raised);padding:.15rem .5rem;border-radius:var(--radius-sm);color:var(--text-secondary)}
.category-badge .conf.low{color:var(--danger);background:rgba(239,68,68,.15)}
.category-badge .conf.high{color:var(--success);background:rgba(34,197,94,.15)}
.provider{font-size:.9rem;color:var(--text-secondary)}
.order-block{background:var(--surface-raised);border-radius:var(--radius-sm);padding:.75rem 1rem;margin-bottom:.5rem}
.order-item{font-size:.85rem;color:var(--text-secondary);margin-top:.25rem}
.order-total{font-size:.9rem;font-weight:600;margin-top:.5rem;color:var(--accent)}
.doc-viewer-watermark{position:sticky;bottom:1rem;float:right;opacity:.04;pointer-events:none;z-index:0;transform:rotate(-12deg);margin-right:-1rem}
.doc-viewer-thumb{position:relative;z-index:1;margin-bottom:1rem;max-width:400px}
.memory-content{user-select:text;background:var(--bg);border:1px solid var(--border);border-radius:var(--radius);padding:1rem;font-family:ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,monospace;font-size:.875rem;line-height:1.6;white-space:pre-wrap;color:var(--text);max-height:400px;overflow-y:auto}
.raw-json-section{margin-top:1rem;border-top:1px solid rgba(255,255,255,.06);padding-top:.75rem}
.raw-json-section summary{cursor:pointer;color:var(--text-muted);font-size:.8rem;user-select:none}
.raw-json{user-select:text;margin-top:.5rem;max-height:400px;overflow:auto;font-size:.7rem;background:rgba(0,0,0,.3);padding:.75rem;border-radius:8px;white-space:pre-wrap;word-break:break-all}
.insight-flag-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:.85rem 1rem;margin-bottom:.5rem}
.insight-flag-card .flag-metric{font-size:.85rem;font-weight:600;color:var(--text);margin-bottom:.25rem}
.insight-flag-card .flag-values{display:flex;gap:1rem;flex-wrap:wrap;font-size:.78rem;color:var(--text-secondary);margin-bottom:.35rem}
.insight-flag-card .flag-note{font-size:.8rem;color:var(--text-muted);line-height:1.45}
.insight-flag-card .sev-high{border-left:3px solid var(--danger)}
.insight-flag-card .sev-medium{border-left:3px solid var(--warning)}
.insight-flag-card .sev-low{border-left:3px solid var(--accent)}
.insight-trend{display:flex;align-items:flex-start;gap:.5rem;padding:.35rem 0;font-size:.85rem;color:var(--text-secondary);line-height:1.45}
.insight-trend .trend-arrow{flex-shrink:0;font-weight:700;font-size:.9rem;min-width:1.2rem}
.insight-trend .trend-metric{color:var(--text);font-weight:600}
.insight-observation{font-size:.85rem;color:var(--text-secondary);line-height:1.55;padding:.35rem 0 .35rem .75rem;border-left:2px solid var(--border)}
.insight-observation+.insight-observation{margin-top:.15rem}
.insight-correlation{display:flex;align-items:flex-start;gap:.6rem;padding:.4rem 0;font-size:.85rem;color:var(--text-secondary);line-height:1.5}
.insight-correlation .corr-icon{flex-shrink:0;font-size:.8rem;margin-top:.15rem}
.insight-interaction{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:.75rem 1rem;margin-bottom:.5rem}
.insight-interaction .int-supps{font-size:.85rem;font-weight:600;color:var(--text);margin-bottom:.15rem}
.insight-interaction .int-concern{font-size:.8rem;color:var(--text-secondary);margin-bottom:.25rem;line-height:1.4}
.insight-interaction .int-note{font-size:.78rem;color:var(--text-muted);line-height:1.4}
.insight-recommendation{display:flex;gap:.5rem;padding:.35rem 0;font-size:.85rem;color:var(--text-secondary);line-height:1.5}
.insight-recommendation .rec-num{flex-shrink:0;font-weight:700;color:var(--accent);min-width:1.2rem}
.research-rating-row{display:flex;align-items:center;gap:.5rem;flex-wrap:wrap;margin-bottom:.5rem}
.research-quick-summary{font-size:.95rem;color:var(--text-secondary);line-height:1.5;margin-bottom:.5rem}
.research-benefit-row{display:flex;gap:.6rem;padding:.5rem 0;border-bottom:1px solid rgba(255,255,255,.04)}
.research-benefit-row:last-child{border-bottom:none}
.evidence-dot{flex-shrink:0;width:10px;height:10px;border-radius:50%;margin-top:.4rem;background:var(--text-muted)}
.evidence-dot.strong{background:var(--success)}
.evidence-dot.moderate{background:var(--accent)}
.evidence-dot.limited{background:var(--warning)}
.evidence-dot.insufficient{background:var(--danger)}
.evidence-level{font-size:.7rem;text-transform:uppercase;letter-spacing:.05em;color:var(--text-muted);margin-left:.4rem}
.research-formulation{padding:.6rem .8rem;background:var(--surface-raised);border-radius:var(--radius-sm);margin-bottom:.4rem}
.research-formulation strong{display:inline-block;margin-right:.4rem}
.research-formulation .benefit-detail{font-size:.8rem;color:var(--text-muted);margin-top:.2rem}
.research-section-text{font-size:.9rem;color:var(--text-secondary);line-height:1.55}
.research-sources{list-style:none;padding:0}
.research-sources li{padding:.3rem 0;font-size:.85rem}
.research-sources a{color:var(--accent);text-decoration:none;display:inline-flex;align-items:center;gap:.3rem}
.research-sources a:hover{text-decoration:underline}
.research-meta{display:flex;gap:.5rem;align-items:center;font-size:.75rem;color:var(--text-muted);margin-top:1rem;padding-top:.75rem;border-top:1px solid var(--border)}
.modal-content.doc-viewer-modal{animation:${ANIM.zoomIn} ${DURATION.slow}ms ${EASING.easeOut}}
.modal-content.doc-viewer-pending .modal-body{opacity:.55;filter:saturate(.7);pointer-events:none;transition:opacity ${DURATION.quick}ms ${EASING.easeOut},filter ${DURATION.quick}ms ${EASING.easeOut}}
.modal-content.doc-viewer-focused{max-width:min(1100px,96vw)}
.scratchpad-document-view{position:relative;z-index:1}
`

const inject = createCSSInjector(CSS)
const ChartCard = lazy(() => import('./ChartCard'))


const METRICS_COLUMNS = [
  { key: 'name', label: 'Name' },
  { key: 'value', label: 'Value' },
  { key: 'unit', label: 'Unit' },
  { key: 'flag', label: 'Flag', render: (v) => <span className={`flag ${v || 'normal'}`}>{v || 'normal'}</span> },
]

function SamsungHealthView({ extracted }) {
  return (
    <>
      <div className="extracted-section">
        <div className="patient-info">
          <span><strong>Records:</strong> {extracted.records_imported}</span>
          <span><strong>Daily summaries:</strong> {extracted.aggregated_records}</span>
          {extracted.date_range && (
            <span><strong>Range:</strong> {new Date(extracted.date_range.from).toLocaleDateString()} – {new Date(extracted.date_range.to).toLocaleDateString()}</span>
          )}
        </div>
      </div>
      {extracted.stages?.length > 0 && (
        <div className="extracted-section">
          <h4>Processing Stages</h4>
          <ul className="diagnosis-list">
            {extracted.stages.map((s, i) => (
              <li key={i}>
                <strong>{s.stage}</strong>
                {s.metric_type && <span className="status">{s.metric_type}</span>}
                {s.count != null && <span className="date">{s.count.toLocaleString()} records</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  )
}

function InsightSection({ extracted }) {
  return (
    <>
      {extracted.assessment && (
        <div className="extracted-section">
          <span className="badge" style={{
            background: { Excellent: 'var(--success)', Good: 'var(--success)', Moderate: 'var(--accent)', 'Needs Review': 'var(--warning)' }[extracted.assessment] || 'var(--text-muted)',
            color: '#000', fontSize: '0.85rem', padding: '0.25rem 0.75rem',
          }}>{extracted.assessment}</span>
        </div>
      )}
      {extracted.observations?.length > 0 && (
        <div className="extracted-section">
          <h4><SearchCheck size={14} /> Observations</h4>
          {extracted.observations.map((o, i) => (
            <div key={i} className="insight-observation">{o}</div>
          ))}
        </div>
      )}
      {extracted.correlations?.length > 0 && (
        <div className="extracted-section">
          <h4><Link size={14} /> Correlations</h4>
          {extracted.correlations.map((c, i) => (
            <div key={i} className="insight-correlation">
              <span className="corr-icon">🔗</span>
              <span>{c}</span>
            </div>
          ))}
        </div>
      )}
      {extracted.interactions?.length > 0 && (
        <div className="extracted-section">
          <h4><TriangleAlert size={14} /> Supplement Interactions</h4>
          {extracted.interactions.map((ix, i) => {
            const sev = (ix.severity || '').toLowerCase()
            const sevColor = sev === 'high' ? 'var(--danger)' : sev === 'medium' ? 'var(--warning)' : 'var(--accent)'
            return (
            <div key={i} className="insight-interaction">
              <div className="int-supps">
                {Array.isArray(ix.supplements) ? ix.supplements.join(' + ') : ix.supplements || 'Interaction'}
                {ix.severity && <span className="badge" style={{background: sevColor, color:'#000', fontSize:'.65rem', verticalAlign:'middle', marginLeft:'.4rem'}}>{ix.severity}</span>}
              </div>
              {ix.concern && <div className="int-concern">{ix.concern}</div>}
              {ix.note && <div className="int-note">{ix.note}</div>}
            </div>
          )})}
        </div>
      )}
      {extracted.medication_flags?.length > 0 && (
        <div className="extracted-section">
          <h4><TriangleAlert size={14} /> Medication Flags</h4>
          {extracted.medication_flags.map((mf, i) => (
            <div key={i} className="insight-interaction">
              <div className="int-supps">{mf.medication} + {mf.supplement}
                {mf.severity && <span className="badge" style={{background: mf.severity === 'high' ? 'var(--danger)' : 'var(--warning)', color:'#000', fontSize:'.65rem', verticalAlign:'middle', marginLeft:'.4rem'}}>{mf.severity}</span>}
              </div>
              {mf.concern && <div className="int-concern">{mf.concern}</div>}
              {mf.note && <div className="int-note">{mf.note}</div>}
            </div>
          ))}
        </div>
      )}
      {extracted.flags?.length > 0 && (
        <div className="extracted-section">
          <h4><TriangleAlert size={14} /> Flags</h4>
          {extracted.flags.map((f, i) => {
            const sev = (f.severity || '').toLowerCase()
            const sevBorder = sev === 'high' || sev === 'critical' ? 'sev-high' : sev === 'medium' ? 'sev-medium' : 'sev-low'
            const sevColor = sev === 'high' || sev === 'critical' ? 'var(--danger)' : sev === 'medium' ? 'var(--warning)' : 'var(--accent)'
            return (
            <div key={i} className={`insight-flag-card ${sevBorder}`}>
              <div className="flag-metric">{f.metric} {f.severity && <span className="badge" style={{background: sevColor, color:'#000', fontSize:'.65rem', verticalAlign:'middle', marginLeft:'.4rem'}}>{f.severity}</span>}</div>
              <div className="flag-values">
                <span>Observed: <strong>{f.observed_value}</strong></span>
                {f.typical_range && <span>Reference: {f.typical_range}</span>}
              </div>
              {f.note && <div className="flag-note">{f.note}</div>}
            </div>
          )})}
        </div>
      )}
      {extracted.trends?.length > 0 && (
        <div className="extracted-section">
          <h4><ChartNoAxesColumnIncreasing size={14} /> Trends</h4>
          {extracted.trends.map((t, i) => {
            const dirArrow = t.direction === 'up' ? '↑' : t.direction === 'down' ? '↓' : t.direction === 'stable' ? '→' : '↕'
            const dirColor = t.direction === 'up' ? 'var(--success)' : t.direction === 'down' ? 'var(--danger)' : t.direction === 'stable' ? 'var(--accent)' : 'var(--warning)'
            return (
            <div key={i} className="insight-trend">
              <span className="trend-arrow" style={{color: dirColor}}>{dirArrow}</span>
              <span><span className="trend-metric">{t.metric}</span> — {t.description}</span>
            </div>
          )})}
        </div>
      )}
      {extracted.recommendations?.length > 0 && (
        <div className="extracted-section">
          <h4><ClipboardList size={14} /> Recommendations</h4>
          {extracted.recommendations.map((r, i) => (
            <div key={i} className="insight-recommendation">
              <span className="rec-num">{i + 1}.</span>
              <span>{r}</span>
            </div>
          ))}
        </div>
      )}
      {extracted.disclaimer && (
        <div className="alert alert-info">{extracted.disclaimer}</div>
      )}
    </>
  )
}

function ExtractedDataSection({ extracted }) {
  return (
    <>
      <ExtractedTable title="Metrics" icon={ChartNoAxesColumnIncreasing} items={extracted.metrics} columns={METRICS_COLUMNS} />
      <ExtractedPills title="Medications" icon={Pill} items={extracted.medications} />
      <ExtractedPills title="Supplements" icon={Leaf} items={extracted.supplements} />
      <ExtractedList
        title="Diagnoses" icon={Stethoscope} items={extracted.diagnoses}
        render={(d) => (
          <>
            <strong>{d.condition}</strong>
            {d.status && <span className={`status ${d.status}`}>{d.status}</span>}
            {d.date && <span className="date">{d.date}</span>}
          </>
        )}
      />
      <ExtractedList
        title="Appointments" icon={Calendar} items={extracted.appointments}
        render={(a) => (
          <>
            <strong>{a.type}</strong>
            {a.date && <span className="date">{a.date} {a.time}</span>}
            {a.provider && <span>{a.provider}</span>}
          </>
        )}
      />
      {extracted.recommendations?.length > 0 && (
        <div className="extracted-section"><h4><ClipboardList size={16} /> Recommendations</h4><ul>{extracted.recommendations.map((r, i) => <li key={i}>{r}</li>)}</ul></div>
      )}
      {extracted.orders?.length > 0 && (
        <div className="extracted-section">
          <h4><ShoppingCart size={16} /> Orders</h4>
          {extracted.orders.map((o, i) => (
            <div key={i} className="order-block">
              <strong>Order {o.order_id}</strong>
              {o.items?.map((item, j) => (
                <div key={j} className="order-item">
                  {item.name} {'×'} {item.quantity}
                  {item.unit_price && <span> @ ${item.unit_price}</span>}
                </div>
              ))}
              {o.total && <div className="order-total">Total: {o.currency} {o.total}</div>}
            </div>
          ))}
        </div>
      )}
    </>
  )
}

function StructuredView({ extracted }) {
  if (!extracted) return null
  const scratchPadVisual = getScratchPadVisual(extracted)
  if (scratchPadVisual) {
    return <ScratchPadVisualDocument extracted={extracted} />
  }
  return (
    <>
      {extracted._meta?.model === 'samsung_health_parser' && <SamsungHealthView extracted={extracted} />}
      {extracted._charts?.length > 0 && (
        <div className="extracted-section">
          <Suspense fallback={<div className="sp-chart-card" />}>
            {extracted._charts.map((c, i) => (
              <ChartCard key={i} visual={c} className="sp-chart-card" />
            ))}
          </Suspense>
        </div>
      )}
      {(extracted._insight_type || extracted.observations) && <InsightSection extracted={extracted} />}
      {extracted._other_flag && <div className="alert alert-warning">This file doesn't appear to be health-related.</div>}
      {extracted.raw_summary && !extracted._other_flag && !extracted._insight_type && !extracted.observations && (
        <div className="extracted-section"><p className="summary">{extracted.raw_summary}</p></div>
      )}
      {extracted.provider && (
        <div className="extracted-section">
          <span className="provider"><Hospital size={14} /> {extracted.provider}</span>
          {extracted.document_date && <span className="date"> <Calendar size={14} /> {extracted.document_date}</span>}
        </div>
      )}
      {extracted.extracted && <ExtractedDataSection extracted={extracted.extracted} />}
      {extracted.follow_up_required && <div className="alert alert-info"><strong>Follow-up:</strong> {extracted.follow_up_details}</div>}
      {extracted._error && <ErrorState>Error: {extracted._error}</ErrorState>}
    </>
  )
}

function ResearchSections({ research }) {
  if (!research) return null
  const ratingClass = (research.scientific_rating || '').toLowerCase()
  return (
    <>
      {(research.scientific_rating || research.quick_summary) && (
        <div className="extracted-section">
          {research.scientific_rating && (
            <div className="research-rating-row">
              <span className="evidence-dot" data-rating={ratingClass} />
              <strong>Scientific evidence:</strong> {research.scientific_rating}
              {research.rating_source && (
                <span className="evidence-level">
                  · {research.rating_source === 'research' ? 'Researched' : 'Provisional'}
                </span>
              )}
            </div>
          )}
          {research.quick_summary && <p className="research-quick-summary">{research.quick_summary}</p>}
        </div>
      )}
      {research.benefits?.length > 0 && (
        <div className="extracted-section">
          <h4><SearchCheck size={14} /> Evidence by Claim</h4>
          {research.benefits.map((b, i) => (
            <div key={i} className="research-benefit-row">
              <span className={`evidence-dot ${(b.level || '').toLowerCase()}`} />
              <div>
                <strong>{b.benefit}</strong>
                <span className="evidence-level">{b.level}</span>
                {b.detail && <p className="benefit-detail" style={{ marginTop: '.25rem', fontSize: '.85rem', color: 'var(--text-muted)' }}>{b.detail}</p>}
              </div>
            </div>
          ))}
        </div>
      )}
      {research.formulations?.length > 0 && (
        <div className="extracted-section">
          <h4><FlaskConical size={14} /> Forms & Formulations</h4>
          {research.formulations.map((f, i) => (
            <div key={i} className="research-formulation">
              <strong>{f.form}</strong>
              {f.rating && <><span className={`evidence-dot ${(f.rating || '').toLowerCase()}`} /><span className="evidence-level">{f.rating}</span></>}
              {f.bioavailability && <p className="benefit-detail"><em>Absorption:</em> {f.bioavailability}</p>}
              {f.half_life && <p className="benefit-detail"><em>Half-life:</em> {f.half_life}</p>}
              {f.best_for && <p className="benefit-detail"><em>Best for:</em> {f.best_for}</p>}
              {f.notes && <p className="benefit-detail">{f.notes}</p>}
            </div>
          ))}
        </div>
      )}
      {research.mechanism && (
        <div className="extracted-section">
          <h4><Beaker size={14} /> Mechanism</h4>
          <p className="research-section-text">{research.mechanism}</p>
        </div>
      )}
      {research.typical_dosage && (
        <div className="extracted-section">
          <h4><Pill size={14} /> Typical Dosage</h4>
          <p className="research-section-text">{research.typical_dosage}</p>
        </div>
      )}
      {research.safety && (
        <div className="extracted-section">
          <h4><ShieldAlert size={14} /> Safety & Side Effects</h4>
          <p className="research-section-text">{research.safety}</p>
        </div>
      )}
      {research.interactions && (
        <div className="extracted-section">
          <h4><TriangleAlert size={14} /> Interactions</h4>
          <p className="research-section-text">{research.interactions}</p>
        </div>
      )}
      {research.research_quality && (
        <div className="extracted-section">
          <h4><BookOpen size={14} /> Research Quality</h4>
          <p className="research-section-text">{research.research_quality}</p>
        </div>
      )}
      {research.sources?.length > 0 && (
        <div className="extracted-section">
          <h4><Link size={14} /> Sources</h4>
          <ul className="research-sources">
            {research.sources.map((s, i) => (
              <li key={i}>
                {s.url ? (
                  <a href={s.url} target="_blank" rel="noopener noreferrer">
                    {s.title || s.url} <ExternalLink size={11} />
                  </a>
                ) : (
                  <span>{s.title}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {research.researched_at && (
        <div className="research-meta">
          Researched {new Date(research.researched_at).toLocaleDateString()}
        </div>
      )}
    </>
  )
}

function resolveDocType(extractions) {
  if (!extractions) return 'other'
  if (extractions._insight_type) return 'analysis_insight'
  if (extractions._meta?.model === 'samsung_health_parser') return 'wearable_export'
  const cat = extractions.document_category || extractions.document_type
  if (!cat || cat === 'auto') return 'other'
  return cat
}

export function resolveDocTitle(doc) {
  const dtype = doc?.document_type
  if (dtype === 'scratchpad') return doc.title || doc.extracted_data?.title || 'Scratch Pad'
  if (dtype === 'analysis_report') return doc.extracted_data?.title || 'Report'
  if (dtype === 'analysis_insight') {
    return getCategory('insight_' + doc.extracted_data?._insight_type).label || 'Analysis Insight'
  }
  return (dtype || 'Document').replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase())
}

export default function DocumentViewer({ title, content, extractions, researchSections, thumbnailUrl, documentId, onClose, onDelete, onPrint, pendingState = '', pendingLabel = '' }) {
  inject()
  initMotion()
  const deleteMutation = useMutationState(documentId ? mutationKey('document', documentId) : null)
  const resolvedPendingState = pendingState || (deleteMutation?.status === 'pending' ? 'Deleting' : '')
  const resolvedPendingLabel = pendingLabel || (resolvedPendingState === 'Deleting' ? 'Deleting' : '')
  const scratchPadVisual = getScratchPadVisual(extractions)
  const hasMarkdown = !!content && !scratchPadVisual
  const hasExtractions = extractions && Object.keys(extractions).length > 0
  const hasResearch = !!researchSections
  const docType = hasResearch ? 'supplement' : resolveDocType(extractions)
  const docMeta = getCategory(docType)
  const WatermarkIcon = docMeta.icon

  const handlePdf = useMemo(() => {
    if (onPrint) return onPrint
    if (!documentId) return null
    return async () => {
      try {
        const res = await api.get(`/documents/${documentId}/pdf`, { responseType: 'blob' })
        const url = URL.createObjectURL(res.data)
        const a = document.createElement('a')
        a.href = url
        const disposition = res.headers?.['content-disposition'] || ''
        const match = disposition.match(/filename="?([^"]+)"?/)
        a.download = match ? match[1] : `document-${documentId.slice(0, 8)}.pdf`
        document.body.appendChild(a)
        a.click()
        a.remove()
        URL.revokeObjectURL(url)
      } catch {
        window.print()
      }
    }
  }, [documentId, onPrint])

  const showPdf = !!(onPrint || documentId || hasMarkdown)
  const showThumbnail = !!thumbnailUrl && !scratchPadVisual
  const showRawJson = hasExtractions && !scratchPadVisual

  const actions = useMemo(() => (
    <>
      {onDelete && (
        <button className="btn-ghost btn-small" onClick={() => onDelete()} disabled={!!resolvedPendingState}>
          <Trash2 size={14} /> {resolvedPendingState ? (resolvedPendingLabel || resolvedPendingState) : 'Delete'}
        </button>
      )}
      {showPdf && (
        <button className="btn-secondary btn-small" onClick={handlePdf || (() => window.print())}><Printer size={14} /> Print / PDF</button>
      )}
    </>
  ), [onDelete, showPdf, handlePdf, resolvedPendingState, resolvedPendingLabel])

  return (
    <BaseModal onClose={onClose} title={title || 'Document'} actions={actions} className={`doc-viewer-modal${scratchPadVisual ? ' doc-viewer-focused' : ''}${resolvedPendingState ? ' doc-viewer-pending' : ''}`}>
      <div className="doc-viewer-watermark" aria-hidden="true">
        <WatermarkIcon size={160} />
      </div>
      {showThumbnail && (
        <div className="doc-viewer-thumb">
          <DocThumbnail document={{ thumbnail_url: thumbnailUrl }} size="lg" />
        </div>
      )}
      {hasMarkdown && (
        <div className="report-body">
          <MarkdownRenderer content={content} className="memory-content" style={{ maxHeight: 'none' }} />
        </div>
      )}
      {hasExtractions && <StructuredView extracted={extractions} />}
      {hasResearch && <ResearchSections research={researchSections} />}
      {showRawJson && (
        <details className="raw-json-section">
          <summary>Raw JSON{hasResearch ? ' (record)' : ''}</summary>
          <pre className="raw-json">{JSON.stringify(extractions, null, 2)}</pre>
        </details>
      )}
      {hasResearch && (
        <details className="raw-json-section">
          <summary>Raw JSON (research)</summary>
          <pre className="raw-json">{JSON.stringify(researchSections, null, 2)}</pre>
        </details>
      )}
      {!hasMarkdown && !hasExtractions && !hasResearch && (
        <p className="muted">No content to display.</p>
      )}
    </BaseModal>
  )
}
