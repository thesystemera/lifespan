import { AudioInteractionManager } from './audioInteractionManager'
import { safeStorage } from './safeStorage'
import { logger } from '../services/logger'

const STREAM_MIME = 'audio/webm; codecs="opus"'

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
const CANCEL_FADE_MS = 40
const TRIM_BEHIND_SEC = 30
const TRIM_KEEP_SEC = 10
const QUOTA_KEEP_SEC = 0.2
const QUOTA_RETRY_MS = 250

const MediaSourceCtor = typeof window !== 'undefined' ? (window.MediaSource || window.ManagedMediaSource || null) : null
const IS_MANAGED_MEDIA_SOURCE = typeof window !== 'undefined' && !window.MediaSource && !!window.ManagedMediaSource

export function isStreamPlaybackSupported() {
  if (!MediaSourceCtor) return false
  try {
    return typeof MediaSourceCtor.isTypeSupported !== 'function' || MediaSourceCtor.isTypeSupported(STREAM_MIME)
  } catch {
    return false
  }
}

function bufferedStart(sourceBuffer) {
  try {
    const ranges = sourceBuffer.buffered
    return ranges.length ? ranges.start(0) : 0
  } catch {
    return 0
  }
}

export function createLevelMeter(analyser, bands) {
  const data = new Uint8Array(analyser.frequencyBinCount)
  const binHz = analyser.context.sampleRate / analyser.fftSize
  const last = data.length - 1
  const ranges = bands.map(({ name, lo, hi }) => ({
    name,
    lo: Math.floor(lo / binHz),
    hi: Math.min(Math.floor(hi / binHz), last),
  }))
  const levels = { overall: 0, peak: 0 }
  for (const { name } of ranges) levels[name] = 0

  return () => {
    analyser.getByteFrequencyData(data)
    let sumAll = 0, maxAll = 0, totalCount = 0
    for (let b = 0; b < ranges.length; b++) {
      const { name, lo, hi } = ranges[b]
      let sum = 0, max = 0
      for (let i = lo; i <= hi; i++) {
        const v = data[i]
        sum += v
        if (v > max) max = v
      }
      const count = Math.max(0, hi - lo + 1)
      levels[name] = count > 0 ? sum / count / 255 : 0
      sumAll += sum
      if (max > maxAll) maxAll = max
      totalCount += count
    }
    levels.overall = totalCount > 0 ? sumAll / totalCount / 255 : 0
    levels.peak = maxAll / 255
    return levels
  }
}

export class VoiceAudioEngine {
  constructor() {
    this.ctx = null
    this.audio = null
    this.source = null
    this.gain = null
    this.analyser = null
    this.supported = isStreamPlaybackSupported()

    // id → { chunks: Uint8Array[], ended: boolean }
    this.streamBuffers = new Map()
    this.streamQueue = []
    this.currentStreamId = null

    // One MediaSource + SourceBuffer per audio session, shared by every stream in it
    this.mediaSource = null
    this.sourceBuffer = null

    this.onLevels = null
    this.onPlayingChange = null
    this._readLevels = null
    this._levelRaf = null
    this._initializing = false
    this._hasData = false
    this._playing = false
    this._endTimer = null
    this._retryTimer = null
    this._fadeTimer = null
    this._releaseGesture = null
    this._sessionEndReceived = false
    this._setupStartedAt = 0
    this._onDeviceChange = null
    this._unregisterElement = null
    this._onPlaying = () => this._handlePlaying()
    this._onEnded = () => this._handleEnded()
    this._onError = () => {
      if (this.audio?.error) this._handleMediaError('media element', this.audio.error)
    }
  }

