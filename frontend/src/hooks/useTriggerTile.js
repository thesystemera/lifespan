import { useState, useEffect, useCallback, useMemo } from 'react'
import api, { extractApiError } from '../services/api'
import { logger } from '../services/logger'
import { mutationKey, useProcessingActions, useProcessingMutations } from '../context/ProcessingContext'
import { useConfirm } from '../context/ConfirmContext'

const ENDPOINTS = {
  insight: {
    load: '/analysis/insights/latest',
    loadExtract: (res) => (res.data.runs || []).map((r) => ({ ...r, _kind: 'insight' })),
    loadMatch: (item, type) => item.insight_type === type,
    generate: '/analysis/insights',
    generateBody: (type, force) => ({ insight_type: type, force: !!force }),
    remove: (id) => `/documents/${id}`,
    label: 'insight',
  },
  report: {
    load: '/reports/latest',
    loadExtract: (res) => (Array.isArray(res.data) ? res.data : []).map((r) => ({ ...r, _kind: 'report' })),
    loadMatch: (item, type) => item.report_type === type,
    generate: '/reports/generate',
    generateBody: (type, force) => ({ report_type: type, force: !!force }),
    remove: (id) => `/reports/${id}`,
    label: 'report',
  },
}

const inflightLoads = new Map()

function sharedLoad(url) {
  if (!inflightLoads.has(url)) {
    inflightLoads.set(url, api.get(url).finally(() => inflightLoads.delete(url)))
  }
  return inflightLoads.get(url)
}

export default function useTriggerTile(kind, type, refreshVersion = 0, cooldown = null) {
  const [latest, setLatest] = useState(null)
  const [loading, setLoading] = useState(false)
  const cfg = ENDPOINTS[kind]
  const { addToast, markDataChanged, mutateAction } = useProcessingActions()
  const { isMutating, filterDeletedEntities } = useProcessingMutations()
  const confirm = useConfirm()
  const dataScopes = useMemo(() => kind === 'report'
    ? ['reports', 'documents', 'sources']
    : ['insights', 'documents', 'sources'], [kind])

  const load = useCallback(() => {
    if (!cfg) return undefined
    let cancelled = false
    sharedLoad(cfg.load)
      .then((res) => {
        if (cancelled) return
        const entity = kind === 'report' ? 'report' : 'insight'
        const items = filterDeletedEntities(entity, cfg.loadExtract(res))
        const match = items.find((item) => cfg.loadMatch(item, type))
        setLatest(match || null)
      })
      .catch((err) => logger.warn(`TriggerTile load failed: ${kind}/${type}`, err))
    return () => { cancelled = true }
  }, [type, cfg, kind, filterDeletedEntities])

  useEffect(() => load(), [load, refreshVersion])

  const _confirmOverride = useCallback(async (cd) => {
    if (!cfg) return false
    const days = cd?.days_remaining || 0
    const lastDate = cd?.last_generated_at
      ? new Date(cd.last_generated_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
      : null
    return confirm({
      title: `Regenerate ${cfg.label}?`,
      message: lastDate
        ? `You generated this ${cfg.label} on ${lastDate} (${days} day${days === 1 ? '' : 's'} until the next auto-refresh). Regenerating will trigger a fresh LLM run and cost a real API call. Continue?`
        : `Cooldown is active${days ? ` (${days} day${days === 1 ? '' : 's'} remaining)` : ''}. Regenerating costs a real API call. Continue?`,
      confirmLabel: 'Regenerate',
    })
  }, [cfg, confirm])

  const _doGenerate = useCallback(async (force) => {
    if (!cfg) return
    setLoading(true)
    try {
      try {
        await api.post(cfg.generate, cfg.generateBody(type, force), { timeout: 180000 })
      } catch (err) {
        const detail = err.response?.data?.detail
        if (!force && err.response?.status === 409 && detail?.cooldown) {
          const ok = await _confirmOverride(detail.cooldown)
          if (!ok) return
          await api.post(cfg.generate, cfg.generateBody(type, true), { timeout: 180000 })
        } else {
          throw err
        }
      }
      markDataChanged?.(dataScopes)
      load()
    } catch (err) {
      logger.error(`TriggerTile generate failed: ${kind}/${type}`, err)
      addToast?.({ title: `${cfg.label} generation failed`, stage: extractApiError(err, 'Generation failed'), variant: 'error' })
    } finally {
      setLoading(false)
    }
  }, [kind, type, cfg, load, addToast, markDataChanged, dataScopes, _confirmOverride])

  const generate = useCallback(async () => {
    if (cooldown?.blocked) {
      const ok = await _confirmOverride(cooldown)
      if (!ok) return
      return _doGenerate(true)
    }
    return _doGenerate(false)
  }, [cooldown, _confirmOverride, _doGenerate])

  const remove = useCallback(async () => {
    if (!latest || !cfg) return false
    const label = kind === 'report' ? 'report' : 'insight'
    const ok = await confirm({ message: `Delete this ${label}?` })
    if (!ok) return false
    try {
      await mutateAction({
        key: mutationKey(label, latest.id),
        entity: label,
        id: latest.id,
        action: 'delete',
        label,
        scopes: dataScopes,
        request: () => api.delete(cfg.remove(latest.id)),
        onSuccess: () => setLatest(null),
      })
      return true
    } catch (err) {
      logger.error(`TriggerTile remove failed: ${kind}/${type}`, err)
      return false
    }
  }, [latest, kind, type, cfg, mutateAction, dataScopes, confirm])

  const removing = !!(latest && isMutating?.(mutationKey(kind === 'report' ? 'report' : 'insight', latest.id)))

  return { latest, loading, generate, remove, removing }
}
