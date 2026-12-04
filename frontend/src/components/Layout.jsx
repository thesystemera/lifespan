import { useState, useEffect, useLayoutEffect, useRef, lazy, Suspense, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import {
  mutationKey,
  useProcessingActions,
  useProcessingDocument,
  useProcessingMutations,
} from '../context/ProcessingContext'
import { useConfirm } from '../context/ConfirmContext'
import api from '../services/api'
import { logger } from '../services/logger'
import { useOnlineStatus } from '../hooks/useOnlineStatus'
import { useIsMobile } from '../hooks/useIsMobile'
import ChatWidget from './ChatWidget'
import ScratchPad from '../design-language/ScratchPad'
import DocumentViewer, { resolveDocTitle } from '../design-language/DocumentViewer'
import OfflineBanner from '../design-language/OfflineBanner'
import InstallBanner from '../design-language/InstallBanner'
import Topbar from '../design-language/Topbar'
import LoadingState from '../design-language/LoadingState'

const SettingsModal = lazy(() => import('../design-language/SettingsModal'))
const CHECKOUT_TIER_POLLS = 10
const CHECKOUT_TIER_POLL_MS = 2000
const NAV_LINKS = [
  { id: 'section-integrations', label: 'Integrations' },
  { id: 'section-metrics', label: 'Metrics' },
  { id: 'section-correlation', label: 'Correlation' },
  { id: 'section-reports', label: 'Reports' },
  { id: 'section-insights', label: 'Insights' },
  { id: 'section-stack', label: 'Stack' },
  { id: 'section-procurement', label: 'Procurement' },
  { id: 'section-medications', label: 'Medications' },
  { id: 'section-diagnoses', label: 'Diagnoses' },
  { id: 'section-documents', label: 'Documents' },
]

export default function Layout({ children }) {
  const { user, updateUser } = useAuth()
  const { openDocument, setOpenDocument } = useProcessingDocument()
  const { addToast, mutateAction } = useProcessingActions()
  const [searchParams, setSearchParams] = useSearchParams()
  const checkoutPollRef = useRef(null)
  const { isEntityDeleted } = useProcessingMutations()
  const confirm = useConfirm()
  const { isOnline } = useOnlineStatus()
  const isMobile = useIsMobile()
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [navOpen, setNavOpen] = useState(false)
  const [historyNode, setHistoryNode] = useState(null)
  const [chatNode, setChatNode] = useState(null)
  const mobilePanelsRef = useRef(null)
  const panelGestureRef = useRef(null)
  const toggleNav = useCallback((value) => {
    setNavOpen((current) => value ?? !current)
  }, [])
  const openSettings = useCallback(() => setSettingsOpen(true), [])

  const userId = user?.id
  useEffect(() => {
    if (!userId) return
    let timer = null
    const HEARTBEAT_MS = 30 * 60 * 1000

    const trigger = () => {
      api.post('/integrations/sync-stale').catch((err) => logger.warn('Integration stale sync failed', err))
    }
    const start = () => {
      trigger()
      timer = setInterval(() => {
        if (document.visibilityState === 'visible') trigger()
      }, HEARTBEAT_MS)
    }
    const onVisibility = () => {
      if (document.visibilityState === 'visible' && !timer) start()
    }

    if (document.visibilityState === 'visible') start()
    document.addEventListener('visibilitychange', onVisibility)

    return () => {
      if (timer) clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [userId])

  useEffect(() => () => clearTimeout(checkoutPollRef.current), [])

  useEffect(() => {
    const checkout = searchParams.get('checkout')
    if (!checkout) return
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      next.delete('checkout')
      return next
    }, { replace: true })
    if (checkout !== 'success') {
      addToast({ message: 'Checkout cancelled - no charge was made', variant: 'info' })
      return
    }
    addToast({ message: 'Payment received - activating Premium', variant: 'success' })
    let attempts = 0
    const refreshTier = () => {
      api.get('/auth/me')
        .then((res) => {
          updateUser?.(res.data)
          if (res.data?.tier === 'premium') {
            addToast({ message: 'Premium is active', variant: 'success' })
            return
          }
          attempts += 1
          if (attempts < CHECKOUT_TIER_POLLS) checkoutPollRef.current = setTimeout(refreshTier, CHECKOUT_TIER_POLL_MS)
        })
        .catch((err) => logger.warn('Post-checkout profile refresh failed', err))
    }
    clearTimeout(checkoutPollRef.current)
    refreshTier()
  }, [addToast, searchParams, setSearchParams, updateUser])

  const scrollTo = useCallback((id) => {
    const el = document.getElementById(id)
    if (el) {
      const section = el.closest('.accordion-section')
      if (section) {
        const body = section.querySelector('.accordion-body')
        const header = section.querySelector('.accordion-header')
        if (body && body.classList.contains('collapsed')) {
          header.click()
        }
      }
      el.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [])

  const scrollToPanel = useCallback((index, behavior = 'smooth') => {
    const panels = mobilePanelsRef.current
    if (panels) {
      const maxIndex = Math.max(0, panels.children.length - 1)
      const nextIndex = Math.min(Math.max(index, 0), maxIndex)
      panels.scrollTo({ left: nextIndex * panels.clientWidth, behavior })
    }
  }, [])
  const selectChatPanel = useCallback(() => scrollToPanel(2), [scrollToPanel])

  const startPanelGesture = useCallback((target, x, y) => {
    if (!isMobile) return
    if (target?.closest?.('button, a, input, textarea, select, [contenteditable="true"], .chat-input-bar')) return
    panelGestureRef.current = {
      x,
      y,
      scrollLeft: mobilePanelsRef.current?.scrollLeft || 0,
    }
  }, [isMobile])

  const finishPanelGestureAt = useCallback((x, y) => {
    const gesture = panelGestureRef.current
    panelGestureRef.current = null
    const panels = mobilePanelsRef.current
    if (!gesture || !panels) return
    const dx = x - gesture.x
    const dy = y - gesture.y
    const absX = Math.abs(dx)
    const absY = Math.abs(dy)
    if (absX < 56 || absX < absY * 1.25) return
    const baseIndex = Math.round(gesture.scrollLeft / panels.clientWidth)
    scrollToPanel(baseIndex + (dx < 0 ? 1 : -1))
  }, [scrollToPanel])

  const rememberPanelGesture = useCallback((event) => {
    if (event.pointerType === 'mouse') return
    startPanelGesture(event.target, event.clientX, event.clientY)
  }, [startPanelGesture])

  const finishPanelGesture = useCallback((event) => {
    if (event.pointerType === 'mouse') return
    finishPanelGestureAt(event.clientX, event.clientY)
  }, [finishPanelGestureAt])

  const rememberPanelTouch = useCallback((event) => {
    const touch = event.touches[0]
    if (touch) startPanelGesture(event.target, touch.clientX, touch.clientY)
  }, [startPanelGesture])

  const finishPanelTouch = useCallback((event) => {
    const touch = event.changedTouches[0]
    if (touch) finishPanelGestureAt(touch.clientX, touch.clientY)
  }, [finishPanelGestureAt])

  useLayoutEffect(() => {
    if (!isMobile) return
    const id = requestAnimationFrame(() => scrollToPanel(1, 'auto'))
    return () => cancelAnimationFrame(id)
  }, [isMobile, scrollToPanel])

  useEffect(() => {
    if (openDocument && isEntityDeleted?.('document', openDocument.id)) {
      setOpenDocument(null)
    }
  }, [isEntityDeleted, openDocument, setOpenDocument])

  return (
    <div className="layout">
      <OfflineBanner show={!isOnline} />
      <InstallBanner />
      <Topbar
        navOpen={navOpen}
        onToggleNav={toggleNav}
        navLinks={NAV_LINKS}
        onNavigate={scrollTo}
        onSettings={openSettings}
      />

      {!isMobile && (
        <>
          <main className="main-content">{children}</main>
          {user && <ChatWidget />}
          {user && <ScratchPad />}
        </>
      )}

      {isMobile && (
        <div
          className="mobile-panels"
          ref={mobilePanelsRef}
          onPointerDownCapture={rememberPanelGesture}
          onPointerUpCapture={finishPanelGesture}
          onTouchStartCapture={rememberPanelTouch}
          onTouchEndCapture={finishPanelTouch}
          onTouchCancelCapture={() => { panelGestureRef.current = null }}
        >
          <div className="mobile-panel" id="panel-scratchpad">
            {user && <ScratchPad mobile />}
          </div>
          <div className="mobile-panel" id="panel-main">{children}</div>
          <div className="mobile-panel" ref={setChatNode} id="panel-chat" />
          <div className="mobile-panel" ref={setHistoryNode} id="panel-history" />
        </div>
      )}
      {isMobile && user && <ChatWidget mobile historyPortal={historyNode} chatPortal={chatNode} onSelectChat={selectChatPanel} />}

      {user && openDocument && (
        <DocumentViewer
          title={resolveDocTitle(openDocument)}
          content={openDocument.extracted_data?.content_md}
          extractions={openDocument.extracted_data || {}}
          thumbnailUrl={`/documents/${openDocument.id}/thumbnail`}
          documentId={openDocument.id}
          onClose={() => setOpenDocument(null)}
          onDelete={async () => {
            const ok = await confirm({ message: 'Delete this document?' })
            if (!ok) return
            try {
              await mutateAction({
                key: mutationKey('document', openDocument.id),
                entity: 'document',
                id: openDocument.id,
                action: 'delete',
                label: 'document',
                scopes: ['documents', 'metrics', 'sources', 'scorecard', 'correlation', 'nuggets', 'insights', 'reports'],
                request: () => api.delete(`/documents/${openDocument.id}`),
                onSuccess: () => setOpenDocument(null),
              })
            } catch (err) {
              logger.error('Document delete failed', err)
            }
          }}
        />
      )}

      {settingsOpen && (
        <Suspense fallback={<LoadingState>Loading settings...</LoadingState>}>
          <SettingsModal onClose={() => setSettingsOpen(false)} />
        </Suspense>
      )}
    </div>
  )
}
