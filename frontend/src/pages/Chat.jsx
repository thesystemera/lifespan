import { useEffect, useCallback, useState } from 'react'
import { Mic, Circle, Upload, Paperclip, SendHorizontal, X } from 'lucide-react'
import { useDropzone } from 'react-dropzone'
import DlTooltip from '../design-language/Tooltip'
import { useChat } from '../hooks/useChat'
import useChatUploads, { buildAttachmentMessage } from '../hooks/useChatUploads'
import { useVoiceStream } from '../hooks/useVoiceStream'
import { DROPZONE_ACCEPT } from '../design-language/theme'
import DocumentViewer from '../design-language/DocumentViewer'
import TaskSignal from '../design-language/TaskSignal'
import ChatSidebar from '../components/ChatSidebar'
import ChatMessages from '../components/ChatMessages'

export default function Chat() {
  const chat = useChat()
  const { setMessages } = chat
  const [selectedDoc, setSelectedDoc] = useState(null)
  const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null
  const handleChatMessage = useCallback((content, msgId, merge) => {
    if (merge) {
      setMessages((prev) => {
        const idx = prev.findIndex((m) => m.id === msgId)
        if (idx >= 0) {
          const copy = [...prev]
          copy[idx] = { ...copy[idx], content }
          return copy
        }
        return [...prev, { id: msgId, role: 'assistant', content, input_method: 'voice' }]
      })
    } else {
      setMessages((prev) => [...prev, { id: msgId || 'voice-' + Date.now(), role: 'assistant', content, input_method: 'voice' }])
    }
  }, [setMessages])
  const voice = useVoiceStream({
    token,
    onTranscript: (text) => chat.doSend(text),
    onChatMessage: handleChatMessage,
  })
  const { startRecording, stopRecording } = voice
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

  const startPushToTalk = useCallback((e) => {
    if (chat.loading) return
    e.preventDefault()
    e.currentTarget.setPointerCapture?.(e.pointerId)
    startRecording()
  }, [chat.loading, startRecording])

  const stopPushToTalk = useCallback((e) => {
    e.preventDefault()
    if (e.currentTarget.hasPointerCapture?.(e.pointerId)) {
      e.currentTarget.releasePointerCapture?.(e.pointerId)
    }
    stopRecording()
  }, [stopRecording])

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
    if (readyAttachments.length > 0) {
      const attachmentMessage = buildAttachmentMessage(chat.input, readyAttachments)
      chat.doSend(attachmentMessage.content, {
        attachments: attachmentMessage.attachments,
        displayContent: attachmentMessage.displayContent,
      })
      clearPendingAttachments(readyAttachments.map((item) => item.id))
      return
    }
    chat.doSend()
  }

  useEffect(() => { chat.loadConversations() }, [chat, chat.loadConversations])

  return (
    <div className="chat-layout">
      <ChatSidebar
        conversations={chat.conversations}
        activeConversationId={chat.activeConversationId}
        loadingConversations={chat.loadingConversations}
        onSelect={chat.loadMessages}
        onNew={chat.startNewChat}
        onDelete={chat.deleteConversation}
        isDeleting={chat.isDeletingConversation}
      />
      <div {...getRootProps()} onPaste={onPaste} className={`chat-main ${isDragActive ? 'chat-dropzone-active' : ''}`}>
        <input {...getInputProps()} />
        {isDragActive && <div className="chat-drag-overlay"><Upload size={24} /><span>Drop files to analyze</span></div>}
        <ChatMessages
          messages={chat.messages}
          streaming={chat.streaming}
          loading={chat.loading}
          messagesEndRef={chat.messagesEndRef}
          onExampleClick={chat.doSend}
          onDocClick={handleDocClick}
        />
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
            {voice.voiceReady && (
              <DlTooltip content={voice.voiceEnabled ? 'Disable voice' : 'Enable voice'}>
                <button
                  type="button"
                  className={`chat-mic-btn ${voice.voiceEnabled ? 'active' : ''}`}
                  onClick={voice.voiceEnabled ? voice.disconnectVoice : voice.connectVoice}
                >
                  <Mic size={18} />
                </button>
              </DlTooltip>
            )}
            {voice.voiceEnabled && voice.voiceReady && (
              <DlTooltip content="Hold to talk">
                <button
                  type="button"
                  className={`chat-mic-btn record ${voice.recording ? 'recording' : ''}`}
                  onPointerDown={startPushToTalk}
                  onPointerUp={stopPushToTalk}
                  onPointerCancel={stopPushToTalk}
                  onLostPointerCapture={stopRecording}
                  onContextMenu={(e) => e.preventDefault()}
                  disabled={chat.loading}
                >
                  {voice.recording ? <Circle size={16} fill="#ef4444" color="#ef4444" /> : <Circle size={16} />}
                </button>
              </DlTooltip>
            )}
            <input
              ref={chat.inputRef}
              type="text"
              placeholder="Ask about your health data..."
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
      </div>
    </div>
  )
}
