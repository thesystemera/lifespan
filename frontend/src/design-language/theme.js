import {
  Pill, Heart, Activity, Moon, Sparkles, FileText, ClipboardList, Plug,
  ChartNoAxesColumnIncreasing, FlaskConical, Scale, Brain, Droplets,
  Syringe, Zap, Candy, Dna, Flame, Bandage, HeartPulse, TestTubes, Gem,
  Calendar, NotepadText, Hospital, Mail, Watch, CircleCheckBig, CircleMinus,
  TriangleAlert, Circle, CircleHelp, FolderOpen, SearchCheck, Stethoscope,
  CalendarCheck, UserRound, PillBottle, FileImage, FileSpreadsheet,
  FileType, FileJson, FileCode, FileArchive, Paperclip, CircleAlert,
  Microscope, Archive, Link, Database, ShoppingCart, BookmarkPlus,
  Wrench, Shield, RefreshCw, HardDrive, FileSearch, Trash2, Plus, Pencil, MessageSquare,
} from 'lucide-react'

import Lungs from './icons/Lungs'
import Liver from './icons/Liver'
import Kidney from './icons/Kidney'
import Thyroid from './icons/Thyroid'
import XRay from './icons/XRay'
import Ring from './icons/Ring'
import Meditation from './icons/Meditation'

const ICONS = {
  Activity, Archive, Bandage, Brain, Calendar, CalendarCheck, Candy,
  ChartNoAxesColumnIncreasing, Circle, CircleAlert, CircleCheckBig, CircleHelp,
  CircleMinus, ClipboardList, Database, Dna, Droplets, FileArchive, FileCode,
  FileImage, FileJson, FileSpreadsheet, FileText, FileType, Flame, FlaskConical,
  FolderOpen, Gem, Heart, HeartPulse, Hospital, Link, Mail, Microscope, Moon,
  NotepadText, Paperclip, Pill, PillBottle, Plug, Scale, SearchCheck,
  ShoppingCart, BookmarkPlus, Sparkles, Stethoscope, Syringe, TestTubes, TriangleAlert, UserRound, Watch,
  Wrench, Shield, RefreshCw, HardDrive, FileSearch, Trash2, Plus, Pencil, MessageSquare,
  Zap, Kidney, Liver, Lungs, Meditation, Ring, Thyroid, XRay,
}

export function getIconComponent(name, fallback = FolderOpen) {
  return ICONS[name] || fallback
}

export const CHART = {
  gridStroke: '#334155',
  tickFill: '#94a3b8',
  tooltipBg: '#1e293b',
  tooltipBorder: '1px solid #334155',
  tooltipRadius: '8px',
}

export const CHART_MARGIN = { top: 12, right: 12, bottom: 8, left: 8 }

export const CHART_TICK = { fontSize: 11, fill: CHART.tickFill, fontWeight: 600 }

export const CHART_TOOLTIP_STYLE = {
  background: CHART.tooltipBg,
  border: CHART.tooltipBorder,
  borderRadius: CHART.tooltipRadius,
  fontSize: '.75rem',
}

export const SLEEP_COLORS = { deep: '#1e40af', light: '#60a5fa', rem: '#06b6d4', awake: '#f59e0b' }

export const HR_COLORS = { resting: '#a855f7', avg: '#38bdf8', max: '#ef4444', min: '#22c55e' }

export const VITALITY_COLORS = { activity: '#f59e0b', sleep: '#3b82f6', shr: '#06b6d4', shrv: '#a855f7' }

export const CORRELATION_COLORS = { score: '#ffffff', anomaly: '#c084fc' }

export const BODY_COMP_COLORS = { fat: '#f59e0b', muscle: '#ef4444', water: '#3b82f6', other: '#6366f1' }

export const NORM_COLORS = {
  populationFill: '#f59e0b',
  populationLine: '#fbbf24',
  optimalFill: '#22c55e',
  optimalLine: '#4ade80',
  optimalLegend: '#86efac',
}

export const VALENCE_COLORS = {
  positive: '#34d399',
  negative: '#f472b6',
  mixed: '#fbbf24',
  neutral: '#60a5fa',
}

