import { Package } from 'lucide-react'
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

function supplementKey(s) {
  if (typeof s === 'string') return normaliseKey(s)
  return s?.canonical_key || normaliseKey(s?.canonical_name || s?.supplement_name)
}

function ratingCategory(rating) {
  if (!rating) return 'rating_unresearched'
  return 'rating_' + rating.toLowerCase()
}

function supplyLabel(supply, quantity) {
  if (supply?.status === 'out') return 'Ran out'
  if (supply?.remaining_days != null) return `${supply.remaining_days}d left`
  if (quantity) return `${quantity} count`
  return ''
}

function supplyTone(status) {
  if (status === 'ok') return 'success'
  if (status === 'soon') return 'warning'
  if (status === 'low' || status === 'out') return 'danger'
  return 'meta'
}

const domain = {
  entity: 'supplement',
  entityLabel: 'Supplement',
  entityLabelPlural: 'supplements',
  apiBase: '/health/supplements',
  pageTitle: 'Supplement Stack',
  pageSubtitle: 'Track what you take and see the scientific evidence.',
  pageClass: 'stack',
  nameField: 'supplement_name',
  keyFn: supplementKey,
  ratingPrefix: 'rating_',
  ratingCategory,
  autocompleteCategory: 'supplements',
  autocompletePlaceholder: 'Name (e.g. Vitamin D3)',
  scorecardKey: 'stack',
  hasToggleStopped: true,
  deleteConfirmMessage: 'Delete this supplement?',
  dataVersionScopes: ['supplements', 'stack'],
  markDataChangedScopes: ['supplements', 'stack', 'scorecard', 'sources'],
  insightCategory: 'insight_supplement',
  insightType: 'supplement',
  insightLabel: 'Stack Review',
  insightHint: 'Generate an AI-powered review of your stack — interactions, medication checks, and evidence quality.',
  insightViewIcon: 'stack',
  insightViewTitle: 'Supplement Stack Review',
  insightMeta: (r) => [
    r.insights?.interactions?.length > 0 && {
      key: 'interactions',
      icon: getCategory('interaction').icon,
      category: 'interaction',
      content: `${r.insights.interactions.length} interaction${r.insights.interactions.length !== 1 ? 's' : ''}`,
    },
    r.insights?.medication_flags?.length > 0 && {
      key: 'medication-flags',
      icon: getCategory('medication_flag').icon,
      category: 'medication_flag',
      tone: 'warning',
      content: `${r.insights.medication_flags.length} medication flag${r.insights.medication_flags.length !== 1 ? 's' : ''}`,
    },
  ].filter(Boolean),
  reportCategory: 'report_supplement',
  reportType: 'supplement_report',
  reportLabel: 'Supplement Report',
  reportHint: 'Per-supplement effectiveness analysis — cross-references research with your health metrics.',
  protocolCategory: 'insight_stack_protocol',
  protocolType: 'stack_protocol',
  protocolLabel: 'Stack Protocol',
  protocolHint: 'Daily supplement routine optimised for timing, absorption, and least-effort compliance.',
  defaultForm: buildTrackedFormDefaults('supplement_name', [...PRODUCT_FIELD_KEYS, 'delivery_format', 'notes'], {
    form: { placeholder: 'Form (e.g. MK-7, glycinate)' },
  }),
  formToPayload: (form) => trackedFormToPayload('supplement_name', form, [...PRODUCT_FIELD_KEYS, 'delivery_format', 'notes']),
  itemToForm: (s) => trackedItemToForm('supplement_name', s, [...PRODUCT_FIELD_KEYS, 'delivery_format', 'notes']),
  renderFormFields: ({ form, setForm }) => renderTrackedFields({
    form,
    setForm,
    fieldKeys: [...PRODUCT_FIELD_KEYS, 'delivery_format'],
    overrides: { form: { placeholder: 'Form (e.g. MK-7, glycinate)' } },
  }),
  renderHeaderCard: ({ card }) => (
    card?.active_count > 0 ? (
      <Tile width="half" height="tall" category="body" className="supp-card">
        <div className="stack-gauge-wrap">
          <HealthGauge
            title="Stack Evidence Score"
            titleIcon={getCategory('stack').icon}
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
  renderItemMeta: (s) => (
    <>
      <span className="supp-dose">
        {[s.brand, s.form, s.delivery_format, s.dose_mg ? `${s.dose_mg}mg` : '', s.frequency].filter(Boolean).join(' · ')}
      </span>
      {s.supply?.status && s.supply.status !== 'unknown' && (
        <SignalBadge tone={supplyTone(s.supply.status)} icon={Package}>
          {supplyLabel(s.supply, s.quantity)}
        </SignalBadge>
      )}
      {s.supply?.status === 'unknown' && supplyLabel(s.supply, s.quantity) && (
        <SignalBadge tone="meta" icon={Package}>
          {supplyLabel(s.supply, s.quantity)}
        </SignalBadge>
      )}
      {s.stopped_at && <SignalBadge tone="danger" variant="status" size="sm">Stopped {new Date(s.stopped_at).toLocaleDateString()}</SignalBadge>}
    </>
  ),
}

export default function Stack({ embedded, scorecard }) {
  return <TrackedItemPage domain={domain} embedded={embedded} scorecard={scorecard} />
}
