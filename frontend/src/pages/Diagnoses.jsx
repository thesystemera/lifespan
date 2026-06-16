import { Tile } from '../design-language/Tile'
import SignalBadge from '../design-language/SignalBadge'
import MetaStrip from '../design-language/MetaStrip'
import { getCategory } from '../design-language/theme'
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

function statusCategory(status) {
  switch (status) {
    case 'active': return 'medications'
    case 'monitoring': return 'insights'
    case 'resolved': return 'metrics'
    case 'remission': return 'other'
    default: return ''
  }
}

function severityTone(severity) {
  if (severity === 'severe') return 'danger'
  if (severity === 'moderate') return 'warning'
  if (severity === 'mild') return 'success'
  return 'meta'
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
  insightMeta: (r) => [
    r.insights?.treatment_gaps?.length > 0 && {
      key: 'treatment-gaps',
      icon: getCategory('medication_flag').icon,
      category: 'medication_flag',
      tone: 'warning',
      content: `${r.insights.treatment_gaps.length} treatment gap${r.insights.treatment_gaps.length !== 1 ? 's' : ''}`,
    },
    r.insights?.comorbidity_flags?.length > 0 && {
      key: 'comorbidity-flags',
      icon: getCategory('interaction').icon,
      category: 'interaction',
      content: `${r.insights.comorbidity_flags.length} comorbidity flag${r.insights.comorbidity_flags.length !== 1 ? 's' : ''}`,
    },
  ].filter(Boolean),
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
          <MetaStrip>
            {card?.active_count > 0 && (
              <SignalBadge variant="status" category={statusCategory('active')}>
                {card.active_count} active
              </SignalBadge>
            )}
            {card?.monitoring_count > 0 && (
              <SignalBadge variant="status" category={statusCategory('monitoring')}>
                {card.monitoring_count} monitoring
              </SignalBadge>
            )}
            {card?.researched_count > 0 && (
              <SignalBadge tone="info">{card.researched_count} researched</SignalBadge>
            )}
          </MetaStrip>
        </div>
      </Tile>
    ) : null
  ),
  renderItemMeta: (d) => (
    <>
      <MetaStrip>
        {d.status && (
          <SignalBadge variant="status" category={statusCategory(d.status)} size="sm">
            {d.status}
          </SignalBadge>
        )}
        {d.severity && (
          <SignalBadge tone={severityTone(d.severity)} variant="status" size="sm">{d.severity}</SignalBadge>
        )}
      </MetaStrip>
      {d.diagnosed_at && <span className="supp-dose">Diagnosed {new Date(d.diagnosed_at).toLocaleDateString()}</span>}
    </>
  ),
}

export default function Diagnoses({ embedded, scorecard }) {
  return <TrackedItemPage domain={domain} embedded={embedded} scorecard={scorecard} />
}