export const SMOOTH_OPTIONS = [
  { label: 'Daily', value: 1 },
  { label: '7-day', value: 7 },
  { label: '14-day', value: 14 },
  { label: '30-day', value: 30 },
]

export const DATE_RANGE_OPTIONS = [
  { label: '7 days', value: 7 },
  { label: '30 days', value: 30 },
  { label: '90 days', value: 90 },
  { label: '6 months', value: 180 },
  { label: '1 year', value: 365 },
  { label: '2 years', value: 730 },
  { label: 'All', value: 3650 },
]

const DATE_LABELS = Object.fromEntries(DATE_RANGE_OPTIONS.map(o => [o.value, o.label.toLowerCase()]))

export function dateRangeLabel(days) {
  if (days in DATE_LABELS) return DATE_LABELS[days]
  if (!days || days <= 0) return 'all time'
  if (days >= 3650) return 'all time'
  return `last ${days} days`
}

export const DROPZONE_ACCEPT = {
  'application/pdf': ['.pdf'],
  'image/*': ['.png', '.jpg', '.jpeg'],
  'text/plain': ['.txt'],
  'text/csv': ['.csv'],
  'application/zip': ['.zip'],
  'application/x-zip-compressed': ['.zip'],
  'application/x-sqlite3': ['.db', '.sqlite', '.sqlite3'],
}

export const FILE_ICON = {
  pdf:  { icon: FileText,        label: 'PDF',  color: '#ef4444' },
  png:  { icon: FileImage,       label: 'PNG',  color: '#22c55e' },
  jpg:  { icon: FileImage,       label: 'JPG',  color: '#f59e0b' },
  jpeg: { icon: FileImage,       label: 'JPEG', color: '#f59e0b' },
  gif:  { icon: FileImage,       label: 'GIF',  color: '#f97316' },
  webp: { icon: FileImage,       label: 'WEBP', color: '#8b5cf6' },
  bmp:  { icon: FileImage,       label: 'BMP',  color: '#3b82f6' },
  csv:  { icon: FileSpreadsheet, label: 'CSV',  color: '#10b981' },
  txt:  { icon: FileType,        label: 'TXT',  color: '#64748b' },
  json: { icon: FileJson,        label: 'JSON', color: '#f59e0b' },
  xml:  { icon: FileCode,        label: 'XML',  color: '#f97316' },
  html: { icon: FileCode,        label: 'HTML', color: '#eab308' },
  md:   { icon: FileText,        label: 'MD',   color: '#64748b' },
  zip:  { icon: FileArchive,     label: 'ZIP',  color: '#a16207' },
  db:   { icon: Database,        label: 'DB',   color: '#3b82f6' },
  sqlite:  { icon: Database,     label: 'DB',   color: '#3b82f6' },
  sqlite3: { icon: Database,     label: 'DB',   color: '#3b82f6' },
  file: { icon: Paperclip,       label: 'File', color: '#9ca3af' },
}

export function getFileIcon(filename) {
  const ext = (filename || '').split('.').pop()?.toLowerCase()
  const entry = FILE_ICON[ext] || FILE_ICON.file
  return { ...entry }
}

const MASTER = {
  metrics:      { icon: ChartNoAxesColumnIncreasing, label: 'Metrics',      color: '#22c55e' },
  labs:         { icon: FlaskConical,                 label: 'Lab Results',  color: '#8b5cf6' },
  documents:    { icon: FileText,                     label: 'Documents',    color: '#3b82f6' },
  supplements:  { icon: Pill,                         label: 'Supplements',  color: '#6366f1' },
  insights:     { icon: Sparkles,                     label: 'Insights',     color: '#f59e0b' },
  reports:      { icon: ClipboardList,                label: 'Reports',      color: '#64748b' },
  integrations: { icon: Plug,                         label: 'Integrations', color: '#06b6d4' },
  other:        { icon: FolderOpen,                   label: 'Other',        color: '#64748b' },
  correlation:  { icon: Microscope,                   label: 'Correlation',  color: '#ec4899' },
  stack:        { icon: PillBottle,                   label: 'Supplement Stack', color: '#6366f1' },
  procurement:     { icon: ShoppingCart,                 label: 'Procurement',      color: '#14b8a6' },
  purchase_shortlist: { icon: BookmarkPlus,           label: 'Purchase Shortlist', color: '#f97316' },
  medications:  { icon: Pill,                         label: 'Medications',  color: '#ef4444' },
  diagnoses:    { icon: Stethoscope,                  label: 'Diagnoses',    color: '#f59e0b' },
}

