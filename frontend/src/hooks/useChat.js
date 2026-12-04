import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import api, { getAccessToken, refreshAccessToken } from '../services/api'
import { useConfirm } from '../context/ConfirmContext'
import { mutationKey, useProcessingActions, useProcessingMutations } from '../context/ProcessingContext'
import { logger } from '../services/logger'

function normaliseMessageText(text) {
  return String(text || '').replace(/\s+/g, ' ').trim()
}

const DUPLICATE_REPLY_POLLS = 5
const DUPLICATE_REPLY_POLL_MS = 3000
const STREAM_TEXT_EVENT_TYPES = new Set(['text', 'speech', 'thinking'])

function newClientMessageId() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID()
  const bytes = window.crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

function dropFailedRoundText(events) {
  let lastToolIndex = -1
  events.forEach((event, index) => { if (event.type === 'tool') lastToolIndex = index })
  return events.filter((event, index) => (
    index <= lastToolIndex || event.voice_filler || !STREAM_TEXT_EVENT_TYPES.has(event.type)
  ))
}

function hasReplyAfter(messages, userMessageId) {
  const index = messages.findIndex((msg) => msg.id === userMessageId)
  if (index < 0) return false
  for (const msg of messages.slice(index + 1)) {
    if (msg.role === 'user' || msg.role === 'boss') return false
    if (msg.role === 'assistant' && msg.content?.trim()) return true
  }
  return false
}

function mergeIntelligence(base, incoming) {
  const out = { ...(base || {}) }
  for (const key in (incoming || {})) {
    const v = incoming[key]
    const empty = v === null || v === undefined
      || (typeof v === 'string' && v.trim() === '')
      || (Array.isArray(v) && v.length === 0)
    if (!empty) out[key] = v
  }
  return out
}

