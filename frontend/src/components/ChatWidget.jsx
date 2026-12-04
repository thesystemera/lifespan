import { useState, useEffect, useCallback, useRef } from 'react'
import { createPortal } from 'react-dom'
import { Mic, Volume2, Circle, Maximize2, Minimize2, X, MessageCircle, Upload, Plus, Paperclip, SendHorizontal } from 'lucide-react'
import DlTooltip from '../design-language/Tooltip'
import { useDropzone } from 'react-dropzone'
import { useChat } from '../hooks/useChat'
import { useVoiceStream } from '../hooks/useVoiceStream'
import useChatUploads, { buildAttachmentMessage } from '../hooks/useChatUploads'
import { useProcessingVisuals } from '../context/ProcessingContext'
import { createCSSInjector, getMood, getTone, getMoodColor, hexToRgba, DROPZONE_ACCEPT } from '../design-language/theme'
import { ANIM, initMotion } from '../design-language/motion'
import ChatSidebar from './ChatSidebar'
import ChatMessages from './ChatMessages'
import DocumentViewer from '../design-language/DocumentViewer'
import TaskSignal from '../design-language/TaskSignal'

function audioGlowBoxShadow(levels, color) {
  const [r, g, b] = color
  return [
    `0 0 ${4 + levels.bass * 28}px ${2 + levels.bass * 14}px rgba(${r},${g},${b},${0.25 + levels.bass * 0.55})`,
    `0 0 ${2 + levels.treble * 12}px ${1 + levels.treble * 5}px rgba(${r},${g},${b},${0.15 + levels.treble * 0.35})`,
    `inset 0 0 ${levels.mid * 14}px rgba(${r},${g},${b},${0.3 + levels.mid * 0.4})`,
  ].join(', ')
}

function audioGlowTransform(levels, intensity) {
  return `scale(${1 + levels.bass * intensity})`
}

const TTS_COLOR = [59, 130, 246]
const MIC_COLOR = [239, 68, 68]

function useAudioGlow(btnRef, levelsRef, color, active) {
  const rafRef = useRef(null)

  useEffect(() => {
    if (!active) {
      if (rafRef.current) { cancelAnimationFrame(rafRef.current); rafRef.current = null }
      if (btnRef.current) {
        btnRef.current.style.boxShadow = ''
        btnRef.current.style.transform = ''
      }
      return
    }

    function tick() {
      const el = btnRef.current
      const levels = levelsRef.current
      if (el && levels) {
        el.style.boxShadow = audioGlowBoxShadow(levels, color)
        el.style.transform = audioGlowTransform(levels, color === MIC_COLOR ? 0.1 : 0.08)
        el.style.transition = 'transform 60ms linear'
      }
      rafRef.current = requestAnimationFrame(tick)
    }

    rafRef.current = requestAnimationFrame(tick)
    return () => { if (rafRef.current) cancelAnimationFrame(rafRef.current) }
  }, [active, btnRef, levelsRef, color])
}

const CSS = `
.chat-dropzone-active {
  outline: 2px dashed rgba(94, 234, 212, 0.6);
  outline-offset: -2px;
}
.chat-drag-overlay {
  position: absolute;
  inset: 0;
  z-index: 10;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 0.75rem;
  background: rgba(18, 25, 45, 0.85);
  border-radius: inherit;
  pointer-events: none;
}
.chat-drag-overlay span {
  font-size: 1.1rem;
  font-weight: 600;
  color: var(--text);
}
.fab-drag-pulse {
  animation: ${ANIM.fabPulse} 1.2s ease-in-out infinite;
}
.chat-voice-notice {
  padding: 6px 12px;
  margin: 4px 8px;
  border-radius: 6px;
  background: var(--warning-surface);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: 0.85em;
}
@media (prefers-reduced-motion: reduce) {
  .fab-drag-pulse {
    animation: none;
  }
}
@media (max-width: 768px) {
  .chat-fab {
    display: none;
  }
  .chat-panel {
    width: 100vw;
    height: 100vh;
    height: 100dvh;
    max-width: 100vw;
    max-height: 100vh;
    max-height: 100dvh;
    bottom: 0;
    right: 0;
    border-radius: 0;
    padding-bottom: env(safe-area-inset-bottom, 0px);
  }
  .chat-fullscreen-overlay {
    padding-bottom: env(safe-area-inset-bottom, 0px);
    left: 0;
  }
}
`

const inject = createCSSInjector(CSS)


