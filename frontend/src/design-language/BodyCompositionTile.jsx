import { useMemo } from 'react'
import { Ruler, Droplets, Zap, Activity } from 'lucide-react'
import { CompositionBar } from './CompositionBar'
import { createCSSInjector } from './theme'

const CSS = `

.body-comp{display:flex;flex-direction:column;min-height:100%}
.body-comp .tile-header h4{display:inline-flex;align-items:center;gap:.35rem}
.body-comp-main{display:flex;flex-direction:column;gap:.65rem;padding:.55rem 1rem .85rem}
.body-comp-hero{display:flex;align-items:flex-end;justify-content:space-between;gap:.85rem}
.body-comp-hero .bc-weight{display:flex;flex-direction:column;gap:.05rem;flex:0 0 auto}
.body-comp-hero .bc-weight-num{font-size:1.85rem;font-weight:750;color:var(--text);line-height:1;font-variant-numeric:tabular-nums}
.body-comp-hero .bc-weight-unit{font-size:.72rem;color:var(--text-muted);text-transform:uppercase;letter-spacing:.04em;margin-left:.2rem}
.body-comp-chips{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:.35rem}
.bc-chip{display:inline-flex;align-items:center;gap:.3rem;padding:.22rem .5rem;border-radius:999px;font-size:.7rem;font-weight:650;font-variant-numeric:tabular-nums;border:1px solid transparent;white-space:nowrap}
.bc-chip.bc-ok{background:rgba(34,197,94,.12);color:#22c55e;border-color:rgba(34,197,94,.25)}
.bc-chip.bc-warn{background:rgba(245,158,11,.12);color:#f59e0b;border-color:rgba(245,158,11,.25)}
.bc-chip.bc-high{background:rgba(239,68,68,.12);color:#ef4444;border-color:rgba(239,68,68,.25)}
.bc-chip.bc-neutral{background:rgba(255,255,255,.06);color:var(--text-secondary);border-color:var(--border)}
.bc-chip svg{opacity:.7}
.bc-compact-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:.45rem}
.bc-compact-stat{min-width:0;padding:.45rem .5rem;border:1px solid color-mix(in srgb,var(--tile-color,#3b82f6) 16%,var(--border));border-radius:var(--radius-sm);background:rgba(0,0,0,.13)}
.bc-compact-label{display:block;font-size:.55rem;text-transform:uppercase;letter-spacing:.06em;color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bc-compact-val{display:block;margin-top:.15rem;font-size:.82rem;font-weight:750;color:var(--text);font-variant-numeric:tabular-nums;white-space:nowrap}
.bc-mini-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:.55rem}
.bc-mini-stat{display:flex;flex-direction:column;gap:.1rem;padding:.4rem .55rem;background:rgba(0,0,0,.15);border:1px solid var(--border);border-radius:var(--radius-sm)}
.bc-mini-stat-label{font-size:.55rem;text-transform:uppercase;letter-spacing:.06em;color:var(--text-muted);display:inline-flex;align-items:center;gap:.25rem}
.bc-mini-stat-val{font-size:.85rem;font-weight:700;color:var(--text);font-variant-numeric:tabular-nums}
.bc-mini-stat-sub{font-size:.6rem;color:var(--text-muted)}
@media(max-width:768px){.body-comp-main{padding:.5rem .65rem .65rem}.body-comp-hero{align-items:flex-start;flex-direction:column;gap:.45rem}.body-comp-chips{justify-content:flex-start}.bc-compact-grid{grid-template-columns:1fr}.bc-compact-stat:nth-child(n+2){display:none}}
`

const inject = createCSSInjector(CSS)

function bmiColor(bmi) {
  if (bmi == null) return 'bc-neutral'
  if (bmi < 18.5) return 'bc-warn'
  if (bmi < 25) return 'bc-ok'
  if (bmi < 30) return 'bc-warn'
  return 'bc-high'
}

function fmt(value, unit = '') {
  if (value == null) return '-'
  return `${typeof value === 'number' ? value.toFixed(1).replace(/\.0$/, '') : value}${unit}`

}

