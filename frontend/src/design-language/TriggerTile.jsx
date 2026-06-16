import { memo } from 'react'
import { Loader, Sparkles } from 'lucide-react'
import { Tile } from './Tile'
import useTileHoverExpansion from '../hooks/useTileHoverExpansion'
import { getCategory, createCSSInjector } from './theme'
import { ANIM, DURATION, EASING, initMotion } from './motion'
import MetaStrip from './MetaStrip'
import SignalBadge from './SignalBadge'

const CSS = `
.tile.tile-trigger[data-category] {
  background:linear-gradient(145deg,color-mix(in srgb,var(--tile-color,#5eead4) 10%,rgba(18,25,45,.20)) 0%,color-mix(in srgb,var(--tile-color,#5eead4) 3%,rgba(12,18,35,.40)) 100%);
}
.tile.tile-trigger-empty[data-category] {
  border-style:dashed;
}
.trigger-empty{display:flex;flex-direction:column;align-items:center;text-align:center;padding:.5rem .5rem .25rem;gap:.4rem}
.trigger-empty-icon{opacity:.55;margin-bottom:.1rem}
.trigger-empty-label{font-size:.9rem;color:var(--text);font-weight:600}
.trigger-empty-hint{font-size:.73rem;color:var(--text-muted);line-height:1.45;max-width:200px}
.trigger-content{display:flex;flex-direction:column;gap:.25rem;min-height:0}
.trigger-header{display:flex;justify-content:space-between;align-items:flex-start;gap:.5rem}
.trigger-name{font-size:.85rem;color:var(--text);display:flex;align-items:center;gap:.35rem;font-weight:600}
.trigger-loading{display:flex;align-items:center;gap:.35rem;font-size:.76rem;color:var(--text-muted);padding:.2rem 0}
.trigger-body{display:flex;flex-direction:column;align-items:center;gap:.25rem;padding:.45rem 0 .3rem}
.trigger-body.trigger-body-expanded{flex-direction:row;align-items:flex-start;gap:.9rem;padding:.15rem 0 .1rem}
.trigger-gauge{display:flex;flex-direction:column;align-items:center;gap:.2rem;flex-shrink:0}
.trigger-detail{flex:1;min-width:0;display:flex;flex-direction:column;gap:.3rem}
.trigger-assessment{font-size:.8rem;font-weight:600;text-transform:uppercase;letter-spacing:.04em}
.trigger-report-icon{padding:.2rem 0;opacity:.5}
.trigger-date{font-size:.68rem;color:var(--text-muted)}
.trigger-summary{font-size:.82rem;color:var(--text);line-height:1.5}
.trigger-meta{display:flex;gap:.4rem;flex-wrap:wrap;align-items:center}
.trigger-progress{margin-top:.15rem;padding-top:.35rem;border-top:1px solid var(--border)}
.trigger-stage{font-size:.76rem;color:var(--accent);margin-bottom:.3rem;font-weight:500}
.trigger-tools{display:flex;flex-wrap:wrap;gap:.25rem;margin-bottom:.35rem}
.trigger-bar-wrap{height:3px;background:var(--border);border-radius:2px;overflow:hidden;margin-top:.3rem}
.trigger-bar-fill{height:100%;background:var(--accent);border-radius:2px;transition:width ${DURATION.slow}ms ease}
.trigger-bar-fill.indeterminate{width:25%;animation:${ANIM.triggerBar} 1.8s ease-in-out infinite;background:linear-gradient(90deg,transparent,var(--accent),transparent)}
.assessment-ring{flex-shrink:0}
.trigger-unavailable{opacity:.45}
.trigger-missing{font-size:.68rem;color:var(--text-muted);margin-top:.15rem;font-style:italic}
.trigger-cooldown{font-size:.68rem;color:var(--text-muted);margin-top:.1rem;font-style:italic}
@media (prefers-reduced-motion:reduce){.trigger-bar-fill,.trigger-bar-fill.indeterminate,.assessment-ring circle{animation:none;transition:none}}
`

