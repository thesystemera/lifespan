export const METRIC_LABELS = {
  heart_rate_daily: 'Heart Rate', heart_rate: 'Heart Rate', resting_heart_rate: 'Resting HR',
  sleep_daily: 'Sleep', sleep: 'Sleep', sleep_stage: 'Sleep Stages',
  stress_daily: 'Stress', stress: 'Stress',
  steps_daily: 'Steps', steps: 'Steps', pedometer: 'Pedometer',
  calories_daily: 'Calories', distance: 'Distance', floors_daily: 'Floors', elevation_gained: 'Elevation',
  activity_summary: 'Activity', exercise: 'Exercise',
  blood_pressure: 'Blood Pressure', oxygen_saturation: 'Blood Oxygen',
  weight: 'Weight', height: 'Height', hrv: 'HRV', vo2_max: 'VO2 Max', recovery_hr: 'HR Recovery',
  skin_temperature: 'Skin Temp', respiratory_rate: 'Respiratory Rate',
  bmi: 'BMI', body_fat_percentage: 'Body Fat %',
  skeletal_muscle_mass: 'Skeletal Muscle', body_water: 'Body Water',
  bmr: 'BMR', visceral_fat: 'Visceral Fat', vitality_daily: 'Vitality', movement_daily: 'Movement',
  hemoglobin: 'Hemoglobin', hba1c: 'HbA1c',
  ldl_cholesterol: 'LDL', hdl_cholesterol: 'HDL',
  total_cholesterol: 'Total Cholesterol', triglycerides: 'Triglycerides',
  glucose: 'Glucose', tsh: 'TSH', free_t4: 'Free T4', free_t3: 'Free T3',
  vitamin_d: 'Vitamin D', vitamin_b12: 'Vitamin B12', ferritin: 'Ferritin',
  crp: 'CRP', hs_crp: 'hs-CRP',
  alt: 'ALT', ast: 'AST', creatinine: 'Creatinine', egfr: 'eGFR',
}

export const METRIC_CATEGORIES = {
  activity: ['steps_daily', 'steps', 'pedometer', 'activity_summary', 'exercise', 'calories_daily', 'distance', 'floors_daily', 'elevation_gained', 'movement_daily', 'vitality_daily'],
  sleep: ['sleep_daily', 'sleep', 'sleep_stage'],
  heart: ['heart_rate_daily', 'heart_rate', 'resting_heart_rate', 'hrv', 'blood_pressure', 'stress_daily', 'stress', 'vo2_max', 'recovery_hr'],
  body: ['weight', 'height', 'bmi', 'body_fat_percentage', 'skeletal_muscle_mass', 'body_water', 'bmr', 'visceral_fat', 'skin_temperature', 'respiratory_rate', 'oxygen_saturation'],
}

export const MULTI_LINE_CONFIG = {
  blood_pressure: [
    { key: 'systolic', series_key: 'bp_systolic', color: '#ef4444', name: 'Systolic' },
    { key: 'diastolic', series_key: 'bp_diastolic', color: '#3b82f6', name: 'Diastolic' },
  ],
  heart_rate_daily: [
    { key: 'avg', series_key: 'hr_avg', color: '#38bdf8', name: 'Avg' },
    { key: 'min', series_key: 'hr_min', color: '#22c55e', name: 'Min' },
    { key: 'max', series_key: 'hr_max', color: '#ef4444', name: 'Max' },
    { key: 'resting', series_key: 'hr_resting', color: '#a855f7', name: 'Resting' },
  ],
  sleep_daily: [
    { key: 'deep_minutes', series_key: 'sleep_deep', color: '#3b82f6', name: 'Deep' },
    { key: 'light_minutes', series_key: 'sleep_light', color: '#22c55e', name: 'Light' },
    { key: 'rem_minutes', series_key: 'sleep_rem', color: '#a855f7', name: 'REM' },
    { key: 'awake_minutes', series_key: 'sleep_awake', color: '#f59e0b', name: 'Awake' },
  ],
  stress_daily: [
    { key: 'avg', series_key: 'stress_avg', color: '#38bdf8', name: 'Avg' },
    { key: 'max', series_key: 'stress_max', color: '#ef4444', name: 'Max' },
  ],
  sleep: [
    { key: 'score', series_key: 'sleep_score', color: '#a855f7', name: 'Score' },
    { key: 'efficiency', series_key: 'sleep_efficiency', color: '#22c55e', name: 'Efficiency %' },
  ],
  activity_summary: [
    { key: 'calories', series_key: 'exercise_calories', color: '#f59e0b', name: 'Calories' },
    { key: 'active_time_minutes', series_key: 'active_minutes', color: '#38bdf8', name: 'Active Min' },
  ],
  exercise: [
    { key: 'duration_minutes', series_key: 'exercise_duration', color: '#38bdf8', name: 'Duration' },
    { key: 'calories', series_key: 'exercise_calories', color: '#f59e0b', name: 'Calories' },
  ],
}

export const FLAG_RANK = { critical: 0, high: 1, low: 2, normal: 3 }

