import { createContext, useContext, useEffect, useState, useCallback, useRef, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from './AuthContext'
import { logger } from '../services/logger'
import api from '../services/api'
import { tokenExpired, fetchWsTicket, performLogout } from '../services/authBus'
import { normaliseScopes, mergeAction, normaliseEntityLabel, mutationCopy, isDeleteAction, mutationErrorMessage, visualKey, scopesFromPayload, isActionFinished } from '../utils/processing'
import ProcessingStatusBar from '../components/ProcessingStatusBar'

const CLOSE_AUTH_FAILED = 4001
const ACTION_TTL_MS = 8000
const TOAST_TTL_MS = 6000
const MUTATION_TTL_MS = 1200
const DELETE_TOMBSTONE_TTL_MS = 60000
const DATA_CHANGE_DEBOUNCE_MS = 80
const DERIVED_DATA_CHANGE_DELAY_MS = 120
const ALL_DATA_SCOPES = ['documents', 'metrics', 'norms', 'supplements', 'medications', 'diagnoses', 'stack', 'procurement', 'reports', 'insights', 'integrations', 'sources', 'scorecard', 'correlation', 'nuggets']

const ROUTE_SECTIONS = {
  '/integrations': 'section-integrations',
  '/correlation': 'section-correlation',
  '/reports': 'section-reports',
  '/insights': 'section-insights',
  '/stack': 'section-stack',
  '/procurement': 'section-procurement',
  '/documents': 'section-documents',
  '/metrics': 'section-metrics',
}

const ProcessingContext = createContext(null)
const ProcessingActionsContext = createContext(null)
const ProcessingJobsContext = createContext(null)
const ProcessingDataContext = createContext(null)
const ProcessingMutationsContext = createContext(null)
const ProcessingResourcesContext = createContext(null)
const ProcessingVisualsContext = createContext(null)
const ProcessingSectionsContext = createContext(null)
const ProcessingDocumentContext = createContext(null)

export function mutationKey(entity, id) {
  return [entity, id].filter((part) => part !== undefined && part !== null && part !== '').join(':')
}

export function ProcessingProvider({ children }) {
  const { token } = useAuth()
  const navigate = useNavigate()
  const [connected, setConnected] = useState(false)
  const [jobs, setJobs] = useState({})
  const [dataVersions, setDataVersions] = useState({})
  const [visuals, setVisuals] = useState([])
  const [scratchPadOpen, setScratchPadOpen] = useState(false)
  const [sectionStates, setSectionStates] = useState({})
  const [openDocument, setOpenDocument] = useState(null)
  const [mutations, setMutations] = useState({})
  const [deleteTombstones, setDeleteTombstones] = useState({})
  const [resources, setResources] = useState({})

  const notifySectionData = useCallback((sectionId, hasData) => {
    setSectionStates((prev) => {
      const prevState = prev[sectionId]
      const prevGlowKey = prevState?.glowKey || 0
      return {
        ...prev,
        [sectionId]: {
          hasData,
          glowKey: hasData ? prevGlowKey + 1 : prevGlowKey,
        },
      }
    })
  }, [])
  const ws = useRef(null)
  const reconnectTimer = useRef(null)
  const reconnectAttempts = useRef(0)
  const openedOnce = useRef(false)
  const pendingScopes = useRef(new Set())
  const pendingDerivedScopes = useRef(new Set())
  const dataTimer = useRef(null)
  const derivedDataTimer = useRef(null)
  const mutationSequence = useRef(0)
  const deleteTombstonesRef = useRef({})
  const resourceRequests = useRef({})
  const resourcesRef = useRef({})

  const clearVisuals = useCallback(() => setVisuals([]), [])
  const removeVisual = useCallback((id) => {
    setVisuals((prev) => prev.filter((visual) => visual._id !== id && visual._key !== id && visual.document_id !== id))
  }, [])
  const toggleScratchPad = useCallback(() => setScratchPadOpen((o) => !o), [])

  const bumpDataVersions = useCallback((scopes) => {
    const scopesToBump = normaliseScopes(scopes)
    if (scopesToBump.length === 0) return
    setDataVersions((prev) => {
      const next = { ...prev }
      scopesToBump.forEach((scope) => { next[scope] = (next[scope] || 0) + 1 })
      return next
    })
  }, [])

  const markDataChanged = useCallback((scopes) => {
    const normalized = normaliseScopes(scopes)
    if (normalized.length === 0) return

    if (normalized.includes('documents')) {
      bumpDataVersions(['documents'])
      const derivedScopes = normalized.filter((scope) => scope !== 'documents')
      if (derivedScopes.length > 0) {
        derivedScopes.forEach((scope) => pendingDerivedScopes.current.add(scope))
        if (derivedDataTimer.current) clearTimeout(derivedDataTimer.current)
        derivedDataTimer.current = setTimeout(() => {
          const scopesToBump = [...pendingDerivedScopes.current]
          pendingDerivedScopes.current.clear()
          derivedDataTimer.current = null
          bumpDataVersions(scopesToBump)
        }, DERIVED_DATA_CHANGE_DELAY_MS)
      }
      return
    }

    normalized.forEach((scope) => pendingScopes.current.add(scope))
    if (dataTimer.current) clearTimeout(dataTimer.current)
    dataTimer.current = setTimeout(() => {
      const scopesToBump = [...pendingScopes.current]
      pendingScopes.current.clear()
      dataTimer.current = null
      bumpDataVersions(scopesToBump)
    }, DATA_CHANGE_DEBOUNCE_MS)
  }, [bumpDataVersions])

  const addToast = useCallback((toast) => {
    const id = toast.id || ('toast-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6))
    const variant = toast.variant || (toast.type === 'error' ? 'error' : 'info')
    const groupKey = toast.groupKey || null
    const active = !!toast._active
    const entry = {
      id,
      jobType: toast.jobType || 'toast',
      title: toast.title || toast.message || 'Action',
      lastEvent: active ? 'job.stage' : variant === 'error' ? 'job.failed' : 'job.completed',
      stage: toast.stage ?? (active ? toast.message || '' : ''),
      groupKey: groupKey,
      percent: toast.percent ?? (active ? null : 100),
      timestamp: Date.now() / 1000,
      _finishedAt: active ? null : Date.now(),
      _failed: variant === 'error',
      _variant: variant,
      _isToast: true,
      events: [],
    }
    setJobs((prev) => ({
      ...prev,
      [id]: mergeAction(prev[id], entry),
    }))
  }, [])

  const clearMutation = useCallback((key, startedAt, delay = MUTATION_TTL_MS) => {
    setTimeout(() => {
      setMutations((prev) => {
        if (prev[key]?.startedAt !== startedAt) return prev
        const next = { ...prev }
        delete next[key]
        return next
      })
    }, delay)
  }, [])

  const tombstoneDelete = useCallback((key, ttl = DELETE_TOMBSTONE_TTL_MS) => {
    if (!key) return
    const expiresAt = Date.now() + ttl
    const next = { ...deleteTombstonesRef.current, [key]: expiresAt }
    deleteTombstonesRef.current = next
    setDeleteTombstones(next)
    setTimeout(() => {
      if (deleteTombstonesRef.current[key] !== expiresAt) return
      const cleared = { ...deleteTombstonesRef.current }
      delete cleared[key]
      deleteTombstonesRef.current = cleared
      setDeleteTombstones(cleared)
    }, ttl)
  }, [])

  const clearDeleteTombstone = useCallback((key) => {
    if (!key) return
    if (!deleteTombstonesRef.current[key]) return
    const next = { ...deleteTombstonesRef.current }
    delete next[key]
    deleteTombstonesRef.current = next
    setDeleteTombstones(next)
  }, [])

  const loadResource = useCallback(async (key, loader, {
    transform,
    apply,
    onError,
    initialData = null,
    keepPreviousData = true,
    silent = false,
    throwOnError = false,
  } = {}) => {
    if (!key || !loader) return null
    const requestId = (resourceRequests.current[key] || 0) + 1
    resourceRequests.current[key] = requestId
    const existingResource = resourcesRef.current[key]
    const hasData = existingResource?.loaded || existingResource?.data != null || initialData != null
    resourcesRef.current = {
      ...resourcesRef.current,
      [key]: {
        ...(existingResource || {}),
        data: existingResource?.data ?? initialData,
        loading: !(silent || (keepPreviousData && hasData)),
        refreshing: silent || (keepPreviousData && hasData),
        error: null,
        loaded: existingResource?.loaded || false,
      },
    }
    setResources(resourcesRef.current)

    try {
      const raw = await loader()
      if (resourceRequests.current[key] !== requestId) return null
      const data = transform ? transform(raw) : raw
      const nextEntry = {
        data,
        loading: false,
        refreshing: false,
        error: null,
        loaded: true,
        updatedAt: Date.now(),
      }
      resourcesRef.current = {
        ...resourcesRef.current,
        [key]: nextEntry,
      }
      setResources(resourcesRef.current)
      await apply?.(data)
      return data
    } catch (err) {
      if (resourceRequests.current[key] === requestId) {
        const existing = resourcesRef.current[key] || { data: initialData }
        resourcesRef.current = {
          ...resourcesRef.current,
          [key]: {
            ...existing,
            loading: false,
            refreshing: false,
            error: err,
            loaded: existing.loaded || false,
          },
        }
        setResources(resourcesRef.current)
      }
      onError?.(err)
      if (throwOnError) throw err
      return null
    }
  }, [])

  const updateResource = useCallback((key, updater) => {
    if (!key || !updater) return null
    const existing = resourcesRef.current[key] || {}
    const nextData = updater(existing.data)
    const nextEntry = {
      ...existing,
      data: nextData,
      loading: false,
      refreshing: false,
      error: null,
      loaded: true,
      updatedAt: Date.now(),
    }
    resourcesRef.current = {
      ...resourcesRef.current,
      [key]: nextEntry,
    }
    setResources(resourcesRef.current)
    return nextData
  }, [])

  const mutateAction = useCallback(async ({
    key,
    entity = 'item',
    id,
    action = 'update',
    label,
    title,
    scopes = [],
    request,
    activeMessage,
    successMessage,
    errorMessage,
    toast = true,
    groupKey,
    keepStateMs = MUTATION_TTL_MS,
    onStart,
    onSuccess,
    onError,
    onSettled,
  }) => {
    if (!request) throw new Error('mutateAction requires a request')
    const fallbackId = `${action}-${++mutationSequence.current}`
    const resolvedKey = key || mutationKey(entity, id ?? fallbackId)
    const entityLabel = label || normaliseEntityLabel(entity)
    const copy = mutationCopy(action)
    const startedAt = Date.now()
    const baseEntry = {
      key: resolvedKey,
      entity,
      id,
      action,
      label: entityLabel,
      title: title || `${copy.active} ${entityLabel}`,
      scopes: normaliseScopes(scopes),
      status: 'pending',
      error: null,
      startedAt,
      finishedAt: null,
    }

    setMutations((prev) => ({ ...prev, [resolvedKey]: baseEntry }))
    onStart?.()
    if (toast) {
      addToast({
        id: `mutation-${resolvedKey}`,
        jobType: 'mutation',
        title: baseEntry.title,
        stage: activeMessage || copy.active,
        percent: null,
        groupKey: groupKey || `mutation:${entity}`,
        action,
        _active: true,
      })
    }

    try {
      const result = await request()
      if (isDeleteAction(action)) tombstoneDelete(resolvedKey)
      onSuccess?.(result)
      setMutations((prev) => ({
        ...prev,
        [resolvedKey]: {
          ...baseEntry,
          status: 'success',
          result,
          finishedAt: Date.now(),
        },
      }))
      if (baseEntry.scopes.length > 0) markDataChanged(baseEntry.scopes)
      if (toast) {
        addToast({
          id: `mutation-${resolvedKey}`,
          jobType: 'mutation',
          title: baseEntry.title,
          stage: successMessage || copy.success,
          variant: 'success',
          percent: 100,
          groupKey: groupKey || `mutation:${entity}`,
          action,
        })
      }
      clearMutation(resolvedKey, startedAt, keepStateMs)
      return result
    } catch (err) {
      if (isDeleteAction(action)) clearDeleteTombstone(resolvedKey)
      const message = errorMessage || mutationErrorMessage(err, copy.error)
      setMutations((prev) => ({
        ...prev,
        [resolvedKey]: {
          ...baseEntry,
          status: 'error',
          error: message,
          rawError: err,
          finishedAt: Date.now(),
        },
      }))
      onError?.(err)
      if (toast) {
        addToast({
          id: `mutation-${resolvedKey}`,
          jobType: 'mutation',
          title: baseEntry.title,
          stage: message,
          variant: 'error',
          percent: 100,
          groupKey: groupKey || `mutation:${entity}`,
          action,
        })
      }
      clearMutation(resolvedKey, startedAt, keepStateMs * 2)
      throw err
    } finally {
      onSettled?.()
    }
  }, [addToast, clearDeleteTombstone, clearMutation, markDataChanged, tombstoneDelete])

  const normalizeEvent = useCallback((msg) => {
    const type = msg.type || ''
    const p = msg.payload || {}

    if (!type.startsWith('job.')) return null
    if (!msg.job_id) {
      logger.warn('Processing WS - job event missing job_id', type)
      return null
    }

    const detail = p.detail || {}
    const result = p.result || {}
    const failed = type === 'job.failed'
    const finished = type === 'job.completed' || failed
    return {
      id: msg.job_id,
      jobType: p.job_type || 'job',
      title: p.title || 'Processing',
      groupKey: p.group_key || '',
      activityId: detail.activity_id || result.activity_id || p.activity_id || '',
      lastEvent: type,
      stage: p.stage || result.message || '',
      percent: p.percent ?? null,
      error: p.error || null,
      categories: p.categories || (result.category ? [result.category] : []),
      tools: detail.tools || result.tools_used || [],
      filename: result.filename || p.filename || p.title || '',
      category: result.category || p.category || '',
      isOther: result.is_other || p.is_other || false,
      timestamp: msg.timestamp,
      events: [msg],
      _finishedAt: finished ? Date.now() : null,
      _failed: failed,
    }
  }, [])

  const connect = useCallback(async () => {
    const tok = localStorage.getItem('token')
    if (!tok) return
    if (tokenExpired(tok)) {
      performLogout({ redirect: true })
      return
    }
    if (ws.current && [WebSocket.CONNECTING, WebSocket.OPEN].includes(ws.current.readyState)) return

    let ticket
    try {
      ticket = await fetchWsTicket(api)
    } catch (err) {
      const status = err?.response?.status
      if (status === 401 || status === 403) {
        logger.warn('Processing WS — ticket fetch returned auth error, interceptor handling')
        return
      }
      logger.warn('Processing WS — ticket fetch failed (status', status, '), scheduling retry')
      const attempts = reconnectAttempts.current + 1
      reconnectAttempts.current = attempts
      if (attempts <= 3) {
        const delay = Math.min(1000 * Math.pow(2, attempts), 15000)
        reconnectTimer.current = setTimeout(() => connect(), delay)
      }
      return
    }

    const wsUrl = (window.location.protocol === 'https:' ? 'wss://' : 'ws://') + window.location.host + '/ws/processing?ticket=' + ticket

    try {
      ws.current = new WebSocket(wsUrl)

      ws.current.onopen = () => {
        logger.info('Processing WS connected')
        setConnected(true)
        setJobs({})
        reconnectAttempts.current = 0
        if (openedOnce.current) markDataChanged(ALL_DATA_SCOPES)
        openedOnce.current = true
        if (reconnectTimer.current) {
          clearTimeout(reconnectTimer.current)
          reconnectTimer.current = null
        }
      }

      ws.current.onmessage = (event) => {
        let msg
        try {
          msg = JSON.parse(event.data)
        } catch {
          logger.warn('Processing WS — failed to parse message')
          return
        }
        if (msg.type === 'pong') return

        if (msg.type === 'visual.push') {
          const payload = msg.payload || {}
          const key = visualKey(payload)
          setVisuals((prev) => {
            if (prev.some((visual) => visual._key === key)) return prev
            return [{ ...payload, _key: key, _id: 'v-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6) }, ...prev]
          })
          setScratchPadOpen(true)
          return
        }
        if (msg.type === 'visual.clear') {
          setVisuals([])
          return
        }
        if (msg.type === 'data.changed') {
          markDataChanged(scopesFromPayload(msg.payload || {}))
          return
        }
        if (msg.type === 'ui.open_document') {
          setOpenDocument(msg.payload)
          return
        }
        if (msg.type === 'ui.navigate_to') {
          const { route, section } = msg.payload
          const targetSection = section || ROUTE_SECTIONS[route]
          const targetRoute = targetSection ? '/' : route
          if (targetRoute && window.location.pathname !== targetRoute) {
            navigate(targetRoute)
          }
          if (targetSection) {
            setTimeout(() => {
              const el = document.getElementById(targetSection)
              if (!el) return
              const sec = el.closest('.accordion-section')
              if (sec) {
                const body = sec.querySelector('.accordion-body')
                const header = sec.querySelector('.accordion-header')
                if (body && body.classList.contains('collapsed')) header.click()
              }
              el.scrollIntoView({ behavior: 'smooth', block: 'start' })
            }, 120)
          } else {
            navigate(route || '/')
          }
          return
        }

        const normalized = normalizeEvent(msg)
        if (!normalized) return

        setJobs((prev) => {
          const existing = prev[normalized.id]
          const merged = mergeAction(existing, normalized)
          return { ...prev, [normalized.id]: merged }
        })
      }

      ws.current.onclose = (event) => {
        logger.warn('Processing WS closed (code', event.code, ')')
        setConnected(false)

        if (event.code === CLOSE_AUTH_FAILED) {
          const tok = localStorage.getItem('token')
          if (!tok || tokenExpired(tok)) {
            logger.info('Processing WS — auth failed and token is expired, redirecting to login')
            performLogout({ redirect: true })
            return
          }
          logger.info('Processing WS — ticket rejected, fetching a fresh ticket')
          const attempts = reconnectAttempts.current + 1
          reconnectAttempts.current = attempts
          if (attempts <= 3) {
            reconnectTimer.current = setTimeout(() => connect(), 500)
          } else {
            logger.error('Processing WS — ticket rejected repeatedly, leaving session signed in')
          }
          return
        }

        const tok = localStorage.getItem('token')
        if (!tok || tokenExpired(tok)) {
          logger.info('Processing WS — token expired or missing, redirecting to login')
          performLogout({ redirect: true })
          return
        }

        const attempts = reconnectAttempts.current + 1
        reconnectAttempts.current = attempts
        if (attempts <= 3) {
          const delay = Math.min(1000 * Math.pow(2, attempts), 15000)
          logger.info('Processing WS — reconnecting in', delay, 'ms (attempt', attempts, ')')
          reconnectTimer.current = setTimeout(() => connect(), delay)
        } else {
          logger.error('Processing WS — max reconnection attempts reached, redirecting to login')
          performLogout({ redirect: true })
        }
      }

      ws.current.onerror = () => {
        logger.warn('Processing WS error')
        ws.current?.close()
      }
    } catch {
      logger.warn('Processing WS — failed to create WebSocket')
      setConnected(false)
    }
  }, [normalizeEvent, markDataChanged, navigate])

  useEffect(() => {
    if (token && !connected) {
      connect()
    }
  }, [token, connected, connect])

  useEffect(() => {
    return () => {
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current)
      if (dataTimer.current) clearTimeout(dataTimer.current)
      if (derivedDataTimer.current) clearTimeout(derivedDataTimer.current)
      ws.current?.close()
    }
  }, [])

  useEffect(() => {
    const onRateLimit = (e) => addToast({ message: e.detail, variant: 'warning' })
    window.addEventListener('lifespan:ratelimit', onRateLimit)
    return () => window.removeEventListener('lifespan:ratelimit', onRateLimit)
  }, [addToast])

  useEffect(() => {
    const onLogout = () => {
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current)
        reconnectTimer.current = null
      }
      reconnectAttempts.current = 0
      try { ws.current?.close(1000, 'logout') } catch {}
      setConnected(false)
      setJobs({})
      setMutations({})
      setResources({})
      resourcesRef.current = {}
      resourceRequests.current = {}
      deleteTombstonesRef.current = {}
      setDeleteTombstones({})
    }
    window.addEventListener('auth:logout', onLogout)
    return () => window.removeEventListener('auth:logout', onLogout)
  }, [])

  useEffect(() => {
    resourcesRef.current = resources
  }, [resources])

  useEffect(() => {
    const interval = setInterval(() => {
      setJobs((prev) => {
        const next = {}
        Object.values(prev).forEach((j) => {
          if (j._finishedAt === null) {
            next[j.id] = j
            return
          }
          const ttl = j._isToast ? TOAST_TTL_MS : ACTION_TTL_MS
          if (Date.now() - j._finishedAt < ttl) next[j.id] = j
        })
        return next
      })
    }, 2000)
    return () => clearInterval(interval)
  }, [])

  const activeJobs = useMemo(() =>
    Object.values(jobs).filter(
      (j) => j.lastEvent && !isActionFinished(j)
    ), [jobs])

  const getMutationState = useCallback((key) => mutations[key] || null, [mutations])
  const isMutating = useCallback((key) => mutations[key]?.status === 'pending', [mutations])
  const isEntityDeleted = useCallback((entity, id) => {
    if (id === undefined || id === null) return false
    const key = mutationKey(entity, id)
    return !!deleteTombstonesRef.current[key]
  }, [])
  const filterDeletedEntities = useCallback((entity, items, getId = (item) => item?.id) => {
    if (!Array.isArray(items)) return []
    return items.filter((item) => !isEntityDeleted(entity, getId(item)))
  }, [isEntityDeleted])

  const actionsCtx = useMemo(() => ({
    addToast, markDataChanged, mutateAction,
  }), [addToast, markDataChanged, mutateAction])

  const jobsCtx = useMemo(() => ({
    connected, activeJobs,
  }), [connected, activeJobs])

  const mutationsCtx = useMemo(() => ({
    mutations, getMutationState, isMutating,
    deleteTombstones, isEntityDeleted, filterDeletedEntities,
  }), [mutations, getMutationState, isMutating, deleteTombstones, isEntityDeleted, filterDeletedEntities])

  const resourcesCtx = useMemo(() => ({
    resources, loadResource, updateResource,
  }), [resources, loadResource, updateResource])

  const visualsCtx = useMemo(() => ({
    visuals, clearVisuals, removeVisual, scratchPadOpen, toggleScratchPad,
  }), [visuals, clearVisuals, removeVisual, scratchPadOpen, toggleScratchPad])

  const sectionsCtx = useMemo(() => ({
    sectionStates, notifySectionData,
  }), [sectionStates, notifySectionData])

  const documentCtx = useMemo(() => ({
    openDocument, setOpenDocument,
  }), [openDocument])

  const ctx = useMemo(() => ({
    connected, activeJobs, addToast, dataVersions, markDataChanged,
    mutations, mutateAction, getMutationState, isMutating,
    resources, loadResource, updateResource,
    deleteTombstones, isEntityDeleted, filterDeletedEntities,
    visuals, clearVisuals, removeVisual, scratchPadOpen, toggleScratchPad,
    sectionStates, notifySectionData, openDocument, setOpenDocument,
  }), [connected, activeJobs, addToast, dataVersions, markDataChanged, mutations, mutateAction, getMutationState, isMutating, resources, loadResource, updateResource, deleteTombstones, isEntityDeleted, filterDeletedEntities, visuals, clearVisuals, removeVisual, scratchPadOpen, toggleScratchPad, sectionStates, notifySectionData, openDocument])

  return (
    <ProcessingActionsContext.Provider value={actionsCtx}>
      <ProcessingJobsContext.Provider value={jobsCtx}>
        <ProcessingDataContext.Provider value={dataVersions}>
          <ProcessingMutationsContext.Provider value={mutationsCtx}>
            <ProcessingResourcesContext.Provider value={resourcesCtx}>
              <ProcessingVisualsContext.Provider value={visualsCtx}>
                <ProcessingSectionsContext.Provider value={sectionsCtx}>
                  <ProcessingDocumentContext.Provider value={documentCtx}>
                    <ProcessingContext.Provider value={ctx}>
                      {children}
                      <ProcessingStatusBar actions={Object.values(jobs)} connected={connected} />
                    </ProcessingContext.Provider>
                  </ProcessingDocumentContext.Provider>
                </ProcessingSectionsContext.Provider>
              </ProcessingVisualsContext.Provider>
            </ProcessingResourcesContext.Provider>
          </ProcessingMutationsContext.Provider>
        </ProcessingDataContext.Provider>
      </ProcessingJobsContext.Provider>
    </ProcessingActionsContext.Provider>
  )
}

export function useProcessing() {
  return useContext(ProcessingContext)
}

export function useProcessingActions() {
  return useContext(ProcessingActionsContext) || {}
}

export function useProcessingJobs() {
  return useContext(ProcessingJobsContext) || { connected: false, activeJobs: [] }
}

export function useProcessingMutations() {
  return useContext(ProcessingMutationsContext) || {}
}

export function useProcessingResources() {
  return useContext(ProcessingResourcesContext) || {}
}

export function useProcessingVisuals() {
  return useContext(ProcessingVisualsContext) || {
    visuals: [],
    clearVisuals: () => {},
    removeVisual: () => {},
    scratchPadOpen: false,
    toggleScratchPad: () => {},
  }
}

export function useProcessingSections() {
  return useContext(ProcessingSectionsContext) || {
    sectionStates: {},
    notifySectionData: () => {},
  }
}

export function useProcessingDocument() {
  return useContext(ProcessingDocumentContext) || {
    openDocument: null,
    setOpenDocument: () => {},
  }
}

export function useMutationState(key) {
  const mutationsCtx = useContext(ProcessingMutationsContext)
  const combinedCtx = useContext(ProcessingContext)
  const ctx = mutationsCtx || combinedCtx
  if (!ctx || !key) return null
  return ctx.mutations?.[key] || null
}

export function useIsMutating(key) {
  const state = useMutationState(key)
  return state?.status === 'pending'
}

export function useDataVersion(scopes) {
  const dataCtx = useContext(ProcessingDataContext)
  const combinedCtx = useContext(ProcessingContext)
  const dataVersions = dataCtx || combinedCtx?.dataVersions
  if (!dataVersions) return 0
  return normaliseScopes(scopes).reduce((sum, scope) => sum + (dataVersions[scope] || 0), 0)
}

export function useScopedResource({ scopes, loader, enabled = true, initialData = null, onSuccess, onError, keepPreviousData = true }) {
  const version = useDataVersion(scopes)
  const resourcesCtx = useContext(ProcessingResourcesContext)
  const combinedCtx = useContext(ProcessingContext)
  const ctx = resourcesCtx || combinedCtx
  const resourceKey = normaliseScopes(scopes).join(':') || 'resource'
  const loadContextResource = ctx?.loadResource
  const contextResource = ctx?.resources?.[resourceKey]
  const localRequestRef = useRef(0)
  const localLoadedRef = useRef(false)
  const [localState, setLocalState] = useState({
    data: initialData,
    loading: enabled,
    refreshing: false,
    error: null,
    loaded: false,
  })

  const reload = useCallback(async ({ silent = false, throwOnError = false } = {}) => {
    if (!enabled || !loader) return null
    if (loadContextResource) {
      return loadContextResource(resourceKey, loader, {
        initialData,
        keepPreviousData,
        silent,
        throwOnError,
        apply: onSuccess,
        onError,
      })
    }
    const requestId = ++localRequestRef.current
    const background = silent || (keepPreviousData && localLoadedRef.current)
    setLocalState((prev) => ({
      ...prev,
      loading: !background,
      refreshing: background,
      error: null,
    }))
    try {
      const data = await loader()
      if (requestId !== localRequestRef.current) return data
      localLoadedRef.current = true
      setLocalState({
        data,
        loading: false,
        refreshing: false,
        error: null,
        loaded: true,
      })
      onSuccess?.(data)
      return data
    } catch (err) {
      if (requestId === localRequestRef.current) {
        setLocalState((prev) => ({
          ...prev,
          loading: false,
          refreshing: false,
          error: err,
          loaded: localLoadedRef.current,
        }))
        onError?.(err)
      }
      if (throwOnError) throw err
      return null
    }
  }, [enabled, initialData, keepPreviousData, loadContextResource, loader, onError, onSuccess, resourceKey])

  useEffect(() => {
    if (!enabled) return
    reload()
  }, [enabled, version, reload])

  const state = contextResource || localState
  return { ...state, reload }
}
