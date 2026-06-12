import { TriangleAlert } from 'lucide-react'
import HealthGauge from '../design-language/HealthGauge'
import { getCategory } from '../design-language/theme'

export default function ScorecardCard({ kind, data, expanded }) {
  if (!data) return null

  const meta = getCategory('scorecard_' + kind)

  let sublabel
  if (kind === 'vitals') {
    sublabel = data.contributors > 0 ? `${data.contributors} active metrics` : 'No data'
  } else if (kind === 'labs') {
    sublabel = data.marker_count > 0
      ? `${data.marker_count} markers · ${data.flagged_count} flagged`
      : 'No labs yet'
  } else if (kind === 'stack') {
    sublabel = data.active_count > 0
      ? `${data.active_count} active · ${data.researched_count} researched`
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
          <div className="hometer-pill-row">
            {data.panels.map((p) => (
              <span key={p.panel} className={`hometer-pill ${p.flagged_count > 0 ? 'has-flagged' : ''}`}>
                {getCategory(p.panel).label}
                <strong> {Math.round(p.score)}%</strong>
                {p.flagged_count > 0 && <em> · {p.flagged_count} <TriangleAlert size={12} style={{ display: 'inline', verticalAlign: '-2px' }} /></em>}
              </span>
            ))}
          </div>
        </div>
      )}
      {expanded && kind === 'stack' && data.supplements?.length > 0 && (
        <div className="hometer-detail-section">
          <h5>By supplement</h5>
          <div className="hometer-pill-row">
            {data.supplements.map((s) => (
              <span key={s.name} className={`hometer-pill rating-${(s.scientific_rating || 'unknown').toLowerCase()}`} data-source={s.rating_source || undefined}>
                {s.name}
                {s.scientific_rating && <strong> · {s.scientific_rating}</strong>}
                {s.scientific_rating && s.rating_source && (
                  <span className={`hometer-pill-source rating-source-${s.rating_source}`}>
                    {s.rating_source === 'research' ? '✓' : '~'}
                  </span>
                )}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