const inject = createCSSInjector(CSS)

const STATUS_COLOR = {
  Excellent: 'var(--success)',
  Good: 'var(--success)',
  Moderate: 'var(--accent)',
  'Needs Review': 'var(--warning)',
  Strong: 'var(--success)',
  Stable: 'var(--accent)',
}

const ASSESSMENT_FILL = {
  Excellent: 0.95,
  Good: 0.78,
  Strong: 0.78,
  Moderate: 0.50,
  Stable: 0.50,
  'Needs Review': 0.22,
}

function fmtDate(d) {
  if (!d) return ''
  return new Date(d).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}

function AssessmentRing({ rating, size = 44, strokeWidth = 2.5 }) {
  const fill = ASSESSMENT_FILL[rating] || 0.5
  const color = STATUS_COLOR[rating] || 'var(--text-muted)'
  const radius = (size - strokeWidth) / 2
  const circumference = 2 * Math.PI * radius
  const dashOffset = circumference * (1 - fill)
  const center = size / 2

  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="assessment-ring">
      <circle cx={center} cy={center} r={radius} fill="none" stroke="var(--border)" strokeWidth={strokeWidth} />
      <circle
        cx={center} cy={center} r={radius}
        fill="none"
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        style={{
          stroke: color,
          strokeDasharray: circumference,
          strokeDashoffset: dashOffset,
          transition: `stroke-dashoffset ${DURATION.glacial}ms ${EASING.easeOut}, stroke ${DURATION.glacial}ms ${EASING.easeOut}`,
        }}
      />
    </svg>
  )
}

const DOMAIN_LABELS = {
  metrics: 'metrics data',
  supplements: 'supplements tracked',
  medications: 'medications tracked',
  diagnoses: 'diagnoses tracked',
  documents: 'documents',
  emails: 'emails',
}

