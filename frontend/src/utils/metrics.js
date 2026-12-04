export const METRIC_LABELS = {
  heart_rate_daily: 'Heart Rate', heart_rate: 'Heart Rate', resting_heart_rate: 'Resting HR',
  sleep_daily: 'Sleep', sleep: 'Sleep', sleep_stage: 'Sleep Stages',
  stress_daily: 'Stress', stress: 'Stress',
  steps_daily: 'Steps', steps: 'Steps', pedometer: 'Pedometer',
  calories_daily: 'Calories', distance: 'Distance', floors_daily: 'Floors', elevation_gained: 'Elevation',
  activity_summary: 'Activity', exercise: 'Exercise',
  blood_pressure: 'Blood Pressure', oxygen_saturation: 'Blood Oxygen',
  weight: 'Weight', height: 'Height', hrv: 'HRV', vo2_max: 'VO2 Max', recovery_hr: 'HR Recovery',
  skin_temperature: 'Skin Temp', body_temperature: 'Body Temp', respiratory_rate: 'Respiratory Rate',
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
  body: ['weight', 'height', 'bmi', 'body_fat_percentage', 'skeletal_muscle_mass', 'body_water', 'bmr', 'visceral_fat', 'skin_temperature', 'body_temperature', 'respiratory_rate', 'oxygen_saturation'],
}

export const CHART_SERIES_COLORS = {
  red: '#ef4444',
  blue: '#3b82f6',
  sky: '#38bdf8',
  green: '#22c55e',
  purple: '#a855f7',
  amber: '#f59e0b',
  indigo: '#6366f1',
}

export const MULTI_LINE_CONFIG = {
  blood_pressure: [
    { key: 'systolic', series_key: 'bp_systolic', color: CHART_SERIES_COLORS.red, name: 'Systolic' },
    { key: 'diastolic', series_key: 'bp_diastolic', color: CHART_SERIES_COLORS.blue, name: 'Diastolic' },
  ],
  heart_rate_daily: [
    { key: 'avg', series_key: 'hr_avg', color: CHART_SERIES_COLORS.sky, name: 'Avg' },
    { key: 'min', series_key: 'hr_min', color: CHART_SERIES_COLORS.green, name: 'Min' },
    { key: 'max', series_key: 'hr_max', color: CHART_SERIES_COLORS.red, name: 'Max' },
    { key: 'resting', series_key: 'hr_resting', color: CHART_SERIES_COLORS.purple, name: 'Resting' },
  ],
  sleep_daily: [
    { key: 'deep_minutes', series_key: 'sleep_deep', color: CHART_SERIES_COLORS.blue, name: 'Deep' },
    { key: 'light_minutes', series_key: 'sleep_light', color: CHART_SERIES_COLORS.green, name: 'Light' },
    { key: 'rem_minutes', series_key: 'sleep_rem', color: CHART_SERIES_COLORS.purple, name: 'REM' },
    { key: 'awake_minutes', series_key: 'sleep_awake', color: CHART_SERIES_COLORS.amber, name: 'Awake' },
  ],
  stress_daily: [
    { key: 'avg', series_key: 'stress_avg', color: CHART_SERIES_COLORS.sky, name: 'Avg' },
    { key: 'max', series_key: 'stress_max', color: CHART_SERIES_COLORS.red, name: 'Max' },
  ],
  sleep: [
    { key: 'score', series_key: 'sleep_score', color: CHART_SERIES_COLORS.purple, name: 'Score' },
    { key: 'efficiency', series_key: 'sleep_efficiency', color: CHART_SERIES_COLORS.green, name: 'Efficiency %' },
  ],
  activity_summary: [
    { key: 'calories', series_key: 'exercise_calories', color: CHART_SERIES_COLORS.amber, name: 'Calories' },
    { key: 'active_time_minutes', series_key: 'active_minutes', color: CHART_SERIES_COLORS.sky, name: 'Active Min' },
  ],
  exercise: [
    { key: 'duration_minutes', series_key: 'exercise_duration', color: CHART_SERIES_COLORS.sky, name: 'Duration' },
    { key: 'calories', series_key: 'exercise_calories', color: CHART_SERIES_COLORS.amber, name: 'Calories' },
  ],
  steps_daily: [
    { key: 'total_steps', series_key: 'steps', color: CHART_SERIES_COLORS.sky, name: 'Steps' },
    { key: 'total_distance_m', series_key: 'distance_m', color: CHART_SERIES_COLORS.green, name: 'Distance (m)' },
    { key: 'total_calories', series_key: 'active_calories', color: CHART_SERIES_COLORS.amber, name: 'Active kcal' },
  ],
  calories_daily: [
    { key: 'total', series_key: 'calories_total', color: CHART_SERIES_COLORS.red, name: 'Total' },
    { key: 'active', series_key: 'calories_active', color: CHART_SERIES_COLORS.amber, name: 'Active' },
    { key: 'rest', series_key: 'calories_rest', color: CHART_SERIES_COLORS.indigo, name: 'Resting' },
  ],
  movement_daily: [
    { key: 'active_minutes', series_key: 'movement_active_minutes', color: CHART_SERIES_COLORS.sky, name: 'Active Min' },
    { key: 'avg_intensity', series_key: 'movement_intensity', color: CHART_SERIES_COLORS.purple, name: 'Intensity' },
  ],
}

export const FLAG_RANK = { critical: 0, high: 1, low: 2, normal: 3 }

export function getMetricCategory(type, source) {
  for (const [cat, types] of Object.entries(METRIC_CATEGORIES)) {
    if (types.includes(type)) return cat
  }
  return source === 'lab_document' ? 'labs' : 'other'
}

export function getLabPanel(metric) {
  return metric?.record_metadata?.panel || 'labs'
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
  const staged = ['deep_minutes', 'light_minutes', 'rem_minutes', 'awake_minutes', 'sleeping_minutes']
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

export function formatDetailValue(k, v) {
  if (typeof v !== 'number') return { label: k.replace(/_/g, ' '), value: String(v) }
  if (k.includes('minutes') && v > 60) return { label: k.replace(/_/g, ' '), value: `${(v / 60).toFixed(1)}h` }
  if (k.includes('distance') && v > 1000) return { label: k.replace(/_/g, ' '), value: `${(v / 1000).toFixed(1)} km` }
  if (Number.isInteger(v)) return { label: k.replace(/_/g, ' '), value: v.toLocaleString() }
  return { label: k.replace(/_/g, ' '), value: v.toFixed(1) }
}