const SUBS = {
  heart:     { icon: Heart,      label: 'Heart & Cardio',    master: 'metrics', color: '#ef4444' },
  sleep:     { icon: Moon,       label: 'Sleep',             master: 'metrics', color: '#8b5cf6' },
  activity:  { icon: Activity,   label: 'Activity',          master: 'metrics', color: '#22c55e' },
  body:      { icon: Scale,      label: 'Body',              master: 'metrics', color: '#3b82f6' },
  stress:    { icon: Meditation, label: 'Stress & Recovery', master: 'metrics', color: '#a855f7' },
  oxygen:    { icon: Lungs,      label: 'Oxygen',            master: 'metrics', color: '#06b6d4' },

  cbc:              { icon: Droplets,     label: 'Complete Blood Count', master: 'labs', color: '#ef4444', summary: 'Red cells, white cells, and platelets — screens for anemia, infection, and blood disorders.' },
  lipid_panel:      { icon: Syringe,      label: 'Lipid Panel',          master: 'labs', color: '#f59e0b', summary: 'Cholesterol and triglycerides — key markers for cardiovascular and metabolic health.' },
  liver_function:   { icon: Liver,        label: 'Liver Function',       master: 'labs', color: '#a16207', summary: 'Liver enzymes and proteins — detects liver damage, inflammation, or impaired function.' },
  kidney_function:  { icon: Kidney,       label: 'Kidney Function',      master: 'labs', color: '#d946ef', summary: 'Creatinine, eGFR, and BUN — measures how well your kidneys filter waste from blood.' },
  electrolytes:     { icon: Zap,          label: 'Electrolytes',         master: 'labs', color: '#eab308', summary: 'Sodium, potassium, chloride — essential minerals for nerve signaling, hydration, and muscle function.' },
  thyroid:          { icon: Thyroid,      label: 'Thyroid',              master: 'labs', color: '#ec4899', summary: 'TSH, T3, T4 — regulates metabolism, energy, and body temperature via thyroid hormones.' },
  diabetes:         { icon: Candy,        label: 'Diabetes',             master: 'labs', color: '#f97316', summary: 'Glucose and HbA1c — tracks blood sugar control and long-term diabetes risk.' },
  iron_studies:     { icon: FlaskConical, label: 'Iron Studies',         master: 'labs', color: '#6b7280', summary: 'Iron, ferritin, and transferrin — assesses iron stores and oxygen-carrying capacity.' },
  vitamins:         { icon: Dna,          label: 'Vitamins',             master: 'labs', color: '#10b981', summary: 'Vitamin D, B12, folate — micronutrients essential for bone health, energy, and cell production.' },
  inflammation:     { icon: Flame,        label: 'Inflammation',         master: 'labs', color: '#ef4444', summary: 'CRP and ESR — systemic inflammation markers linked to infection and chronic disease.' },
  coagulation:      { icon: Bandage,      label: 'Coagulation',          master: 'labs', color: '#f87171', summary: 'PT, INR, aPTT — measures how quickly your blood clots and monitors anticoagulant therapy.' },
  cardiac:          { icon: HeartPulse,   label: 'Cardiac',              master: 'labs', color: '#ef4444', summary: 'Troponin, CK-MB — detects heart muscle damage from heart attacks or cardiac stress.' },

  lab_results:       { icon: TestTubes,    label: 'Lab Results',        master: 'documents', color: '#8b5cf6' },
  imaging:           { icon: XRay,         label: 'Imaging',            master: 'documents', color: '#3b82f6' },
  medication:        { icon: Pill,         label: 'Medications',        master: 'documents', color: '#6366f1' },
  supplement:        { icon: Gem,          label: 'Supplements',        master: 'documents', color: '#10b981' },
  appointment:       { icon: Calendar,     label: 'Appointments',       master: 'documents', color: '#06b6d4' },
  gp_notes:          { icon: NotepadText,  label: 'GP Notes',           master: 'documents', color: '#64748b' },
  discharge_summary: { icon: Hospital,     label: 'Discharge Summary',  master: 'documents', color: '#f59e0b' },
  vaccination:       { icon: Syringe,      label: 'Vaccinations',       master: 'documents', color: '#22c55e' },
  correspondence:    { icon: Mail,         label: 'Correspondence',     master: 'documents', color: '#3b82f6' },
  prescription:      { icon: PillBottle,   label: 'Prescriptions',      master: 'documents', color: '#6366f1' },
  wearable_export:   { icon: Watch,        label: 'Wearable Import',    master: 'documents', color: '#f97316' },
  memory_note:       { icon: Brain,        label: 'Memory Note',        master: 'documents', color: '#ec4899' },
  analysis_insight:        { icon: Sparkles,     label: 'Analysis Insight',   master: 'documents', color: '#f59e0b' },
  analysis_report:         { icon: ClipboardList,label: 'Analysis Report',    master: 'documents', color: '#64748b' },
  wearable_sync:     { icon: Watch,        label: 'Wearable Sync',       master: 'documents', color: '#f97316' },
  manual_metric:     { icon: Activity,     label: 'Manual Metric',       master: 'documents', color: '#22c55e' },
  diagnosis:         { icon: Stethoscope,  label: 'Diagnosis',           master: 'documents', color: '#f59e0b' },
  legal:             { icon: Scale,        label: 'Legal',               master: 'documents', color: '#64748b' },
  scratchpad:        { icon: ClipboardList,label: 'Scratch Pad',        master: 'documents', color: '#14b8a6' },
  bug_report:        { icon: CircleAlert,  label: 'Bug Reports',        master: 'documents', color: '#ef4444' },
  bug_reports:       { icon: CircleAlert,  label: 'Bug Reports',        master: 'documents', color: '#ef4444' },

  rating_strong:       { icon: CircleCheckBig, label: 'Strong Evidence',      master: 'supplements', color: '#22c55e' },
  rating_moderate:     { icon: CircleMinus,    label: 'Moderate Evidence',    master: 'supplements', color: '#eab308' },
  rating_limited:      { icon: TriangleAlert,  label: 'Limited Evidence',     master: 'supplements', color: '#f97316' },
  rating_insufficient: { icon: Circle,         label: 'Insufficient Evidence', master: 'supplements', color: '#9ca3af' },
  rating_unresearched: { icon: CircleHelp,     label: 'Not Researched',       master: 'supplements', color: '#9ca3af' },

  gmail:    { icon: Mail,       label: 'Gmail',        master: 'integrations', color: '#ef4444' },
  drive:    { icon: FolderOpen, label: 'Google Drive',  master: 'integrations', color: '#f59e0b' },
  calendar: { icon: CalendarCheck, label: 'Google Calendar', master: 'integrations', color: '#14b8a6' },
  fitbit:   { icon: Watch,      label: 'Fitbit',        master: 'integrations', color: '#06b6d4' },
  oura:     { icon: Ring,       label: 'Oura Ring',     master: 'integrations', color: '#a855f7' },
  withings: { icon: Scale,      label: 'Withings',      master: 'integrations', color: '#3b82f6' },
  gmail_searches:  { icon: SearchCheck, label: 'Searches',        master: 'integrations', color: '#ef4444' },
  archived_emails: { icon: Archive,     label: 'Archived Emails',  master: 'integrations', color: '#f59e0b' },

  iherb:            { icon: ShoppingCart, label: 'iHerb',             master: 'integrations', color: '#5aa700' },
  vitacost:         { icon: ShoppingCart, label: 'Vitacost',          master: 'integrations', color: '#e4002b' },
  myprotein:        { icon: ShoppingCart, label: 'Myprotein',         master: 'integrations', color: '#1d1d1b' },
  chemistwarehouse: { icon: ShoppingCart, label: 'Chemist Warehouse', master: 'integrations', color: '#e2001a' },

  insight_full:           { icon: SearchCheck, label: 'Full Analysis',        master: 'insights', color: '#ec4899' },
  insight_sleep:          { icon: Moon,        label: 'Sleep Deep-Dive',      master: 'insights', color: '#8b5cf6' },
  insight_supplement:     { icon: Pill,        label: 'Supplement Review',    master: 'insights', color: '#6366f1' },
  insight_cardiovascular: { icon: HeartPulse,  label: 'Cardiovascular Check', master: 'insights', color: '#ef4444' },
  insight_lab:              { icon: FlaskConical,                label: 'Lab Results Review',   master: 'insights', color: '#8b5cf6' },
  insight_population_norms: { icon: ChartNoAxesColumnIncreasing, label: 'Population Norms',      master: 'insights', color: '#22d3ee' },
  insight_stack_protocol:  { icon: CalendarCheck,                 label: 'Stack Protocol',         master: 'insights', color: '#10b981' },

  report_doctor_visit:        { icon: Stethoscope,   label: 'Doctor Visit',        master: 'reports', color: '#22c55e' },
  report_specialist_referral: { icon: UserRound,     label: 'Specialist Referral',  master: 'reports', color: '#8b5cf6' },
  report_annual_review:       { icon: CalendarCheck, label: 'Annual Review',        master: 'reports', color: '#3b82f6' },
  report_supplement:          { icon: PillBottle,    label: 'Supplement Report',    master: 'reports', color: '#6366f1' },
  report_emergency_card:      { icon: CircleAlert,   label: 'Emergency Card',       master: 'reports', color: '#ef4444' },

  scorecard_vitals: { icon: Activity,      label: 'Vitals Health', master: 'metrics',     color: '#22c55e' },
  scorecard_labs:   { icon: FlaskConical,  label: 'Labs Health',   master: 'labs',         color: '#8b5cf6' },
  scorecard_stack:  { icon: PillBottle,    label: 'Stack Health',  master: 'supplements',  color: '#6366f1' },

  rating_med_strong:       { icon: CircleCheckBig, label: 'Strong Evidence',      master: 'medications', color: '#22c55e' },
  rating_med_moderate:     { icon: CircleMinus,    label: 'Moderate Evidence',    master: 'medications', color: '#eab308' },
  rating_med_limited:      { icon: TriangleAlert,  label: 'Limited Evidence',     master: 'medications', color: '#f97316' },
  rating_med_insufficient: { icon: Circle,         label: 'Insufficient Evidence', master: 'medications', color: '#9ca3af' },
  rating_med_unresearched: { icon: CircleHelp,     label: 'Not Researched',       master: 'medications', color: '#9ca3af' },

  rating_diag_strong:       { icon: CircleCheckBig, label: 'Strong Understanding', master: 'diagnoses', color: '#22c55e' },
  rating_diag_moderate:     { icon: CircleMinus,    label: 'Moderate Understanding', master: 'diagnoses', color: '#eab308' },
  rating_diag_limited:      { icon: TriangleAlert,  label: 'Limited Research',    master: 'diagnoses', color: '#f97316' },
  rating_diag_insufficient: { icon: Circle,         label: 'Poorly Understood',   master: 'diagnoses', color: '#9ca3af' },
  rating_diag_unresearched: { icon: CircleHelp,     label: 'Not Researched',      master: 'diagnoses', color: '#9ca3af' },

  insight_medication: { icon: Pill,        label: 'Medication Review',  master: 'insights', color: '#ef4444' },
  insight_condition:  { icon: Stethoscope, label: 'Condition Review',   master: 'insights', color: '#f59e0b' },

  report_medication:       { icon: PillBottle,    label: 'Medication Report',   master: 'reports', color: '#ef4444' },
  report_condition_summary: { icon: Stethoscope,  label: 'Condition Summary',   master: 'reports', color: '#f59e0b' },

  scorecard_medications: { icon: Pill,        label: 'Medications',  master: 'medications', color: '#ef4444' },
  scorecard_diagnoses:   { icon: Stethoscope, label: 'Diagnoses',    master: 'diagnoses',   color: '#f59e0b' },

  interaction:     { icon: Link,           label: 'Interaction',     master: 'supplements', color: '#06b6d4' },
  medication_flag: { icon: TriangleAlert,  label: 'Medication Flag', master: 'supplements', color: '#ef4444' },
}