  init() {
    if (this.ctx) return
    this.ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 48000 })
    AudioInteractionManager.audioContexts.add(this.ctx)
    if (this.ctx.state !== 'running') this.ctx.resume().catch(() => {})

    const preferredSpeaker = safeStorage.get('preferredSpeakerId')
    if (preferredSpeaker && typeof this.ctx.setSinkId === 'function') {
      this.ctx.setSinkId(preferredSpeaker).catch((err) => logger.warn('AudioEngine preferred speaker unavailable', err))
    }

    this._onDeviceChange = (e) => {
      const { deviceId, requestId } = e.detail
      const respond = (detail) => window.dispatchEvent(new CustomEvent('audio-output-device-response', { detail: { requestId, ...detail } }))
      if (!this.ctx || typeof this.ctx.setSinkId !== 'function') {
        respond({ success: false, error: 'Output device selection is not supported in this browser' })
        return
      }
      this.ctx.setSinkId(deviceId).then(
        () => respond({ success: true }),
        (err) => respond({ success: false, error: err.message })
      )
    }
    window.addEventListener('audio-output-device-change', this._onDeviceChange)

    this.audio = new Audio()
    this.audio.crossOrigin = 'anonymous'
    this.audio.preload = 'auto'
    this.audio.setAttribute('playsinline', '')
    if (IS_MANAGED_MEDIA_SOURCE) this.audio.disableRemotePlayback = true
    this.audio.addEventListener('playing', this._onPlaying)
    this.audio.addEventListener('ended', this._onEnded)
    this.audio.addEventListener('error', this._onError)
    this._unregisterElement = AudioInteractionManager.registerMediaElement(this.audio)

    this.source = this.ctx.createMediaElementSource(this.audio)
    this.gain = this.ctx.createGain()
    this.analyser = this.ctx.createAnalyser()
    this.analyser.fftSize = 2048
    this.analyser.smoothingTimeConstant = 0.8
    this.source.connect(this.gain)
    this.gain.connect(this.analyser)
    this.analyser.connect(this.ctx.destination)
    this._readLevels = createLevelMeter(this.analyser, FREQ_BANDS)

    if (!this.supported) logger.warn('AudioEngine: MediaSource WebM/Opus is not supported — voice playback unavailable in this browser')
    logger.info('AudioEngine ready')
  }

  startStream(streamId) {
    if (!this.ctx) this.init()
    if (!this.supported || this.streamBuffers.has(streamId)) return
    if (this._endTimer) { clearTimeout(this._endTimer); this._endTimer = null }

    this.streamBuffers.set(streamId, { chunks: [], ended: false })
    this.streamQueue.push(streamId)
    if (!this.currentStreamId) this._kickDrain()
  }

  appendChunk(streamId, bytes) {
    const buf = this.streamBuffers.get(streamId)
    if (!buf || buf.ended || !bytes.byteLength) return
    buf.chunks.push(bytes)
    if (streamId === this.currentStreamId) this._drainCurrent()
    else if (!this.currentStreamId && this.streamQueue[0] === streamId) this._advanceStream()
  }

  endStream(streamId) {
    const buf = this.streamBuffers.get(streamId)
    if (!buf) return
    buf.ended = true
    if (streamId === this.currentStreamId) this._drainCurrent()
    else if (!this.currentStreamId && this.streamQueue[0] === streamId) this._advanceStream()
  }

  // Backend tts_session_end — close the MediaSource once everything queued has been appended.
  sessionEnd() {
    this._sessionEndReceived = true
    this._finishSession()
  }

  // Barge-in: drop everything queued and fade out what is audible.
  abort() {
    this.streamQueue = []
    this.streamBuffers.clear()
    this._sessionEndReceived = false
    const audible = this._playing && this.ctx?.state === 'running'
    this._teardownSession(audible ? CANCEL_FADE_MS : 0)
  }

  destroy() {
    this.streamQueue = []
    this.streamBuffers.clear()
    this._sessionEndReceived = false
    this._teardownSession(0)
    if (this._fadeTimer) {
      clearTimeout(this._fadeTimer)
      this._fadeTimer = null
      this._detachElement()
    }
    if (this._onDeviceChange) {
      window.removeEventListener('audio-output-device-change', this._onDeviceChange)
      this._onDeviceChange = null
    }
    if (this.audio) {
      this.audio.removeEventListener('playing', this._onPlaying)
      this.audio.removeEventListener('ended', this._onEnded)
      this.audio.removeEventListener('error', this._onError)
    }
    if (this._unregisterElement) { this._unregisterElement(); this._unregisterElement = null }
    try { this.source?.disconnect() } catch { /* ignore */ }
    if (this.ctx && this.ctx.state !== 'closed') {
      AudioInteractionManager.audioContexts.delete(this.ctx)
      this.ctx.close().catch(() => {})
    }
    this.ctx = null
    this.audio = null
    this.source = null
    this.gain = null
    this.analyser = null
    this._readLevels = null
    this.onLevels = null
    this.onPlayingChange = null
  }

  // MediaSource lifecycle

  _kickDrain() {
    if (this._initializing || !this.audio) return
    const ms = this.mediaSource
    if (!ms) {
      this._setupMediaSource()
      return
    }
    if (ms.readyState === 'open') {
      if (!this.currentStreamId) this._advanceStream()
      return
    }
    // Finished session still playing its tail — _handleEnded restarts the drain, so it isn't cut off.
    if (ms.readyState === 'ended' && !this.audio.paused && !this.audio.ended) return
    this._teardownSession(0)
    this._setupMediaSource()
  }

  _setupMediaSource() {
    if (this._fadeTimer) {
      clearTimeout(this._fadeTimer)
      this._fadeTimer = null
      this._restoreGain()
    }
    this._initializing = true
    this._hasData = false
    this.sourceBuffer = null
    this._setupStartedAt = performance.now()

    const ms = new MediaSourceCtor()
    const url = URL.createObjectURL(ms)
    this.mediaSource = ms
    ms.addEventListener('sourceopen', () => {
      URL.revokeObjectURL(url)
      if (ms !== this.mediaSource) return
      let sb
      try {
        sb = ms.addSourceBuffer(STREAM_MIME)
        sb.mode = 'sequence'
      } catch (err) {
        logger.error('AudioEngine SourceBuffer setup failed', err)
        this.abort()
        return
      }
      sb.addEventListener('updateend', () => {
        if (sb === this.sourceBuffer) this._drainCurrent()
      })
      sb.addEventListener('error', () => {
        if (sb === this.sourceBuffer) this._handleMediaError('SourceBuffer')
      })
      this.sourceBuffer = sb
      this._initializing = false
      this._drainCurrent()
      this._play()
    }, { once: true })
    this.audio.src = url
  }

  _play() {
    if (!this.audio || !this.audio.paused) return
    if (this.ctx.state !== 'running') this.ctx.resume().catch(() => {})
    const ms = this.mediaSource
    const attempt = this.audio.play()
    if (!attempt || typeof attempt.catch !== 'function') return
    attempt.catch((err) => {
      if (ms !== this.mediaSource || err?.name === 'AbortError') return
      if (err?.name === 'NotAllowedError' && !this._releaseGesture) {
        logger.warn('AudioEngine playback blocked — waiting for the next tap')
        this._releaseGesture = AudioInteractionManager.onUserGesture(() => {
          this._releaseGesture = null
          if (ms === this.mediaSource) this._play()
        })
        return
      }
      logger.warn('AudioEngine play() failed', err)
    })
  }

  _finishSession() {
    const ms = this.mediaSource
    const sb = this.sourceBuffer
    if (!ms) {
      this._sessionEndReceived = false
      return
    }
    if (!sb || sb.updating || this.currentStreamId || this.streamQueue.length > 0) return
    this._sessionEndReceived = false
    if (this._endTimer) { clearTimeout(this._endTimer); this._endTimer = null }
    if (!this._hasData) {
      this._teardownSession(0)
      return
    }
    if (ms.readyState !== 'open') return
    try { ms.endOfStream() } catch (err) { logger.warn('AudioEngine endOfStream failed', err) }
  }

  _advanceStream() {
    if (!this.sourceBuffer || this.mediaSource.readyState !== 'open') return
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
    const head = this.streamBuffers.get(this.streamQueue[0])
    if (head && !head.ended && head.chunks.length === 0) return
    this.currentStreamId = this.streamQueue.shift()
    this._drainCurrent()
  }

  // Append one chunk of the current stream. Re-entered on every updateend.
  _drainCurrent() {
    const sb = this.sourceBuffer
    if (!sb || sb.updating || this.mediaSource.readyState !== 'open') return
    if (this._trimPlayed(sb)) return
    if (!this.currentStreamId) { this._advanceStream(); return }

    const buf = this.streamBuffers.get(this.currentStreamId)
    if (!buf) { this.currentStreamId = null; this._advanceStream(); return }

    if (buf.chunks.length > 0) {
      try {
        sb.appendBuffer(buf.chunks[0])
      } catch (err) {
        if (err?.name === 'QuotaExceededError') this._handleQuota(sb)
        else this._handleMediaError('appendBuffer', err)
        return
      }
      buf.chunks.shift()
      this._hasData = true
      return
    }

    if (buf.ended) {
      this.streamBuffers.delete(this.currentStreamId)
      this.currentStreamId = null
      this._advanceStream()
    }
  }

  _trimPlayed(sb) {
    const now = this.audio.currentTime || 0
    const start = bufferedStart(sb)
    if (now - start <= TRIM_BEHIND_SEC) return false
    try {
      sb.remove(start, now - TRIM_KEEP_SEC)
      return true
    } catch (err) {
      logger.warn('AudioEngine buffer trim failed', err)
      return false
    }
  }

  _handleQuota(sb) {
    const now = this.audio.currentTime || 0
    const start = bufferedStart(sb)
    if (now - QUOTA_KEEP_SEC - start > 0.1) {
      try {
        sb.remove(start, now - QUOTA_KEEP_SEC)
        return
      } catch (err) {
        logger.warn('AudioEngine quota trim failed', err)
      }
    }
    if (this._retryTimer) return
    this._retryTimer = setTimeout(() => {
      this._retryTimer = null
      this._drainCurrent()
    }, QUOTA_RETRY_MS)
  }

  _handlePlaying() {
    if (!this.mediaSource || this._playing) return
    this._playing = true
    AudioInteractionManager.markUnlocked(this.audio)
    logger.info(`AudioEngine playing | setup=${(performance.now() - this._setupStartedAt).toFixed(0)}ms`)
    this._startLevelLoop()
    this.onPlayingChange?.(true)
  }

  // Fires only after endOfStream() and all buffered audio has played out.
  _handleEnded() {
    if (!this.mediaSource) return
    this._teardownSession(0)
    if (this.streamQueue.length > 0) this._kickDrain()
  }

  _handleMediaError(where, err) {
    if (!this.mediaSource) return
    logger.error(`AudioEngine ${where} error — dropping stream ${this.currentStreamId || ''}`, err)
    if (this.currentStreamId) this.streamBuffers.delete(this.currentStreamId)
    if (this.streamQueue.length === 0) this._sessionEndReceived = false
    this._teardownSession(0)
    if (this.streamQueue.length > 0) this._kickDrain()
  }

  _teardownSession(fadeMs) {
    if (this._endTimer) { clearTimeout(this._endTimer); this._endTimer = null }
    if (this._retryTimer) { clearTimeout(this._retryTimer); this._retryTimer = null }
    if (this._releaseGesture) { this._releaseGesture(); this._releaseGesture = null }
    this.mediaSource = null
    this.sourceBuffer = null
    this.currentStreamId = null
    this._initializing = false
    this._hasData = false
    this._stopLevelLoop()

    if (fadeMs > 0 && this.gain) {
      const t = this.ctx.currentTime
      this.gain.gain.cancelScheduledValues(t)
      this.gain.gain.setValueAtTime(this.gain.gain.value, t)
      this.gain.gain.linearRampToValueAtTime(0, t + fadeMs / 1000)
      if (this._fadeTimer) clearTimeout(this._fadeTimer)
      this._fadeTimer = setTimeout(() => {
        this._fadeTimer = null
        this._detachElement()
        this._restoreGain()
      }, fadeMs)
    } else if (!this._fadeTimer) {
      this._detachElement()
    }

    if (this._playing) {
      this._playing = false
      this.onPlayingChange?.(false)
    }
  }

  _detachElement() {
    const audio = this.audio
    if (!audio) return
    try {
      if (!audio.paused) audio.pause()
      if (audio.getAttribute('src') !== null) {
        audio.removeAttribute('src')
        audio.load()
      }
    } catch (err) {
      logger.warn('AudioEngine element reset failed', err)
    }
  }

  _restoreGain() {
    if (!this.gain || !this.ctx) return
    const t = this.ctx.currentTime
    this.gain.gain.cancelScheduledValues(t)
    this.gain.gain.setValueAtTime(1, t)
  }

  // Level meter runs only while audio is audible — no idle rAF, no per-frame allocation.
  _startLevelLoop() {
    if (this._levelRaf || !this._readLevels) return
    const tick = () => {
      this._levelRaf = requestAnimationFrame(tick)
      this.onLevels?.(this._readLevels())
    }
    this._levelRaf = requestAnimationFrame(tick)
  }

  _stopLevelLoop() {
    if (!this._levelRaf) return
    cancelAnimationFrame(this._levelRaf)
    this._levelRaf = null
  }
}
