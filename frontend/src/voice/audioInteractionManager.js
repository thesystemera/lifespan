import { logger } from '../services/logger'
import { safeStorage } from './safeStorage'
const INTERACTION_KEY = 'hadUserInteraction'

class AudioInteractionManagerClass {
  constructor() {
    this.audioContexts = new Set()
    this.initialized = false
  }

  init() {
    if (this.initialized) return

    const events = ['click', 'touchstart', 'touchend', 'keydown']
    events.forEach(eventType => {
      document.addEventListener(eventType, this.handleInteraction.bind(this), {
        capture: true,
        passive: true
      })
    })

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && this.hasInteraction()) {
        this.resumeAudioContexts()
      }
    })
    window.addEventListener('pageshow', () => {
      if (this.hasInteraction()) {
        this.resumeAudioContexts()
      }
    })

    this.initialized = true
    logger.info('Interaction Manager active')
  }

  handleInteraction() {
    if (safeStorage.get(INTERACTION_KEY) === 'true') {
      this.resumeAudioContexts()
      return
    }

    safeStorage.set(INTERACTION_KEY, 'true')
    logger.info('User interaction captured — audio unlocked')
    this.resumeAudioContexts()
  }

  hasInteraction() {
    return safeStorage.get(INTERACTION_KEY) === 'true'
  }

  resumeAudioContexts() {
    this.audioContexts.forEach(ctx => {
      if (ctx.state === 'suspended') {
        ctx.resume()
          .then(() => {
            logger.info('AudioContext resumed')
          })
          .catch(error => {
            logger.warn('AudioContext resume failed:', error)
          })
      }
    })
  }
}

export const AudioInteractionManager = new AudioInteractionManagerClass()

if (typeof window !== 'undefined') {
  AudioInteractionManager.init()
}