const TriggerTile = memo(function TriggerTile({
  category, label, hint, latest, loading, job, onGenerate, onRemove, onView,
  getRating, getSummary, getMeta, noExpand: _noExpand, variant = 'cta', className = '',
  available = true, missing = [],
  cooldown = null,
  ...tileProps
}) {
  inject()
  initMotion()
  const hover = useTileHoverExpansion()
  const meta = getCategory(category)
  const displayLabel = label || meta.label
  const rating = latest && getRating ? getRating(latest) : null
  const summary = latest && getSummary ? getSummary(latest) : null
  const metaChips = latest && getMeta ? getMeta(latest) : null
  const metaItems = Array.isArray(metaChips)
    ? [
      latest?.created_at && { key: 'created', content: fmtDate(latest.created_at), tone: 'muted' },
      ...metaChips,
    ].filter(Boolean)
    : null
  const hasContent = !!(latest && (rating || summary))
  const isGenerating = loading && job
  const hasProgress = !!(job?.stage || (job?.tools?.length > 0))
  const isHovered = !_noExpand && hover.isHovered(category)
  const statusColor = rating ? (STATUS_COLOR[rating] || 'var(--text-muted)') : null
  const isExpandable = !_noExpand
  const cooldownBlocked = !!cooldown?.blocked
  const cooldownLastDate = cooldown?.last_generated_at ? fmtDate(cooldown.last_generated_at) : null
  const cooldownDaysRemaining = cooldown?.days_remaining || 0
  const generateLabel = cooldownBlocked ? 'Regenerate' : 'Generate'

  return (
    <Tile
      width={isHovered ? 'half' : (tileProps.width || 'quarter')}
      category={category}
      className={`tile-trigger${!hasContent && !loading ? ' tile-trigger-empty' : ''} ${className}`.trim()}
      watermark
      onRemove={latest && onRemove ? onRemove : undefined}
      onRefresh={latest && onGenerate ? onGenerate : undefined}
      refreshLabel={`Regenerate ${displayLabel}`}
      refreshTooltip={cooldownBlocked
        ? `Regenerate ${displayLabel} (cooldown active - ${cooldownDaysRemaining}d remaining)`
        : `Regenerate ${displayLabel}`}
      refreshLoading={loading}
      refreshDisabled={loading}
      onClick={() => { if (latest && onView) onView(latest) }}
      {...(isExpandable ? hover.getHoverProps(category) : {})}
      {...tileProps}
    >
      {!hasContent && !loading ? (
        <div className={`trigger-empty${!available ? ' trigger-unavailable' : ''}`}>
          <div className="trigger-empty-icon">
            <meta.icon size={28} />
          </div>
          <div className="trigger-empty-label">{displayLabel}</div>
          {hint && <div className="trigger-empty-hint">{hint}</div>}
          {!available ? (
            <div className="trigger-missing">
              Needs {missing.map((d) => DOMAIN_LABELS[d] || d).join(', ')}
            </div>
          ) : variant === 'cta' ? (
            <>
              <button
                className="btn-primary btn-small"
                onClick={(e) => { e.stopPropagation(); onGenerate() }}
                style={{ marginTop: '0.15rem' }}
              >
                <Sparkles size={13} /> {generateLabel}
              </button>
              {cooldownBlocked && cooldownLastDate && (
                <div className="trigger-cooldown">
                  Last run {cooldownLastDate} • {cooldownDaysRemaining}d cooldown
                </div>
              )}
            </>
          ) : null}
        </div>
      ) : (
        <div className="trigger-content">
          <div className="trigger-header">
            <strong className="trigger-name"><meta.icon size={14} /> {displayLabel}</strong>
          </div>

          {loading && !hasProgress && (
            <div className="trigger-loading"><Loader size={12} className="spinner-icon" /> Working...</div>
          )}

          {isGenerating && hasProgress && (
            <div className="trigger-progress">
              {job.stage && <div className="trigger-stage">{job.stage}</div>}
              {job.tools?.length > 0 && (
                <div className="trigger-tools">
                  {job.tools.map((t) => <span className="tool-chip-mono" key={t}>{t}</span>)}
                </div>
              )}
              <div className="trigger-bar-wrap">
                <div
                  className={`trigger-bar-fill${job.percent == null ? ' indeterminate' : ''}`}
                  style={job.percent != null ? { width: `${job.percent}%` } : undefined}
                />
              </div>
            </div>
          )}

          {!loading && (
            isHovered ? (
              <div className="trigger-body trigger-body-expanded">
                <div className="trigger-gauge">
                  {rating ? (
                    <>
                      <AssessmentRing rating={rating} size={56} strokeWidth={3} />
                      <span className="trigger-assessment" style={{ color: statusColor }}>{rating}</span>
                    </>
                  ) : (
                    <div className="trigger-report-icon">
                      <meta.icon size={34} />
                    </div>
                  )}
                </div>
                <div className="trigger-detail">
                  {summary && <p className="trigger-summary">{summary}</p>}
                  {(metaChips || latest?.created_at) && (
                    metaItems ? (
                      <MetaStrip className="trigger-meta" items={metaItems} size="sm" />
                    ) : (
                      <MetaStrip className="trigger-meta" size="sm">
                        {latest?.created_at && <SignalBadge tone="muted" size="sm">{fmtDate(latest.created_at)}</SignalBadge>}
                        {metaChips}
                      </MetaStrip>
                    )
                  )}
                </div>
              </div>
            ) : (
              <div className="trigger-body">
                {rating ? (
                  <>
                    <AssessmentRing rating={rating} size={48} strokeWidth={2.5} />
                    <span className="trigger-assessment" style={{ color: statusColor }}>{rating}</span>
                  </>
                ) : (
                  <div className="trigger-report-icon">
                    <meta.icon size={30} />
                  </div>
                )}
                {latest?.created_at && (
                  <span className="trigger-date">{fmtDate(latest.created_at)}</span>
                )}
              </div>
            )
          )}
        </div>
      )}
    </Tile>
  )
})

export default TriggerTile