function normalizeKey(id) {
  return typeof id === 'string' ? id.toLowerCase().replace(/[\s-]+/g, '_') : id
}

function labelFromKey(key) {
  return String(key || 'document')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (l) => l.toUpperCase())
}

export function hexToRgba(hex, alpha) {
  const h = hex.replace('#', '')
  const r = parseInt(h.substring(0, 2), 16)
  const g = parseInt(h.substring(2, 4), 16)
  const b = parseInt(h.substring(4, 6), 16)
  return `rgba(${r},${g},${b},${alpha})`
}

function withTints(entry) {
  const tint = hexToRgba(entry.color, 0.18)
  const mid = hexToRgba(entry.color, 0.45)
  return { ...entry, tintColor: tint, midColor: mid }
}

const CATEGORY_CACHE = new Map()

function resolveCategory(key) {
  const sub = SUBS[key]
  if (sub) return withTints(sub)
  const master = MASTER[key]
  if (master) return withTints(master)
  return withTints({
    icon: FolderOpen,
    label: labelFromKey(key),
    color: MASTER.documents.color,
    master: 'documents',
  })
}

export function getCategory(id) {
  const key = id ? normalizeKey(id) : 'documents'
  let entry = CATEGORY_CACHE.get(key)
  if (!entry) {
    entry = resolveCategory(key)
    CATEGORY_CACHE.set(key, entry)
  }
  return entry
}

