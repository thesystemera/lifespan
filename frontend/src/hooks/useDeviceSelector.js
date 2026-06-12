import { useState, useEffect, useCallback } from 'react'
import { logger } from '../services/logger'

export function useDeviceSelector() {
  const [devices, setDevices] = useState({ microphones: [], speakers: [] })
  const [selectedMicrophone, setSelectedMicrophone] = useState(() => localStorage.getItem('preferredMicrophoneId') || '')
  const [selectedSpeaker, setSelectedSpeaker] = useState(() => localStorage.getItem('preferredSpeakerId') || '')
  const [loading, setLoading] = useState(false)

  const loadDevices = useCallback(async () => {
    try {
      setLoading(true)
      const devices = await navigator.mediaDevices.enumerateDevices()

      const microphones = devices
        .filter(device => device.kind === 'audioinput')
        .map(device => ({
          id: device.deviceId,
          label: device.label || `Microphone ${device.deviceId.slice(0, 5)}`
        }))

      const speakers = devices
        .filter(device => device.kind === 'audiooutput')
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

  useEffect(() => { loadDevices() }, [loadDevices])

  const selectMicrophone = useCallback((deviceId) => {
    setSelectedMicrophone(deviceId)
    localStorage.setItem('preferredMicrophoneId', deviceId)
  }, [])

  const selectSpeaker = useCallback(async (deviceId) => {
    setSelectedSpeaker(deviceId)
    localStorage.setItem('preferredSpeakerId', deviceId)

    return new Promise((resolve, reject) => {
      const requestId = Math.random().toString(36).slice(2)

      const handleResponse = (e) => {
        if (e.detail.requestId !== requestId) return
        window.removeEventListener('audio-output-device-response', handleResponse)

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

      setTimeout(() => {
        window.removeEventListener('audio-output-device-response', handleResponse)
        resolve()
      }, 2000)
    })
  }, [])

  const requestPermissions = useCallback(async () => {
    try {
      await navigator.mediaDevices.getUserMedia({ audio: true })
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