export default function BodyCompositionTile({ weight, bmi, bodyFat, muscle, bodyWater, bmr, visceralFat, height, isExpanded, viewSize, onClick }) {
  inject()
  const pv = weight?.record_metadata?.parsed_value
  const weightVal = weight?.value
  const bmiVal = bmi?.value ?? pv?.bmi
  const fatPct = bodyFat?.value ?? pv?.body_fat
  const muscleKg = muscle?.value ?? pv?.skeletal_muscle_mass ?? pv?.muscle_mass
  const waterL = bodyWater?.value ?? pv?.total_body_water
  const bmrVal = bmr?.value ?? pv?.basal_metabolic_rate
  const visceralVal = visceralFat?.value ?? pv?.visceral_fat_level
  const heightCm = height?.value ?? pv?.height

  const compSegments = useMemo(() => {
    if (!weightVal || weightVal <= 0) return null
    const segs = []
    const fatMass = fatPct != null ? (fatPct / 100) * weightVal : null
    const muscleMass = muscleKg ?? null
    const waterMass = waterL ?? null
    const accounted = (fatMass || 0) + (muscleMass || 0) + (waterMass || 0)
    if (fatMass && fatMass > 0) segs.push({ key: 'fat', label: 'Fat', value: fatMass, color: '#f59e0b' })
    if (muscleMass && muscleMass > 0) segs.push({ key: 'muscle', label: 'Muscle', value: muscleMass, color: '#ef4444' })
    if (waterMass && waterMass > 0) segs.push({ key: 'water', label: 'Water', value: waterMass, color: '#3b82f6' })
    const other = weightVal - accounted
    if (other > 0.5 && segs.length > 0) segs.push({ key: 'other', label: 'Other', value: Math.round(other * 10) / 10, color: '#6366f1' })
    return segs.length > 0 ? segs : null
  }, [weightVal, fatPct, muscleKg, waterL])

  const full = viewSize === 'full' || isExpanded
  const compactStats = [
    fatPct != null ? { label: 'Fat', value: `${fmt(fatPct)}%` } : null,
    muscleKg != null ? { label: 'Muscle', value: `${fmt(muscleKg)}kg` } : null,
    waterL != null ? { label: 'Water', value: `${fmt(waterL)}L` } : null,
  ].filter(Boolean)

  return (
    <div className="body-comp" onClick={onClick} style={{ cursor: onClick ? 'pointer' : undefined }}>
      <div className="tile-header">
        <h4><Activity size={16} /> Body Composition</h4>
      </div>
      <div className="body-comp-main">
        <div className="body-comp-hero">
          <div className="bc-weight">
            <span className="bc-weight-num">{weightVal != null ? fmt(weightVal) : '-'}<span className="bc-weight-unit">kg</span></span>
          </div>
          <div className="body-comp-chips">
            {bmiVal != null && <span className={`bc-chip ${bmiColor(bmiVal)}`}><Ruler size={12} />BMI {fmt(bmiVal)}</span>}
            {heightCm != null && <span className="bc-chip bc-neutral"><Ruler size={12} />{fmt(heightCm)}cm</span>}
          </div>
        </div>

        {compSegments && (
          <CompositionBar
            segments={compSegments}
            formatValue={(v) => `${fmt(v)}kg`}
            size={full ? 'lg' : 'md'}
            showLegend={full}
          />
        )}

        {!full && compactStats.length > 0 && (
          <div className="bc-compact-grid">
            {compactStats.map((stat) => (
              <div className="bc-compact-stat" key={stat.label}>
                <span className="bc-compact-label">{stat.label}</span>
                <span className="bc-compact-val">{stat.value}</span>
              </div>
            ))}
          </div>
        )}

        {full && (
          <div className="bc-mini-grid">
            {bmrVal != null && (
              <div className="bc-mini-stat">
                <span className="bc-mini-stat-label"><Zap size={10} /> BMR</span>
                <span className="bc-mini-stat-val">{Math.round(bmrVal)}<span className="bc-mini-stat-sub"> kcal</span></span>
              </div>
            )}
            {muscleKg != null && (
              <div className="bc-mini-stat">
                <span className="bc-mini-stat-label"><Activity size={10} /> Muscle</span>
                <span className="bc-mini-stat-val">{fmt(muscleKg)}<span className="bc-mini-stat-sub"> kg</span></span>
              </div>
            )}
            {waterL != null && (
              <div className="bc-mini-stat">
                <span className="bc-mini-stat-label"><Droplets size={10} /> Water</span>
                <span className="bc-mini-stat-val">{fmt(waterL)}<span className="bc-mini-stat-sub"> L</span></span>
              </div>
            )}
            {visceralVal != null && (
              <div className="bc-mini-stat">
                <span className="bc-mini-stat-label">Visceral fat</span>
                <span className="bc-mini-stat-val">{Math.round(visceralVal)}<span className="bc-mini-stat-sub"> level</span></span>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
