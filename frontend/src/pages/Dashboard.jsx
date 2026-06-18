import { useEffect, useState, useMemo, useCallback, lazy, Suspense, useRef } from 'react'
import { useDropzone } from 'react-dropzone'
import api, { extractApiError } from '../services/api'
import {
  mutationKey,
  useDataVersion,
  useProcessingActions,
  useProcessingJobs,
  useProcessingMutations,
  useProcessingResources,
  useProcessingSections,
} from '../context/ProcessingContext'
import { useDocumentTypes } from '../context/DocumentTypesContext'
import useFileUpload from '../hooks/useFileUpload'
import { logger } from '../services/logger'
import { useConfirm } from '../context/ConfirmContext'
import { FolderOpen, ChevronDown, ChevronRight, Trash2, Plug, MessageCircle } from 'lucide-react'
import { Tile, TileGrid } from '../design-language/Tile'
import AccordionSection from '../design-language/AccordionSection'
import DocumentViewer, { resolveDocTitle } from '../design-language/DocumentViewer'
import DashboardLoading from '../design-language/DashboardLoading'
import UploadProgressList from '../design-language/UploadProgressList'
import UploadResultsTray from '../design-language/UploadResultsTray'
import ScorecardCard from '../components/ScorecardCard'
import BodyCompositionTile from '../design-language/BodyCompositionTile'
import { LabPanelTile, DocumentCard, NuggetTile, DataSourcesSummary } from '../components/DashboardTiles'
import UploadResultTile from '../design-language/UploadResultTile'
import TriggerTile from '../design-language/TriggerTile'
import useTriggerTile from '../hooks/useTriggerTile'
import useTileHoverExpansion from '../hooks/useTileHoverExpansion'

import { getCategory, getFileIcon, DROPZONE_ACCEPT } from '../design-language/theme'
import {
  getComparableNorm, getDisplayValue, getDisplayName, getMetricCategory,
} from '../utils/metrics'
import { smoothSMA } from '../utils/chartMath'
import { makeClientId } from '../utils/clientIds'
import { spectrumPosition } from '../design-language/NormsIndicator'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'
import ErrorState from '../design-language/ErrorState'
import SignalBadge from '../design-language/SignalBadge'
import ToggleSwitch from '../design-language/ToggleSwitch'
import Tooltip from '../design-language/Tooltip'

function InsightTriggerTile({ typeKey, typeMeta, insightsVersion, insightJob, onGenerateOverride, onView, generateRef, sources }) {
  const cooldown = typeMeta.cooldown || null
  const tile = useTriggerTile('insight', typeKey, insightsVersion, cooldown)

  useEffect(() => {
    if (generateRef) generateRef.current = tile.generate
  }, [generateRef, tile.generate])

  const hasSource = (d) => (sources?.[d]?.count > 0) || (sources?.documents?.by_category?.[d] > 0)
  const reqs = typeMeta.requires || []
  const reqsAny = typeMeta.requires_any
  const missing = sources ? reqs.filter((d) => !hasSource(d)) : []
  const anyMet = !reqsAny || reqsAny.length === 0 || reqsAny.some((d) => hasSource(d))
  const showMissing = anyMet ? missing : [...missing, `any: ${(reqsAny || []).join(', ')}`]
  const available = missing.length === 0 && anyMet

  return (
    <TriggerTile
      category={'insight_' + typeKey}
      hint={typeMeta.hint}
      latest={tile.latest}
      loading={tile.loading}
      job={insightJob}
            onGenerate={onGenerateOverride || tile.generate}
            onRemove={tile.remove}
            onView={onView}
            pendingState={tile.removing ? 'Deleting' : ''}
            pendingLabel="Deleting"
            getRating={(r) => r.insights?.assessment || null}
      getSummary={(r) => r.insights?.card_summary || null}
      available={available}
      missing={showMissing}
      cooldown={cooldown}
    />
  )
}

const Insights = lazy(() => import('./Insights'))
const MetricTile = lazy(() => import('../components/MetricTile'))
const Stack = lazy(() => import('./Stack'))
const Shopping = lazy(() => import('./Shopping'))
const Medications = lazy(() => import('./Medications'))
const Diagnoses = lazy(() => import('./Diagnoses'))
const Integrations = lazy(() => import('./Integrations'))
const HealthCorrelation = lazy(() => import('./HealthCorrelation'))
const Reports = lazy(() => import('./Reports'))

const LOAD_STEPS = [
  { key: 'metrics', label: 'Loading metrics and charts' },
  { key: 'documents', label: 'Loading documents and thumbnails' },
  { key: 'nuggets', label: 'Preparing highlights' },
  { key: 'sources', label: 'Checking sources and integrations' },
  { key: 'scorecard', label: 'Calculating health scorecards' },
]

const DOCUMENT_MUTATION_SCOPES = ['documents', 'metrics', 'sources', 'scorecard', 'correlation', 'nuggets', 'insights', 'reports']

function createLoadingSteps(status = 'pending') {
  return LOAD_STEPS.reduce((acc, step) => ({ ...acc, [step.key]: status }), {})
}

function sortDocuments(rows) {
  return [...rows].sort((a, b) => new Date(b.recorded_at || 0) - new Date(a.recorded_at || 0))
}

function upsertDocument(rows, doc) {
  if (!doc?.id) return rows || []
  const next = [doc, ...(rows || []).filter((row) => row.id !== doc.id)]
  return sortDocuments(next)
}

function metricSourceDocumentId(metric) {
  return metric?.source_document_id || metric?.record_metadata?._source_document_id || metric?.record_metadata?.document_id || null
}

function sameId(left, right) {
  return left != null && right != null && String(left) === String(right)
}

function HoverTile({ hover, hoverKey, expanded, children }) {
  const viewSize = expanded ? 'full' : hover.isHovered(hoverKey) ? 'half' : 'quarter'
  return children(viewSize, hover.getHoverProps(hoverKey))
}

