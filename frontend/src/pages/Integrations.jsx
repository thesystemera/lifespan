import { useState, useEffect, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import api from '../services/api'
import { mutationKey, useDataVersion, useProcessingActions, useProcessingMutations } from '../context/ProcessingContext'
import { useConfirm } from '../context/ConfirmContext'
import { Archive, CalendarDays, SearchCheck } from 'lucide-react'
import { TileGrid } from '../design-language/Tile'
import { BaseModal } from '../design-language/BaseModal'
import IntegrationTile from '../design-language/IntegrationTile'
import ProviderToggleTile from '../design-language/ProviderToggleTile'
import SignalBadge from '../design-language/SignalBadge'
import { logger } from '../services/logger'
import ErrorState from '../design-language/ErrorState'

const SHOPPING_PROVIDER_SUBTITLES = {
  iherb: 'Global supplement marketplace',
  vitacost: 'North America value retailer',
  myprotein: 'UK / Europe direct-to-consumer',
  chemistwarehouse: 'Australia / New Zealand pharmacy',
}

export default function Integrations({ embedded }) {
  const [searchParams, setSearchParams] = useSearchParams()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const [gmail, setGmail] = useState(null)
  const [drive, setDrive] = useState(null)
  const [calendar, setCalendar] = useState(null)
  const [fitbit, setFitbit] = useState(null)
  const [oura, setOura] = useState(null)
  const [withings, setWithings] = useState(null)
  const [profiles, setProfiles] = useState([])
  const [emails, setEmails] = useState([])
  const [driveProfiles, setDriveProfiles] = useState([])
  const [driveFolders, setDriveFolders] = useState([])
  const [driveFiles, setDriveFiles] = useState([])
  const [calendarEvents, setCalendarEvents] = useState([])
  const [shopping, setShopping] = useState(null)
  const [syncing, setSyncing] = useState({})
  const [form, setForm] = useState({ display_name: '', query: '' })
  const [driveForm, setDriveForm] = useState({ display_name: '', query: '', folder_id: '', folder_name: '', full_text: false })
  const [settingsModal, setSettingsModal] = useState(null)
  const [modalTab, setModalTab] = useState('queries')
  const integrationsVersion = useDataVersion('integrations')
  const confirm = useConfirm()
  const { mutateAction } = useProcessingActions()
  const { getMutationState } = useProcessingMutations()

  const fetchGmail = useCallback(async () => {
    try {
      const data = (await api.get('/integrations/gmail/status')).data
      setGmail(data)
      return data
    } catch {
      setGmail(null)
      return null
    }
  }, [])
  const fetchDrive = useCallback(async () => {
    try {
      const data = (await api.get('/integrations/drive/status')).data
      setDrive(data)
      return data
    } catch {
      setDrive(null)
      return null
    }
  }, [])
  const fetchCalendar = useCallback(async () => {
    try {
      const data = (await api.get('/integrations/calendar/status')).data
      setCalendar(data)
      return data
    } catch {
      setCalendar(null)
      return null
    }
  }, [])
  const fetchFitbit = useCallback(async () => {
    try { setFitbit((await api.get('/integrations/fitbit/status')).data) } catch { setFitbit({ connected: false }) }
  }, [])
  const fetchOura = useCallback(async () => {
    try { setOura((await api.get('/integrations/oura/status')).data) } catch { setOura({ connected: false }) }
  }, [])
  const fetchWithings = useCallback(async () => {
    try { setWithings((await api.get('/integrations/withings/status')).data) } catch { setWithings({ connected: false }) }
  }, [])
  const fetchProfiles = useCallback(async () => {
    try { setProfiles((await api.get('/integrations/gmail/search-profiles')).data) } catch { setProfiles([]) }
  }, [])
  const fetchEmails = useCallback(async () => {
    try { setEmails((await api.get('/integrations/gmail/emails')).data) } catch { setEmails([]) }
  }, [])
  const fetchDriveProfiles = useCallback(async () => {
    try { setDriveProfiles((await api.get('/integrations/drive/search-profiles')).data) } catch { setDriveProfiles([]) }
  }, [])
  const fetchDriveFolders = useCallback(async () => {
    try { setDriveFolders((await api.get('/integrations/drive/folders')).data) } catch { setDriveFolders([]) }
  }, [])
  const fetchDriveFiles = useCallback(async () => {
    try { setDriveFiles((await api.get('/integrations/drive/files')).data) } catch { setDriveFiles([]) }
  }, [])
  const fetchCalendarEvents = useCallback(async () => {
    try { setCalendarEvents((await api.get('/integrations/calendar/events')).data) } catch { setCalendarEvents([]) }
  }, [])
  const fetchShopping = useCallback(async () => {
    try { setShopping((await api.get('/procurement/providers')).data) } catch { setShopping(null) }
  }, [])
  const toggleProvider = (provider, enabled) => async () => {
    setShopping((prev) => {
      if (!prev) return prev
      const prefs = {}
      prev.available.forEach((p) => { prefs[p] = enabled ? p === provider : (p === provider ? false : (prev.prefs?.[p] ?? false)) })
      return { ...prev, prefs, enabled: enabled ? [provider] : [] }
    })
    try {
      await api.put(`/procurement/providers/${provider}`, { enabled })
      fetchShopping()
    } catch (err) {
      logger.error('Provider toggle failed', provider, err)
      setError(err.response?.data?.detail || 'Failed to update provider')
      fetchShopping()
    }
  }

  const searchParamString = searchParams.toString()

  useEffect(() => {
    async function loadIntegrations() {
      const [gmailStatus, driveStatus, calendarStatus] = await Promise.all([
        fetchGmail(),
        fetchDrive(),
        fetchCalendar(),
        fetchFitbit(),
        fetchOura(),
        fetchWithings(),
        fetchShopping(),
      ])
      if (gmailStatus?.connected) {
        fetchProfiles()
        fetchEmails()
      }
      if (driveStatus?.connected) {
        fetchDriveProfiles()
        fetchDriveFiles()
      }
      if (calendarStatus?.connected) {
        fetchCalendarEvents()
      }
    }

    loadIntegrations()

    const params = new URLSearchParams(searchParamString)
    if (params.get('gmail') === 'connected') {
      const convId = params.get('conversation_id')
      setSearchParams({}, { replace: true })
      window.dispatchEvent(new CustomEvent('lifespan:open-chat', { detail: { conversation_id: convId, watch: true } }))
    }
    if (params.get('gmail') === 'reconnect') {
      setNotice('Authorization updated. Click Connect to try again.')
      setSearchParams({}, { replace: true })
    }
    if (params.get('drive') === 'connected') {
      const convId = params.get('conversation_id')
      setSearchParams({}, { replace: true })
      window.dispatchEvent(new CustomEvent('lifespan:open-chat', { detail: { conversation_id: convId, watch: true } }))
    }
    if (params.get('drive') === 'reconnect') {
      setNotice('Authorization updated. Click Connect to try again.')
      setSearchParams({}, { replace: true })
    }
    if (params.get('calendar') === 'connected') {
      setNotice('Calendar connected. Run a sync to pull appointments and meetings.')
      setSearchParams({}, { replace: true })
    }
    if (params.get('calendar') === 'reconnect') {
      setNotice('Authorization updated. Click Connect to try again.')
      setSearchParams({}, { replace: true })
    }
    if (params.get('fitbit') === 'connected') {
      setNotice('Fitbit connected. Sync your data below.')
      setSearchParams((p) => { const next = new URLSearchParams(p); next.delete('fitbit'); return next }, { replace: true })
    }
    if (params.get('oura') === 'connected') {
      setNotice('Oura connected. Sync your data below.')
      setSearchParams((p) => { const next = new URLSearchParams(p); next.delete('oura'); return next }, { replace: true })
    }
  }, [integrationsVersion, fetchGmail, fetchDrive, fetchCalendar, fetchFitbit, fetchOura, fetchWithings, fetchProfiles, fetchEmails, fetchDriveProfiles, fetchDriveFiles, fetchCalendarEvents, fetchShopping, searchParamString, setSearchParams])

  useEffect(() => {
    function handleMessage(e) {
      if (!e.data || e.data.source !== 'lifespan') return
      if (e.data.event === 'gmail-connected') {
        fetchGmail()
        window.dispatchEvent(new CustomEvent('lifespan:open-chat', { detail: { conversation_id: e.data.conversation_id, watch: true } }))
      }
      if (e.data.event === 'gmail-reconnect') {
        fetchGmail()
        setNotice('Authorization updated. Click Connect to try again.')
      }
      if (e.data.event === 'drive-connected') {
        fetchDrive()
        window.dispatchEvent(new CustomEvent('lifespan:open-chat', { detail: { conversation_id: e.data.conversation_id, watch: true } }))
      }
      if (e.data.event === 'drive-reconnect') {
        fetchDrive()
        setNotice('Authorization updated. Click Connect to try again.')
      }
      if (e.data.event === 'calendar-connected') {
        fetchCalendar()
        setNotice('Calendar connected. Run a sync to pull appointments and meetings.')
      }
      if (e.data.event === 'calendar-reconnect') {
        fetchCalendar()
        setNotice('Authorization updated. Click Connect to try again.')
      }
    }
    window.addEventListener('message', handleMessage)
    return () => window.removeEventListener('message', handleMessage)
  }, [fetchGmail, fetchDrive, fetchCalendar])

  const connect = (provider) => async (e) => {
    e.stopPropagation()
    setLoading(true)
    try {
      const res = await api.get(`/integrations/${provider}/connect`)
      if (res.data.authorization_url) {
        if (provider === 'gmail' || provider === 'drive' || provider === 'calendar') {
          const w = 600, h = 700
          const left = window.screenX + (window.outerWidth - w) / 2
          const top = window.screenY + (window.outerHeight - h) / 2
          window.open(res.data.authorization_url, `${provider}-oauth`,
            `width=${w},height=${h},left=${left},top=${top}`)
        } else {
          window.location.href = res.data.authorization_url
        }
      }
    } catch (err) {
      logger.error('OAuth connect failed', provider, err)
      setError(err.response?.data?.detail || 'Failed to start OAuth')
    } finally { setLoading(false) }
  }

  const disconnectSingle = (provider) => async () => {
    const ok = await confirm({ message: `Disconnect ${provider}? This will stop importing data from this source.` })
    if (!ok) return
    setLoading(true)
    try {
      await mutateAction({
        key: mutationKey('integration', provider),
        entity: 'integration',
        id: provider,
        action: 'disconnect',
        label: provider,
        scopes: ['integrations', 'sources'],
        request: () => api.delete(`/integrations/${provider}/disconnect`),
        onSuccess: () => {
          if (provider === 'fitbit') setFitbit({ connected: false })
          if (provider === 'oura') setOura({ connected: false })
          if (provider === 'withings') setWithings({ connected: false })
        },
      })
    } catch (err) {
      logger.error('Disconnect failed', provider, err)
      setError(err.response?.data?.detail || 'Failed to disconnect')
    } finally { setLoading(false) }
  }

  const runSyncSingle = (provider) => async () => {
    setSyncing((s) => ({ ...s, [provider]: true }))
    setError('')
    setNotice('')
    try {
      const res = await mutateAction({
        key: mutationKey('sync', provider),
        entity: 'integration',
        id: provider,
        action: 'sync',
        label: provider,
        scopes: ['integrations', 'documents', 'metrics', 'sources', 'scorecard', 'correlation', 'nuggets'],
        request: () => api.post(`/integrations/${provider}/sync`),
      })
      if (provider === 'drive') {
        setNotice(`Drive: ${res.data.processed} files imported, ${res.data.other_filtered} skipped`)
      } else {
        setNotice(`Synced ${res.data.metrics_inserted} new metrics`)
      }
    } catch (err) {
      logger.error('Sync failed', provider, err)
      setError(err.response?.data?.detail || `${provider} sync failed`)
    } finally { setSyncing((s) => ({ ...s, [provider]: false })) }
  }

  const disconnect = (provider, integrationId) => async () => {
    const ok = await confirm({ message: `Disconnect this ${provider} integration? You can reconnect later.` })
    if (!ok) return
    setLoading(true)
    try {
      await mutateAction({
        key: mutationKey('integration', integrationId),
        entity: 'integration',
        id: integrationId,
        action: 'disconnect',
        label: provider,
        scopes: ['integrations', 'sources'],
        request: () => api.delete(`/integrations/${provider}/disconnect/${integrationId}`),
        onSuccess: () => {
          if (provider === 'gmail') {
            setGmail((prev) => {
              const accounts = (prev?.accounts || []).filter((a) => a.id !== integrationId)
              return { connected: accounts.length > 0, accounts }
            })
          }
          if (provider === 'drive') {
            setDrive((prev) => {
              const accounts = (prev?.accounts || []).filter((a) => a.id !== integrationId)
              return { connected: accounts.length > 0, accounts }
            })
          }
          if (provider === 'calendar') {
            setCalendar((prev) => {
              const accounts = (prev?.accounts || []).filter((a) => a.id !== integrationId)
              return { connected: accounts.length > 0, accounts }
            })
          }
        },
      })
    } catch (err) {
      logger.error('Disconnect failed', provider, err)
      setError(err.response?.data?.detail || 'Failed to disconnect')
    } finally { setLoading(false) }
  }

  const startSetupChat = useCallback(async (provider) => {
    window.dispatchEvent(new CustomEvent('lifespan:open-chat'))
    const res = await api.post(`/integrations/${provider}/setup-chat`)
    const convId = res.data?.conversation_id
    if (convId) {
      window.dispatchEvent(new CustomEvent('lifespan:open-chat', { detail: { conversation_id: convId, watch: true } }))
    }
    return convId
  }, [])

  const runSync = (provider, integrationId) => async () => {
    const key = `${provider}-${integrationId}`
    setSyncing((s) => ({ ...s, [key]: true }))
    setError('')
    setNotice('')
    try {
      const res = await mutateAction({
        key: mutationKey('sync', integrationId),
        entity: 'integration',
        id: integrationId,
        action: 'sync',
        label: provider,
        scopes: ['integrations', 'documents', 'metrics', 'sources', 'scorecard', 'correlation', 'nuggets'],
        request: () => api.post(`/integrations/${provider}/sync/${integrationId}`),
      })
      if (provider === 'gmail') {
        setNotice('Gmail sync started')
        fetchEmails()
      } else if (provider === 'drive') {
        setNotice(`Drive: ${res.data.processed} files imported, ${res.data.other_filtered} skipped`)
      } else if (provider === 'calendar') {
        setNotice('Calendar sync started')
        fetchCalendarEvents()
      } else {
        setNotice(`Synced ${res.data.metrics_inserted} new metrics`)
      }
    } catch (err) {
      logger.error('Sync failed', provider, err)
      const detail = err.response?.data?.detail
      if (provider === 'gmail' && detail === 'No search profiles') {
        setNotice('Gmail needs search queries first')
        try {
          await startSetupChat('gmail')
        } catch (setupErr) {
          logger.error('Gmail setup chat failed', setupErr)
          setError('Gmail needs search queries, but setup chat failed to open')
        }
      } else {
        setError(detail || `${provider} sync failed`)
      }
    } finally { setSyncing((s) => ({ ...s, [key]: false })) }
  }

  const refineSetup = (provider) => async (e) => {
    e.stopPropagation()
    setLoading(true)
    try {
      await startSetupChat(provider)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to start refine chat')
    } finally { setLoading(false) }
  }

  const openSettings = (provider) => (e) => {
    e.stopPropagation()
    if (provider === 'gmail') fetchProfiles()
    if (provider === 'drive') {
      fetchDriveProfiles()
      fetchDriveFolders()
      fetchDriveFiles()
    }
    if (provider === 'calendar') fetchCalendarEvents()
    setSettingsModal(provider)
  }

  const addProfile = async (e) => {
    e.preventDefault()
    setLoading(true)
    try {
      await mutateAction({
        key: mutationKey('gmail-profile', 'form'),
        entity: 'gmail profile',
        id: 'form',
        action: 'create',
        label: 'Gmail search',
        scopes: ['integrations'],
        request: () => api.post('/integrations/gmail/search-profiles', form),
        onSuccess: () => {
          setForm({ display_name: '', query: '' })
          fetchProfiles()
        },
      })
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to add')
    } finally { setLoading(false) }
  }

  const deleteProfile = async (id) => {
    const ok = await confirm({ message: 'Delete this email search profile?' })
    if (!ok) return
    setLoading(true)
    try {
      await mutateAction({
        key: mutationKey('gmail-profile', id),
        entity: 'gmail profile',
        id,
        action: 'delete',
        label: 'Gmail search',
        scopes: ['integrations'],
        request: () => api.delete(`/integrations/gmail/search-profiles/${id}`),
        onSuccess: () => setProfiles((prev) => prev.filter((profile) => profile.id !== id)),
      })
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to delete')
    } finally { setLoading(false) }
  }

  const addDriveProfile = async (e) => {
    e.preventDefault()
    setLoading(true)
    try {
      const payload = {
        display_name: driveForm.display_name || driveForm.query,
        query: driveForm.query,
        folder_id: driveForm.folder_id || null,
        folder_name: driveForm.folder_name || null,
        full_text: driveForm.full_text,
      }
      await mutateAction({
        key: mutationKey('drive-profile', 'form'),
        entity: 'drive profile',
        id: 'form',
        action: 'create',
        label: 'Drive search',
        scopes: ['integrations'],
        request: () => api.post('/integrations/drive/search-profiles', payload),
        onSuccess: () => {
          setDriveForm({ display_name: '', query: '', folder_id: '', folder_name: '', full_text: false })
          fetchDriveProfiles()
        },
      })
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to add')
    } finally { setLoading(false) }
  }

  const deleteDriveProfile = async (id) => {
    const ok = await confirm({ message: 'Delete this Drive search profile?' })
    if (!ok) return
    setLoading(true)
    try {
      await mutateAction({
        key: mutationKey('drive-profile', id),
        entity: 'drive profile',
        id,
        action: 'delete',
        label: 'Drive search',
        scopes: ['integrations'],
        request: () => api.delete(`/integrations/drive/search-profiles/${id}`),
        onSuccess: () => setDriveProfiles((prev) => prev.filter((profile) => profile.id !== id)),
      })
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to delete')
    } finally { setLoading(false) }
  }

  const processEmail = async (id) => {
    try {
      await mutateAction({
        key: mutationKey('email', id),
        entity: 'email',
        id,
        action: 'process',
        label: 'email',
        scopes: ['integrations', 'documents', 'metrics', 'supplements', 'medications', 'diagnoses', 'stack', 'sources', 'scorecard', 'correlation', 'nuggets'],
        request: () => api.post(`/integrations/gmail/emails/${id}/process`),
        onSuccess: () => fetchEmails(),
      })
    } catch (err) {
      logger.error('Email process failed', err)
      setError(err.response?.data?.detail || 'Failed to process email')
    }
  }

  const gmailStats = gmail?.connected ? {
    emails: emails.length,
    queries: profiles.length,
  } : null
  const driveStats = drive?.connected ? {
    files: driveFiles.length,
    queries: driveProfiles.length,
  } : null
  const calendarStats = calendar?.connected ? {
    events: calendarEvents.length,
  } : null

  const content = (
    <>
      {!embedded && <h1>Integrations</h1>}
      {error && <ErrorState>{error}</ErrorState>}
      {notice && <div className="alert alert-success-msg">{notice}</div>}

      <TileGrid minTileWidth="340px" orderKey="integrations:providers" reorderable>
        <IntegrationTile
          provider="gmail"
          subtitle="Health emails, prescriptions, lab results"
          connected={gmail?.connected}
          accounts={gmail?.accounts || []}
          stats={gmailStats}
          profiles={profiles}
          emails={emails}
          loading={loading}
          syncing={syncing}
          onConnect={connect('gmail')}
          onDisconnect={(id) => disconnect('gmail', id)()}
          onSync={(id) => runSync('gmail', id)()}
          onOpenSettings={openSettings('gmail')}
          onRefine={refineSetup('gmail')}
          pendingState={getMutationState?.(mutationKey('integration', 'gmail'))?.status === 'pending' ? 'Updating' : ''}
          pendingLabel="Updating"
        />
        <IntegrationTile
          provider="drive"
          subtitle="Medical PDFs, scans, health documents"
          connected={drive?.connected}
          accounts={drive?.accounts || []}
          stats={driveStats}
          profiles={driveProfiles.map((p) => ({ id: p.id, display_name: p.display_name, query: p.query }))}
          loading={loading}
          syncing={syncing}
          onConnect={connect('drive')}
          onDisconnect={(id) => disconnect('drive', id)()}
          onSync={(id) => runSync('drive', id)()}
          onOpenSettings={openSettings('drive')}
          onRefine={refineSetup('drive')}
          pendingState={getMutationState?.(mutationKey('integration', 'drive'))?.status === 'pending' ? 'Updating' : ''}
          pendingLabel="Updating"
        />
        <IntegrationTile
          provider="calendar"
          subtitle="Appointments, meetings, stress context"
          connected={calendar?.connected}
          accounts={calendar?.accounts || []}
          stats={calendarStats}
          events={calendarEvents}
          loading={loading}
          syncing={syncing}
          onConnect={connect('calendar')}
          onDisconnect={(id) => disconnect('calendar', id)()}
          onSync={(id) => runSync('calendar', id)()}
          onOpenSettings={openSettings('calendar')}
          pendingState={getMutationState?.(mutationKey('integration', 'calendar'))?.status === 'pending' ? 'Updating' : ''}
          pendingLabel="Updating"
        />
        <IntegrationTile
          provider="fitbit"
          subtitle="Heart rate, sleep, steps, weight, SpO2"
          connected={fitbit?.connected}
          loading={loading}
          syncing={syncing}
          onConnect={connect('fitbit')}
          onDisconnect={() => disconnectSingle('fitbit')()}
          onSync={() => runSyncSingle('fitbit')()}
          pendingState={getMutationState?.(mutationKey('integration', 'fitbit'))?.status === 'pending' ? 'Updating' : ''}
          pendingLabel="Updating"
        />
        <IntegrationTile
          provider="oura"
          subtitle="Sleep, readiness, HRV, temp, SpO2, activity"
          connected={oura?.connected}
          loading={loading}
          syncing={syncing}
          onConnect={connect('oura')}
          onDisconnect={() => disconnectSingle('oura')()}
          onSync={() => runSyncSingle('oura')()}
          pendingState={getMutationState?.(mutationKey('integration', 'oura'))?.status === 'pending' ? 'Updating' : ''}
          pendingLabel="Updating"
        />
        <IntegrationTile
          provider="withings"
          subtitle="Weight, body comp, BP, sleep, activity"
          connected={withings?.connected}
          loading={loading}
          syncing={syncing}
          onConnect={connect('withings')}
          onDisconnect={() => disconnectSingle('withings')()}
          onSync={() => runSyncSingle('withings')()}
          pendingState={getMutationState?.(mutationKey('integration', 'withings'))?.status === 'pending' ? 'Updating' : ''}
          pendingLabel="Updating"
        />
      </TileGrid>

      {shopping?.available?.length > 0 && (
        <div style={{ marginTop: '1.75rem' }}>
          <TileGrid minTileWidth="340px">
            {shopping.available.map((provider) => (
              <ProviderToggleTile
                key={provider}
                provider={provider}
                enabled={shopping.enabled.includes(provider)}
                recommended={shopping.recommended.includes(provider)}
                subtitle={SHOPPING_PROVIDER_SUBTITLES[provider]}
                onToggle={(next) => toggleProvider(provider, next)()}
              />
            ))}
          </TileGrid>
        </div>
      )}

      {settingsModal === 'gmail' && (
        <BaseModal title="Gmail" onClose={() => { setSettingsModal(null); setModalTab('queries') }} maxWidth="600px">
          <div className="modal-tabs">
            <button className={`modal-tab ${modalTab === 'queries' ? 'active' : ''}`} onClick={() => setModalTab('queries')}>
              <SearchCheck size={14} /> Queries ({profiles.length})
            </button>
            <button className={`modal-tab ${modalTab === 'archived' ? 'active' : ''}`} onClick={() => setModalTab('archived')}>
              <Archive size={14} /> Archived ({emails.length})
            </button>
          </div>

          {modalTab === 'queries' && (
            <>
              <p className="muted" style={{ marginBottom: '1rem' }}>Queries run across all connected Gmail accounts.</p>
              <form onSubmit={addProfile} className="profile-form">
                <div className="form-row">
                  <input type="text" placeholder="Name (e.g. My Doctor)" value={form.display_name}
                    onChange={(e) => setForm({ ...form, display_name: e.target.value })} required />
                  <input type="text" placeholder="Gmail query (e.g. from:doctor.com)" value={form.query}
                    onChange={(e) => setForm({ ...form, query: e.target.value })} required />
                </div>
                <button type="submit" className="btn-secondary" disabled={loading || getMutationState?.(mutationKey('gmail-profile', 'form'))?.status === 'pending'}>Add Search</button>
              </form>
              {profiles.length > 0 ? (
                <ul className="profile-list">
                  {profiles.map((p) => {
                    const deleting = getMutationState?.(mutationKey('gmail-profile', p.id))?.status === 'pending'
                    return (
                    <li key={p.id} className={`profile-item${deleting ? ' deleting' : ''}`}>
                      <div><strong>{p.display_name}</strong><code className="query-tag">{p.query}</code></div>
                      <button className="btn-ghost btn-small" onClick={() => deleteProfile(p.id)} disabled={loading || deleting}>{deleting ? 'Removing...' : 'Remove'}</button>
                    </li>
                  )})}
                </ul>
              ) : <p className="muted">No searches yet.</p>}
            </>
          )}

          {modalTab === 'archived' && (
            emails.length > 0 ? (
              <ul className="email-list">
                {emails.map((e) => (
                  <li key={e.id} className="email-item">
                    <div className="email-header"><strong>{e.subject || '(no subject)'}</strong><span className="muted">{e.from_address}</span></div>
                    <div className="email-meta">
                      <span>{e.date?.slice(0, 10)}</span>
                      {e.attachment_count > 0 && <SignalBadge tone="info" size="sm">{e.attachment_count} attachments</SignalBadge>}
                      {e.ai_processed_at
                        ? <SignalBadge tone="success" size="sm">{e.ai_extracted?.document_category || 'processed'}</SignalBadge>
                        : <button className="btn-ghost btn-small" onClick={() => processEmail(e.id)} disabled={getMutationState?.(mutationKey('email', e.id))?.status === 'pending'}>
                          {getMutationState?.(mutationKey('email', e.id))?.status === 'pending' ? 'Processing...' : 'Process'}
                        </button>}
                    </div>
                  </li>
                ))}
              </ul>
            ) : <p className="muted">No emails archived yet. Run a sync to pull them.</p>
          )}
        </BaseModal>
      )}

      {settingsModal === 'drive' && (
        <BaseModal title="Drive" onClose={() => { setSettingsModal(null); setModalTab('queries') }} maxWidth="600px">
          <div className="modal-tabs">
            <button className={`modal-tab ${modalTab === 'queries' ? 'active' : ''}`} onClick={() => setModalTab('queries')}>
              <SearchCheck size={14} /> Searches ({driveProfiles.length})
            </button>
            <button className={`modal-tab ${modalTab === 'archived' ? 'active' : ''}`} onClick={() => setModalTab('archived')}>
              <Archive size={14} /> Files ({driveFiles.length})
            </button>
          </div>

          {modalTab === 'queries' && (
            <>
              <p className="muted" style={{ marginBottom: '1rem' }}>Searches run across all connected Drive accounts.</p>
              <form onSubmit={addDriveProfile} className="profile-form">
                <div className="form-row">
                  <input type="text" placeholder="Name (e.g. Lab PDFs)" value={driveForm.display_name}
                    onChange={(e) => setDriveForm({ ...driveForm, display_name: e.target.value })} />
                  <input type="text" placeholder="Keyword (e.g. blood, lab, scan)" value={driveForm.query}
                    onChange={(e) => setDriveForm({ ...driveForm, query: e.target.value })} required />
                </div>
                <div className="form-row">
                  <select value={driveForm.folder_id}
                    onChange={(e) => {
                      const f = driveFolders.find((x) => x.id === e.target.value)
                      setDriveForm({ ...driveForm, folder_id: e.target.value, folder_name: f?.name || '' })
                    }}>
                    <option value="">Any folder</option>
                    {driveFolders.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
                  </select>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85rem' }}>
                    <input type="checkbox" checked={driveForm.full_text}
                      onChange={(e) => setDriveForm({ ...driveForm, full_text: e.target.checked })} />
                    Search inside file contents
                  </label>
                </div>
                <button type="submit" className="btn-secondary" disabled={loading || getMutationState?.(mutationKey('drive-profile', 'form'))?.status === 'pending'}>Add Search</button>
              </form>
              {driveProfiles.length > 0 ? (
                <ul className="profile-list">
                  {driveProfiles.map((p) => {
                    const deleting = getMutationState?.(mutationKey('drive-profile', p.id))?.status === 'pending'
                    return (
                    <li key={p.id} className={`profile-item${deleting ? ' deleting' : ''}`}>
                      <div>
                        <strong>{p.display_name}</strong>
                        <code className="query-tag">{p.query}{p.full_text ? ' (full-text)' : ''}{p.folder_name ? ` in ${p.folder_name}` : ''}</code>
                      </div>
                      <button className="btn-ghost btn-small" onClick={() => deleteDriveProfile(p.id)} disabled={loading || deleting}>{deleting ? 'Removing...' : 'Remove'}</button>
                    </li>
                  )})}
                </ul>
              ) : <p className="muted">No searches yet.</p>}
            </>
          )}

          {modalTab === 'archived' && (
            driveFiles.length > 0 ? (
              <ul className="email-list">
                {driveFiles.map((f) => (
                  <li key={f.id} className="email-item">
                    <div className="email-header">
                      <strong>{f.raw_notes?.replace(/^Synced from Google Drive: /, '') || f.file_key}</strong>
                      <SignalBadge tone="success" size="sm">{f.document_type}</SignalBadge>
                    </div>
                    <div className="email-meta">
                      <span>{f.recorded_at?.slice(0, 10)}</span>
                    </div>
                  </li>
                ))}
              </ul>
            ) : <p className="muted">No Drive files imported yet. Add a search and run a sync.</p>
          )}
        </BaseModal>
      )}

      {settingsModal === 'calendar' && (
        <BaseModal title="Calendar" onClose={() => { setSettingsModal(null); setModalTab('queries') }} maxWidth="600px">
          <div className="modal-tabs">
            <button className="modal-tab active">
              <CalendarDays size={14} /> Events ({calendarEvents.length})
            </button>
          </div>

          {calendarEvents.length > 0 ? (
            <ul className="email-list">
              {calendarEvents.map((event) => (
                <li key={event.id} className="email-item">
                  <div className="email-header">
                    <strong>{event.title || '(busy)'}</strong>
                    {event.is_health_related && <SignalBadge tone="success" size="sm">health</SignalBadge>}
                  </div>
                  <div className="email-meta">
                    <span>{event.start_at?.slice(0, 10)}</span>
                    {event.location && <span>{event.location}</span>}
                    {event.attendees_count > 0 && <span>{event.attendees_count} attendees</span>}
                  </div>
                </li>
              ))}
            </ul>
          ) : <p className="muted">No Calendar events archived yet. Run a sync to pull them.</p>}
        </BaseModal>
      )}
    </>
  )

  if (embedded) return <div className="integrations-embedded">{content}</div>
  return <div className="integrations-page">{content}</div>
}
