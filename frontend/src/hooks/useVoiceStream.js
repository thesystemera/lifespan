import { useState, useRef, useCallback, useEffect } from 'react'
import { VoiceAudioEngine, createLevelMeter, isStreamPlaybackSupported } from '../voice/audioEngine'
import { AudioInteractionManager } from '../voice/audioInteractionManager'
import { safeStorage } from '../voice/safeStorage'
import { logger } from '../services/logger'
import api from '../services/api'
import { fetchWsTicket } from '../services/authBus'

const CLOSE_AUTH_FAILED = 4001
const CLOSE_REPLACED = 4002
const RECONNECT_BASE_MS = 500
const RECONNECT_MAX_MS = 8000
const RECONNECT_MAX_ATTEMPTS = 6
const RECONNECT_STABLE_MS = 10000
const RECORDER_TIMESLICE_MS = 20
const PLAYBACK_SUPPORTED = isStreamPlaybackSupported()
const RECORDER_FORMATS = [
  { mimeType: 'audio/webm; codecs=opus', format: 'webm' },
  { mimeType: 'audio/webm', format: 'webm' },
  { mimeType: 'audio/mp4', format: 'mp4' },
]

const ZERO_LEVELS = { overall: 0, peak: 0, sub: 0, bass: 0, lowMid: 0, mid: 0, highMid: 0, treble: 0, air: 0 }

const MIC_BANDS = [
  { name: 'sub',     lo: 20,   hi: 80   },
  { name: 'bass',    lo: 80,   hi: 250  },
  { name: 'lowMid',  lo: 250,  hi: 600  },
  { name: 'mid',     lo: 600,  hi: 1500 },
  { name: 'highMid', lo: 1500, hi: 4000 },
  { name: 'treble',  lo: 4000, hi: 6500 },
  { name: 'air',     lo: 6500, hi: 8000 },
]

async function openMicrophone() {
  const constraints = { channelCount: 1, sampleRate: 16000 }
  const preferredMic = safeStorage.get('preferredMicrophoneId')
  if (preferredMic) constraints.deviceId = { exact: preferredMic }
  try {
    return await navigator.mediaDevices.getUserMedia({ audio: constraints })
  } catch (err) {
    const staleDevice = constraints.deviceId && (err?.name === 'OverconstrainedError' || err?.name === 'NotFoundError')
    if (!staleDevice) throw err
    logger.warn('Preferred microphone unavailable — using the default microphone')
    delete constraints.deviceId
    return navigator.mediaDevices.getUserMedia({ audio: constraints })
  }
}

function recorderFormat() {
  return RECORDER_FORMATS.find(({ mimeType }) => MediaRecorder.isTypeSupported(mimeType)) || { mimeType: '', format: 'webm' }
}