export default function Dashboard() {
  const [metrics, setMetrics] = useState([])
  const [documents, setDocuments] = useState([])
  const [allDocuments, setAllDocuments] = useState([])
  const [showOther, setShowOther] = useState(false)
  const [sources, setSources] = useState(null)
  const [loading, setLoading] = useState(true)
  const [loadingSteps, setLoadingSteps] = useState(() => createLoadingSteps())
  const [error, setError] = useState('')
  const [smoothWindow, setSmoothWindow] = useState(() => {
    const saved = localStorage.getItem('chartSmoothing')
    return saved ? parseInt(saved, 10) : 1
  })
  const [dateRange, setDateRange] = useState(() => {
    const saved = localStorage.getItem('chartDateRange')
    return saved ? parseInt(saved, 10) : 30
  })
  const [norms, setNorms] = useState({})
  const [selectedDoc, setSelectedDoc] = useState(null)
  const [expandedTiles, setExpandedTiles] = useState({})
  const [expandedGroups, setExpandedGroups] = useState({})
  const [uploadState, setUploadState] = useState(null)
  const [uploadResults, setUploadResults] = useState([])
  const [uploadResultsExiting, setUploadResultsExiting] = useState(false)
  const [nuggets, setNuggets] = useState([])
  const [scorecard, setScorecard] = useState(null)
  const [insightTypes, setInsightTypes] = useState({})
  const { addToast, markDataChanged, mutateAction } = useProcessingActions()
  const { activeJobs } = useProcessingJobs()
  const { sectionStates, notifySectionData } = useProcessingSections()
  const { getMutationState, isEntityDeleted, filterDeletedEntities } = useProcessingMutations()
  const { loadResource, updateResource } = useProcessingResources()
  const initialLoadDone = useRef(false)
  const dataPresence = useRef({ metrics: false, documents: false })
  const previewUrls = useRef(new Set())
  const uploadResultsRef = useRef([])
  const uploadBatch = useRef(0)
  const documentsVersion = useDataVersion('documents')
  const metricsVersion = useDataVersion('metrics')
  const normsVersion = useDataVersion('norms')
  const sourcesVersion = useDataVersion(['sources', 'supplements', 'integrations'])
  const scorecardVersion = useDataVersion(['scorecard', 'metrics', 'supplements'])
  const nuggetsVersion = useDataVersion(['nuggets', 'metrics', 'documents'])
  const insightsVersion = useDataVersion('insights')
  const confirm = useConfirm()
  const tileHover = useTileHoverExpansion()
  const { types: documentTypes, getDocumentType } = useDocumentTypes()
  const normsGenerateRef = useRef(null)

  const startNormsChat = useCallback(async () => {
    try {
      const res = await api.post('/analysis/norms/setup-chat')
      if (res.data?.status === 'ready') {
        await normsGenerateRef.current?.()
        return
      }
      const convId = res.data?.conversation_id
      if (convId) {
        window.dispatchEvent(new CustomEvent('lifespan:open-chat', { detail: { conversation_id: convId, watch: true } }))
      }
    } catch {
      addToast({ message: 'Failed to start norms setup', variant: 'error' })
    }
  }, [addToast])
  const insightJob = activeJobs.find(j => j.jobType === 'insights')

  useEffect(() => {
    setUploadState((prev) => {
      if (!prev) return prev
      const jobsById = new Map(activeJobs.filter((job) => job.jobType === 'upload').map((job) => [job.id, job]))
      if (jobsById.size === 0) return prev
      let changed = false
      const files = prev.files.map((entry) => {
        const job = jobsById.get(entry.id)
        if (!job) return entry
        const nextPct = Math.max(entry.pct || 0, job.percent ?? 0)
        const nextStage = job.stage || entry.stage || 'Processing'
        if (nextPct === entry.pct && nextStage === entry.stage) return entry
        changed = true
        return { ...entry, pct: nextPct, stage: nextStage }
      })
      return changed ? { ...prev, files } : prev
    })
  }, [activeJobs])

  useEffect(() => {
    uploadResultsRef.current = uploadResults
  }, [uploadResults])

  const revokePreviewUrl = useCallback((url) => {
    if (!url || !previewUrls.current.has(url)) return
    URL.revokeObjectURL(url)
    previewUrls.current.delete(url)
  }, [])

  const clearUploadResults = useCallback(() => {
    uploadResultsRef.current.forEach((entry) => revokePreviewUrl(entry._previewUrl))
    uploadResultsRef.current = []
    setUploadResults([])
  }, [revokePreviewUrl])

  useEffect(() => {
    api.get('/analysis/insight-types').then((res) => {
      const types = {}
      ;(res.data || []).forEach((t) => {
        types[t.key] = {
          icon: getCategory('insight_' + t.key).icon,
          label: t.label,
          hint: t.hint,
          dashboard_section: t.dashboard_section,
          dashboard_subsection: t.dashboard_subsection,
          requires: t.requires || [],
          requires_any: t.requires_any,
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
    }).catch(() => {})
  }, [])

  const insightToDoc = (run) => ({
    id: run.id,
    document_type: 'analysis_insight',
    extracted_data: { ...run.insights, _insight_type: run.insight_type },
    recorded_at: run.created_at,
    thumbnail_url: null,
  })

  const visibleDocs = showOther ? allDocuments : documents

  const groupedDocs = useMemo(() => {
    const groups = {}
    visibleDocs.forEach((doc) => {
      const type = doc.document_type || 'other'
      if (!groups[type]) groups[type] = []
      groups[type].push(doc)
    })
    const sorted = Object.entries(groups).map(([type, docs]) => {
      docs.sort((a, b) => new Date(b.recorded_at) - new Date(a.recorded_at))
      return { type, docs }
    })
    sorted.sort((a, b) => new Date(b.docs[0].recorded_at) - new Date(a.docs[0].recorded_at))
    return sorted
  }, [visibleDocs])

  const otherCount = useMemo(() => allDocuments.filter((d) => d.extracted_data?._other_flag).length, [allDocuments])

  const deleteAllDocuments = async () => {
    const ok = await confirm({ message: `Permanently delete ALL ${allDocuments.length} documents? This cannot be undone.` })
    if (!ok) return
    try {
      await mutateAction({
        key: mutationKey('document', 'all'),
        entity: 'document',
        id: 'all',
        action: 'delete',
        label: `${allDocuments.length} documents`,
        scopes: DOCUMENT_MUTATION_SCOPES,
        request: async () => {
          const failures = []
          for (const doc of allDocuments) {
            try {
              await api.delete(`/documents/${doc.id}`)
              removeDocumentCascade(doc.id)
            } catch (err) {
              failures.push(err)
            }
          }
          if (failures.length > 0) throw new Error(`Failed to delete ${failures.length} document${failures.length === 1 ? '' : 's'}`)
          return { deleted: allDocuments.length }
        },
        onSuccess: () => {
          setAllDocuments([])
          setDocuments([])
        },
      })
    } catch (err) {
      logger.error('Delete all documents failed', err)
    }
  }

  const loadNorms = useCallback(async () => {
    return loadResource('norms', async () => {
      const res = await api.get('/health/norms')
      return res.data.norms || {}
    }, {
      initialData: {},
      apply: setNorms,
      throwOnError: true,
    })
  }, [loadResource])

  const loadMetrics = useCallback(async () => {
    return loadResource('metrics', async () => {
      const res = await api.get('/health/metrics')
      return res.data || []
    }, {
      initialData: [],
      throwOnError: true,
      transform: (rows) => filterDeletedEntities('document', rows, metricSourceDocumentId),
      apply: async (rows) => {
        setMetrics(rows)
        dataPresence.current.metrics = rows.length > 0
        notifySectionData('section-metrics', rows.length > 0)
        notifySectionData('section-insights', dataPresence.current.metrics || dataPresence.current.documents)
        notifySectionData('section-correlation', rows.length > 1)
        if (rows.length > 0) {
          try {
            await loadNorms()
          } catch {
            setNorms({})
          }
        } else {
          setNorms({})
        }
      },
    })
  }, [filterDeletedEntities, loadNorms, loadResource, notifySectionData])

  const loadDocuments = useCallback(async () => {
    return loadResource('documents', async () => {
      const res = await api.get('/documents/')
      return res.data || []
    }, {
      initialData: [],
      throwOnError: true,
      transform: (rows) => filterDeletedEntities('document', rows),
      apply: (rawDocs) => {
        setAllDocuments(rawDocs)
        setDocuments(rawDocs.filter((d) => !d.extracted_data?._other_flag))
        dataPresence.current.documents = rawDocs.length > 0
        notifySectionData('section-documents', rawDocs.length > 0)
        notifySectionData('section-reports', rawDocs.length > 0)
        notifySectionData('section-insights', dataPresence.current.metrics || dataPresence.current.documents)
      },
    })
  }, [filterDeletedEntities, loadResource, notifySectionData])

  const mergeDocument = useCallback((doc) => {
    if (!doc?.id || isEntityDeleted?.('document', doc.id)) return
    const nextDocs = updateResource?.('documents', (current) => filterDeletedEntities('document', upsertDocument(current || [], doc))) || []
    setAllDocuments(nextDocs)
    setDocuments(nextDocs.filter((d) => !d.extracted_data?._other_flag))
    dataPresence.current.documents = nextDocs.length > 0
    notifySectionData('section-documents', nextDocs.length > 0)
    notifySectionData('section-reports', nextDocs.length > 0)
    notifySectionData('section-insights', dataPresence.current.metrics || dataPresence.current.documents)
  }, [filterDeletedEntities, isEntityDeleted, notifySectionData, updateResource])

  const removeDocumentCascade = useCallback((docId) => {
    const nextDocs = updateResource?.('documents', (current) =>
      filterDeletedEntities('document', (current || []).filter((d) => !sameId(d.id, docId)))
    ) || []
    setAllDocuments(nextDocs)
    setDocuments(nextDocs.filter((d) => !d.extracted_data?._other_flag))
    dataPresence.current.documents = nextDocs.length > 0
    const nextMetrics = updateResource?.('metrics', (current) =>
      filterDeletedEntities(
        'document',
        (current || []).filter((metric) => !sameId(metricSourceDocumentId(metric), docId)),
        metricSourceDocumentId
      )
    ) || []
    setMetrics(nextMetrics)
    dataPresence.current.metrics = nextMetrics.length > 0
    notifySectionData('section-documents', nextDocs.length > 0)
    notifySectionData('section-reports', nextDocs.length > 0)
    notifySectionData('section-metrics', nextMetrics.length > 0)
    notifySectionData('section-correlation', nextMetrics.length > 1)
    notifySectionData('section-insights', dataPresence.current.metrics || dataPresence.current.documents)
  }, [filterDeletedEntities, notifySectionData, updateResource])

  const loadNuggets = useCallback(async () => {
    return loadResource('nuggets', async () => {
      const res = await api.get('/health/nuggets')
      return res.data.nuggets || []
    }, {
      initialData: [],
      apply: setNuggets,
      throwOnError: true,
    })
  }, [loadResource])

  const loadSources = useCallback(async () => {
    return loadResource('sources', async () => {
      const res = await api.get('/analysis/sources')
      return res.data.sources
    }, {
      initialData: null,
      throwOnError: true,
      apply: (nextSources) => {
        setSources(nextSources)
        notifySectionData('section-stack', (nextSources?.supplements?.count || 0) > 0)
        notifySectionData('section-medications', (nextSources?.medications?.count || 0) > 0)
        notifySectionData('section-diagnoses', (nextSources?.diagnoses?.count || 0) > 0)
        notifySectionData('section-integrations', true)
      },
    })
  }, [loadResource, notifySectionData])

  const loadScorecard = useCallback(async () => {
    return loadResource('scorecard', async () => {
      const res = await api.get('/health/scorecard')
      return res.data
    }, {
      initialData: null,
      apply: setScorecard,
      throwOnError: true,
    })
  }, [loadResource])

  const loadData = useCallback(async () => {
    setLoading(true)
    setError('')
    setLoadingSteps(createLoadingSteps('pending'))
    const runStep = async (key, fn) => {
      setLoadingSteps((prev) => ({ ...prev, [key]: 'active' }))
      try {
        const value = await fn()
        setLoadingSteps((prev) => ({ ...prev, [key]: 'done' }))
        return value
      } catch (err) {
        setLoadingSteps((prev) => ({ ...prev, [key]: 'error' }))
        throw err
      }
    }
    const results = await Promise.allSettled([
      runStep('metrics', loadMetrics),
      runStep('documents', loadDocuments),
      runStep('nuggets', loadNuggets),
      runStep('sources', loadSources),
      runStep('scorecard', loadScorecard),
    ])
    if (results.every((r) => r.status === 'rejected')) {
      const err = results.find((r) => r.status === 'rejected')?.reason
      logger.error('Dashboard loadData failed', err)
      setError(extractApiError(err, 'Failed to load health data. Check your connection and try again.'))
    }
    initialLoadDone.current = true
    setLoading(false)
  }, [loadMetrics, loadDocuments, loadNuggets, loadSources, loadScorecard])

  useEffect(() => { loadData() }, [loadData])

  useEffect(() => {
    if (!initialLoadDone.current) return
    loadDocuments().catch((err) => logger.error('Dashboard documents refresh failed', err))
  }, [documentsVersion, loadDocuments])

  useEffect(() => {
    if (!initialLoadDone.current) return
    loadMetrics().catch((err) => logger.error('Dashboard metrics refresh failed', err))
  }, [metricsVersion, loadMetrics])

  useEffect(() => {
    if (!initialLoadDone.current) return
    if (!dataPresence.current.metrics) return
    loadNorms().catch((err) => logger.error('Dashboard norms refresh failed', err))
  }, [normsVersion, loadNorms])

  useEffect(() => {
    if (!initialLoadDone.current) return
    loadSources().catch((err) => logger.error('Dashboard sources refresh failed', err))
  }, [sourcesVersion, loadSources])

  useEffect(() => {
    if (!initialLoadDone.current) return
    loadScorecard().catch((err) => logger.error('Dashboard scorecard refresh failed', err))
  }, [scorecardVersion, loadScorecard])

  useEffect(() => {
    if (!initialLoadDone.current) return
    loadNuggets().catch((err) => logger.error('Dashboard nuggets refresh failed', err))
  }, [nuggetsVersion, loadNuggets])

  useEffect(() => {
    if (selectedDoc && isEntityDeleted?.('document', selectedDoc.id)) {
      setSelectedDoc(null)
    }
  }, [isEntityDeleted, selectedDoc])

  useEffect(() => {
    if (!initialLoadDone.current) return
    const timer = setTimeout(() => {
      const el = document.getElementById('section-documents')
      if (el) {
        const body = el.querySelector('.accordion-body')
        if (body?.classList.contains('collapsed')) {
          el.querySelector('.accordion-header')?.click()
        }
      }
    }, 400)
    return () => clearTimeout(timer)
  }, [documentsVersion])

  const { uploadFiles } = useFileUpload({ addToast })

  const onDrop = useCallback(async (files) => {
    if (!files || files.length === 0) return
    const batchId = uploadBatch.current + 1
    uploadBatch.current = batchId
    const entries = files.map((f) => {
      const fi = getFileIcon(f.name)
      const ext = (f.name || '').split('.').pop()?.toLowerCase()
      const canThumb = f.type?.startsWith('image/') || ext === 'pdf'
      const documentId = makeClientId()
      const jobId = `upload-${documentId}`
      const previewUrl = f.type?.startsWith('image/') ? URL.createObjectURL(f) : null
      if (previewUrl) previewUrls.current.add(previewUrl)
      return {
        id: jobId,
        documentId,
        file: f,
        name: f.name,
        status: 'uploading',
        pct: 0,
        stage: 'Waiting',
        error: null,
        Icon: fi.icon,
        color: fi.color,
        label: fi.label,
        canThumb,
        thumbnail_url: canThumb ? `/documents/pending/${documentId}/thumbnail` : null,
        _previewUrl: previewUrl,
        _pendingThumbnail: canThumb,
      }
    })
    setUploadState({ files: entries, done: 0, errors: [], exiting: false })
    setUploadResultsExiting(false)
    clearUploadResults()
    const entryByFile = new Map(entries.map((entry) => [entry.file, entry]))

    const results = await uploadFiles(files, {
      onDataChanged: markDataChanged,
      getFileOptions: (file) => {
        const entry = entryByFile.get(file)
        return entry ? { jobId: entry.id, documentId: entry.documentId } : {}
      },
      onFileProgress: (entryId, pct, _file, meta) => {
        setUploadState((prev) => {
          if (!prev) return prev
          const displayPct = meta?.displayPercent ?? pct
          const stage = meta?.stage || 'Uploading'
          return { ...prev, files: prev.files.map((e) => e.id === entryId ? { ...e, pct: Math.max(e.pct || 0, displayPct), stage } : e) }
        })
      },
    })

    let done = 0
    const mapped = []
    for (const r of results) {
      const entry = entryByFile.get(r.file)
      if (r.ok || r.isDuplicate) {
        done++
        setUploadState((prev) => {
          if (!prev) return prev
          return { ...prev, files: prev.files.map((e) => e.id === entry?.id ? { ...e, status: 'done', pct: 100, stage: 'Complete' } : e), done }
        })
        if (r.ok && r.data?.id && r.data?.document_type) mergeDocument(r.data)
        mapped.push({ ...r.data, _kind: r.isWearable ? 'wearable' : 'document', _fileName: r.file?.name, _uploadKey: entry?.id, _previewUrl: entry?._previewUrl })
      } else {
        done++
        setUploadState((prev) => {
          if (!prev) return prev
          return {
            ...prev,
            files: prev.files.map((e) => e.id === entry?.id ? { ...e, status: 'error', error: r.error, stage: 'Failed' } : e),
            done,
            errors: [...prev.errors, r.error || 'Upload failed'],
          }
        })
      }
    }

    setUploadResults(mapped.reverse())
    setTimeout(() => {
      if (uploadBatch.current !== batchId) return
      setUploadState((prev) => prev ? { ...prev, exiting: true } : prev)
    }, 2300)
    setTimeout(() => {
      if (uploadBatch.current !== batchId) return
      setUploadState(null)
    }, 2800)
    setTimeout(() => {
      if (uploadBatch.current === batchId) setUploadResultsExiting(true)
    }, 44500)
    setTimeout(() => {
      if (uploadBatch.current === batchId) {
        clearUploadResults()
        setUploadResultsExiting(false)
      }
      entries.forEach((entry) => {
        revokePreviewUrl(entry._previewUrl)
      })
    }, 45000)
  }, [clearUploadResults, revokePreviewUrl, uploadFiles, markDataChanged, mergeDocument])

  const { getRootProps, getInputProps, isDragActive, open: openFilePicker } = useDropzone({
    onDrop,
    accept: DROPZONE_ACCEPT,
    multiple: true,
  })

  useEffect(() => () => {
    previewUrls.current.forEach((url) => URL.revokeObjectURL(url))
    previewUrls.current.clear()
    uploadResultsRef.current = []
  }, [])

  const toggleTile = (type) => {
    setExpandedTiles((prev) => ({ ...prev, [type]: !prev[type] }))
  }

  const changeSmoothing = (val) => {
    setSmoothWindow(val)
    localStorage.setItem('chartSmoothing', String(val))
  }

  const changeDateRange = (val) => {
    setDateRange(val)
    localStorage.setItem('chartDateRange', String(val))
  }

  const { chartData, latestMetrics, historyByType } = useMemo(() => {
    const byType = {}
    const latest = {}
    const history = {}

    metrics.forEach((m) => {
      const type = m.metric_type
      if (!byType[type]) byType[type] = []
      if (!history[type]) history[type] = []

      const display = getDisplayValue(m)
      const point = {
        date: new Date(m.recorded_at).toLocaleDateString(),
        value: display.value,
        fullDate: m.recorded_at,
      }

      if (m.record_metadata?.parsed_value && typeof m.record_metadata.parsed_value === 'object') {
        Object.entries(m.record_metadata.parsed_value).forEach(([k, v]) => {
          if (typeof v === 'number') point[k] = v
        })
      }

      byType[type].push(point)
      history[type].push({ date: point.date, value: point.value, fullDate: point.fullDate })

      if (!latest[type] || new Date(m.recorded_at) > new Date(latest[type].recorded_at)) {
        latest[type] = m
      }
    })

    Object.keys(byType).forEach((k) => {
      byType[k].sort((a, b) => new Date(a.fullDate) - new Date(b.fullDate))
      history[k].sort((a, b) => new Date(a.fullDate) - new Date(b.fullDate))
    })

    if (smoothWindow > 1) {
      Object.keys(byType).forEach((type) => {
        byType[type] = smoothSMA(byType[type], null, smoothWindow)
      })
    }

    if (dateRange > 0) {
      const filter = (arr) => {
        if (!arr.length) return arr
        const newest = arr.reduce((max, d) => {
          const t = new Date(d.fullDate || d.date).getTime()
          return t > max ? t : max
        }, 0)
        const cutoff = new Date(newest)
        cutoff.setHours(0, 0, 0, 0)
        cutoff.setDate(cutoff.getDate() - dateRange)
        return arr.filter((d) => new Date(d.fullDate || d.date) >= cutoff)
      }
      Object.keys(byType).forEach((type) => {
        byType[type] = filter(byType[type])
        if (history[type]) history[type] = filter(history[type])
      })
    }

    return { chartData: byType, latestMetrics: latest, historyByType: history }
  }, [metrics, smoothWindow, dateRange])

  const BODY_COMPOSITE = new Set(['weight', 'bmi', 'body_fat_percentage', 'skeletal_muscle_mass', 'body_water', 'bmr', 'visceral_fat', 'height'])
  const HIDDEN_METRICS = new Set(['height'])

  const metricTypes = Object.keys(latestMetrics)
  const catOf = (t) => getMetricCategory(t, latestMetrics[t]?.source)
  const categories = {
    activity: metricTypes.filter((t) => catOf(t) === 'activity'),
    sleep: metricTypes.filter((t) => catOf(t) === 'sleep'),
    heart: metricTypes.filter((t) => catOf(t) === 'heart'),
    body: metricTypes.filter((t) => catOf(t) === 'body' && !BODY_COMPOSITE.has(t) && !HIDDEN_METRICS.has(t)),
    labs: metricTypes.filter((t) => catOf(t) === 'labs'),
    other: metricTypes.filter((t) => catOf(t) === 'other'),
  }
  const bodyCompositeTypes = metricTypes.filter((t) => catOf(t) === 'body' && BODY_COMPOSITE.has(t))
  const hasWeight = bodyCompositeTypes.includes('weight')

  if (loading) {
    return (
      <div className="page dashboard">
        <DashboardLoading steps={loadingSteps} definitions={LOAD_STEPS} />
      </div>
    )
  }

  if (error) {
    return (
      <div className="page dashboard">
        <ErrorState actionLabel="Retry" onAction={() => { setError(''); setLoading(true); loadData(); }}>
          <p><strong>Something went wrong</strong></p>
          <p>{error}</p>
        </ErrorState>
      </div>
    )
  }

  const $ = (id) => sectionStates[id] || { hasData: false, glowKey: 0 }
  const allDocsDeleting = getMutationState?.(mutationKey('document', 'all'))?.status === 'pending'
  const isFirstRun = !!sources && !(sources.metrics?.count > 0) && !(sources.documents?.count > 0)
  return (
    <div className="page dashboard">
      {isFirstRun && (
        <div className="dashboard-welcome">
          <h2>Let's build your health profile</h2>
          <p>Lifespan turns lab PDFs, GP notes, photos and wearable exports into one living picture of your health. Start with whatever is closest to hand:</p>
          <div className="welcome-steps">
            <button type="button" className="welcome-step" onClick={openFilePicker}>
              <FolderOpen size={18} />
              <strong>Drop a file</strong>
              <span>Any blood result, scan or letter — AI extracts the data</span>
            </button>
            <button type="button" className="welcome-step" onClick={() => document.getElementById('section-integrations')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>
              <Plug size={18} />
              <strong>Connect a source</strong>
              <span>Gmail, Drive, Calendar or your wearable</span>
            </button>
            <button type="button" className="welcome-step" onClick={() => window.dispatchEvent(new CustomEvent('lifespan:open-chat'))}>
              <MessageCircle size={18} />
              <strong>Just ask</strong>
              <span>Tell the AI what you take or how you slept</span>
            </button>
          </div>
        </div>
      )}
      <div {...getRootProps()} className={`dashboard-dropzone ${isDragActive ? 'active' : ''} ${uploadState ? 'uploading' : ''}`}>
        <input {...getInputProps()} />
        {uploadState ? (
          <UploadProgressList uploadState={uploadState} />
        ) : isDragActive ? (
          <div className="dropzone-content"><span className="dropzone-icon"><FolderOpen size={24} /></span><span>Drop to upload</span></div>
        ) : (
          <div className="dropzone-content">
            <span className="dropzone-icon"><FolderOpen size={24} /></span>
            <span>Drop health files here</span>
            <span className="dropzone-hint">PDF, images, CSV, ZIP — AI auto-categorises</span>
          </div>
        )}
      </div>

      {isDragActive && (
        <div className="drag-overlay" {...getRootProps()}>
          <div className="drag-overlay-content"><span>Drop files anywhere</span></div>
        </div>
      )}

      {uploadResults.length > 0 && (
        <UploadResultsTray exiting={uploadResultsExiting}>
          <TileGrid minTileWidth="180px" gap="0.5rem" className="tile-grid-compact" orderKey="uploads:results" reorderable>
            {uploadResults.map((result) => (
              <UploadResultTile key={result.id || result.document_id || result._uploadKey || result._fileName} result={result} onView={setSelectedDoc} />
            ))}
          </TileGrid>
        </UploadResultsTray>
      )}

      <AccordionSection id="section-integrations" title="Integrations" icon={getCategory('integrations').icon} defaultExpanded={true} muted={false}>
        <Suspense fallback={<LoadingState>Loading integrations...</LoadingState>}>
          <Integrations embedded />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-metrics" title="Metrics" icon={getCategory('metrics').icon} defaultExpanded={$('section-metrics').hasData} muted={!$('section-metrics').hasData} glowKey={$('section-metrics').glowKey}>
        {metricTypes.length === 0 && !scorecard?.vitals?.score ? null : (
          Object.entries(categories).map(([cat, types], catIdx) => {
            if (types.length === 0 && cat !== 'labs' && !(cat === 'body' && hasWeight)) return null
            if (cat === 'other' && types.length === 0) return null
            if (cat === 'labs' && types.length === 0 && (!scorecard?.labs?.marker_count || scorecard.labs.marker_count === 0)) return null

            let renderItems
            if (cat === 'labs') {
              const panelGroups = {}
              types.forEach((type) => {
                const slug = latestMetrics[type]?.record_metadata?.panel || 'other'
                if (!panelGroups[slug]) panelGroups[slug] = []
                panelGroups[slug].push({
                  metricType: type,
                  metric: latestMetrics[type],
                  history: historyByType[type],
                  chartData: chartData[type],
                })
              })
              renderItems = Object.entries(panelGroups).map(([panelSlug, markers]) => {
                const tileKey = `panel:${panelSlug}`
                return (
                  <HoverTile hover={tileHover} key={tileKey} hoverKey={tileKey} expanded={!!expandedTiles[tileKey]}>
                    {(viewSize, hoverProps) => (
                      <Tile
                        width={viewSize}
                        category={panelSlug}
                        className="metric-tile lab-panel-wrap"
                        watermark
                        onClick={() => toggleTile(tileKey)}
                        {...hoverProps}
                      >
                        <LabPanelTile
                          panelSlug={panelSlug}
                          markers={markers}
                          viewSize={viewSize}
                          isExpanded={!!expandedTiles[tileKey]}
                          norms={norms}
                        />
                      </Tile>
                    )}
                  </HoverTile>
                )
              })
            } else {
              renderItems = types.map((type) => {
                const display = getDisplayValue(latestMetrics[type])
                const comparableNorm = getComparableNorm(type, display, norms)
                const spectrumPos = spectrumPosition(display.value, comparableNorm)
                const n = comparableNorm
                let spectrumTitle = ''
                if (n) {
                  const val = typeof display.value === 'number' ? display.value.toFixed(1) : display.value
                  const unit = n.unit ? ` ${n.unit}` : ''
                  spectrumTitle = `Your ${getDisplayName(type)}: ${val}${unit}`
                  if (n.percentiles?.p50 != null) spectrumTitle += `\nPopulation median: ${n.percentiles.p50}${unit}`
                  if (n.optimal_range) spectrumTitle += `\nOptimal range: ${n.optimal_range}`
                  if (n.source) spectrumTitle += `\nSource: ${n.source}`
                }
                return (
                <HoverTile hover={tileHover} key={type} hoverKey={type} expanded={!!expandedTiles[type]}>
                  {(viewSize, hoverProps) => (
                    <Tile
                      width={viewSize}
                      category={cat}
                      className="metric-tile"
                      edgeSpectrum={spectrumPos}
                      spectrumTitle={spectrumTitle}
                      onClick={() => toggleTile(type)}
                      {...hoverProps}
                    >
                      <Suspense fallback={null}>
                        <MetricTile
                          metricType={type}
                          metric={latestMetrics[type]}
                          history={historyByType[type]}
                          chartData={chartData[type]}
                          smoothWindow={smoothWindow}
                          onChangeSmooth={changeSmoothing}
                          dateRange={dateRange}
                          onChangeDateRange={changeDateRange}
                          isExpanded={!!expandedTiles[type]}
                          viewSize={viewSize}
                          category={cat}
                          norm={comparableNorm}
                          norms={norms}
                        />
                      </Suspense>
                    </Tile>
                  )}
                </HoverTile>
              )})
            }

            return (
              <div className="metric-category" key={cat}>
                {(() => { const CatIcon = getCategory(cat).icon; return (
                <h3 className="section-title">
                  <CatIcon size={20} /> {getCategory(cat).label}
                </h3>
                ) })()}
                <TileGrid minTileWidth="300px" orderKey={`metrics:${cat}`} reorderable flow>
                  {catIdx === 0 && scorecard?.vitals && scorecard.vitals.contributors > 0 && (
                    <Tile width="half" category="body" className="metric-tile scorecard-tile" watermark>
                      <ScorecardCard kind="vitals" data={scorecard.vitals} />
                    </Tile>
                  )}
                  {catIdx === 0 && nuggets.length > 0 && (
                    <Tile width="half" category="other" className="metric-tile nugget-tile">
                      <NuggetTile nuggets={nuggets} />
                    </Tile>
                  )}
                  {cat === 'labs' && scorecard?.labs && scorecard.labs.marker_count > 0 && (
                    <Tile width="half" category="labs" className="metric-tile scorecard-tile" watermark>
                      <ScorecardCard kind="labs" data={scorecard.labs} />
                    </Tile>
                  )}
                  {cat === 'body' && hasWeight && (
                    (() => {
                      const tileKey = 'body-composition'
                      return (
                    <HoverTile hover={tileHover} key={tileKey} hoverKey={tileKey} expanded={!!expandedTiles[tileKey]}>
                      {(viewSize, hoverProps) => (
                        <Tile
                          width={viewSize}
                          category="body"
                          className="metric-tile body-comp-tile"
                          onClick={() => toggleTile(tileKey)}
                          {...hoverProps}
                        >
                          <BodyCompositionTile
                            weight={latestMetrics['weight']}
                            bmi={latestMetrics['bmi']}
                            bodyFat={latestMetrics['body_fat_percentage']}
                            muscle={latestMetrics['skeletal_muscle_mass']}
                            bodyWater={latestMetrics['body_water']}
                            bmr={latestMetrics['bmr']}
                            visceralFat={latestMetrics['visceral_fat']}
                            height={latestMetrics['height']}
                            isExpanded={!!expandedTiles[tileKey]}
                            viewSize={viewSize}
                          />
                        </Tile>
                      )}
                    </HoverTile>
                      )
                    })()
                  )}
                  {renderItems}
                  {Object.entries(insightTypes).map(([key, meta]) => {
                    if (meta.dashboard_subsection !== cat) return null
                    return (
                      <InsightTriggerTile
                        key={key}
                        typeKey={key}
                        typeMeta={meta}
                        insightsVersion={insightsVersion}
                        insightJob={insightJob}
                        sources={sources}
                        onView={(run) => setSelectedDoc(insightToDoc(run))}
                      />
                    )
                  })}
                </TileGrid>
              </div>
            )
          })
        )}
        {metricTypes.length > 0 && Object.keys(insightTypes).length > 0 && (() => {
          const generalTypes = Object.entries(insightTypes).filter(([, meta]) => meta.dashboard_section === 'metrics' && !meta.dashboard_subsection)
          if (generalTypes.length === 0) return null
          return (
            <TileGrid minTileWidth="300px" gap="0.875rem" style={{ marginTop: '0.5rem' }} orderKey="metrics:insights" reorderable flow>
              {generalTypes.map(([key, meta]) => (
                <InsightTriggerTile
                  key={key}
                  typeKey={key}
                  typeMeta={meta}
                  insightsVersion={insightsVersion}
                  insightJob={insightJob}
                  sources={sources}
                  onGenerateOverride={key === 'population_norms' ? startNormsChat : undefined}
                  generateRef={key === 'population_norms' ? normsGenerateRef : undefined}
                  onView={(run) => setSelectedDoc(insightToDoc(run))}
                />
              ))}
            </TileGrid>
          )
        })()}
      </AccordionSection>

      <AccordionSection id="section-correlation" title="Correlation" icon={getCategory('correlation').icon} defaultExpanded={$('section-correlation').hasData} muted={!$('section-correlation').hasData} glowKey={$('section-correlation').glowKey}>
        <Suspense fallback={<LoadingState>Loading correlation...</LoadingState>}>
          <HealthCorrelation
            embedded
            onDocumentClick={(docId) => {
              const doc = documents.find((d) => d.id === docId)
              if (doc) setSelectedDoc(doc)
            }}
          />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-reports" title="Reports" icon={getCategory('reports').icon} defaultExpanded={$('section-reports').hasData} muted={!$('section-reports').hasData} glowKey={$('section-reports').glowKey}>
        <Suspense fallback={<LoadingState>Loading reports...</LoadingState>}>
          <Reports embedded sources={sources} />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-insights" title="Insights" icon={getCategory('insights').icon} defaultExpanded={$('section-insights').hasData} muted={!$('section-insights').hasData} glowKey={$('section-insights').glowKey}>
        <Suspense fallback={<LoadingState>Loading insights...</LoadingState>}>
          <Insights embedded sources={sources} />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-stack" title="Supplement Stack" icon={getCategory('stack').icon} defaultExpanded={$('section-stack').hasData} muted={!$('section-stack').hasData} glowKey={$('section-stack').glowKey}>
        <Suspense fallback={<LoadingState>Loading stack...</LoadingState>}>
          <Stack embedded scorecard={scorecard} />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-shopping" title="Shopping" icon={getCategory('shopping').icon} defaultExpanded={true} muted={false} glowKey={$('section-shopping').glowKey}>
        <Suspense fallback={<LoadingState>Loading shopping...</LoadingState>}>
          <Shopping embedded />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-medications" title="Medications" icon={getCategory('medications').icon} defaultExpanded={$('section-medications').hasData} muted={!$('section-medications').hasData} glowKey={$('section-medications').glowKey}>
        <Suspense fallback={<LoadingState>Loading medications...</LoadingState>}>
          <Medications embedded scorecard={scorecard} />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-diagnoses" title="Diagnoses" icon={getCategory('diagnoses').icon} defaultExpanded={$('section-diagnoses').hasData} muted={!$('section-diagnoses').hasData} glowKey={$('section-diagnoses').glowKey}>
        <Suspense fallback={<LoadingState>Loading diagnoses...</LoadingState>}>
          <Diagnoses embedded scorecard={scorecard} />
        </Suspense>
      </AccordionSection>

      <AccordionSection id="section-documents" title="Documents" icon={getCategory('documents').icon} defaultExpanded={$('section-documents').hasData} muted={!$('section-documents').hasData} glowKey={$('section-documents').glowKey}
        actions={
          <div className="doc-section-actions">
            {sources && <DataSourcesSummary sources={sources} kinds={['documents']} documentTypes={documentTypes} />}
            <div className="doc-section-controls">
              <Tooltip content="Show other documents">
                <ToggleSwitch checked={otherCount > 0 && showOther} onChange={setShowOther} count={otherCount} disabled={otherCount === 0} />
              </Tooltip>
              {allDocuments.length > 0 && (
                <Tooltip content={allDocsDeleting ? 'Deleting documents' : 'Delete all documents'}>
                  <button className="btn-ghost btn-small btn-icon doc-delete-all" onClick={deleteAllDocuments} disabled={allDocsDeleting} aria-label="Delete all documents">
                    <Trash2 size={14} />
                  </button>
                </Tooltip>
              )}
            </div>
          </div>
        }
      >
        {visibleDocs.length === 0 ? null : (
          <div className="doc-groups">
            {groupedDocs.map(({ type, docs }) => {
              const meta = getDocumentType(type)
              const isOpen = expandedGroups[type] ?? false

              const delDoc = async (id) => {
                const ok = await confirm({ message: 'Delete this document?' })
                if (!ok) return
                try {
                  await mutateAction({
                    key: mutationKey('document', id),
                    entity: 'document',
                    id,
                    action: 'delete',
                    label: 'document',
                    scopes: DOCUMENT_MUTATION_SCOPES,
                    request: () => api.delete(`/documents/${id}`),
                    onSuccess: () => removeDocumentCascade(id),
                  })
                } catch (err) {
                  logger.error('Document delete failed', err)
                }
              }
              const rescanDoc = async (id) => {
                const ok = await confirm({
                  title: 'Rescan document?',
                  message: 'This will run AI extraction again for this document and update its derived health data. Continue?',
                  confirmLabel: 'Rescan',
                })
                if (!ok) return
                try {
                  await mutateAction({
                    key: mutationKey('document', id),
                    entity: 'document',
                    id,
                    action: 'refresh',
                    label: 'document',
                    scopes: DOCUMENT_MUTATION_SCOPES,
                    request: () => api.post(`/documents/${id}/process`, null, { timeout: 180000 }),
                    onSuccess: () => loadDocuments(),
                  })
                } catch (err) {
                  logger.error('Document rescan failed', err)
                }
              }

              return (
                <div key={type} className={`doc-group${isOpen ? ' open' : ''}`}>
                  <div className="doc-group-header" onClick={() => setExpandedGroups((p) => ({ ...p, [type]: !isOpen }))}>
                    {(() => { const DocIcon = meta.icon; return <span className="doc-group-icon"><DocIcon size={16} /></span> })()}
                    <span className="doc-group-name">{meta.label}</span>
                    <SignalBadge tone="meta" category={type} size="sm">{docs.length}</SignalBadge>
                    <span className="doc-group-chevron">{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>
                  </div>
                  {isOpen && (
                    <TileGrid minTileWidth="280px" gap="0.65rem" orderKey={`documents:${type}`} reorderable>
                      {docs.map((doc) => {
                        const docMutation = getMutationState?.(mutationKey('document', doc.id))
                        const docDeleting = allDocsDeleting || (docMutation?.status === 'pending' && docMutation?.action === 'delete')
                        const docRefreshing = docMutation?.status === 'pending' && docMutation?.action === 'refresh'
                        const pendingLabel = docDeleting ? 'Deleting' : docRefreshing ? 'Rescanning' : ''
                        return (
                        <HoverTile hover={tileHover} key={doc.id} hoverKey={doc.id} expanded={false}>
                          {(viewSize, hoverProps) => (
                            <Tile category={doc.document_type} className="document-card" width={viewSize} watermark
                              onClick={() => setSelectedDoc(doc)} onRemove={() => delDoc(doc.id)}
                              onRefresh={() => rescanDoc(doc.id)}
                              refreshLabel="Rescan document"
                              refreshTooltip="Rescan document"
                              refreshLoading={docRefreshing}
                              refreshDisabled={docRefreshing || docDeleting}
                              pendingState={pendingLabel}
                              pendingLabel={pendingLabel}
                              {...hoverProps}
                            >
                              <DocumentCard doc={doc} documentTypes={documentTypes} />
                            </Tile>
                          )}
                        </HoverTile>
                      )})}
                    </TileGrid>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </AccordionSection>

      {selectedDoc && (
        <DocumentViewer
          title={resolveDocTitle(selectedDoc)}
          content={selectedDoc.extracted_data?.content_md}
          extractions={selectedDoc.extracted_data || {}}
          thumbnailUrl={selectedDoc.thumbnail_url}
          documentId={selectedDoc.id}
          onClose={() => setSelectedDoc(null)}
          onDelete={async () => {
            const ok = await confirm({ message: 'Delete this document?' })
            if (!ok) return
            const docId = selectedDoc.id
            try {
              await mutateAction({
                key: mutationKey('document', docId),
                entity: 'document',
                id: docId,
                action: 'delete',
                label: 'document',
                scopes: DOCUMENT_MUTATION_SCOPES,
                request: () => api.delete(`/documents/${docId}`),
                onSuccess: () => {
                  removeDocumentCascade(docId)
                  setSelectedDoc(null)
                },
              })
            } catch (err) {
              logger.error('Document delete failed', err)
            }
          }}
        />
      )}
    </div>
  )
}
