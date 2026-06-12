import { useState, useRef, useCallback, useEffect } from 'react'
import { getVoiceAudioEngine } from '../voice/audioEngine'
import { AudioInteractionManager } from '../voice/audioInteractionManager'
import { logger } from '../services/logger'
import api from '../services/api'
import { fetchWsTicket } from '../services/authBus'

const CLOSE_AUTH_FAILED = 4001
const CLOSE_REPLACED = 4002

const ZERO_LEVELS = { overall: 0, peak: 0, sub: 0, bass: 0, lowMid: 0, mid: 0, highMid: 0, treble: 0, air: 0 }

export function useVoiceStream({ token, onTranscript, onTranscriptDraft, onTtsStart, onTtsEnd, onChatMessage }) {
  const [voiceReady, setVoiceReady] = useState(false)
  const [voiceConnecting, setVoiceConnecting] = useState(false)
  const [voiceEnabled, setVoiceEnabled] = useState(false)
  const [voiceError, setVoiceError] = useState(null)
  const [recording, setRecording] = useState(false)
  const [ttsPlaying, setTtsPlaying] = useState(false)
  const [micLevel, setMicLevel] = useState(0)
  const ttsLevelsRef = useRef(ZERO_LEVELS)
  const micLevelsRef = useRef(ZERO_LEVELS)

  const wsRef = useRef(null)
  const audioWsRef = useRef(null)
  const recorderRef = useRef(null)
  const recCtxRef = useRef(null)
  const micAnalyserRef = useRef(null)
  const micRafRef = useRef(null)
  const engineRef = useRef(null)
  const userInitiatedRef = useRef(false)
  const recordingCancelRef = useRef(false)
  const ttsPlayingRef = useRef(false)
  const voiceAudioActiveRef = useRef(false)
  const currentTtsStreamIdRef = useRef(null)
  const callbacksRef = useRef({ onTranscript, onTranscriptDraft, onChatMessage })
  callbacksRef.current = { onTranscript, onTranscriptDraft, onChatMessage }

  const queueVoiceMessage = useCallback((msg) => {
    callbacksRef.current.onChatMessage?.(msg.content, msg.id, msg.merge)
  }, [])

  const ensureEngine = useCallback(() => {
    if (!engineRef.current) {
      const engine = getVoiceAudioEngine()
      engine.onLevels = (levels) => ttsLevelsRef.current = levels
      engine.onPlayingChange = (playing) => {
        ttsPlayingRef.current = playing
        setTtsPlaying(playing)
        if (playing) onTtsStart?.()
        else {
          voiceAudioActiveRef.current = false
          ttsLevelsRef.current = ZERO_LEVELS
          onTtsEnd?.()
        }
      }
      engine.init()
      engineRef.current = engine
    }
    return engineRef.current
  }, [onTtsStart, onTtsEnd])

  const connect = useCallback(async () => {
    if (!token) return
    if (wsRef.current && wsRef.current.readyState !== WebSocket.CLOSED) {
      try { wsRef.current.close(1000, 'reconnect') } catch { /* ignore */ }
      wsRef.current = null
    }
    if (audioWsRef.current && audioWsRef.current.readyState !== WebSocket.CLOSED) {
      try { audioWsRef.current.close(1000, 'reconnect') } catch { /* ignore */ }
      audioWsRef.current = null
    }

    let controlTicket
    let audioTicket
    try {
      const tickets = await Promise.all([fetchWsTicket(api), fetchWsTicket(api)])
      controlTicket = tickets[0]
      audioTicket = tickets[1]
    } catch {
      logger.warn('Voice WS — ticket fetch failed (interceptor will handle 401/403)')
      setVoiceError('Voice authentication failed')
      setVoiceConnecting(false)
      return
    }

    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${proto}://${location.host}/ws/voice?ticket=${encodeURIComponent(controlTicket)}`)
    const audioWs = new WebSocket(`${proto}://${location.host}/ws/voice/audio?ticket=${encodeURIComponent(audioTicket)}`)
    audioWs.binaryType = 'arraybuffer'
    wsRef.current = ws
    audioWsRef.current = audioWs

    const markOpen = () => {
      if (wsRef.current !== ws || audioWsRef.current !== audioWs) return
      if (ws.readyState !== WebSocket.OPEN || audioWs.readyState !== WebSocket.OPEN) return
      logger.info('Voice WebSockets connected')
      setVoiceReady(true)
      setVoiceConnecting(false)
      setVoiceError(null)
    }

    const handleClose = (socket, label, event) => {
      if (label === 'control' && wsRef.current !== socket) return
      if (label === 'audio' && audioWsRef.current !== socket) return
      logger.info(`Voice ${label} WebSocket closed (code`, event.code, ')')
      setVoiceReady(false)
      setVoiceEnabled(false)
      setVoiceConnecting(false)
      currentTtsStreamIdRef.current = null

      if (event.code === CLOSE_AUTH_FAILED) {
        logger.info('Voice WS — server rejected ticket')
        setVoiceError('Voice server not ready')
        return
      }
      if (event.code === CLOSE_REPLACED) {
        setVoiceError('Voice connected in another tab')
        return
      }
      if (!userInitiatedRef.current) {
        setVoiceError('Voice disconnected — click mic to reconnect')
      }
      userInitiatedRef.current = false
    }

    ws.onopen = markOpen
    audioWs.onopen = markOpen
    ws.onclose = (event) => handleClose(ws, 'control', event)
    audioWs.onclose = (event) => handleClose(audioWs, 'audio', event)
    ws.onerror = () => {
      if (wsRef.current !== ws) return
      logger.warn('WebSocket error — voice server unreachable')
      setVoiceError('Voice server unreachable')
    }

    audioWs.onerror = () => {
      if (audioWsRef.current !== audioWs) return
      logger.warn('Voice audio WebSocket error')
      setVoiceError('Voice audio server unreachable')
    }

    ws.onmessage = (e) => {
      if (wsRef.current !== ws) return
      try {
        const msg = JSON.parse(e.data)
        if (msg.type === 'voice_transcript' && msg.text) {
          if (msg.draft) {
            callbacksRef.current.onTranscriptDraft?.(msg.text)
          } else {
            callbacksRef.current.onTranscript?.(msg.text)
          }
        } else if (msg.type === 'voice_chat_message') {
          queueVoiceMessage(msg)
        }
      } catch (err) {
        logger.error('message parse error:', err)
      }
    }

    audioWs.onmessage = (e) => {
      if (audioWsRef.current !== audioWs) return
      try {
        if (e.data instanceof ArrayBuffer) {
          const streamId = currentTtsStreamIdRef.current
          if (streamId) ensureEngine().appendChunk(streamId, new Uint8Array(e.data))
          return
        }
        if (e.data instanceof Blob) {
          e.data.arrayBuffer().then((buffer) => {
            if (audioWsRef.current !== audioWs) return
            const streamId = currentTtsStreamIdRef.current
            if (streamId) ensureEngine().appendChunk(streamId, new Uint8Array(buffer))
          })
          return
        }
        const msg = JSON.parse(e.data)
        if (msg.type === 'tts_stream_start') {
          voiceAudioActiveRef.current = true
          currentTtsStreamIdRef.current = msg.stream_id
          ensureEngine().startStream(msg.stream_id)
        } else if (msg.type === 'tts_stream_audio_chunk') {
          const binary = atob(msg.chunk)
          const bytes = new Uint8Array(binary.length)
          for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
          ensureEngine().appendChunk(msg.stream_id, bytes)
        } else if (msg.type === 'tts_stream_end') {
          ensureEngine().endStream(msg.stream_id)
          if (currentTtsStreamIdRef.current === msg.stream_id) currentTtsStreamIdRef.current = null
        } else if (msg.type === 'tts_session_end') {
          ensureEngine().sessionEnd()
          setTimeout(() => {
            if (!ttsPlayingRef.current) {
              voiceAudioActiveRef.current = false
            }
          }, 120)
        }
      } catch (err) {
        logger.error('audio message parse error:', err)
      }
    }
  }, [token, ensureEngine, queueVoiceMessage])

  const connectVoice = useCallback(async () => {
    setVoiceConnecting(true)
    setVoiceError(null)
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      stream.getTracks().forEach((t) => t.stop())
    } catch {
      logger.warn('Microphone access denied')
      setVoiceError('Microphone access denied')
      setVoiceConnecting(false)
      return
    }
    AudioInteractionManager.handleInteraction()
    ensureEngine()
    connect()
    setVoiceEnabled(true)
  }, [connect, ensureEngine])

  const disconnectVoice = useCallback(() => {
    userInitiatedRef.current = true
    if (wsRef.current) wsRef.current.close()
    wsRef.current = null
    if (audioWsRef.current) audioWsRef.current.close()
    audioWsRef.current = null
    if (recorderRef.current) {
      const r = recorderRef.current
      try { r.recorder.stop() } catch { /* ignore */ }
      try { r.source.disconnect() } catch { /* ignore */ }
      r.stream.getTracks().forEach((t) => t.stop())
      recorderRef.current = null
    }
    if (micRafRef.current) { cancelAnimationFrame(micRafRef.current); micRafRef.current = null }
    micAnalyserRef.current = null
    if (recCtxRef.current) {
      AudioInteractionManager.audioContexts.delete(recCtxRef.current)
      try { recCtxRef.current.close() } catch { /* ignore */ }
      recCtxRef.current = null
    }
    if (engineRef.current) {
      engineRef.current.destroy()
      engineRef.current = null
    }
    voiceAudioActiveRef.current = false
    ttsPlayingRef.current = false
    currentTtsStreamIdRef.current = null
    setVoiceEnabled(false)
    setRecording(false)
    setVoiceReady(false)
    setTtsPlaying(false)
    ttsLevelsRef.current = ZERO_LEVELS
  }, [])

  const startRecording = useCallback(async () => {
    recordingCancelRef.current = false
    // Clean up any stale recorder from a previous press that didn't release
    const stale = recorderRef.current
    if (stale) {
      try { stale.recorder.stop() } catch { /* ignore */ }
      try { stale.source.disconnect() } catch { /* ignore */ }
      stale.stream.getTracks().forEach((t) => t.stop())
      recorderRef.current = null
    }
    if (micRafRef.current) { cancelAnimationFrame(micRafRef.current); micRafRef.current = null }
    micAnalyserRef.current = null
    setMicLevel(0)
    micLevelsRef.current = ZERO_LEVELS
    setRecording(false)

    if (engineRef.current) engineRef.current.abort()
    voiceAudioActiveRef.current = false
    ttsPlayingRef.current = false
    currentTtsStreamIdRef.current = null
    setTtsPlaying(false)
    ttsLevelsRef.current = ZERO_LEVELS
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'voice_interrupt' }))
    }

    try {
      const micConstraints = { channelCount: 1, sampleRate: 16000 }
      const preferredMic = localStorage.getItem('preferredMicrophoneId')
      if (preferredMic) {
        micConstraints.deviceId = { exact: preferredMic }
      }
      const stream = await navigator.mediaDevices.getUserMedia({ audio: micConstraints })
      if (recordingCancelRef.current) {
        stream.getTracks().forEach((t) => t.stop())
        return
      }
      const ctx = recCtxRef.current || new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000 })
      recCtxRef.current = ctx
      AudioInteractionManager.audioContexts.add(ctx)
      if (ctx.state === 'suspended') { await ctx.resume() }
      const source = ctx.createMediaStreamSource(stream)

      const analyser = ctx.createAnalyser()
      analyser.fftSize = 1024
      analyser.smoothingTimeConstant = 0.6
      source.connect(analyser)
      micAnalyserRef.current = analyser

      const dataArray = new Uint8Array(analyser.frequencyBinCount)
      const sampleRate = ctx.sampleRate
      const fftSize = analyser.fftSize
      const binHz = sampleRate / fftSize
      const bands = [
        ['sub', 20, 80], ['bass', 80, 250], ['lowMid', 250, 600], ['mid', 600, 1500],
        ['highMid', 1500, 4000], ['treble', 4000, 6500], ['air', 6500, 8000],
      ]

      const tick = () => {
        if (!micAnalyserRef.current) return
        analyser.getByteFrequencyData(dataArray)
        let sumAll = 0, maxAll = 0, totalCount = 0
        const out = {}
        for (const [name, lo, hi] of bands) {
          const lowBin = Math.floor(lo / binHz)
          const highBin = Math.min(Math.floor(hi / binHz), dataArray.length - 1)
          let sum = 0, count = 0, max = 0
          for (let i = lowBin; i <= highBin; i++) {
            const v = dataArray[i]
            sum += v
            if (v > max) max = v
            count++
          }
          out[name] = count > 0 ? (sum / count) / 255 : 0
          sumAll += sum
          if (max > maxAll) maxAll = max
          totalCount += count
        }
        out.overall = totalCount > 0 ? sumAll / totalCount / 255 : 0
        out.peak = maxAll / 255
        micLevelsRef.current = out
        setMicLevel(out.overall)
        micRafRef.current = requestAnimationFrame(tick)
      }
      tick()

      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: 'voice_start' }))
      }

      const mimeType = MediaRecorder.isTypeSupported('audio/webm; codecs=opus')
        ? 'audio/webm; codecs=opus'
        : 'audio/webm'

      const recorder = new MediaRecorder(stream, {
        mimeType,
        audioBitsPerSecond: 32000,
      })

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0 && wsRef.current?.readyState === WebSocket.OPEN) {
          wsRef.current.send(e.data)
        }
      }

      recorder.onstop = () => {
        if (wsRef.current?.readyState === WebSocket.OPEN) {
          wsRef.current.send(JSON.stringify({ type: 'voice_end' }))
        }
      }

      recorder.onerror = () => {
        logger.warn('MediaRecorder error — recording stopped')
      }

      recorder.start(20)

      recorderRef.current = { recorder, source, stream }
      setRecording(true)
      logger.info('Recording started (Opus)')
    } catch {
      logger.warn('Recording failed — mic unavailable')
      setVoiceEnabled(false)
    }
  }, [])

  const stopRecording = useCallback(() => {
    recordingCancelRef.current = true
    const r = recorderRef.current
    if (r) {
      try { r.recorder.stop() } catch { /* ignore */ }
      try { r.source.disconnect() } catch { /* ignore */ }
      r.stream.getTracks().forEach((t) => t.stop())
    }
    if (micRafRef.current) { cancelAnimationFrame(micRafRef.current); micRafRef.current = null }
    micAnalyserRef.current = null
    setMicLevel(0)
    micLevelsRef.current = ZERO_LEVELS
    recorderRef.current = null
    setRecording(false)
    logger.info('Recording stopped')
  }, [])

  useEffect(() => {
    return () => {
      const r = recorderRef.current
      if (r) {
        try { r.recorder.stop() } catch { /* ignore */ }
        try { r.source.disconnect() } catch { /* ignore */ }
        r.stream.getTracks().forEach((t) => t.stop())
        recorderRef.current = null
      }
      if (recCtxRef.current) {
        AudioInteractionManager.audioContexts.delete(recCtxRef.current)
        try { recCtxRef.current.close() } catch { /* ignore */ }
        recCtxRef.current = null
      }
      if (micRafRef.current) { cancelAnimationFrame(micRafRef.current); micRafRef.current = null }
      micAnalyserRef.current = null
      if (wsRef.current) wsRef.current.close()
      wsRef.current = null
      if (audioWsRef.current) audioWsRef.current.close()
      audioWsRef.current = null
      if (engineRef.current) engineRef.current.destroy()
      engineRef.current = null
    }
  }, [])

  useEffect(() => {
    const onLogout = () => {
      userInitiatedRef.current = true
      try { wsRef.current?.close(1000, 'logout') } catch { /* ignore */ }
      try { audioWsRef.current?.close(1000, 'logout') } catch { /* ignore */ }
      setVoiceReady(false)
      setVoiceEnabled(false)
      setVoiceConnecting(false)
      setVoiceError(null)
    }
    window.addEventListener('auth:logout', onLogout)
    return () => window.removeEventListener('auth:logout', onLogout)
  }, [])

  return {
    voiceReady, voiceConnecting, voiceEnabled, voiceError,
    recording, ttsPlaying, micLevel, ttsLevelsRef, micLevelsRef,
    connectVoice, disconnectVoice, startRecording, stopRecording,
  }
}
