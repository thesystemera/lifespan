import { useState, useRef, useCallback, useEffect } from 'react'
import { logger } from '../services/logger'

export default function DeviceTester({ deviceId, type = 'mic' }) {
  const [isTesting, setIsTesting] = useState(false)
  const [level, setLevel] = useState(0)
  const audioContextRef = useRef(null)
  const sourceRef = useRef(null)
  const analyserRef = useRef(null)
  const rafRef = useRef(null)
  const timeoutRef = useRef(null)

  const stopTest = useCallback(() => {
    if (rafRef.current) {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current)
      timeoutRef.current = null
    }
    if (sourceRef.current) {
      if (sourceRef.current.oscillator) {
        try { sourceRef.current.oscillator.stop() } catch { /* may already be stopped */ }
      }
      if (sourceRef.current.mediaStream) {
        sourceRef.current.mediaStream.getTracks().forEach(t => t.stop())
      }
      sourceRef.current = null
    }
    if (audioContextRef.current && audioContextRef.current.state !== 'closed') {
      audioContextRef.current.close()
    }
    audioContextRef.current = null
    analyserRef.current = null
    setIsTesting(false)
    setLevel(0)
  }, [])

  const startTest = useCallback(async () => {
    if (isTesting) {
      stopTest()
      return
    }

    try {
      setIsTesting(true)
      const ctx = new (window.AudioContext || window.webkitAudioContext)()
      audioContextRef.current = ctx

      const analyser = ctx.createAnalyser()
      analyser.fftSize = 256
      analyserRef.current = analyser
      const dataArray = new Uint8Array(analyser.frequencyBinCount)

      if (type === 'mic') {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: deviceId ? { deviceId: { exact: deviceId } } : true
        })
        const source = ctx.createMediaStreamSource(stream)
        source.connect(analyser)
        sourceRef.current = { mediaStream: stream }
      } else {
        if (deviceId && typeof ctx.setSinkId === 'function') {
          await ctx.setSinkId(deviceId)
        }
        const osc = ctx.createOscillator()
        const gain = ctx.createGain()
        osc.type = 'sine'
        osc.frequency.setValueAtTime(440, ctx.currentTime)
        gain.gain.setValueAtTime(0.15, ctx.currentTime)
        osc.connect(gain)
        gain.connect(analyser)
        analyser.connect(ctx.destination)
        osc.start()
        sourceRef.current = { oscillator: osc }
      }

      const updateLevel = () => {
        if (!analyserRef.current) return
        analyserRef.current.getByteFrequencyData(dataArray)
        let peak = 0
        for (let i = 0; i < dataArray.length; i++) {
          if (dataArray[i] > peak) peak = dataArray[i]
        }
        setLevel(Math.min(100, (peak / 255) * 100))
        rafRef.current = requestAnimationFrame(updateLevel)
      }
      updateLevel()

      timeoutRef.current = setTimeout(stopTest, 4000)
    } catch (err) {
      logger.error('Device test failed:', err)
      stopTest()
    }
  }, [deviceId, isTesting, stopTest, type])

  useEffect(() => () => stopTest(), [stopTest])

  return (
    <div className="device-tester">
      <div className="device-tester-bar">
        <div
          className="device-tester-fill"
          style={{
            width: `${level}%`,
            opacity: isTesting ? 1 : 0.3,
          }}
        />
      </div>
      <button
        onClick={startTest}
        className={`btn-ghost btn-tiny ${
          isTesting ? 'tester-active' : ''
        }`}
      >
        {isTesting ? 'Testing...' : 'Test'}
      </button>
    </div>
  )
}