export function useChat({ autoOpenFirst } = {}) {
  const [conversations, setConversations] = useState([])
  const [activeConversationId, setActiveConversationId] = useState(null)
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [loading, setLoading] = useState(false)
  const [loadingConversations, setLoadingConversations] = useState(true)
  const [streaming, setStreaming] = useState(null)
  const [taskSignal, setTaskSignal] = useState(null)
  const [hasOlderMessages, setHasOlderMessages] = useState(false)
  const [loadingOlderMessages, setLoadingOlderMessages] = useState(false)
  const oldestMessageIdRef = useRef(null)
  const draftMsgIdRef = useRef(null)
  const messagesEndRef = useRef(null)
  const inputRef = useRef(null)
  const suppressAutoOpenRef = useRef(false)
  const streamAbortRef = useRef(null)
  const pendingVoiceTurnIdRef = useRef(null)
  const pendingVoiceEventsRef = useRef([])
  const voiceEventIdRef = useRef(0)
  const taskSignalTimerRef = useRef(null)
  const activeConversationIdRef = useRef(null)
  const messagesRequestRef = useRef(0)
  const confirm = useConfirm()
  const { mutateAction } = useProcessingActions()
  const { isMutating } = useProcessingMutations()

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }

  const lastMessage = messages[messages.length - 1]
  useEffect(() => { scrollToBottom() }, [lastMessage, streaming])

  useEffect(() => {
    activeConversationIdRef.current = activeConversationId
  }, [activeConversationId])

  useEffect(() => () => {
    streamAbortRef.current?.abort()
    if (taskSignalTimerRef.current) clearTimeout(taskSignalTimerRef.current)
  }, [])

  const showTaskSignal = useCallback((result) => {
    const payload = result?.result || {}
    setTaskSignal({
      id: Date.now(),
      outcome: payload.outcome || 'success',
      summary: payload.summary || '',
      notes: payload.notes || '',
    })
    if (taskSignalTimerRef.current) clearTimeout(taskSignalTimerRef.current)
    taskSignalTimerRef.current = setTimeout(() => setTaskSignal(null), 2200)
  }, [])

  const cancelStream = useCallback(() => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    pendingVoiceTurnIdRef.current = null
    pendingVoiceEventsRef.current = []
    setLoading(false)
    setStreaming(null)
  }, [])

  const updateConversationFromIntelligence = useCallback((conversationId, intelligence) => {
    if (!conversationId || !intelligence) return
    const updatedAt = new Date().toISOString()
    setConversations((prev) => {
      let found = false
      const next = prev.map((conv) => {
        if (conv.id !== conversationId) return conv
        found = true
        return {
          ...conv,
          title: intelligence.title || conv.title,
          summary: intelligence.summary || conv.summary,
          mood: intelligence.mood || conv.mood,
          tone: intelligence.tone || conv.tone,
          updated_at: updatedAt,
        }
      })
      if (found) return next
      return [{
        id: conversationId,
        title: intelligence.title || 'New conversation',
        summary: intelligence.summary || null,
        mood: intelligence.mood || null,
        tone: intelligence.tone || null,
        is_active: true,
        updated_at: updatedAt,
      }, ...prev]
    })
  }, [])

  const loadMessagesRaw = useCallback(async (conversationId) => {
    if (streamAbortRef.current) {
      if (conversationId === activeConversationIdRef.current) return null
      cancelStream()
    }
    const requestId = ++messagesRequestRef.current
    try {
      const res = await api.get(`/chat/conversations/${conversationId}/messages`)
      if (requestId !== messagesRequestRef.current) return null
      const loadedMessages = res.data.messages || []
      oldestMessageIdRef.current = loadedMessages[0]?.id || null
      setHasOlderMessages(!!res.data.has_more)
      setMessages(loadedMessages)
      setActiveConversationId(conversationId)
      activeConversationIdRef.current = conversationId
      return loadedMessages
    } catch (e) {
      logger.error('Failed to load messages', e)
      return null
    }
  }, [cancelStream])

  const loadOlderMessages = useCallback(async () => {
    const conversationId = activeConversationIdRef.current
    const before = oldestMessageIdRef.current
    if (!conversationId || !before || loadingOlderMessages) return
    const requestId = messagesRequestRef.current
    setLoadingOlderMessages(true)
    try {
      const res = await api.get(`/chat/conversations/${conversationId}/messages`, { params: { before } })
      if (requestId !== messagesRequestRef.current || conversationId !== activeConversationIdRef.current) return
      const older = res.data.messages || []
      if (older.length) oldestMessageIdRef.current = older[0].id
      setHasOlderMessages(!!res.data.has_more && older.length > 0)
      setMessages((prev) => {
        const known = new Set(prev.map((msg) => msg.id))
        return [...older.filter((msg) => !known.has(msg.id)), ...prev]
      })
    } catch (e) {
      logger.error('Failed to load older messages', e)
    } finally {
      setLoadingOlderMessages(false)
    }
  }, [loadingOlderMessages])

  const loadMessages = useCallback(async (conversationId) => {
    if (conversationId) return loadMessagesRaw(conversationId)
    try {
      const res = await api.get('/chat/conversations')
      const convs = res.data.conversations || []
      setConversations(convs)
      if (convs.length > 0) {
        await loadMessagesRaw(convs[0].id)
      }
      return convs
    } catch (e) {
      logger.error('Failed to load conversations', e)
      return null
    } finally {
      setLoadingConversations(false)
    }
  }, [loadMessagesRaw])

  const loadConversations = useCallback(async () => {
    try {
      const res = await api.get('/chat/conversations')
      const convs = res.data.conversations || []
      setConversations(convs)
      if (autoOpenFirst && convs.length > 0 && !activeConversationIdRef.current && !suppressAutoOpenRef.current && !streamAbortRef.current) {
        loadMessages(convs[0].id)
      }
      suppressAutoOpenRef.current = false
    } catch (e) {
      logger.error('Failed to load conversations', e)
    } finally {
      setLoadingConversations(false)
    }
  }, [autoOpenFirst, loadMessages])

  const startNewChat = useCallback((initialMessages = []) => {
    if (streamAbortRef.current) cancelStream()
    messagesRequestRef.current += 1
    suppressAutoOpenRef.current = true
    setActiveConversationId(null)
    activeConversationIdRef.current = null
    oldestMessageIdRef.current = null
    setHasOlderMessages(false)
    setMessages(initialMessages)
    inputRef.current?.focus()
  }, [cancelStream])

  const deleteConversation = useCallback(async (convId, e) => {
    e?.stopPropagation()
    const ok = await confirm({ message: 'Delete this conversation?' })
    if (!ok) return false
    try {
      await mutateAction({
        key: mutationKey('conversation', convId),
        entity: 'conversation',
        id: convId,
        action: 'delete',
        label: 'conversation',
        request: () => api.delete(`/chat/conversations/${convId}`),
        onSuccess: () => {
          setConversations((prev) => prev.filter((c) => c.id !== convId))
          if (activeConversationId === convId) startNewChat()
        },
      })
      return true
    } catch (err) {
      logger.error('Delete failed', err)
      return false
    }
  }, [activeConversationId, confirm, mutateAction, startNewChat])

  const _sendToAI = useCallback(async (userContent, { skipUserMsg, voice, attachments, conversationId, endpoint, displayContent } = {}) => {
    streamAbortRef.current?.abort()
    const controller = new window.AbortController()
    streamAbortRef.current = controller
    setLoading(true)
    setStreaming(null)
    let requestConversationId = conversationId ?? activeConversationId
    const clientMessageId = endpoint ? null : newClientMessageId()

    if (!skipUserMsg) {
      const userMsg = { id: 'user-' + Date.now(), role: 'user', content: displayContent ?? userContent, input_method: 'text', attachments }
      setMessages((prev) => [...prev, userMsg])
    }

    let token = await getAccessToken()
    if (controller.signal.aborted) return
    if (!token) {
      setMessages((prev) => [...prev, { id: 'error-' + Date.now(), role: 'assistant', content: 'Please log in again.', isError: true }])
      setLoading(false)
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      return
    }

    const postStream = () => fetch(endpoint || '/api/chat/send/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({ conversation_id: requestConversationId, content: userContent, voice: !!voice, attachments, client_message_id: clientMessageId }),
      signal: controller.signal,
    })

    let res
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        res = await postStream()
        break
      } catch {
        if (controller.signal.aborted) return
        if (attempt === 1) break
        await new Promise((r) => setTimeout(r, 2000))
      }
    }

    if (res?.status === 401) {
      try {
        token = await refreshAccessToken(token)
        if (controller.signal.aborted) return
        res = await postStream()
      } catch (err) {
        if (controller.signal.aborted || err?.name === 'AbortError') return
        logger.warn('Chat stream re-auth failed', err)
      }
    }

    if (!res) {
      setMessages((prev) => [...prev, { id: 'error-' + Date.now(), role: 'assistant', content: 'Connection failed. Please try again.', isError: true }])
      setLoading(false)
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      return
    }

    if (res.status === 401 || res.status === 403) {
      setMessages((prev) => [...prev, { id: 'error-' + Date.now(), role: 'assistant', content: 'Your session could not be verified. Please try again or sign in again.', isError: true }])
      setLoading(false)
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      return
    }
    if (res.status === 409) {
      let detail = null
      try {
        detail = (await res.json())?.detail
      } catch (err) {
        logger.warn('Chat duplicate response unreadable', err)
      }
      const duplicateConversationId = detail?.conversation_id || requestConversationId
      if (duplicateConversationId && !activeConversationIdRef.current) {
        setActiveConversationId(duplicateConversationId)
        activeConversationIdRef.current = duplicateConversationId
      }
      if (detail?.reply) {
        setMessages((prev) => (prev.some((msg) => msg.id === detail.reply.id) ? prev : [...prev, detail.reply]))
      } else if (duplicateConversationId && detail?.user_message_id) {
        for (let attempt = 0; attempt < DUPLICATE_REPLY_POLLS; attempt++) {
          await new Promise((r) => setTimeout(r, DUPLICATE_REPLY_POLL_MS))
          if (controller.signal.aborted || activeConversationIdRef.current !== duplicateConversationId) break
          try {
            const page = await api.get(`/chat/conversations/${duplicateConversationId}/messages`)
            const loaded = page.data.messages || []
            if (hasReplyAfter(loaded, detail.user_message_id)) {
              oldestMessageIdRef.current = loaded[0]?.id || null
              setHasOlderMessages(!!page.data.has_more)
              setMessages(loaded)
              break
            }
          } catch (err) {
            logger.warn('Chat duplicate reply poll failed', err)
          }
        }
      }
      setLoading(false)
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      return
    }
    if (res.status === 429) {
      setMessages((prev) => [...prev, { id: 'error-' + Date.now(), role: 'assistant', content: 'Rate limit reached. Please wait a moment.', isError: true }])
      setLoading(false)
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      return
    }
    if (!res.ok) {
      setMessages((prev) => [...prev, { id: 'error-' + Date.now(), role: 'assistant', content: 'Request failed. Please try again.', isError: true }])
      setLoading(false)
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      return
    }

    try {

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let doneData = null
      let contextIntelligence = null
      let contextIntelligenceStatus = null
      let contextIntelligenceSkippedReason = null
      const pendingVoiceTurnId = pendingVoiceTurnIdRef.current
      const streamTurnId = pendingVoiceTurnId || `stream-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
      let streamEvents = pendingVoiceTurnId ? [...pendingVoiceEventsRef.current] : []
      let streamEventId = 0

      const ensureConversationShell = (conversationId) => {
        if (!conversationId) return
        const updatedAt = new Date().toISOString()
        setConversations((prev) => {
          if (prev.some((conv) => conv.id === conversationId)) return prev
          return [{
            id: conversationId,
            title: 'New conversation',
            summary: null,
            mood: null,
            tone: null,
            is_active: true,
            updated_at: updatedAt,
          }, ...prev]
        })
      }

      const streamTurn = (overrides = {}) => ({
        id: streamTurnId,
        role: 'assistant',
        content: '',
        input_method: voice ? 'voice' : 'text',
        _stream_turn: true,
        _stream_events: streamEvents,
        context_intelligence: contextIntelligence,
        _context_intelligence_status: contextIntelligenceStatus,
        _context_intelligence_skipped_reason: contextIntelligenceSkippedReason,
        ...overrides,
      })

      const syncStreamTurn = (overrides = {}) => {
        if (pendingVoiceTurnIdRef.current === streamTurnId) {
          const knownEvents = new Map(streamEvents.map((event) => [event.id, event]))
          for (const event of pendingVoiceEventsRef.current) {
            if (!knownEvents.has(event.id)) streamEvents = [...streamEvents, event]
          }
          pendingVoiceEventsRef.current = streamEvents
        }
        const turn = streamTurn(overrides)
        setMessages((prev) => {
          const idx = prev.findIndex((msg) => msg.id === streamTurnId)
          if (idx < 0) return [...prev, turn]
          const copy = [...prev]
          copy[idx] = { ...copy[idx], ...turn }
          return copy
        })
        setStreaming((prev) => (prev?.active ? prev : { active: true }))
      }

      const appendEvent = (type, text) => {
        if (!text) return streamEvents
        const last = streamEvents[streamEvents.length - 1]
        const sep = type === 'speech' ? ' ' : ''
        if (last?.type === type) {
          const merged = `${last.text || ''}${sep}${text}`
          streamEvents = [
            ...streamEvents.slice(0, -1),
            { ...last, text: type === 'speech' ? merged.trim() : merged },
          ]
        } else {
          streamEvents = [...streamEvents, { id: `${type}-${streamEventId++}`, type, text }]
        }
        return streamEvents
      }

      const appendToolStartEvent = (calls) => {
        streamEvents = [...streamEvents, {
          id: `tool-${streamEventId++}`,
          type: 'tool',
          calls: calls || [],
          status: 'running',
        }]
        return streamEvents
      }

      const completeToolEvent = (results) => {
        let completed = false
        streamEvents = streamEvents.map((entry) => {
          if (completed || entry.type !== 'tool' || entry.status !== 'running') return entry
          completed = true
          return { ...entry, status: 'done', results: results || [] }
        })
        if (!completed) {
          streamEvents = [...streamEvents, {
            id: `tool-${streamEventId++}`,
            type: 'tool',
            calls: [],
            status: 'done',
            results: results || [],
          }]
        }
        return streamEvents
      }

      const parseLines = (lines) => {
        for (const rawLine of lines) {
          const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
          if (!line.startsWith('data:')) continue
          const payload = line.slice(5).trimStart()
          if (!payload) continue
          let event
          try {
            event = JSON.parse(payload)
          } catch (parseErr) {
            logger.warn('Chat stream - dropped malformed SSE event', parseErr)
            continue
          }
          if (event.type === 'conversation') {
            requestConversationId = event.conversation_id || requestConversationId
            ensureConversationShell(requestConversationId)
            if (!activeConversationId && requestConversationId) setActiveConversationId(requestConversationId)
          } else if (event.type === 'context_intelligence_start') {
            contextIntelligenceStatus = 'checking'
            syncStreamTurn()
          } else if (event.type === 'context_intelligence_skipped') {
            contextIntelligenceStatus = 'skipped'
            contextIntelligenceSkippedReason = event.reason
            syncStreamTurn()
          } else if (event.type === 'context_intelligence') {
            contextIntelligence = mergeIntelligence(contextIntelligence, event.context_intelligence)
            contextIntelligenceStatus = contextIntelligence?.cache_hit ? 'cache' : 'llm'
            updateConversationFromIntelligence(requestConversationId, contextIntelligence)
            syncStreamTurn()
          } else if (event.type === 'context_enrich') {
            contextIntelligence = mergeIntelligence(contextIntelligence, event.context_enrich)
            updateConversationFromIntelligence(requestConversationId, contextIntelligence)
            syncStreamTurn()
          } else if (event.type === 'context_thinking') {
            contextIntelligenceStatus = 'thinking'
            appendEvent('context_thinking', event.text)
            syncStreamTurn()
          } else if (event.type === 'thinking') {
            appendEvent('thinking', event.text)
            syncStreamTurn()
          } else if (event.type === 'text') {
            appendEvent('text', event.text)
            syncStreamTurn()
          } else if (event.type === 'speech') {
            appendEvent('speech', event.text)
            syncStreamTurn({ input_method: 'voice' })
          } else if (event.type === 'tool_start') {
            appendToolStartEvent(event.calls)
            syncStreamTurn()
          } else if (event.type === 'tool_end') {
            const results = event.results || []
            const bossResult = results.find((r) => r.tool === 'complete_boss_task' && r.status === 'ok')
            if (bossResult) showTaskSignal(bossResult)
            completeToolEvent(results)
            syncStreamTurn()
          } else if (event.type === 'restart') {
            streamEvents = [
              ...dropFailedRoundText(streamEvents),
              { id: `notice-${streamEventId++}`, type: 'notice', message: `Switched to backup model (${event.provider || 'fallback'}) — continuing` },
            ]
            syncStreamTurn()
          } else if (event.type === 'error') {
            streamEvents = [...streamEvents, { id: `error-${streamEventId++}`, type: 'error', message: event.message }]
            syncStreamTurn()
          } else if (event.type === 'done') {
            doneData = event
          }
        }
      }

      while (true) {
        const { done, value } = await reader.read()
        if (controller.signal.aborted) return
        if (done) {
          buffer += decoder.decode()
          if (buffer) parseLines([buffer])
          break
        }

        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''
        parseLines(lines)
      }

      if (doneData) {
        const intelligence = mergeIntelligence(contextIntelligence, doneData.context_intelligence)
        const doneConversationId = doneData.conversation_id || requestConversationId
        updateConversationFromIntelligence(doneConversationId, intelligence)
        if (!activeConversationId && doneConversationId) {
          setActiveConversationId(doneConversationId)
        }
        if (streamEvents.length > 0) {
          setMessages((prev) => prev.map((msg) => msg.id === streamTurnId ? {
            ...msg,
            context_intelligence: intelligence,
            _context_intelligence_status: contextIntelligenceStatus,
            _context_intelligence_skipped_reason: contextIntelligenceSkippedReason,
          } : msg))
        }
        if (pendingVoiceTurnIdRef.current === streamTurnId) {
          pendingVoiceTurnIdRef.current = null
          pendingVoiceEventsRef.current = []
        }
      }
    } catch (err) {
      if (controller.signal.aborted || err?.name === 'AbortError') return
      logger.error('Send failed', err)
      setMessages((prev) => [...prev, { id: 'error-' + Date.now(), role: 'assistant', content: 'Sorry, something went wrong.', isError: true }])
    } finally {
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      if (!controller.signal.aborted) {
        setLoading(false)
        setStreaming(null)
      }
    }
  }, [activeConversationId, updateConversationFromIntelligence, showTaskSignal])

  const doSend = useCallback(async (content, opts = {}) => {
    const userContent = (content || input).trim()
    const hasAttachments = Array.isArray(opts.attachments) && opts.attachments.length > 0
    if ((!userContent && !hasAttachments) || loading) return
    setInput('')
    _sendToAI(userContent, { skipUserMsg: false, ...opts })
  }, [input, loading, _sendToAI])

  const continueConversation = useCallback((conversationId) => {
    if (!conversationId || loading) return
    setActiveConversationId(conversationId)
    _sendToAI('', {
      skipUserMsg: true,
      conversationId,
      endpoint: `/api/chat/conversations/${conversationId}/continue/stream`,
    })
  }, [loading, _sendToAI])

  const showDraftTranscript = useCallback((text) => {
    if (!text) return
    const id = 'draft-' + Date.now()
    draftMsgIdRef.current = id
    setMessages((prev) => [...prev, { id, role: 'user', content: text, isDraft: true, input_method: 'voice' }])
    setInput('')
  }, [])

  const finalizeTranscript = useCallback(async (text) => {
    if (!text) return
    const id = draftMsgIdRef.current
    const pendingTurnId = pendingVoiceTurnIdRef.current
    const userMessage = { id: id || 'user-' + Date.now(), role: 'user', content: text, input_method: 'voice' }
    setMessages((prev) => {
      const withoutDraft = id ? prev.filter((m) => m.id !== id) : prev
      const turnIndex = pendingTurnId ? withoutDraft.findIndex((m) => m.id === pendingTurnId) : -1
      if (turnIndex < 0) return [...withoutDraft, userMessage]
      return [
        ...withoutDraft.slice(0, turnIndex),
        userMessage,
        ...withoutDraft.slice(turnIndex),
      ]
    })
    draftMsgIdRef.current = null
    _sendToAI(text, { skipUserMsg: true, voice: true })
  }, [_sendToAI])

  const addVoiceMessage = useCallback((content, msgId, _merge) => {
    const incoming = normaliseMessageText(content)
    if (!incoming) return

    const turnId = pendingVoiceTurnIdRef.current || `voice-turn-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
    pendingVoiceTurnIdRef.current = turnId
    const eventId = msgId ? `speech-${msgId}` : `speech-filler-${voiceEventIdRef.current++}`
    const nextEvent = { id: eventId, type: 'speech', text: content, voice_filler: true }

    let events = pendingVoiceEventsRef.current
    const existingIndex = events.findIndex((event) => event.id === eventId)
    if (existingIndex >= 0) {
      events = events.map((event, index) => index === existingIndex ? { ...event, text: content } : event)
    } else {
      events = [...events, nextEvent]
    }
    pendingVoiceEventsRef.current = events

    setMessages((prev) => {
      const turn = {
        id: turnId,
        role: 'assistant',
        content: '',
        input_method: 'voice',
        _stream_turn: true,
        _stream_events: events,
      }
      const idx = prev.findIndex((m) => m.id === turnId)
      if (idx < 0) return [...prev, turn]
      const copy = [...prev]
      copy[idx] = { ...copy[idx], ...turn }
      return copy
    })
  }, [])

  const injectUserMessage = useCallback((content, meta = {}) => {
    const id = meta.id || 'user-' + Date.now()
    setMessages((prev) => [...prev, { id, role: 'user', content, ...meta }])
    return id
  }, [])

  const updateMessage = useCallback((id, updates) => {
    setMessages((prev) => prev.map((m) => m.id === id ? { ...m, ...updates } : m))
  }, [])

  return useMemo(() => ({
    conversations, activeConversationId, messages, input, setInput,
    loading, loadingConversations, streaming, taskSignal,
    messagesEndRef, inputRef,
    loadConversations, loadMessages, startNewChat, deleteConversation, doSend, continueConversation, cancelStream,
    showDraftTranscript, finalizeTranscript, addVoiceMessage,
    injectUserMessage, updateMessage,
    hasOlderMessages, loadingOlderMessages, loadOlderMessages,
    isDeletingConversation: (id) => isMutating?.(mutationKey('conversation', id)),
    setActiveConversationId, setMessages, setConversations, setLoadingConversations,
  }), [conversations, activeConversationId, messages, input, loading, loadingConversations,
    streaming, loadConversations, loadMessages, startNewChat, deleteConversation, doSend, continueConversation, cancelStream,
    showDraftTranscript, finalizeTranscript, addVoiceMessage, isMutating,
    injectUserMessage, updateMessage, taskSignal, hasOlderMessages, loadingOlderMessages, loadOlderMessages])
}