export function getCategoryIcon(id) {
  return getCategory(id).icon
}

export function getCategoryColor(id) {
  return getCategory(id).color
}

const STAGE_META = {
  thinking:   { icon: Brain,       label: 'Thinking',   color: '#a78bfa' },
  tools:      { icon: Wrench,      label: 'Tool use',   color: '#f59e0b' },
  redaction:  { icon: Shield,      label: 'Redacting',  color: '#64748b' },
  extraction: { icon: FileSearch,  label: 'Extracting', color: '#3b82f6' },
  upload:     { icon: HardDrive,   label: 'Saving',     color: '#10b981' },
  sync:       { icon: RefreshCw,   label: 'Syncing',    color: '#06b6d4' },
}

export function getStageMeta(stage) {
  if (!stage) return null
  const s = String(stage).toLowerCase()
  if (s.startsWith('thinking')) return STAGE_META.thinking
  if (s.includes('tool') || s.includes('using tools')) return STAGE_META.tools
  if (s.includes('redact')) return STAGE_META.redaction
  if (s.includes('extract')) return STAGE_META.extraction
  if (s.includes('upload') || s.includes('saving') || s.includes('save')) return STAGE_META.upload
  if (s.includes('sync')) return STAGE_META.sync
  return null
}

const ACTION_META = {
  delete:     { icon: Trash2,    label: 'Deleting',     color: '#ef4444' },
  remove:     { icon: Trash2,    label: 'Removing',     color: '#ef4444' },
  create:     { icon: Plus,      label: 'Creating',     color: '#10b981' },
  update:     { icon: Pencil,    label: 'Updating',     color: '#3b82f6' },
  save:       { icon: Pencil,    label: 'Saving',       color: '#3b82f6' },
  toggle:     { icon: Pencil,    label: 'Updating',     color: '#3b82f6' },
  upload:     { icon: HardDrive, label: 'Uploading',    color: '#10b981' },
  sync:       { icon: RefreshCw, label: 'Syncing',      color: '#06b6d4' },
  disconnect: { icon: Plug,      label: 'Disconnecting',color: '#64748b' },
  generate:   { icon: Sparkles,  label: 'Generating',   color: '#f59e0b' },
  process:    { icon: Zap,       label: 'Processing',   color: '#8b5cf6' },
  error:      { icon: TriangleAlert, label: 'Error',    color: '#ef4444' },
  done:       { icon: CircleCheckBig, label: 'Complete', color: '#10b981' },
}

