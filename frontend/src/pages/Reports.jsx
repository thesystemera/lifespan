import { useState, useMemo, useCallback } from 'react'
import { Check } from 'lucide-react'
import api, { extractApiError } from '../services/api'
import { mutationKey, useProcessingActions, useProcessingJobs, useProcessingMutations } from '../context/ProcessingContext'
import { useConfirm } from '../context/ConfirmContext'
import DocumentViewer from '../design-language/DocumentViewer'
import { GeneratingIndicator } from '../design-language/BaseModal'
import { TileGrid } from '../design-language/Tile'
import TriggerTile from '../design-language/TriggerTile'
import TypeSelector from '../design-language/TypeSelector'
import MetaStrip from '../design-language/MetaStrip'
import PageShell from '../components/PageShell'
import { getCategory } from '../design-language/theme'
import { logger } from '../services/logger'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'
import ErrorState from '../design-language/ErrorState'
import { computeUnavailable, confirmRegenerate } from '../utils/analysis'
import { useAnalysisTypes, useAnalysisHistory } from '../hooks/useAnalysis'

const SPECIALTIES = [
  'Cardiologist', 'Endocrinologist', 'Sleep Specialist', 'Neurologist',
  'Rheumatologist', 'Gastroenterologist', 'Dermatologist', 'Pulmonologist',
  'Nephrologist', 'Hematologist', 'Oncologist', 'Psychiatrist',
]

export default function Reports({ embedded, sources }) {
  const { types: reportTypes, currentType: reportType, setCurrentType: setReportType } = useAnalysisTypes('/reports/types', 'report_', 'doctor_visit')
  const { items: reports, setItems: setReports, loading: historyLoading, error, setError, deleteItem: deleteReport } = useAnalysisHistory({
    entity: 'report',
    scope: 'reports',
    loadPath: '/reports/?limit=30',
    loadExtract: (res) => res.data || [],
    deletePath: (id) => `/reports/${id}`,
    deleteScopes: ['reports', 'documents', 'sources'],
    deleteLabel: 'report',
  })
  const [generating, setGenerating] = useState(false)
  const [specialty, setSpecialty] = useState('')
  const [viewing, setViewing] = useState(null)
  const { markDataChanged } = useProcessingActions()
  const { activeJobs } = useProcessingJobs()
  const { getMutationState } = useProcessingMutations()
  const confirm = useConfirm()

  const unavailableReportTypes = useMemo(() => computeUnavailable(reportTypes, sources), [reportTypes, sources])

  const _postReport = useCallback(async (rt, force) => {
    const payload = { report_type: rt, force: !!force }
    if (rt === 'specialist_referral' && specialty) payload.specialty = specialty
    const res = await api.post('/reports/generate', payload, { timeout: 180000 })
    setReports((prev) => [res.data, ...prev])
    markDataChanged(['reports', 'documents', 'sources'])
    return res.data
  }, [specialty, markDataChanged, setReports])

  const generate = useCallback(async (type) => {
    const rt = type || reportType
    const label = reportTypes[rt]?.label || rt
    setGenerating(true)
    setError('')
    try {
      await _postReport(rt, false)
    } catch (err) {
      const detail = err.response?.data?.detail
      if (err.response?.status === 409 && detail?.cooldown) {
        const ok = await confirmRegenerate(confirm, label, detail.cooldown)
        if (ok) {
          try {
            await _postReport(rt, true)
          } catch (retryErr) {
            logger.error('Report regenerate failed', retryErr)
            setError(extractApiError(retryErr, 'Failed to regenerate report'))
          }
        }
      } else {
        const msg = err.code === 'ECONNABORTED'
          ? 'Report generation timed out. Try again.'
          : extractApiError(err, 'Failed to generate report')
        logger.error('Report generation failed', err)
        setError(msg)
      }
    } finally {
      setGenerating(false)
    }
  }, [reportType, reportTypes, confirm, setError, _postReport])

  const reportJob = useMemo(() => {
    return activeJobs.find((j) => j.jobType === 'report')
  }, [activeJobs])

  const content = (
    <>
      {!embedded && (
        <header className="page-header">
          <h2>Reports</h2>
          <p className="subtitle">Generate health reports for doctors, specialists, or your own review.</p>
        </header>
      )}

      {error && <ErrorState>{error}</ErrorState>}

      <TypeSelector
        types={reportTypes}
        value={reportType}
        onSelect={(key) => { setReportType(key); if (key !== 'specialist_referral') generate(key) }}
        generating={generating}
        unavailable={unavailableReportTypes}
      />

      {reportType === 'specialist_referral' && (
        <MetaStrip
          style={{ marginTop: '0.5rem' }}
          items={SPECIALTIES.map((s) => ({
            key: s,
            content: s,
            active: specialty === s,
            tone: specialty === s ? 'info' : 'meta',
            icon: specialty === s ? Check : undefined,
            onClick: () => {
              setSpecialty(specialty === s ? '' : s)
              if (specialty !== s) generate('specialist_referral')
            },
          }))}
        />
      )}

      {generating && (
        <GeneratingIndicator
          icon={reportTypes[reportType].icon}
          label={reportTypes[reportType].label}
          stage={reportJob?.stage}
          tools={reportJob?.tools || []}
        />
      )}

      {reports.length > 0 && !generating && (
        <TileGrid minTileWidth="280px" gap="0.65rem" orderKey="reports:history" reorderable flow>
          {reports.map((r) => (
            <TriggerTile
              key={r.id}
              variant="history"
              category={'report_' + (r.report_type || 'doctor_visit')}
              latest={r}
              label={r.title}
              onGenerate={() => generate(r.report_type || 'doctor_visit')}
              onRemove={() => deleteReport(r.id, viewing, setViewing)}
              onView={(rpt) => setViewing(rpt)}
              pendingState={getMutationState?.(mutationKey('report', r.id))?.status === 'pending' ? 'Deleting' : ''}
              pendingLabel="Deleting"
              getSummary={(rpt) => rpt.title || ''}
            />
          ))}
        </TileGrid>
      )}

      {historyLoading ? (
        <LoadingState>Loading report history...</LoadingState>
      ) : !generating && reports.length === 0 && (
        <EmptyState><p>No reports yet. Select a type above to generate your first report.</p></EmptyState>
      )}
    </>
  )

  return (
    <>
      <PageShell embedded={embedded} pageClass="reports">{content}</PageShell>
      {viewing && (
        <DocumentViewer
          title={(() => { const Icon = reportTypes[viewing.report_type]?.icon || getCategory('documents').icon; return <><Icon size={18} /> {viewing.title}</> })()}
          content={viewing.content_md}
          extractions={{ report_type: viewing.report_type, title: viewing.title, metadata: viewing.metadata, created_at: viewing.created_at }}
          onClose={() => setViewing(null)}
          pendingState={getMutationState?.(mutationKey('report', viewing.id))?.status === 'pending' ? 'Deleting' : ''}
          pendingLabel="Deleting"
          onDelete={async () => {
            const deleted = await deleteReport(viewing.id, viewing, setViewing)
            if (deleted) setViewing(null)
          }}
        />
      )}
    </>
  )
}
