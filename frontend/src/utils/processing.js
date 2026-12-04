import { extractApiError } from '../services/api'

const STAGE_LABELS = {
  'job.started': 'Starting',
  'job.stage': 'Processing',
  'job.progress': 'Syncing',
  'job.completed': '',
  'job.failed': 'Failed',
}

const MUTATION_COPY = {
  create: { active: 'Creating', success: 'Created', error: 'Create failed' },
  update: { active: 'Saving', success: 'Saved', error: 'Save failed' },
  save: { active: 'Saving', success: 'Saved', error: 'Save failed' },
  delete: { active: 'Deleting', success: 'Deleted', error: 'Delete failed' },
  remove: { active: 'Removing', success: 'Removed', error: 'Remove failed' },
  toggle: { active: 'Updating', success: 'Updated', error: 'Update failed' },
  generate: { active: 'Generating', success: 'Generated', error: 'Generation failed' },
  sync: { active: 'Syncing', success: 'Sync started', error: 'Sync failed' },
  disconnect: { active: 'Disconnecting', success: 'Disconnected', error: 'Disconnect failed' },
  process: { active: 'Processing', success: 'Processed', error: 'Processing failed' },
}

export function normaliseEntityLabel(entity) {
  return String(entity || 'item').replace(/[-_]/g, ' ')
}

export function mutationCopy(action) {
  return MUTATION_COPY[action] || MUTATION_COPY.update
}

export function mutationErrorMessage(err, fallback) {
  return extractApiError(err, fallback)
}

export function isDeleteAction(action) {
  return action === 'delete' || action === 'remove'
}

export function getStageLabel(job) {
  if (job.stage) return job.stage
  return STAGE_LABELS[job.lastEvent] || job.lastEvent?.replace(/\./g, ' ') || ''
}

export function getJobProgress(job) {
  if (job.percent != null) return job.percent
  if (job.lastEvent === 'job.completed' || job.lastEvent === 'job.failed') return 100
  return 0
}

export function normaliseScopes(scopes) {
  const raw = Array.isArray(scopes) ? scopes : [scopes]
  return [...new Set(raw.filter(Boolean))]
}

export function scopesFromPayload(payload) {
  if (Array.isArray(payload?.scopes) && payload.scopes.length > 0) {
    return normaliseScopes(payload.scopes)
  }
  return []
}

export function visualKey(visual) {
  return JSON.stringify({
    type: visual?.type,
    title: visual?.title,
    timestamp: visual?.timestamp,
    series: visual?.series,
    annotations: visual?.annotations,
    columns: visual?.columns,
    rows: visual?.rows,
    content: visual?.content,
  })
}

export function isActionFinished(action) {
  return action._finishedAt != null || action.lastEvent === 'job.completed' || action.lastEvent === 'job.failed'
}

export function statusForAction(action) {
  if (action._failed || action.lastEvent === 'job.failed') return 'failed'
  if (isActionFinished(action)) return 'done'
  return 'active'
}

export function resolvePercent(existing, incoming) {
  const next = incoming.percent ?? existing?.percent ?? null
  if (!existing || next == null) return next
  if (isActionFinished(incoming)) return next
  const previous = existing.percent ?? null
  if (previous == null) return next
  return Math.max(previous, next)
}

export function mergeAction(existing, incoming) {
  const events = incoming.events
    ? [...(existing?.events || []), ...incoming.events].slice(-30)
    : existing?.events || []
  if (existing && isActionFinished(existing) && !isActionFinished(incoming)) {
    return { ...existing, events }
  }
  return {
    ...existing,
    ...incoming,
    events,
    stage: incoming.stage || existing?.stage || '',
    percent: resolvePercent(existing, incoming),
    error: incoming.error || existing?.error || null,
    tools: incoming.tools?.length ? incoming.tools : existing?.tools || [],
    categories: incoming.categories?.length ? incoming.categories : existing?.categories || [],
    _createdAt: existing?._createdAt || incoming._createdAt || Date.now(),
    _finishedAt: incoming._finishedAt === undefined ? existing?._finishedAt ?? null : incoming._finishedAt,
    _failed: incoming._failed ?? existing?._failed ?? false,
  }
}

export function titleFromGroup(groupKey, items) {
  if (items.length === 1) return items[0].title || items[0].filename || 'Action'
  if (groupKey?.startsWith('upload:')) return 'Uploads'
  if (groupKey === 'task:research') return 'Research'
  if (groupKey === 'task:insights') return 'Insights'
  if (groupKey === 'task:report') return 'Reports'
  if (groupKey === 'task:snapshot') return 'Metric baselines'
  if (groupKey === 'norms') return 'Population norms'
  if (groupKey?.startsWith('sync:')) return `${groupKey.slice(5).replace(/_/g, ' ')} sync`
  if (groupKey?.startsWith('mutation:')) return `${groupKey.slice(9).replace(/_/g, ' ')} changes`
  return 'Activity'
}

export function summaryForGroup(items) {
  const active = items.filter((j) => statusForAction(j) === 'active').length
  const failed = items.filter((j) => statusForAction(j) === 'failed').length
  const done = items.filter((j) => statusForAction(j) === 'done').length
  const parts = []
  if (active) parts.push(`${active} running`)
  if (done) parts.push(`${done} complete`)
  if (failed) parts.push(`${failed} failed`)
  return parts.join(' - ')
}

export function sortGroupItems(items) {
  return [...items].sort((a, b) => {
    if (a._status === 'active' && b._status !== 'active') return -1
    if (a._status !== 'active' && b._status === 'active') return 1
    const created = (a._createdAt || 0) - (b._createdAt || 0)
    if (created !== 0) return created
    return String(a.title || a.filename || a.id).localeCompare(String(b.title || b.filename || b.id))
  })
}
