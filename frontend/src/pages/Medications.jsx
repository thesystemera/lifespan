import { Tile } from '../design-language/Tile'
import HealthGauge from '../design-language/HealthGauge'
import SignalBadge from '../design-language/SignalBadge'
import { getCategory } from '../design-language/theme'
import TrackedItemPage from '../design-language/TrackedItemPage'
import {
  PRODUCT_FIELD_KEYS,
  buildTrackedFormDefaults,
  renderTrackedFields,
  trackedFormToPayload,
  trackedItemToForm,
} from '../design-language/TrackedFields'

function normaliseKey(value) {
  return String(value || '').toLowerCase().replace(/[^a-z0-9\s]/g, '').replace(/\s+/g, ' ').trim()
}

function medicationKey(m) {
  if (typeof m === 'string') return normaliseKey(m)
  return m?.canonical_key || normaliseKey(m?.canonical_name || m?.medication_name)
}

function ratingCategory(rating) {
  if (!rating) return 'rating_med_unresearched'
  return 'rating_med_' + rating.toLowerCase()
}

const medicationFields = [...PRODUCT_FIELD_KEYS, 'prescriber', 'prescribed_dose', 'reason', 'notes']
const medicationFieldOverrides = {
  form: { placeholder: 'Route/Form (e.g. Oral tablet, IV)' },
  frequency: {
    defaultValue: 'daily',
    input: 'select',
    options: [
      { value: 'daily', label: 'Daily' },
      { value: 'twice_daily', label: 'Twice daily' },
      { value: 'weekly', label: 'Weekly' },
      { value: 'as_needed', label: 'As needed' },
    ],
  },
}

const domain = {
  entity: 'medication',
  entityLabel: 'Medication',
  entityLabelPlural: 'medications',
  apiBase: '/health/medications',
  pageTitle: 'Medications',
  pageSubtitle: 'Track your prescriptions and see the clinical evidence.',
  pageClass: 'stack',
  nameField: 'medication_name',
  keyFn: medicationKey,
  ratingPrefix: 'rating_med_',
  ratingCategory,
  autocompleteCategory: 'medications',
  autocompletePlaceholder: 'Name (e.g. Metformin)',
  scorecardKey: 'medications',
  hasToggleStopped: true,
  deleteConfirmMessage: 'Delete this medication?',
  dataVersionScopes: ['medications', 'stack'],
  markDataChangedScopes: ['medications', 'stack', 'scorecard', 'sources'],
  insightCategory: 'insight_medication',
  insightType: 'medication',
  insightLabel: 'Medication Review',
  insightHint: 'AI-powered review of your medications — interactions, evidence quality, and polypharmacy check.',
  insightViewIcon: 'medications',
  insightViewTitle: 'Medication Review',
  insightMeta: (r) => [
    r.insights?.interactions?.length > 0 && {
      key: 'interactions',
      icon: getCategory('interaction').icon,
      category: 'interaction',
      content: `${r.insights.interactions.length} interaction${r.insights.interactions.length !== 1 ? 's' : ''}`,
    },
    r.insights?.polypharmacy_flags?.length > 0 && {
      key: 'polypharmacy-flags',
      icon: getCategory('medication_flag').icon,
      category: 'medication_flag',
      tone: 'warning',
      content: `${r.insights.polypharmacy_flags.length} polypharmacy flag${r.insights.polypharmacy_flags.length !== 1 ? 's' : ''}`,
    },
  ].filter(Boolean),
  reportCategory: 'report_medication',
  reportType: 'medication_report',
  reportLabel: 'Medication Report',
  reportHint: 'Per-medication effectiveness analysis — cross-references clinical evidence with your health metrics.',
  defaultForm: buildTrackedFormDefaults('medication_name', medicationFields, medicationFieldOverrides),
  formToPayload: (form) => trackedFormToPayload('medication_name', form, medicationFields),
  itemToForm: (m) => trackedItemToForm('medication_name', m, medicationFields, 'medication_name', medicationFieldOverrides),
  renderFormFields: ({ form, setForm }) => renderTrackedFields({
    form,
    setForm,
    fieldKeys: medicationFields,
    overrides: medicationFieldOverrides,
  }),
  renderHeaderCard: ({ card }) => (
    card?.active_count > 0 ? (
      <Tile width="half" height="tall" category="medications" className="supp-card">
        <div className="stack-gauge-wrap">
          <HealthGauge
            title="Medication Evidence Score"
            titleIcon={getCategory('medications').icon}
            pct={card.score}
            label={card.label || ''}
            sublabel={`${card.researched_count ?? 0}/${card.active_count ?? 0} researched`}
            size="large"
            confidence={card.confidence}
          />
        </div>
      </Tile>
    ) : null
  ),
  renderItemMeta: (m) => (
    <>
      <span className="supp-dose">
        {[m.brand, m.form, m.dose_mg ? `${m.dose_mg}mg` : '', m.frequency].filter(Boolean).join(' · ')}
      </span>
      {m.prescriber && <span className="supp-dose">{m.prescriber}</span>}
      {m.reason && <span className="supp-dose">For: {m.reason}</span>}
      {m.stopped_at && <SignalBadge tone="danger" variant="status" size="sm">Stopped {new Date(m.stopped_at).toLocaleDateString()}</SignalBadge>}
    </>
  ),
}

export default function Medications({ embedded, scorecard }) {
  return <TrackedItemPage domain={domain} embedded={embedded} scorecard={scorecard} />
}
