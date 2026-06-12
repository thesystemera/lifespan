import { AudioInteractionManager } from './audioInteractionManager'
import { logger } from '../services/logger'

const FREQ_BANDS = [
  { name: 'sub',     lo: 20,    hi: 80    },
  { name: 'bass',    lo: 80,    hi: 250   },
  { name: 'lowMid',  lo: 250,   hi: 600   },
  { name: 'mid',     lo: 600,   hi: 1500  },
  { name: 'highMid', lo: 1500,  hi: 4000  },
  { name: 'treble',  lo: 4000,  hi: 9000  },
  { name: 'air',     lo: 9000,  hi: 18000 },
]

const END_STREAM_FALLBACK_MS = 1000
const MIN_PREBUFFER_CHUNKS = 1

export class VoiceAudioEngine {
  constructor() {
    this.ctx = null
    this.audio = null
    this.source = null
    this.analyser = null

    // id → { chunks: Uint8Array[], ended: boolean }
    this.streamBuffers = new Map()
    // ordered list of stream ids waiting to become current
    this.streamQueue = []
    this.currentStreamId = null

    // Single MediaSource + SourceBuffer, kept open across all streams in a session
    this.mediaSource = null
    this.sourceBuffer = null

    this.onLevels = null
    this.onPlayingChange = null
    this._levelRaf = null
    this._destroyed = false
    this._initializing = false
    this._playing = false
    this._endTimer = null
    this._sessionEndReceived = false
    this._onDeviceChange = null
    this._eventFns = { play: null, ended: null }
  }

