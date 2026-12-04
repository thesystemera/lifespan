import { useState, useEffect, useCallback } from 'react'
import { safeStorage } from '../voice/safeStorage'
import { logger } from '../services/logger'

const SPEAKER_RESPONSE_TIMEOUT_MS = 2000

export function useDeviceSelector() {
  const [devices, setDevices] = useState({ microphones: [], speakers: [] })
  const [selectedMicrophone, setSelectedMicrophone] = useState(() => safeStorage.get('preferredMicrophoneId') || '')
  const [selectedSpeaker, setSelectedSpeaker] = useState(() => safeStorage.get('preferredSpeakerId') || '')
  const [loading, setLoading] = useState(false)

  const loadDevices = useCallback(async () => {
    try {
      setLoading(true)
      const devices = await navigator.mediaDevices.enumerateDevices()

      const microphones = devices
        .filter(device => device.kind === 'audioinput' && device.deviceId)
        .map(device => ({
          id: device.deviceId,
          label: device.label || `Microphone ${device.deviceId.slice(0, 5)}`
        }))

      const speakers = devices
        .filter(device => device.kind === 'audiooutput' && device.deviceId)
        .map(device => ({
          id: device.deviceId,
          label: device.label || `Speaker ${device.deviceId.slice(0, 5)}`
        }))

      setDevices({ microphones, speakers })
    } catch (error) {
      logger.error('Failed to enumerate devices:', error)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadDevices()
    const mediaDevices = navigator.mediaDevices
    if (!mediaDevices?.addEventListener) return
    mediaDevices.addEventListener('devicechange', loadDevices)
    return () => mediaDevices.removeEventListener('devicechange', loadDevices)
  }, [loadDevices])

  const selectMicrophone = useCallback((deviceId) => {
    setSelectedMicrophone(deviceId)
    safeStorage.set('preferredMicrophoneId', deviceId)
  }, [])

  const selectSpeaker = useCallback(async (deviceId) => {
    setSelectedSpeaker(deviceId)
    safeStorage.set('preferredSpeakerId', deviceId)

    return new Promise((resolve, reject) => {
      const requestId = Math.random().toString(36).slice(2)
      let timer = null

      const handleResponse = (e) => {
        if (e.detail.requestId !== requestId) return
        window.removeEventListener('audio-output-device-response', handleResponse)
        clearTimeout(timer)

        if (e.detail.success) {
          resolve()
        } else {
          reject(new Error(e.detail.error || 'Failed to set output device'))
        }
      }

      window.addEventListener('audio-output-device-response', handleResponse)

      window.dispatchEvent(new CustomEvent('audio-output-device-change', {
        detail: { deviceId, requestId }
      }))

      // No live voice engine to answer: the stored preference is applied when one starts.
      timer = setTimeout(() => {
        window.removeEventListener('audio-output-device-response', handleResponse)
        resolve()
      }, SPEAKER_RESPONSE_TIMEOUT_MS)
    })
  }, [])

  const requestPermissions = useCallback(async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      stream.getTracks().forEach(track => track.stop())
      await loadDevices()
    } catch (error) {
      logger.error('Failed to get media permissions:', error)
    }
  }, [loadDevices])

  return {
    devices,
    selectedMicrophone,
    selectedSpeaker,
    loading,
    selectMicrophone,
    selectSpeaker,
    requestPermissions,
    refreshDevices: loadDevices
  }
}
