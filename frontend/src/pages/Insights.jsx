import { useEffect, useState, useMemo, useCallback } from 'react'
import api from '../services/api'
import { mutationKey, useDataVersion, useProcessingActions, useProcessingJobs, useProcessingMutations } from '../context/ProcessingContext'
import { useConfirm } from '../context/ConfirmContext'
import { TileGrid } from '../design-language/Tile'
import { GeneratingIndicator } from '../design-language/BaseModal'
import DocumentViewer from '../design-language/DocumentViewer'
import TriggerTile from '../design-language/TriggerTile'
import TypeSelector from '../design-language/TypeSelector'
import PageShell from '../components/PageShell'
import { getCategory } from '../design-language/theme'
import { logger } from '../services/logger'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'
import ErrorState from '../design-language/ErrorState'

export default function Insights({ embedded, sources }) {
  const [runs, setRuns] = useState([])
  const [generating, setGenerating] = useState(false)
  const [error, setError] = useState('')
  const [insightType, setInsightType] = useState('full')
  const [insightTypes, setInsightTypes] = useState({})
  const [viewing, setViewing] = useState(null)
  const [historyLoading, setHistoryLoading] = useState(true)
  const { addToast, markDataChanged, mutateAction } = useProcessingActions()
  const { activeJobs } = useProcessingJobs()
  const { getMutationState, filterDeletedEntities } = useProcessingMutations()
  const confirm = useConfirm()
  const insightsVersion = useDataVersion('insights')

  const loadHistory = useCallback(async () => {
    try {
      setHistoryLoading(true)
      const res = await api.get('/analysis/insights')
      setRuns(filterDeletedEntities('insight', res.data.runs || []))
      setError('')
    } catch (err) {
      logger.error('Failed to load insight history', err)
      setError('Failed to load insight history.')
    } finally {
      setHistoryLoading(false)
    }
  }, [filterDeletedEntities])

  const _postInsight = useCallback(async (itype, force) => {
    const res = await api.post('/analysis/insights', { insight_type: itype, force: !!force }, { timeout: 120000 })
    const newRun = {
      id: res.data.run_id || `gen-${Date.now()}`,
      created_at: new Date().toISOString(),
      insights: res.data.insights,
      insight_type: res.data.insight_type || itype,
    }
    setRuns((prev) => [newRun, ...prev])
    markDataChanged(['insights', 'documents', 'sources'])
    return res.data
  }, [markDataChanged])

  const _maybeRetryAfterCooldown = useCallback(async (err, itype, label) => {
    const detail = err.response?.data?.detail
    if (err.response?.status !== 409 || !detail?.cooldown) return null
    const cd = detail.cooldown
    const lastDate = cd.last_generated_at
      ? new Date(cd.last_generated_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
      : null
    const ok = await confirm({
      title: `Regenerate ${label}?`,
      message: lastDate
        ? `You generated this on ${lastDate} (${cd.days_remaining} day${cd.days_remaining === 1 ? '' : 's'} until the next auto-refresh). Regenerating costs a real LLM run. Continue?`
        : `Cooldown is active (${cd.days_remaining} day${cd.days_remaining === 1 ? '' : 's'} remaining). Regenerating costs a real LLM run. Continue?`,
      confirmLabel: 'Regenerate',
    })
    if (!ok) return 'cancelled'
    return _postInsight(itype, true)
  }, [confirm, _postInsight])

  const generateNew = useCallback(async (type) => {
    const itype = type || insightType
    const label = insightTypes[itype]?.label || itype

    if (itype === 'population_norms') {
      setGenerating(true)
      setError('')
      try {
        const setup = await api.post('/analysis/norms/setup-chat')
        const convId = setup.data?.conversation_id
        if (convId) {
          window.dispatchEvent(new CustomEvent('lifespan:open-chat', { detail: { conversation_id: convId, watch: true } }))
          addToast({ message: 'Chat opened - follow the AI to compare your metrics', variant: 'info' })
          return setup.data
        }
        if (setup.data?.status === 'ready') {
          try {
            return await _postInsight(itype, false)
          } catch (err) {
            const retry = await _maybeRetryAfterCooldown(err, itype, label)
            if (retry === 'cancelled') return null
            if (retry) return retry
            throw err
          }
        }
        if (setup.data) return setup.data
        throw new Error('Missing demographic setup response')
      } catch (err) {
        const detail = err.response?.data?.detail
        setError(typeof detail === 'string' ? detail : (detail?.message || 'Failed to start norms setup'))
      } finally {
        setGenerating(false)
      }
      return
    }

    setGenerating(true)
    setError('')
    try {
      await _postInsight(itype, false)
    } catch (err) {
      const retry = await _maybeRetryAfterCooldown(err, itype, label)
      if (retry === 'cancelled') {
        setGenerating(false)
        return
      }
      if (!retry) {
        const detail = err.response?.data?.detail
        const detailMsg = typeof detail === 'string' ? detail : (detail?.message)
        const msg = err.code === 'ECONNABORTED'
          ? 'Analysis timed out. Try again or choose a more focused insight type.'
          : detailMsg || err.message || 'Failed to generate insights'
        logger.error('Insight generation failed', err)
        setError(msg)
      }
    } finally {
      setGenerating(false)
    }
  }, [insightType, insightTypes, addToast, _postInsight, _maybeRetryAfterCooldown])

  useEffect(() => {
    api.get('/analysis/insight-types').then((res) => {
      const types = {}
      ;(res.data || []).forEach((t) => {
        const reqs = (t.requires || [])
        const reqsAny = t.requires_any
        const allReqs = [...reqs, ...(reqsAny ? [`any: ${reqsAny.join(', ')}`] : [])]
        const reqHint = allReqs.length > 0 ? ` Requires: ${allReqs.join(', ')}.` : ''
        types[t.key] = {
          icon: getCategory('insight_' + t.key).icon,
          label: t.label,
          hint: t.hint + reqHint,
          requires: reqs,
          requires_any: reqsAny,
          cooldown: {
            blocked: !!t.blocked,
            days_remaining: t.days_remaining || 0,
            cooldown_days: t.cooldown_days || 0,
            last_generated_at: t.last_generated_at || null,
            last_generated_id: t.last_generated_id || null,
          },
        }
      })
      setInsightTypes(types)
      if (Object.keys(types).length > 0) {
        setInsightType((prev) => types[prev] ? prev : Object.keys(types)[0])
      }
    }).catch(() => {})
  }, [])

  const insightJob = useMemo(() => {
    return activeJobs.find((j) => j.jobType === 'insights')
  }, [activeJobs])

  useEffect(() => { loadHistory() }, [insightsVersion, loadHistory])

  const deleteRun = async (runId) => {
    const ok = await confirm({ message: 'Delete this insight?' })
    if (!ok) return false
    try {
      await mutateAction({
        key: mutationKey('insight', runId),
        entity: 'insight',
        id: runId,
        action: 'delete',
        label: 'insight',
        scopes: ['insights', 'documents', 'sources'],
        request: () => api.delete(`/documents/${runId}`),
        onSuccess: () => {
          setRuns((prev) => prev.filter((r) => r.id !== runId))
          if (viewing?.id === runId) setViewing(null)
        },
      })
      return true
    } catch (err) {
      logger.error('Insight delete failed', err)
      return false
    }
  }

  const INSIGHT_TYPE_META = insightTypes

  const unavailableInsightTypes = useMemo(() => {
    if (!sources) return new Set()
    const set = new Set()
    const has = (d) => (sources[d]?.count > 0) || (sources.documents?.by_category?.[d] > 0)
    Object.entries(insightTypes).forEach(([key, meta]) => {
      const reqs = meta.requires || []
      const reqsAny = meta.requires_any
      const allMet = reqs.length === 0 || reqs.every((d) => has(d))
      const anyMet = !reqsAny || reqsAny.length === 0 || reqsAny.some((d) => has(d))
      if (!allMet || !anyMet) set.add(key)
    })
    return set
  }, [insightTypes, sources])

  const content = (
    <>
      {!embedded && (
        <header className="page-header">
          <h2>Insights</h2>
          <TypeSelector
            types={INSIGHT_TYPE_META}
            value={insightType}
            onSelect={(key) => { setInsightType(key); generateNew(key) }}
            generating={generating}
            unavailable={unavailableInsightTypes}
          />
        </header>
      )}
      {embedded && (
        <TypeSelector
          types={INSIGHT_TYPE_META}
          value={insightType}
          onSelect={(key) => { setInsightType(key); generateNew(key) }}
          generating={generating}
          unavailable={unavailableInsightTypes}
        />
      )}
      {error && <ErrorState>{error}</ErrorState>}
      {generating && (
        <GeneratingIndicator
          icon={getCategory('insight_' + insightType).icon}
          label={getCategory('insight_' + insightType).label}
          stage={insightJob?.stage === 'Analysing with AI' ? 'Analysing your health data with AI…' : insightJob?.stage}
          tools={insightJob?.tools || []}
        />
      )}
      {runs.length > 0 && !generating && (
        <TileGrid minTileWidth="280px" gap="0.65rem" orderKey="insights:history" reorderable flow>
          {runs.map((run) => (
            <TriggerTile
              key={run.id}
              variant="history"
              category={'insight_' + (run.insight_type || 'full')}
              latest={run}
              onGenerate={() => generateNew(run.insight_type || 'full')}
              onRemove={() => deleteRun(run.id)}
              onView={(r) => setViewing(r)}
              pendingState={getMutationState?.(mutationKey('insight', run.id))?.status === 'pending' ? 'Deleting' : ''}
              pendingLabel="Deleting"
              getRating={(r) => r.insights?.assessment || null}
              getSummary={(r) => r.insights?.card_summary || ''}
              getMeta={(r) => [
                r.insights?.observations?.length > 0 && {
                  key: 'observations',
                  tone: 'info',
                  content: `${r.insights.observations.length} observation${r.insights.observations.length !== 1 ? 's' : ''}`,
                },
                r.insights?.correlations?.length > 0 && {
                  key: 'correlations',
                  category: 'correlation',
                  content: `${r.insights.correlations.length} correlation${r.insights.correlations.length !== 1 ? 's' : ''}`,
                },
              ].filter(Boolean)}
            />
          ))}
        </TileGrid>
      )}
      {historyLoading ? (
        <LoadingState>Loading insight history...</LoadingState>
      ) : !generating && runs.length === 0 && (
        <EmptyState><p>No insights yet. Select a type above to generate your first insight.</p></EmptyState>
      )}
    </>
  )

  return (
    <>
      <PageShell embedded={embedded} pageClass="insights">{content}</PageShell>
      {viewing && (
        <DocumentViewer
          title={(() => { const meta = getCategory('insight_' + viewing.insight_type); const Icon = meta.icon; return <><Icon size={18} /> {meta.label}</> })()}
          extractions={{ ...viewing.insights, _insight_type: viewing.insight_type }}
          onClose={() => setViewing(null)}
          pendingState={getMutationState?.(mutationKey('insight', viewing.id))?.status === 'pending' ? 'Deleting' : ''}
          pendingLabel="Deleting"
          onDelete={async () => {
            const deleted = await deleteRun(viewing.id)
            if (deleted) setViewing(null)
          }}
        />
      )}
    </>
  )
}