export function getActionMeta(action) {
  if (!action) return null
  return ACTION_META[action] || null
}

const GROUP_META = {
  upload:     { icon: HardDrive,  color: '#10b981' },
  task:       { icon: Zap,        color: '#8b5cf6' },
  research:   { icon: Brain,      color: '#a78bfa' },
  insights:   { icon: Sparkles,   color: '#f59e0b' },
  report:     { icon: ClipboardList, color: '#64748b' },
  snapshot:   { icon: ChartNoAxesColumnIncreasing, color: '#3b82f6' },
  norms:      { icon: ChartNoAxesColumnIncreasing, color: '#22d3ee' },
  sync:       { icon: RefreshCw,  color: '#06b6d4' },
  chat:       { icon: MessageSquare, color: '#8b5cf6' },
  document:   { icon: FileText,   color: '#3b82f6' },
  mutation:   { icon: Pencil,     color: '#3b82f6' },
  procurement: { icon: ShoppingCart, color: '#14b8a6' },
}

export function getGroupMeta(groupKey) {
  if (!groupKey) return null
  const kind = String(groupKey).split(':')[0]
  if (kind === 'task') {
    const identifier = String(groupKey).split(':')[1]
    if (GROUP_META[identifier]) return GROUP_META[identifier]
  }
  if (kind === 'mutation' && String(groupKey).includes(':delete')) return { icon: Trash2, color: '#ef4444' }
  if (kind === 'mutation' && String(groupKey).includes(':create')) return { icon: Plus, color: '#10b981' }
  return GROUP_META[kind] || null
}