export function useVoiceStream({ token, onTranscript, onTranscriptDraft, onTtsStart, onTtsEnd, onChatMessage }) {
  const [voiceReady, setVoiceReady] = useState(false)
  const [voiceConnecting, setVoiceConnecting] = useState(false)
  const [voiceEnabled, setVoiceEnabled] = useState(false)
  const [voiceError, setVoiceError] = useState(null)
  const [recording, setRecording] = useState(false)
  const [ttsPlaying, setTtsPlaying] = useState(false)
  const ttsLevelsRef = useRef(ZERO_LEVELS)
  const micLevelsRef = useRef(ZERO_LEVELS)

  const wsRef = useRef(null)
  const audioWsRef = useRef(null)
  const recorderRef = useRef(null)
  const recCtxRef = useRef(null)
  const micRafRef = useRef(null)
  const engineRef = useRef(null)
  const recordGenRef = useRef(0)
  const connectGenRef = useRef(0)
  const wantVoiceRef = useRef(false)
  const reconnectRef = useRef({ attempt: 0, timer: null })
  const connectRef = useRef(null)
  const currentTtsStreamIdRef = useRef(null)
  const callbacksRef = useRef({ onTranscript, onTranscriptDraft, onChatMessage, onTtsStart, onTtsEnd })
  callbacksRef.current = { onTranscript, onTranscriptDraft, onChatMessage, onTtsStart, onTtsEnd }

  const sendControl = useCallback((msg) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) wsRef.current.send(JSON.stringify(msg))
  }, [])

  const ensureEngine = useCallback(() => {
    if (!engineRef.current) {
      const engine = new VoiceAudioEngine()
      engine.onLevels = (levels) => { ttsLevelsRef.current = levels }
      engine.onPlayingChange = (playing) => {
        setTtsPlaying(playing)
        if (playing) callbacksRef.current.onTtsStart?.()
        else {
          ttsLevelsRef.current = ZERO_LEVELS
          callbacksRef.current.onTtsEnd?.()
        }
      }
      engine.init()
      engineRef.current = engine
    }
    return engineRef.current
  }, [])

  const releaseEngine = useCallback(() => {
    engineRef.current?.destroy()
    engineRef.current = null
    currentTtsStreamIdRef.current = null
    ttsLevelsRef.current = ZERO_LEVELS
  }, [])

  // flush=true lets MediaRecorder deliver its final chunk and send voice_end via onstop.
  const releaseRecorder = useCallback((flush) => {
    const r = recorderRef.current
    recorderRef.current = null
    if (micRafRef.current) { cancelAnimationFrame(micRafRef.current); micRafRef.current = null }
    micLevelsRef.current = ZERO_LEVELS
    if (!r) return
    if (!flush) {
      r.recorder.ondataavailable = null
      r.recorder.onstop = null
    }
    try { if (r.recorder.state !== 'inactive') r.recorder.stop() } catch { /* ignore */ }
    try { r.source?.disconnect() } catch { /* ignore */ }
    r.stream.getTracks().forEach((t) => t.stop())
  }, [])

  const closeMicContext = useCallback(() => {
    const ctx = recCtxRef.current
    recCtxRef.current = null
    if (!ctx) return
    AudioInteractionManager.audioContexts.delete(ctx)
    ctx.close().catch(() => {})
  }, [])

  const closeSockets = useCallback((reason) => {
    const ws = wsRef.current
    const audioWs = audioWsRef.current
    wsRef.current = null
    audioWsRef.current = null
    try { ws?.close(1000, reason) } catch { /* ignore */ }
    try { audioWs?.close(1000, reason) } catch { /* ignore */ }
  }, [])

  const clearReconnect = useCallback(() => {
    const r = reconnectRef.current
    if (r.timer) clearTimeout(r.timer)
    r.timer = null
    r.attempt = 0
  }, [])

  const scheduleReconnect = useCallback(() => {
    const r = reconnectRef.current
    if (!wantVoiceRef.current || r.attempt >= RECONNECT_MAX_ATTEMPTS) return false
    if (r.timer) return true
    const backoff = Math.min(RECONNECT_MAX_MS, RECONNECT_BASE_MS * 2 ** r.attempt)
    const delay = backoff / 2 + Math.random() * backoff / 2
    r.attempt += 1
    logger.info(`Voice reconnect ${r.attempt}/${RECONNECT_MAX_ATTEMPTS} in ${delay.toFixed(0)}ms`)
    r.timer = setTimeout(() => {
      r.timer = null
      if (wantVoiceRef.current) connectRef.current?.()
    }, delay)
    setVoiceConnecting(true)
    return true
  }, [])

  const giveUp = useCallback((message) => {
    wantVoiceRef.current = false
    clearReconnect()
    setVoiceEnabled(false)
    setVoiceConnecting(false)
    setVoiceError(message)
  }, [clearReconnect])

  const connect = useCallback(async () => {
    if (!token) {
      if (wantVoiceRef.current) giveUp('Voice authentication failed')
      return
    }
    const gen = ++connectGenRef.current
    closeSockets('reconnect')

    let controlTicket
    let audioTicket
    try {
      [controlTicket, audioTicket] = await Promise.all([fetchWsTicket(api), fetchWsTicket(api)])
    } catch {
      if (gen !== connectGenRef.current || !wantVoiceRef.current) return
      logger.warn('Voice WS — ticket fetch failed (interceptor will handle 401/403)')
      if (!scheduleReconnect()) giveUp('Voice authentication failed')
      return
    }
    if (gen !== connectGenRef.current || !wantVoiceRef.current) return

    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${proto}://${location.host}/ws/voice?ticket=${encodeURIComponent(controlTicket)}`)
    const audioWs = new WebSocket(`${proto}://${location.host}/ws/voice/audio?ticket=${encodeURIComponent(audioTicket)}`)
    audioWs.binaryType = 'arraybuffer'
    wsRef.current = ws
    audioWsRef.current = audioWs
    let openedAt = 0

    const markOpen = () => {
      if (wsRef.current !== ws || audioWsRef.current !== audioWs) return
      if (ws.readyState !== WebSocket.OPEN || audioWs.readyState !== WebSocket.OPEN) return
      openedAt = performance.now()
      logger.info('Voice WebSockets connected')
      setVoiceReady(true)
      setVoiceConnecting(false)
      setVoiceError(null)
    }

    const handleClose = (socket, label, event) => {
      if ((label === 'control' ? wsRef.current : audioWsRef.current) !== socket) return
      logger.info(`Voice ${label} WebSocket closed (code ${event.code})`)
      closeSockets('peer closed')
      recordGenRef.current++
      releaseRecorder(false)
      const engine = engineRef.current
      if (engine) {
        if (currentTtsStreamIdRef.current) engine.endStream(currentTtsStreamIdRef.current)
        engine.sessionEnd()
      }
      currentTtsStreamIdRef.current = null
      setVoiceReady(false)
      setRecording(false)
      if (openedAt && performance.now() - openedAt > RECONNECT_STABLE_MS) reconnectRef.current.attempt = 0

      if (event.code === CLOSE_REPLACED) { giveUp('Voice connected in another tab'); return }
      if (scheduleReconnect()) return
      if (event.code === CLOSE_AUTH_FAILED) giveUp('Voice server not ready')
      else if (!openedAt) giveUp('Voice server unreachable')
      else giveUp('Voice disconnected — click mic to reconnect')
    }

    ws.onopen = markOpen
    audioWs.onopen = markOpen
    ws.onclose = (event) => handleClose(ws, 'control', event)
    audioWs.onclose = (event) => handleClose(audioWs, 'audio', event)
    ws.onerror = () => {
      if (wsRef.current === ws) logger.warn('Voice control WebSocket error')
    }
    audioWs.onerror = () => {
      if (audioWsRef.current === audioWs) logger.warn('Voice audio WebSocket error')
    }

    ws.onmessage = (e) => {
      if (wsRef.current !== ws) return
      try {
        const msg = JSON.parse(e.data)
        if (msg.type === 'voice_transcript' && msg.text) {
          if (msg.draft) callbacksRef.current.onTranscriptDraft?.(msg.text)
          else callbacksRef.current.onTranscript?.(msg.text)
        } else if (msg.type === 'voice_chat_message') {
          callbacksRef.current.onChatMessage?.(msg.content, msg.id, msg.merge)
        }
      } catch (err) {
        logger.error('message parse error:', err)
      }
    }

    audioWs.onmessage = (e) => {
      if (audioWsRef.current !== audioWs) return
      if (e.data instanceof ArrayBuffer) {
        const streamId = currentTtsStreamIdRef.current
        if (streamId) ensureEngine().appendChunk(streamId, new Uint8Array(e.data))
        return
      }
      try {
        const msg = JSON.parse(e.data)
        if (msg.type === 'tts_stream_start') {
          currentTtsStreamIdRef.current = msg.stream_id
          ensureEngine().startStream(msg.stream_id)
        } else if (msg.type === 'tts_stream_end') {
          ensureEngine().endStream(msg.stream_id)
          if (currentTtsStreamIdRef.current === msg.stream_id) currentTtsStreamIdRef.current = null
        } else if (msg.type === 'tts_session_end') {
          ensureEngine().sessionEnd()
        }
      } catch (err) {
        logger.error('audio message parse error:', err)
      }
    }
  }, [token, ensureEngine, closeSockets, releaseRecorder, scheduleReconnect, giveUp])
  connectRef.current = connect

  const connectVoice = useCallback(async () => {
    wantVoiceRef.current = true
    clearReconnect()
    setVoiceConnecting(true)
    setVoiceError(null)
    AudioInteractionManager.handleInteraction()
    ensureEngine()
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      stream.getTracks().forEach((t) => t.stop())
    } catch {
      logger.warn('Microphone access denied')
      wantVoiceRef.current = false
      releaseEngine()
      setVoiceError('Microphone access denied')
      setVoiceConnecting(false)
      return
    }
    if (!wantVoiceRef.current) return
    connect()
    setVoiceEnabled(true)
  }, [connect, ensureEngine, releaseEngine, clearReconnect])

  const releaseAll = useCallback(() => {
    wantVoiceRef.current = false
    connectGenRef.current++
    recordGenRef.current++
    clearReconnect()
    closeSockets('disconnect')
    releaseRecorder(false)
    closeMicContext()
    releaseEngine()
  }, [clearReconnect, closeSockets, releaseRecorder, closeMicContext, releaseEngine])

  const disconnectVoice = useCallback(() => {
    releaseAll()
    setVoiceEnabled(false)
    setVoiceConnecting(false)
    setVoiceError(null)
    setRecording(false)
    setVoiceReady(false)
    setTtsPlaying(false)
  }, [releaseAll])

  const startRecording = useCallback(async () => {
    const gen = ++recordGenRef.current
    if (recorderRef.current) {
      releaseRecorder(false)
      sendControl({ type: 'voice_end' })
    }
    setRecording(false)

    engineRef.current?.abort()
    currentTtsStreamIdRef.current = null
    setTtsPlaying(false)
    ttsLevelsRef.current = ZERO_LEVELS
    sendControl({ type: 'voice_interrupt' })

    // Created and resumed inside the press gesture; awaiting resume() here would stall on iOS.
    let ctx = recCtxRef.current
    if (!ctx || ctx.state === 'closed') {
      ctx = new (window.AudioContext || window.webkitAudioContext)()
      recCtxRef.current = ctx
      AudioInteractionManager.audioContexts.add(ctx)
    }
    if (ctx.state !== 'running') ctx.resume().catch(() => {})

    let stream
    try {
      stream = await openMicrophone()
    } catch (err) {
      if (gen !== recordGenRef.current) return
      logger.warn('Recording failed — mic unavailable', err)
      setVoiceEnabled(false)
      return
    }
    if (gen !== recordGenRef.current) {
      stream.getTracks().forEach((t) => t.stop())
      return
    }

    const { mimeType, format } = recorderFormat()
    let recorder
    try {
      recorder = new MediaRecorder(stream, { ...(mimeType ? { mimeType } : {}), audioBitsPerSecond: 32000 })
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop())
      logger.warn('Recording failed — MediaRecorder unavailable', err)
      setVoiceEnabled(false)
      return
    }

    recorder.ondataavailable = (e) => {
      if (e.data.size > 0 && wsRef.current?.readyState === WebSocket.OPEN) wsRef.current.send(e.data)
    }
    recorder.onstop = () => sendControl({ type: 'voice_end' })
    recorder.onerror = () => logger.warn('MediaRecorder error — recording stopped')

    let source = null
    let readLevels = null
    try {
      source = ctx.createMediaStreamSource(stream)
      const analyser = ctx.createAnalyser()
      analyser.fftSize = 1024
      analyser.smoothingTimeConstant = 0.6
      source.connect(analyser)
      readLevels = createLevelMeter(analyser, MIC_BANDS)
    } catch (err) {
      logger.warn('Mic level meter unavailable', err)
    }

    sendControl({ type: 'voice_start', format })
    recorder.start(RECORDER_TIMESLICE_MS)
    recorderRef.current = { recorder, source, stream }
    if (readLevels) {
      const tick = () => {
        micLevelsRef.current = readLevels()
        micRafRef.current = requestAnimationFrame(tick)
      }
      micRafRef.current = requestAnimationFrame(tick)
    }
    setRecording(true)
    logger.info(`Recording started (${mimeType || 'browser default'})`)
  }, [releaseRecorder, sendControl])

  const stopRecording = useCallback(() => {
    recordGenRef.current++
    releaseRecorder(true)
    setRecording(false)
    logger.info('Recording stopped')
  }, [releaseRecorder])

  useEffect(() => releaseAll, [releaseAll])

  useEffect(() => {
    window.addEventListener('auth:logout', disconnectVoice)
    return () => window.removeEventListener('auth:logout', disconnectVoice)
  }, [disconnectVoice])

  return {
    voiceReady, voiceConnecting, voiceEnabled, voiceError,
    recording, ttsPlaying, ttsLevelsRef, micLevelsRef, playbackSupported: PLAYBACK_SUPPORTED,
    connectVoice, disconnectVoice, startRecording, stopRecording,
  }
}
