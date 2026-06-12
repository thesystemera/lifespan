import { Tile } from '../design-language/Tile'
import { getCategory, getCategoryColor } from '../design-language/theme'
import TrackedItemPage from '../design-language/TrackedItemPage'

function normaliseKey(value) {
  return String(value || '').toLowerCase().replace(/[^a-z0-9\s]/g, '').replace(/\s+/g, ' ').trim()
}

function diagnosisKey(d) {
  if (typeof d === 'string') return normaliseKey(d)
  return d?.canonical_key || normaliseKey(d?.canonical_name || d?.diagnosis_name)
}

function ratingCategory(rating) {
  if (!rating) return 'rating_diag_unresearched'
  return 'rating_diag_' + rating.toLowerCase()
}

function statusColor(status) {
  switch (status) {
    case 'active': return getCategoryColor('medications')
    case 'monitoring': return getCategoryColor('insights')
    case 'resolved': return getCategoryColor('metrics')
    case 'remission': return getCategoryColor('other')
    default: return '#9ca3af'
  }
}

const STATUS_OPTIONS = ['active', 'monitoring', 'resolved', 'remission']
const SEVERITY_OPTIONS = ['mild', 'moderate', 'severe']

const domain = {
  entity: 'diagnosis',
  entityLabel: 'Diagnosis',
  entityLabelPlural: 'diagnoses',
  apiBase: '/health/diagnoses',
  pageTitle: 'Diagnoses',
  pageSubtitle: 'Track your conditions and understand the clinical picture.',
  pageClass: 'stack',
  nameField: 'diagnosis_name',
  keyFn: diagnosisKey,
  ratingPrefix: 'rating_diag_',
  ratingCategory,
  autocompleteCategory: 'diagnoses',
  autocompletePlaceholder: 'Name (e.g. Type 2 Diabetes)',
  scorecardKey: 'diagnoses',
  hasToggleStopped: false,
  deleteConfirmMessage: 'Delete this diagnosis?',
  dataVersionScopes: ['diagnoses', 'stack'],
  markDataChangedScopes: ['diagnoses', 'stack', 'scorecard', 'sources'],
  insightCategory: 'insight_condition',
  insightType: 'condition',
  insightLabel: 'Condition Review',
  insightHint: 'AI-powered review — research quality, treatment alignment, and comorbidity analysis.',
  insightViewIcon: 'diagnoses',
  insightViewTitle: 'Condition Review',
  insightMeta: (r) => (
    <>
      {r.insights?.treatment_gaps?.length > 0 && (
        (() => { const Icon = getCategory('medication_flag').icon; return <span className="meta-chip warning"><Icon size={12} /> {r.insights.treatment_gaps.length} treatment gap{r.insights.treatment_gaps.length !== 1 ? 's' : ''}</span> })()
      )}
      {r.insights?.comorbidity_flags?.length > 0 && (
        (() => { const IntIcon = getCategory('interaction').icon; return <span className="meta-chip"><IntIcon size={12} /> {r.insights.comorbidity_flags.length} comorbidity flag{r.insights.comorbidity_flags.length !== 1 ? 's' : ''}</span> })()
      )}
    </>
  ),
  reportCategory: 'report_condition_summary',
  reportType: 'condition_summary',
  reportLabel: 'Condition Summary',
  reportHint: 'Overview of all tracked conditions with treatment coverage and management recommendations.',
  defaultForm: { diagnosis_name: '', diagnosed_at: '', status: 'active', severity: '', notes: '' },
  formToPayload: (form) => ({
    diagnosis_name: form.diagnosis_name,
    diagnosed_at: form.diagnosed_at ? new Date(form.diagnosed_at).toISOString() : null,
    status: form.status || 'active',
    severity: form.severity || null,
    notes: form.notes || null,
  }),
  itemToForm: (d) => ({
    diagnosis_name: d.diagnosis_name,
    diagnosed_at: d.diagnosed_at ? d.diagnosed_at.slice(0, 10) : '',
    status: d.status || 'active', severity: d.severity || '', notes: d.notes || '',
  }),
  renderFormFields: ({ form, setForm }) => (
    <>
      <input type="date" value={form.diagnosed_at}
        onChange={(e) => setForm({ ...form, diagnosed_at: e.target.value })} />
      <select value={form.status} onChange={(e) => setForm({ ...form, status: e.target.value })}>
        {STATUS_OPTIONS.map(s => <option key={s} value={s}>{s.charAt(0).toUpperCase() + s.slice(1)}</option>)}
      </select>
      <select value={form.severity} onChange={(e) => setForm({ ...form, severity: e.target.value })}>
        <option value="">Severity (optional)</option>
        {SEVERITY_OPTIONS.map(s => <option key={s} value={s}>{s.charAt(0).toUpperCase() + s.slice(1)}</option>)}
      </select>
      <input type="text" placeholder="Notes" value={form.notes}
        onChange={(e) => setForm({ ...form, notes: e.target.value })} />
    </>
  ),
  renderHeaderCard: ({ card }) => (
    card?.active_count > 0 || card?.monitoring_count > 0 ? (
      <Tile width="half" category="diagnoses" className="supp-card">
        <div className="stack-gauge-wrap">
          <strong className="supp-name">Condition Summary</strong>
          <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', marginTop: '0.5rem' }}>
            {card?.active_count > 0 && (
              <span className="badge" style={{ background: statusColor('active') + '22', color: statusColor('active'), borderColor: statusColor('active') }}>
                {card.active_count} active
              </span>
            )}
            {card?.monitoring_count > 0 && (
              <span className="badge" style={{ background: statusColor('monitoring') + '22', color: statusColor('monitoring'), borderColor: statusColor('monitoring') }}>
                {card.monitoring_count} monitoring
              </span>
            )}
            {card?.researched_count > 0 && (
              <span className="badge">{card.researched_count} researched</span>
            )}
          </div>
        </div>
      </Tile>
    ) : null
  ),
  renderItemMeta: (d) => (
    <>
      <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap', marginTop: '0.2rem' }}>
        {d.status && (
          <span className="badge" style={{ background: statusColor(d.status) + '22', color: statusColor(d.status), borderColor: statusColor(d.status), fontSize: '0.7rem' }}>
            {d.status}
          </span>
        )}
        {d.severity && (
          <span className="badge" style={{ fontSize: '0.7rem' }}>{d.severity}</span>
        )}
      </div>
      {d.diagnosed_at && <span className="supp-dose">Diagnosed {new Date(d.diagnosed_at).toLocaleDateString()}</span>}
    </>
  ),
}

export default function Diagnoses({ embedded, scorecard }) {
  return <TrackedItemPage domain={domain} embedded={embedded} scorecard={scorecard} />
}