const NAME_PALETTE = [
  '#5eead4', '#f472b6', '#fbbf24', '#60a5fa', '#a78bfa',
  '#fb923c', '#34d399', '#f87171', '#38bdf8', '#c084fc',
  '#facc15', '#14b8a6',
]

export function colorFromString(str) {
  const s = String(str || '').toLowerCase().trim()
  if (!s) return NAME_PALETTE[0]
  let hash = 0
  for (let i = 0; i < s.length; i++) hash = ((hash << 5) - hash + s.charCodeAt(i)) | 0
  return NAME_PALETTE[Math.abs(hash) % NAME_PALETTE.length]
}

const MOOD = {
  curious:     { emoji: '🤔', label: 'Curious',    color: '#f59e0b' },
  concerned:   { emoji: '😟', label: 'Concerned',   color: '#f97316' },
  relieved:    { emoji: '😌', label: 'Relieved',    color: '#22c55e' },
  frustrated:  { emoji: '😤', label: 'Frustrated',  color: '#ef4444' },
  neutral:     { emoji: '😐', label: 'Neutral',     color: '#64748b' },
  happy:       { emoji: '😊', label: 'Happy',       color: '#10b981' },
  anxious:     { emoji: '😰', label: 'Anxious',     color: '#a855f7' },
  determined:  { emoji: '💪', label: 'Determined',  color: '#06b6d4' },
}

const TONE = {
  clinical:       { emoji: '🩺', label: 'Clinical' },
  casual:         { emoji: '💬', label: 'Casual' },
  educational:    { emoji: '📚', label: 'Educational' },
  reassuring:     { emoji: '🤝', label: 'Reassuring' },
  investigative:  { emoji: '🔍', label: 'Investigative' },
}

export function getMood(key) {
  if (!key) return null
  return MOOD[key.toLowerCase()] || null
}

export function getTone(key) {
  if (!key) return null
  return TONE[key.toLowerCase()] || null
}

export function getMoodColor(key) {
  const m = getMood(key)
  return m?.color || null
}

export function createCSSInjector(css) {
  let injected = false
  return function inject() {
    if (injected || typeof document === 'undefined') return
    injected = true
    const el = document.createElement('style')
    el.textContent = css
    document.head.appendChild(el)
  }
}