export function getMetricCategory(type, source) {
  if (source === 'lab_document') return 'labs'
  for (const [cat, types] of Object.entries(METRIC_CATEGORIES)) {
    if (types.includes(type)) return cat
  }
  return 'other'
}

export function getDisplayName(type) {
  return METRIC_LABELS[type] || type.replace(/_/g, ' ')
}

function numericFromParsed(metric, key) {
  const pv = metric.record_metadata?.parsed_value
  if (!pv || typeof pv !== 'object') return null
  const value = pv[key]
  return typeof value === 'number' && !isNaN(value) ? value : null
}

function sleepTotalMinutes(metric) {
  const pv = metric.record_metadata?.parsed_value
  if (!pv || typeof pv !== 'object') return null
  const staged = ['deep_minutes', 'light_minutes', 'rem_minutes', 'awake_minutes']
    .reduce((sum, key) => sum + (typeof pv[key] === 'number' ? pv[key] : 0), 0)
  if (staged > 0) return staged
  return numericFromParsed(metric, 'duration_minutes')
}

const DISPLAY_SPECS = {
  sleep_daily: { compute: sleepTotalMinutes, unit: 'minutes' },
  sleep: { key: 'score', unit: 'score', normComparable: false },
  steps_daily: { key: 'total_steps', unit: 'steps' },
  activity_summary: { key: 'active_time_minutes', unit: 'minutes' },
  calories_daily: { key: 'total', unit: 'kcal' },
  floors_daily: { unit: 'floors' },
  distance: { unit: 'm' },
  elevation_gained: { unit: 'm' },
  blood_pressure: { key: 'systolic', unit: 'mmHg', normSeriesKey: 'systolic' },
  body_water: { unit: 'L', normComparable: false },
  bmr: { unit: 'kcal' },
}

export function getDisplayValue(metric) {
  const spec = DISPLAY_SPECS[metric.metric_type]
  if (spec) {
    const computed = spec.compute ? spec.compute(metric) : null
    const parsed = spec.key ? numericFromParsed(metric, spec.key) : null
    const fallback = Number(metric.value)
    const value = computed ?? parsed ?? fallback
    if (!isNaN(value)) {
      return {
        value,
        unit: spec.unit || metric.unit,
        detail: metric.record_metadata?.parsed_value,
        normComparable: spec.normComparable !== false,
        normSeriesKey: spec.normSeriesKey,
      }
    }
  }

  const val = Number(metric.value)
  if (val !== 0 || !metric.record_metadata?.parsed_value) {
    return { value: val, unit: metric.unit, normComparable: true }
  }
  const pv = metric.record_metadata.parsed_value
  if (typeof pv === 'object' && pv !== null) {
    const priority = ['value', 'avg', 'total', 'total_steps', 'score', 'systolic', 'duration_minutes', 'calories', 'active_time_minutes', 'efficiency']
    for (const key of priority) {
      if (typeof pv[key] === 'number') return { value: pv[key], unit: metric.unit, detail: pv, normComparable: true }
    }
    const firstNum = Object.values(pv).find((v) => typeof v === 'number')
    if (firstNum != null) return { value: firstNum, unit: metric.unit, detail: pv, normComparable: true }
  }
  return { value: val, unit: metric.unit, normComparable: true }
}

function hasUsableNormValues(norm) {
  if (!norm || !norm.percentiles || !norm.optimal_range || norm.optimal_range.toLowerCase?.() === 'n/a') return false
  const vals = Object.values(norm.percentiles).filter((v) => typeof v === 'number' && !isNaN(v))
  return vals.length > 0 && vals.some((v) => v !== 0)
}

export function isNormComparable(display, norm) {
  if (!display?.normComparable || !hasUsableNormValues(norm)) return false
  return true
}

export function getComparableNorm(metricType, display, norms) {
  const norm = norms?.[metricType]
  return isNormComparable(display, norm) ? norm : null
}

export function computeTrend(history) {
  if (history.length < 2) return null
  const latest = history[history.length - 1].value
  const previous = history.length >= 8 ? history[history.length - 8].value : history[0].value
  if (!previous || previous === 0) return null
  const change = ((latest - previous) / Math.abs(previous)) * 100
  if (Math.abs(change) < 2) return { direction: 'stable', change, label: 'Stable' }
  return { direction: change > 0 ? 'up' : 'down', change, label: change > 0 ? 'Up' : 'Down' }
}

export function collectNumericKeys(data) {
  const keys = new Set()
  for (let i = 0; i < data.length; i++) {
    const d = data[i]
    for (const k in d) {
      if (typeof d[k] === 'number' && !isNaN(d[k])) keys.add(k)
    }
  }
  return [...keys]
}

export function smoothSMA(data, keys, window) {
  if (window <= 1 || data.length < window) return data
  const k = keys && keys.length ? keys : collectNumericKeys(data)
  return data.map((point, i) => {
    const start = Math.max(0, i - window + 1)
    const slice = data.slice(start, i + 1)
    const smoothed = { ...point }
    k.forEach((key) => {
      const vals = slice.map((d) => d[key]).filter((v) => v != null && !isNaN(v))
      if (vals.length > 0) smoothed[key] = vals.reduce((a, b) => a + b, 0) / vals.length
    })
    return smoothed
  })
}

