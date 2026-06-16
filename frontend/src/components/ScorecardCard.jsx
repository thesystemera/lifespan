import { TriangleAlert } from 'lucide-react'
import HealthGauge from '../design-language/HealthGauge'
import MetaStrip from '../design-language/MetaStrip'
import { getCategory } from '../design-language/theme'

export default function ScorecardCard({ kind, data, expanded }) {
  if (!data) return null

  const meta = getCategory('scorecard_' + kind)

  let sublabel
  if (kind === 'vitals') {
    sublabel = data.contributors > 0 ? `${data.contributors} active metrics` : 'No data'
  } else if (kind === 'labs') {
    sublabel = data.marker_count > 0
      ? `${data.marker_count} markers - ${data.flagged_count} flagged`
      : 'No labs yet'
  } else if (kind === 'stack') {
    sublabel = data.active_count > 0
      ? `${data.active_count} active - ${data.researched_count} researched`
      : 'No supplements'
  }

  return (
    <div className={`hometer ${expanded ? 'expanded' : ''}`}>
      <HealthGauge
        title={meta.label}
        titleIcon={meta.icon}
        pct={data.score}
        label={data.label || ''}
        sublabel={sublabel}
        size={expanded ? 'large' : 'small'}
        confidence={kind === 'stack' ? data.confidence : undefined}
      />
      {expanded && kind === 'labs' && data.panels?.length > 0 && (
        <div className="hometer-detail-section">
          <h5>By panel</h5>
          <MetaStrip
            items={data.panels.map((p) => ({
              key: p.panel,
              category: p.panel,
              tone: p.flagged_count > 0 ? 'danger' : 'meta',
              icon: p.flagged_count > 0 ? TriangleAlert : undefined,
              content: `${getCategory(p.panel).label} ${Math.round(p.score)}%${p.flagged_count > 0 ? ` - ${p.flagged_count} flagged` : ''}`,
            }))}
          />
        </div>
      )}
      {expanded && kind === 'stack' && data.supplements?.length > 0 && (
        <div className="hometer-detail-section">
          <h5>By supplement</h5>
          <MetaStrip
            items={data.supplements.map((s) => ({
              key: s.name,
              category: s.scientific_rating ? `rating_${s.scientific_rating.toLowerCase()}` : 'rating_unresearched',
              source: s.rating_source || '',
              content: `${s.name}${s.scientific_rating ? ` - ${s.scientific_rating}` : ''}`,
            }))}
          />
        </div>
      )}
    </div>
  )
}