export default function ChatWidget({ mobile, historyPortal, chatPortal, onSelectChat }) {
  inject()
  initMotion()
  const [mode, setMode] = useState('fab')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [selectedDoc, setSelectedDoc] = useState(null)
  const { scratchPadOpen } = useProcessingVisuals()

  useEffect(() => {
    const handler = () => setSidebarOpen((v) => !v)
    window.addEventListener('lifespan:open-chat-sidebar', handler)
    return () => window.removeEventListener('lifespan:open-chat-sidebar', handler)
  }, [])

  const chat = useChat({ autoOpenFirst: true })
  const loadChatMessages = chat.loadMessages
  const loadConversations = chat.loadConversations
  const continueChatConversation = chat.continueConversation

  const startSetupConversation = useCallback(async (conversationId) => {
    const loadedMessages = await loadChatMessages(conversationId)
    const hasAssistantReply = (loadedMessages || []).some((msg) => msg.role === 'assistant' && msg.content?.trim())
    if (!hasAssistantReply) continueChatConversation(conversationId)
  }, [continueChatConversation, loadChatMessages])

  const handleTranscriptDraft = useCallback((text) => chat.showDraftTranscript(text), [chat])
  const handleTranscript = useCallback((text) => chat.finalizeTranscript(text), [chat])
  const handleChatMessage = useCallback((content, msgId, merge) => {
    chat.addVoiceMessage(content, msgId, merge)
  }, [chat])
  const voice = useVoiceStream({
    token: localStorage.getItem('token'),
    onTranscript: handleTranscript,
    onTranscriptDraft: handleTranscriptDraft,
    onChatMessage: handleChatMessage,
  })
  const { startRecording, stopRecording } = voice

  const ttsBtnRef = useRef(null)
  const micBtnRef = useRef(null)

  useAudioGlow(ttsBtnRef, voice.ttsLevelsRef, TTS_COLOR, voice.ttsPlaying)
  useAudioGlow(micBtnRef, voice.micLevelsRef, MIC_COLOR, voice.recording)

  const {
    onDrop,
    onPaste,
    pendingAttachments,
    removePendingAttachment,
    clearPendingAttachments,
  } = useChatUploads(chat)
  const { getRootProps, getInputProps, isDragActive, open: openFileDialog } = useDropzone({
    onDrop,
    accept: DROPZONE_ACCEPT,
    multiple: true,
    noClick: true,
    noKeyboard: true,
  })

  const [fabDragActive, setFabDragActive] = useState(false)
  useEffect(() => {
    if (mode !== 'fab') return
    let counter = 0
    function onEnter(e) {
      if (!e.dataTransfer?.types?.includes('Files')) return
      counter++
      if (counter === 1) setFabDragActive(true)
    }
    function onLeave() {
      counter--
      if (counter <= 0) { counter = 0; setFabDragActive(false) }
    }
    function onPageDrop(e) {
      if (!e.dataTransfer?.types?.includes('Files')) return
      counter = 0
      setFabDragActive(false)
      setMode('panel')
    }
    document.addEventListener('dragenter', onEnter)
    document.addEventListener('dragleave', onLeave)
    document.addEventListener('drop', onPageDrop)
    return () => {
      document.removeEventListener('dragenter', onEnter)
      document.removeEventListener('dragleave', onLeave)
      document.removeEventListener('drop', onPageDrop)
    }
  }, [mode])

  useEffect(() => {
    function handleKey(e) {
      if (e.key === 'Escape') {
        if (mode === 'fullscreen') setMode('panel')
        else if (mode === 'panel') setMode('fab')
      }
    }
    document.addEventListener('keydown', handleKey)
    return () => document.removeEventListener('keydown', handleKey)
  }, [mode])

  useEffect(() => {
    function handleOpenChat(e) {
      const detail = e?.detail || {}
      setMode('panel')
      if (mobile) onSelectChat?.()
      const targetId = detail.conversation_id
      if (targetId) {
        if (detail.watch) startSetupConversation(targetId)
        else loadChatMessages(targetId)
      } else {
        loadChatMessages()
      }
    }
    window.addEventListener('lifespan:open-chat', handleOpenChat)
    return () => window.removeEventListener('lifespan:open-chat', handleOpenChat)
  }, [loadChatMessages, startSetupConversation, mobile, onSelectChat])

  useEffect(() => {
    if (mode !== 'fab') loadConversations()
  }, [mode, loadConversations])

  useEffect(() => {
    if (mobile && (historyPortal || chatPortal)) loadConversations()
  }, [mobile, historyPortal, chatPortal, loadConversations])

  useEffect(() => {
    if (mode !== 'fab') chat.inputRef.current?.focus()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode])

  const handleDocClick = useCallback((msg) => {
    if (msg._doc) {
      setSelectedDoc({ ...msg._doc, _fileName: msg._fileName })
    } else if (msg.attachments?.length > 0) {
      const a = msg.attachments[0]
      setSelectedDoc({
        id: a.doc_id,
        document_type: a.document_type,
        _fileName: a.file_name,
        thumbnail_url: `/documents/${a.doc_id}/thumbnail`,
      })
    }
  }, [])

  const startPushToTalk = useCallback((e) => {
    e.preventDefault()
    e.currentTarget.setPointerCapture?.(e.pointerId)
    chat.cancelStream()
    startRecording()
  }, [chat, startRecording])

  const stopPushToTalk = useCallback((e) => {
    e.preventDefault()
    if (e.currentTarget.hasPointerCapture?.(e.pointerId)) {
      e.currentTarget.releasePointerCapture?.(e.pointerId)
    }
    stopRecording()
  }, [stopRecording])

  const inputBar = (placeholder = 'Ask about your health...') => {
    const readyAttachments = pendingAttachments
      .filter((item) => item.status === 'ready')
      .map((item) => ({
        id: item.id,
        doc_id: item.doc_id,
        file_name: item.file_name,
        document_type: item.document_type,
      }))
    const hasUploadingAttachments = pendingAttachments.some((item) => item.status === 'uploading')
    const canSend = !chat.loading && !hasUploadingAttachments && (chat.input.trim() || readyAttachments.length > 0)
    const submitComposer = () => {
      if (!canSend) return
      const attachmentMessage = readyAttachments.length > 0
        ? buildAttachmentMessage(chat.input, readyAttachments)
        : null
      if (attachmentMessage) {
        chat.doSend(attachmentMessage.content, {
          attachments: attachmentMessage.attachments,
          displayContent: attachmentMessage.displayContent,
        })
        clearPendingAttachments(readyAttachments.map((item) => item.id))
      } else {
        chat.doSend()
      }
    }

    return (
      <form className="chat-input-bar" onSubmit={(e) => { e.preventDefault(); submitComposer() }}>
        {pendingAttachments.length > 0 && (
          <div className="chat-pending-attachments">
            {pendingAttachments.map((item) => {
              const FileIcon = item.icon?.icon
              const statusText = item.status === 'uploading'
                ? `${item.progress || 0}%`
                : item.status === 'error'
                  ? item.error || 'Upload failed'
                  : item.document_type?.replace(/_/g, ' ') || 'Ready'
              return (
                <div key={item.id} className={`chat-pending-attachment ${item.status}`}>
                  <div className="chat-pending-thumb" style={{ color: item.icon?.color }}>
                    {item.previewUrl || item.thumbnail_url ? (
                      <img src={item.previewUrl || item.thumbnail_url} alt="" />
                    ) : FileIcon ? (
                      <FileIcon size={18} />
                    ) : (
                      <Paperclip size={18} />
                    )}
                  </div>
                  <div className="chat-pending-info">
                    <span className="chat-pending-name">{item.file_name}</span>
                    <span className="chat-pending-status">{statusText}</span>
                  </div>
                  {item.status === 'uploading' && (
                    <div className="chat-pending-progress">
                      <span style={{ width: `${item.progress || 0}%` }} />
                    </div>
                  )}
                  <button
                    type="button"
                    className="chat-pending-remove"
                    onClick={() => removePendingAttachment(item.id)}
                    disabled={item.status === 'uploading'}
                    aria-label={`Remove ${item.file_name}`}
                  >
                    <X size={14} />
                  </button>
                </div>
              )
            })}
          </div>
        )}
        <div className="chat-input-row">
          <DlTooltip content={voice.voiceError || (voice.voiceReady ? (voice.voiceEnabled ? 'Disable voice' : 'Enable voice') : (voice.voiceConnecting ? 'Connecting...' : 'Connect voice'))}>
            <button type="button" ref={ttsBtnRef}
              className={`chat-mic-btn ${voice.voiceConnecting ? 'connecting' : ''} ${voice.voiceReady ? 'active' : ''} ${voice.voiceEnabled ? 'enabled' : ''} ${voice.voiceError && !voice.voiceReady ? 'error' : ''}`}
              onClick={voice.voiceEnabled ? voice.disconnectVoice : voice.connectVoice}
            >{voice.ttsPlaying ? <Volume2 size={18} /> : <Mic size={18} />}</button>
          </DlTooltip>
          {voice.voiceEnabled && voice.voiceReady && (
            <DlTooltip content="Hold to talk">
              <button type="button" ref={micBtnRef} className={`chat-mic-btn record ${voice.recording ? 'recording' : ''}`}
                onPointerDown={startPushToTalk}
                onPointerUp={stopPushToTalk}
                onPointerCancel={stopPushToTalk}
                onLostPointerCapture={stopRecording}
                onContextMenu={(e) => e.preventDefault()}
              >{voice.recording ? <Circle size={16} fill="#ef4444" color="#ef4444" /> : <Circle size={16} />}</button>
            </DlTooltip>
          )}
          <input
            ref={chat.inputRef}
            type="text"
            placeholder={placeholder}
            value={chat.input}
            onChange={(e) => chat.setInput(e.target.value)}
            disabled={chat.loading}
          />
          <DlTooltip content="Attach files">
            <button type="button" className="chat-composer-btn chat-attach-btn" onClick={openFileDialog} aria-label="Attach files">
              <Paperclip size={18} />
            </button>
          </DlTooltip>
          <DlTooltip content="Send">
            <button type="submit" className="chat-composer-btn chat-send-btn" disabled={!canSend} aria-label="Send message">
              <SendHorizontal size={18} />
            </button>
          </DlTooltip>
        </div>
      </form>
    )
  }

  const voiceNotice = voice.voiceEnabled && !voice.playbackSupported && (
    <div className="chat-voice-notice" role="status">
      This browser can&apos;t play streamed voice replies. You can still talk; replies appear as text.
    </div>
  )

  const chatBody = (
    <>
      <ChatMessages
        messages={chat.messages}
        streaming={chat.streaming}
        loading={chat.loading}
        messagesEndRef={chat.messagesEndRef}
        onExampleClick={chat.doSend}
        onDocClick={handleDocClick}
        hasOlder={chat.hasOlderMessages}
        loadingOlder={chat.loadingOlderMessages}
        onLoadOlder={chat.loadOlderMessages}
      />
      {voice.voiceError && !voice.voiceConnecting && !voice.voiceReady && (
        <div className="chat-voice-error" role="alert">
          <span>{voice.voiceError}</span>
          <button type="button" className="chat-voice-error-action" onClick={voice.connectVoice}>Reconnect</button>
        </div>
      )}
      {voiceNotice}
      {inputBar()}
      {selectedDoc && (
        <DocumentViewer
          title={selectedDoc._fileName || ''}
          content={selectedDoc.extracted_data?.content_md}
          extractions={selectedDoc.extracted_data || {}}
          thumbnailUrl={selectedDoc.thumbnail_url}
          documentId={selectedDoc.id}
          onClose={() => setSelectedDoc(null)}
        />
      )}
      <TaskSignal signal={chat.taskSignal} />
    </>
  )

  const sidebar = (
    <ChatSidebar
      conversations={chat.conversations}
      activeConversationId={chat.activeConversationId}
      loadingConversations={chat.loadingConversations}
      onSelect={(id) => { chat.loadMessages(id); setSidebarOpen(false) }}
      onNew={() => { chat.startNewChat(); setSidebarOpen(false) }}
      onDelete={chat.deleteConversation}
      isDeleting={chat.isDeletingConversation}
      open={sidebarOpen}
      onClose={() => setSidebarOpen(false)}
      extraBottom={mode === 'fullscreen' ? (
        <button className="btn-ghost chat-minimize-btn" onClick={() => setMode('panel')}>
          <Minimize2 size={14} /> Minimize
        </button>
      ) : null}
    />
  )

  if (mobile) {
    return (
      <>
        {historyPortal && createPortal(
          <div className="mobile-history-shell">
            <ChatSidebar
              conversations={chat.conversations}
              activeConversationId={chat.activeConversationId}
              loadingConversations={chat.loadingConversations}
              onSelect={(id) => { chat.loadMessages(id); onSelectChat?.() }}
              onNew={() => { chat.startNewChat(); onSelectChat?.() }}
              onDelete={chat.deleteConversation}
              isDeleting={chat.isDeletingConversation}
              embedded
            />
          </div>,
          historyPortal
        )}
        {chatPortal && createPortal(
          <div
            {...getRootProps()}
            onPaste={onPaste}
            className={`mobile-chat-shell${isDragActive ? ' chat-dropzone-active' : ''}`}
          >
            <input {...getInputProps()} />
            {isDragActive && <div className="chat-drag-overlay"><Upload size={24} /><span>Drop files to analyze</span></div>}
            <div className="mobile-chat-scroll">
              <ChatMessages
                messages={chat.messages}
                streaming={chat.streaming}
                loading={chat.loading}
                messagesEndRef={chat.messagesEndRef}
                onExampleClick={chat.doSend}
                onDocClick={handleDocClick}
                hasOlder={chat.hasOlderMessages}
                loadingOlder={chat.loadingOlderMessages}
                onLoadOlder={chat.loadOlderMessages}
              />
            </div>
            {voice.voiceError && !voice.voiceConnecting && !voice.voiceReady && (
              <div className="chat-voice-error" role="alert">
                <span>{voice.voiceError}</span>
                <button type="button" className="chat-voice-error-action" onClick={voice.connectVoice}>Reconnect</button>
              </div>
            )}
            {voiceNotice}
            {inputBar('Ask anything...')}
            {selectedDoc && (
              <DocumentViewer
                title={selectedDoc._fileName || ''}
                content={selectedDoc.extracted_data?.content_md}
                extractions={selectedDoc.extracted_data || {}}
                thumbnailUrl={selectedDoc.thumbnail_url}
                documentId={selectedDoc.id}
                onClose={() => setSelectedDoc(null)}
              />
            )}
            <TaskSignal signal={chat.taskSignal} />
          </div>,
          chatPortal
        )}
      </>
    )
  }

  if (mode === 'fullscreen') {
    return (
      <div className={`chat-fullscreen-overlay${scratchPadOpen && !mobile ? ' scratchpad-open' : ''}`}>
        <div className="chat-layout fullscreen">
          {sidebar}
          <div {...getRootProps()} onPaste={onPaste} className={`chat-main ${isDragActive ? 'chat-dropzone-active' : ''}`}>
            <input {...getInputProps()} />
            {isDragActive && <div className="chat-drag-overlay"><Upload size={24} /><span>Drop files to analyze</span></div>}
            {chatBody}
          </div>
        </div>
      </div>
    )
  }

  if (mode === 'panel') {
    const activeConv = chat.conversations.find(c => c.id === chat.activeConversationId)
    const mood = getMood(activeConv?.mood)
    const tone = getTone(activeConv?.tone)
    const moodColor = getMoodColor(activeConv?.mood)

    return (
      <div className="chat-panel" style={moodColor ? { '--panel-mood': hexToRgba(moodColor, 0.15) } : {}}>
        <div className="chat-panel-header" style={moodColor ? { background: `color-mix(in srgb, ${hexToRgba(moodColor, 0.15)}, var(--surface))` } : {}}>
          <span className="chat-panel-title">
            {activeConv?.title || 'Health Assistant'}
            {mood && <span className="conv-mood" title={mood.label} style={{ marginLeft: 6 }}>{mood.emoji}</span>}
            {tone && <span className="conv-tone" title={tone.label} style={{ marginLeft: 4 }}>{tone.emoji}</span>}
          </span>
          <div className="chat-panel-actions">
            <DlTooltip content="New chat"><button className="chat-panel-btn" onClick={() => chat.startNewChat()}><Plus size={16} /></button></DlTooltip>
            <DlTooltip content="Expand"><button className="chat-panel-btn" onClick={() => setMode('fullscreen')}><Maximize2 size={16} /></button></DlTooltip>
            <DlTooltip content="Close"><button className="chat-panel-btn" onClick={() => setMode('fab')}><X size={16} /></button></DlTooltip>
          </div>
        </div>
        <div {...getRootProps()} onPaste={onPaste} className={`chat-panel-body ${isDragActive ? 'chat-dropzone-active' : ''}`}>
          <input {...getInputProps()} />
          {isDragActive && <div className="chat-drag-overlay"><Upload size={24} /><span>Drop files to analyze</span></div>}
          {chatBody}
        </div>
      </div>
    )
  }

  return (
    <DlTooltip content="Open chat"><button className={`chat-fab ${fabDragActive ? 'fab-drag-pulse' : ''}`} onClick={() => setMode('panel')}>
      <MessageCircle size={24} />
    </button></DlTooltip>
  )
}