export function fmtAxisNumber(v) {
  if (v == null || isNaN(v)) return ''
  const abs = Math.abs(v)
  if (abs >= 1e6) return `${(v / 1e6).toFixed(1).replace(/\.0$/, '')}M`
  if (abs >= 10000) return `${Math.round(v / 1000)}k`
  if (abs >= 1000) return `${(v / 1000).toFixed(1).replace(/\.0$/, '')}k`
  if (Number.isInteger(v)) return String(v)
  if (abs >= 10) return v.toFixed(0)
  return v.toFixed(1)
}

const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export function fmtChartDate(d) {
  if (!d) return ''
  const s = String(d)
  let mo, da
  const iso = s.match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (iso) { mo = iso[2]; da = iso[3] }
  else {
    const dmy = s.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})/)
    if (dmy) { mo = dmy[2]; da = dmy[1] }
  }
  if (!mo) return s
  const m = MONTH_SHORT[parseInt(mo, 10) - 1] || mo
  return `${parseInt(da, 10)} ${m}`
}

export function niceXTicks(data, count = 6) {
  if (!data || data.length <= count) return undefined
  return Math.max(1, Math.floor((data.length - 1) / (count - 1)))
}

function niceStep(rawStep) {
  if (!rawStep || rawStep <= 0 || !isFinite(rawStep)) return 1
  const mag = Math.pow(10, Math.floor(Math.log10(rawStep)))
  const norm = rawStep / mag
  if (norm <= 1) return mag
  if (norm <= 2) return 2 * mag
  if (norm <= 2.5) return 2.5 * mag
  if (norm <= 5) return 5 * mag
  return 10 * mag
}

export function niceDomain([min, max], count = 5) {
  if (typeof min !== 'number' || typeof max !== 'number' || isNaN(min) || isNaN(max)) return [min, max]
  if (min === max) {
    if (min === 0) return [0, 1]
    const pad = Math.abs(min) * 0.1
    min -= pad
    max += pad
  }
  const step = niceStep((max - min) / Math.max(1, count - 1))
  let lo = Math.floor(min / step) * step
  let hi = Math.ceil(max / step) * step
  if (min >= 0) lo = Math.max(0, lo)
  if (lo === hi) hi = lo + step
  return [lo, hi]
}

export function niceTicks(domain, count = 5) {
  if (!Array.isArray(domain) || typeof domain[0] !== 'number' || typeof domain[1] !== 'number') return undefined
  const [lo, hi] = domain
  const step = niceStep((hi - lo) / Math.max(1, count - 1))
  const ticks = []
  const start = Math.ceil(lo / step) * step
  for (let v = start; v <= hi + step * 0.25; v += step) {
    const rounded = Math.abs(v) < 1e-9 ? 0 : Number(v.toFixed(6))
    ticks.push(rounded)
    if (ticks.length > 8) break
  }
  return ticks.length >= 2 ? ticks : undefined
}

export function getDomain(data, keys, metricType) {
  const vals = []
  data.forEach((d) => keys.forEach((k) => {
    if (d[k] != null && !isNaN(d[k])) vals.push(d[k])
  }))
  if (vals.length === 0) return [0, 'auto']
  let min = Math.min(...vals)
  let max = Math.max(...vals)
  const pad = Math.max((max - min) * 0.12, 1)

  if (metricType === 'oxygen_saturation') {
    min = Math.max(85, min - 1); max = Math.min(100, max + 0.5)
  } else if (metricType === 'blood_pressure') {
    min = Math.max(40, min - 10); max = max + 10
  } else if (metricType.startsWith('heart_rate')) {
    min = Math.max(30, min - 5); max = max + 5
  } else if (metricType.startsWith('stress')) {
    min = Math.max(0, min - 5); max = Math.min(100, max + 5)
  } else if (metricType.startsWith('sleep') || metricType === 'sleep') {
    min = Math.max(0, min - pad); max = max + pad
  } else if (metricType.startsWith('skin_temperature') || metricType.startsWith('respiratory')) {
    min = min - pad; max = max + pad
  } else {
    min = Math.max(0, min - pad); max = max + pad
  }
  return [min, max]
}

export function formatDetailValue(k, v) {
  if (typeof v !== 'number') return { label: k.replace(/_/g, ' '), value: String(v) }
  if (k.includes('minutes') && v > 60) return { label: k.replace(/_/g, ' '), value: `${(v / 60).toFixed(1)}h` }
  if (k.includes('distance') && v > 1000) return { label: k.replace(/_/g, ' '), value: `${(v / 1000).toFixed(1)} km` }
  if (Number.isInteger(v)) return { label: k.replace(/_/g, ' '), value: v.toLocaleString() }
  return { label: k.replace(/_/g, ' '), value: v.toFixed(1) }
}