  init() {
    if (this.ctx) return
    this.ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 48000 })
    AudioInteractionManager.audioContexts.add(this.ctx)
    if (this.ctx.state === 'suspended') this.ctx.resume().catch(() => {})

    const preferredSpeaker = localStorage.getItem('preferredSpeakerId')
    if (preferredSpeaker && typeof this.ctx.setSinkId === 'function') {
      this.ctx.setSinkId(preferredSpeaker).catch(() => {})
    }

    this._onDeviceChange = (e) => {
      if (this.ctx && typeof this.ctx.setSinkId === 'function') {
        this.ctx.setSinkId(e.detail.deviceId).then(
          () => window.dispatchEvent(new CustomEvent('audio-output-device-response', { detail: { requestId: e.detail.requestId, success: true } })),
          (err) => window.dispatchEvent(new CustomEvent('audio-output-device-response', { detail: { requestId: e.detail.requestId, success: false, error: err.message } }))
        )
      }
    }
    window.addEventListener('audio-output-device-change', this._onDeviceChange)

    this.audio = new Audio()
    this.audio.crossOrigin = 'anonymous'
    this.audio.preload = 'auto'

    this.source = this.ctx.createMediaElementSource(this.audio)
    this.analyser = this.ctx.createAnalyser()
    this.analyser.fftSize = 2048
    this.analyser.smoothingTimeConstant = 0.8
    this.source.connect(this.analyser)
    this.analyser.connect(this.ctx.destination)

    this._startLevelLoop()
    logger.info('AudioEngine ready')
  }


  startStream(streamId) {
    if (!this.ctx) this.init()
    // Cancel any pending endOfStream — more audio is coming
    if (this._endTimer) { clearTimeout(this._endTimer); this._endTimer = null }

    this.streamBuffers.set(streamId, { chunks: [], ended: false })
    this.streamQueue.push(streamId)

    if (!this.currentStreamId && !this._initializing) {
      this._kickDrain()
    }
  }

  appendChunk(streamId, bytes) {
    const buf = this.streamBuffers.get(streamId)
    if (!buf) return
    buf.chunks.push(bytes)
    if (streamId === this.currentStreamId) {
      this._drainCurrent()
    } else if (!this.currentStreamId && this.streamQueue[0] === streamId && buf.chunks.length >= MIN_PREBUFFER_CHUNKS) {
      if (this._prebufferTimer) { clearTimeout(this._prebufferTimer); this._prebufferTimer = null }
      this._advanceStream()
    }
  }

  endStream(streamId) {
    const buf = this.streamBuffers.get(streamId)
    if (buf) buf.ended = true
    if (streamId === this.currentStreamId) this._drainCurrent()
  }

  abort() {
    if (this._endTimer) { clearTimeout(this._endTimer); this._endTimer = null }
    this._removeEventListeners()
    if (this.audio) {
      try { this.audio.pause() } catch { /* ignore */ }
      try { if (this.audio.src) URL.revokeObjectURL(this.audio.src) } catch { /* ignore */ }
      try { this.audio.removeAttribute('src'); this.audio.load() } catch { /* ignore */ }
    }
    if (this.sourceBuffer && this.mediaSource?.readyState === 'open') {
      try {
        if (this.mediaSource.sourceBuffers.length > 0) {
          this.mediaSource.removeSourceBuffer(this.sourceBuffer)
        }
      } catch { /* ignore */ }
    }
    if (this.mediaSource?.readyState === 'open') {
      try { this.mediaSource.endOfStream() } catch { /* ignore */ }
    }
    this.mediaSource = null
    this.sourceBuffer = null
    this.streamQueue = []
    this.currentStreamId = null
    this.streamBuffers.clear()
    this._initializing = false
    this._playing = false
    this._sessionEndReceived = false
    if (this.onPlayingChange) this.onPlayingChange(false)
  }

  destroy() {
    this._destroyed = true
    if (this._levelRaf) cancelAnimationFrame(this._levelRaf)
    if (this._onDeviceChange) {
      window.removeEventListener('audio-output-device-change', this._onDeviceChange)
      this._onDeviceChange = null
    }
    this.abort()
    if (this.source) {
      try { this.source.disconnect() } catch { /* ignore */ }
    }
    if (this.ctx && this.ctx.state !== 'closed') {
      AudioInteractionManager.audioContexts.delete(this.ctx)
      this.ctx.close().catch(() => {})
    }
    this.ctx = null
    this.audio = null
    this.source = null
    this.analyser = null
  }

  // MediaSource lifecycle

  _kickDrain() {
    if (this._initializing) return
    const state = this.mediaSource?.readyState
    if (!state || state === 'ended' || state === 'closed') {
      this._setupMediaSource()
    } else if (state === 'open' && !this.currentStreamId && !this.sourceBuffer?.updating) {
      this._advanceStream()
    }
  }

  // Create a fresh MediaSource + SourceBuffer. Called at session start or after ended.
  _setupMediaSource() {
    this._initializing = true
    if (this.audio?.src) {
      try { URL.revokeObjectURL(this.audio.src) } catch { /* ignore */ }
    }
    this.mediaSource = null
    this.sourceBuffer = null
    this._removeEventListeners()

    const tSetup = performance.now()

    this._eventFns.play = () => {
      this._playing = true
      logger.info(`AudioEngine playing | setup=${(performance.now() - tSetup).toFixed(0)}ms`)
      if (this.onPlayingChange) this.onPlayingChange(true)
    }
    this.audio.addEventListener('play', this._eventFns.play)

    // ended only fires after endOfStream() + all buffered audio plays out
    this._eventFns.ended = () => {
      this._playing = false
      this.mediaSource = null
      this.sourceBuffer = null
      this.currentStreamId = null
      this._removeEventListeners()
      if (this.onPlayingChange) this.onPlayingChange(false)
      // streams may have arrived while we were finishing — restart
      if (this.streamQueue.length > 0) this._kickDrain()
    }
    this.audio.addEventListener('ended', this._eventFns.ended)

    this.mediaSource = new MediaSource()
    this.audio.src = URL.createObjectURL(this.mediaSource)

    this.mediaSource.addEventListener('sourceopen', () => {
      try {
        this.sourceBuffer = this.mediaSource.addSourceBuffer('audio/webm; codecs="opus"')
        this.sourceBuffer.mode = 'sequence'
        this.sourceBuffer.addEventListener('updateend', () => this._drainCurrent())
        this._initializing = false
        this._advanceStream()
        if (this.audio.paused) this.audio.play().catch((err) => logger.warn('play() failed', err))
      } catch (err) {
        logger.error('sourceopen failed', err)
        this._initializing = false
      }
    }, { once: true })
  }

  // Called by backend tts_session_end message — close the stream once drained.
  sessionEnd() {
    if (this._endTimer) { clearTimeout(this._endTimer); this._endTimer = null }
    this._sessionEndReceived = true
    if (!this.currentStreamId && this.streamQueue.length === 0) {
      this._finishSession()
    }
    // else: _advanceStream() will call _finishSession once drain completes
  }

  _finishSession() {
    this._sessionEndReceived = false
    if (this.mediaSource?.readyState === 'open') {
      try { this.mediaSource.endOfStream() } catch { /* ignore */ }
    }
  }

  // Pop next stream from queue and start draining it.
  // Waits for MIN_PREBUFFER_CHUNKS to accumulate before starting, so the
  // SourceBuffer has enough audio to ride through main-thread work (React renders).
  _advanceStream() {
    if (this.streamQueue.length === 0) {
      if (this._sessionEndReceived) {
        this._finishSession()
      } else if (!this._endTimer) {
        this._endTimer = setTimeout(() => {
          this._endTimer = null
          this._finishSession()
        }, END_STREAM_FALLBACK_MS)
      }
      return
    }
    const nextId = this.streamQueue[0]
    const buf = this.streamBuffers.get(nextId)
    if (buf && !buf.ended && buf.chunks.length < MIN_PREBUFFER_CHUNKS) {
      if (!this._prebufferTimer) {
        this._prebufferTimer = setTimeout(() => {
          this._prebufferTimer = null
          this._advanceStream()
        }, 60)
      }
      return
    }
    this.currentStreamId = this.streamQueue.shift()
    this._drainCurrent()
  }

  // Drain one chunk from the current stream into the SourceBuffer.
  // Called by: updateend, appendChunk, endStream, _advanceStream.
  _drainCurrent() {
    if (!this.sourceBuffer || this.sourceBuffer.updating) return
    if (!this.currentStreamId) { this._advanceStream(); return }

    const buf = this.streamBuffers.get(this.currentStreamId)
    if (!buf) { this.currentStreamId = null; this._advanceStream(); return }

    if (buf.chunks.length > 0) {
      const chunk = buf.chunks.shift()
      try { this.sourceBuffer.appendBuffer(chunk) } catch (err) {
        logger.error('appendBuffer failed', err)
      }
      return
    }

    if (buf.ended) {
      this.streamBuffers.delete(this.currentStreamId)
      this.currentStreamId = null
      this._advanceStream()
    }
    // else: stream not yet ended — wait for more appendChunk() / endStream() calls
  }

  // ── Utilities ─────────────────────────────────────────────────────────

  _removeEventListeners() {
    if (!this.audio) return
    if (this._eventFns.play) {
      this.audio.removeEventListener('play', this._eventFns.play)
      this._eventFns.play = null
    }
    if (this._eventFns.ended) {
      this.audio.removeEventListener('ended', this._eventFns.ended)
      this._eventFns.ended = null
    }
  }

  // ── Level meter loop ──────────────────────────────────────────────────

  _startLevelLoop() {
    if (!this.analyser) return
    const dataArray = new Uint8Array(this.analyser.frequencyBinCount)
    const sampleRate = this.ctx.sampleRate
    const fftSize = this.analyser.fftSize
    const binHz = sampleRate / fftSize

    const tick = () => {
      if (this._destroyed || !this.analyser) return
      this.analyser.getByteFrequencyData(dataArray)

      const out = { overall: 0, peak: 0 }
      let sumAll = 0, maxAll = 0, totalCount = 0

      for (const band of FREQ_BANDS) {
        const lo = Math.floor(band.lo / binHz)
        const hi = Math.min(Math.floor(band.hi / binHz), dataArray.length - 1)
        let sum = 0, count = 0, max = 0
        for (let i = lo; i <= hi; i++) {
          const v = dataArray[i]
          sum += v
          if (v > max) max = v
          count++
        }
        out[band.name] = count > 0 ? sum / count / 255 : 0
        sumAll += sum
        if (max > maxAll) maxAll = max
        totalCount += count
      }

      out.overall = totalCount > 0 ? sumAll / totalCount / 255 : 0
      out.peak = maxAll / 255

      if (this.onLevels) this.onLevels(out)
      this._levelRaf = requestAnimationFrame(tick)
    }
    tick()
  }
}

let _engine = null
export function getVoiceAudioEngine() {
  if (!_engine) _engine = new VoiceAudioEngine()
  return _engine
}
