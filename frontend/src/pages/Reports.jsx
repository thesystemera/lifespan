import { useEffect, useState, useMemo, useCallback } from 'react'
import { Check } from 'lucide-react'
import api from '../services/api'
import { mutationKey, useDataVersion, useProcessingActions, useProcessingJobs, useProcessingMutations } from '../context/ProcessingContext'
import { useConfirm } from '../context/ConfirmContext'
import DocumentViewer from '../design-language/DocumentViewer'
import { GeneratingIndicator } from '../design-language/BaseModal'
import { TileGrid } from '../design-language/Tile'
import TriggerTile from '../design-language/TriggerTile'
import TypeSelector from '../design-language/TypeSelector'
import PageShell from '../components/PageShell'
import { getCategory } from '../design-language/theme'
import { logger } from '../services/logger'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'
import ErrorState from '../design-language/ErrorState'

const SPECIALTIES = [
  'Cardiologist', 'Endocrinologist', 'Sleep Specialist', 'Neurologist',
  'Rheumatologist', 'Gastroenterologist', 'Dermatologist', 'Pulmonologist',
  'Nephrologist', 'Hematologist', 'Oncologist', 'Psychiatrist',
]

export default function Reports({ embedded, sources }) {
  const [reports, setReports] = useState([])
  const [generating, setGenerating] = useState(false)
  const [error, setError] = useState('')
  const [reportType, setReportType] = useState('doctor_visit')
  const [reportTypes, setReportTypes] = useState({})
  const [specialty, setSpecialty] = useState('')
  const [viewing, setViewing] = useState(null)
  const [historyLoading, setHistoryLoading] = useState(true)
  const { markDataChanged, mutateAction } = useProcessingActions()
  const { activeJobs } = useProcessingJobs()
  const { getMutationState, filterDeletedEntities } = useProcessingMutations()
  const confirm = useConfirm()
  const reportsVersion = useDataVersion('reports')

  useEffect(() => {
    api.get('/reports/types').then((res) => {
      const types = {}
      ;(res.data || []).forEach((t) => {
        const reqs = (t.requires || [])
        const reqsAny = t.requires_any
        const allReqs = [...reqs, ...(reqsAny ? [`any: ${reqsAny.join(', ')}`] : [])]
        const reqHint = allReqs.length > 0 ? ` Requires: ${allReqs.join(', ')}.` : ''
        types[t.key] = {
          icon: getCategory('report_' + t.key).icon,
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
      setReportTypes(types)
      if (Object.keys(types).length > 0) {
        setReportType((prev) => types[prev] ? prev : Object.keys(types)[0])
      }
    }).catch(() => {})
  }, [])

  useEffect(() => {
    setHistoryLoading(true)
    api.get('/reports/?limit=30')
      .then((res) => setReports(filterDeletedEntities('report', res.data || [])))
      .catch((err) => logger.error('Reports list fetch failed', err))
      .finally(() => setHistoryLoading(false))
  }, [reportsVersion, filterDeletedEntities])

  const REPORT_TYPE_META = reportTypes

  const unavailableReportTypes = useMemo(() => {
    if (!sources) return new Set()
    const set = new Set()
    const has = (d) => (sources[d]?.count > 0) || (sources.documents?.by_category?.[d] > 0)
    Object.entries(reportTypes).forEach(([key, meta]) => {
      const reqs = meta.requires || []
      const reqsAny = meta.requires_any
      const allMet = reqs.length === 0 || reqs.every((d) => has(d))
      const anyMet = !reqsAny || reqsAny.length === 0 || reqsAny.some((d) => has(d))
      if (!allMet || !anyMet) set.add(key)
    })
    return set
  }, [reportTypes, sources])

  const _postReport = useCallback(async (rt, force) => {
    const payload = { report_type: rt, force: !!force }
    if (rt === 'specialist_referral' && specialty) payload.specialty = specialty
    const res = await api.post('/reports/generate', payload, { timeout: 180000 })
    setReports((prev) => [res.data, ...prev])
    markDataChanged(['reports', 'documents', 'sources'])
    return res.data
  }, [specialty, markDataChanged])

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
        if (ok) {
          try {
            await _postReport(rt, true)
          } catch (retryErr) {
            const detailMsg = typeof retryErr.response?.data?.detail === 'string'
              ? retryErr.response.data.detail
              : (retryErr.response?.data?.detail?.message || retryErr.message)
            logger.error('Report regenerate failed', retryErr)
            setError(detailMsg || 'Failed to regenerate report')
          }
        }
      } else {
        const detailMsg = typeof detail === 'string' ? detail : (detail?.message)
        const msg = err.code === 'ECONNABORTED'
          ? 'Report generation timed out. Try again.'
          : detailMsg || err.message || 'Failed to generate report'
        logger.error('Report generation failed', err)
        setError(msg)
      }
    } finally {
      setGenerating(false)
    }
  }, [reportType, reportTypes, confirm, _postReport])

  const reportJob = useMemo(() => {
    return activeJobs.find((j) => j.jobType === 'report')
  }, [activeJobs])

  const deleteReport = async (r) => {
    const ok = await confirm({ message: 'Delete this report?' })
    if (!ok) return false
    try {
      await mutateAction({
        key: mutationKey('report', r.id),
        entity: 'report',
        id: r.id,
        action: 'delete',
        label: 'report',
        scopes: ['reports', 'documents', 'sources'],
        request: () => api.delete(`/reports/${r.id}`),
        onSuccess: () => {
          setReports((prev) => prev.filter((x) => x.id !== r.id))
          if (viewing?.id === r.id) setViewing(null)
        },
      })
      return true
    } catch (err) {
      logger.error('Report delete failed', err)
      return false
    }
  }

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
        types={REPORT_TYPE_META}
        value={reportType}
        onSelect={(key) => { setReportType(key); if (key !== 'specialist_referral') generate(key) }}
        generating={generating}
        unavailable={unavailableReportTypes}
      />

      {reportType === 'specialist_referral' && (
        <div className="source-chips" style={{ marginTop: '0.5rem' }}>
          {SPECIALTIES.map((s) => (
            <span
              key={s}
              className={`source-chip ${specialty === s ? 'active' : ''}`}
              style={{ cursor: 'pointer' }}
              onClick={() => {
                setSpecialty(specialty === s ? '' : s)
                if (specialty !== s) generate('specialist_referral')
              }}
            >
              {specialty === s && <Check size={14} style={{ marginRight: 2, verticalAlign: -2 }} />}{s}
            </span>
          ))}
        </div>
      )}

      {generating && (
        <GeneratingIndicator
          icon={REPORT_TYPE_META[reportType].icon}
          label={REPORT_TYPE_META[reportType].label}
          stage={reportJob?.stage}
          tools={reportJob?.tools || []}
        />
      )}

      {reports.length > 0 && !generating && (
        <TileGrid minTileWidth="280px" gap="0.65rem" orderKey="reports:history" reorderable>
          {reports.map((r) => (
            <TriggerTile
              key={r.id}
              variant="history"
              category={'report_' + (r.report_type || 'doctor_visit')}
              latest={r}
              label={r.title}
              onGenerate={() => generate(r.report_type || 'doctor_visit')}
              onRemove={() => deleteReport(r)}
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
          title={(() => { const Icon = REPORT_TYPE_META[viewing.report_type]?.icon || getCategory('documents').icon; return <><Icon size={18} /> {viewing.title}</> })()}
          content={viewing.content_md}
          extractions={{ report_type: viewing.report_type, title: viewing.title, metadata: viewing.metadata, created_at: viewing.created_at }}
          onClose={() => setViewing(null)}
          pendingState={getMutationState?.(mutationKey('report', viewing.id))?.status === 'pending' ? 'Deleting' : ''}
          pendingLabel="Deleting"
          onDelete={async () => {
            const deleted = await deleteReport(viewing)
            if (deleted) setViewing(null)
          }}
        />
      )}
    </>
  )
}
