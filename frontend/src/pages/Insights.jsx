import { useState, useMemo, useCallback } from 'react'
import api, { extractApiError } from '../services/api'
import { mutationKey, useProcessingActions, useProcessingJobs, useProcessingMutations } from '../context/ProcessingContext'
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
import { computeUnavailable, confirmRegenerate } from '../utils/analysis'
import { useAnalysisTypes, useAnalysisHistory } from '../hooks/useAnalysis'

export default function Insights({ embedded, sources }) {
  const { types: insightTypes, currentType: insightType, setCurrentType: setInsightType } = useAnalysisTypes('/analysis/insight-types', 'insight_', 'full')
  const { items: runs, setItems: setRuns, loading: historyLoading, error, setError, deleteItem: deleteRun } = useAnalysisHistory({
    entity: 'insight',
    scope: 'insights',
    loadPath: '/analysis/insights',
    loadExtract: (res) => res.data.runs || [],
    deletePath: (id) => `/documents/${id}`,
    deleteScopes: ['insights', 'documents', 'sources'],
    deleteLabel: 'insight',
  })
  const [generating, setGenerating] = useState(false)
  const [viewing, setViewing] = useState(null)
  const { addToast, markDataChanged } = useProcessingActions()
  const { activeJobs } = useProcessingJobs()
  const { getMutationState } = useProcessingMutations()
  const confirm = useConfirm()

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
  }, [markDataChanged, setRuns])

  const _maybeRetryAfterCooldown = useCallback(async (err, itype, label) => {
    const detail = err.response?.data?.detail
    if (err.response?.status !== 409 || !detail?.cooldown) return null
    const ok = await confirmRegenerate(confirm, label, detail.cooldown)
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
        setError(extractApiError(err, 'Failed to start norms setup'))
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
        const msg = err.code === 'ECONNABORTED'
          ? 'Analysis timed out. Try again or choose a more focused insight type.'
          : extractApiError(err, 'Failed to generate insights')
        logger.error('Insight generation failed', err)
        setError(msg)
      }
    } finally {
      setGenerating(false)
    }
  }, [insightType, insightTypes, addToast, setError, _postInsight, _maybeRetryAfterCooldown])

  const insightJob = useMemo(() => {
    return activeJobs.find((j) => j.jobType === 'insights')
  }, [activeJobs])

  const unavailableInsightTypes = useMemo(() => computeUnavailable(insightTypes, sources), [insightTypes, sources])

  const content = (
    <>
      {!embedded && (
        <header className="page-header">
          <h2>Insights</h2>
          <TypeSelector
            types={insightTypes}
            value={insightType}
            onSelect={(key) => { setInsightType(key); generateNew(key) }}
            generating={generating}
            unavailable={unavailableInsightTypes}
          />
        </header>
      )}
      {embedded && (
        <TypeSelector
          types={insightTypes}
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
              onRemove={() => deleteRun(run.id, viewing, setViewing)}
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
            const deleted = await deleteRun(viewing.id, viewing, setViewing)
            if (deleted) setViewing(null)
          }}
        />
      )}
    </>
  )
}
