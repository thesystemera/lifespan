import { useCallback, useEffect, useRef, useState } from 'react'
import useFileUpload from './useFileUpload'
import { useProcessingActions } from '../context/ProcessingContext'
import { getFileIcon } from '../design-language/theme'
import { makeClientId } from '../utils/clientIds'

function buildAutoSendMessage(okResults) {
  const attachments = okResults.map((r) => ({
    doc_id: r.data.id,
    file_name: r.file.name,
    document_type: r.data.document_type,
  }))
  const lines = okResults.map((r) => {
    const cat = r.data.document_type || 'document'
    return `- "${r.file.name}" (id: ${r.data.id}, categorized as "${cat}")`
  })
  const intro = okResults.length === 1
    ? 'I just uploaded a file:'
    : `I just uploaded ${okResults.length} files:`
  const instruction = okResults.length === 1
    ? `Please call query_documents with document_ids=["${okResults[0].data.id}"] and summarize any key health data in it.`
    : 'Please call query_documents with document_ids containing every uploaded id and summarize the key health data across them.'
  return {
    content: `${intro}\n${lines.join('\n')}\n\n${instruction}`,
    opts: { attachments },
  }
}

export function buildAttachmentMessage(text, attachments) {
  const displayContent = (text || '').trim()
  const lines = attachments.map((a) => {
    const cat = a.document_type || 'document'
    return `- "${a.file_name}" (id: ${a.doc_id}, categorized as "${cat}")`
  })
  const intro = attachments.length === 1
    ? 'I just uploaded a file:'
    : `I just uploaded ${attachments.length} files:`
  const instruction = attachments.length === 1
    ? `Please call query_documents with document_ids=["${attachments[0].doc_id}"] and use it when responding.`
    : 'Please call query_documents with document_ids containing every uploaded id and summarize the key health data across them.'
  return {
    content: `${displayContent || intro}\n\nAttached files:\n${lines.join('\n')}\n\n${instruction}`,
    displayContent,
    attachments,
  }
}

export default function useChatUploads(chat) {
  const [pendingAttachments, setPendingAttachments] = useState([])
  const pendingAutoSendRef = useRef(null)
  const previewUrlsRef = useRef(new Set())
  const chatRef = useRef(chat)
  const { addToast, markDataChanged } = useProcessingActions()
  const { uploadFile } = useFileUpload({ addToast })

  const releasePreviewUrl = useCallback((url) => {
    if (!url || !previewUrlsRef.current.has(url)) return
    URL.revokeObjectURL(url)
    previewUrlsRef.current.delete(url)
  }, [])

  const removePendingAttachment = useCallback((id) => {
    setPendingAttachments((prev) => {
      const item = prev.find((a) => a.id === id)
      if (item?.previewUrl) releasePreviewUrl(item.previewUrl)
      return prev.filter((a) => a.id !== id)
    })
  }, [releasePreviewUrl])

  const clearPendingAttachments = useCallback((ids = null) => {
    const idSet = ids ? new Set(ids) : null
    setPendingAttachments((prev) => {
      const removed = idSet ? prev.filter((a) => idSet.has(a.id)) : prev
      for (const item of removed) releasePreviewUrl(item.previewUrl)
      return idSet ? prev.filter((a) => !idSet.has(a.id)) : []
    })
  }, [releasePreviewUrl])

  const uploadAsAttachments = useCallback(async (incomingFiles) => {
    const files = Array.from(incomingFiles || [])
    if (files.length === 0) return

    const entries = files.map((f) => {
      const icon = getFileIcon(f.name)
      const ext = (f.name || '').split('.').pop()?.toLowerCase()
      const canThumb = f.type?.startsWith('image/') || ext === 'pdf'
      const documentId = makeClientId()
      const previewUrl = f.type?.startsWith('image/') ? URL.createObjectURL(f) : null
      if (previewUrl) previewUrlsRef.current.add(previewUrl)
      return { file: f, id: documentId, name: f.name, icon, canThumb, documentId, previewUrl }
    })
    setPendingAttachments((prev) => [
      ...prev,
      ...entries.map((e) => ({
        id: e.id,
        file_name: e.name,
        icon: e.icon,
        previewUrl: e.previewUrl,
        progress: 0,
        status: 'uploading',
      })),
    ])

    const uploadGroupKey = 'upload:chat-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8)
    const results = await Promise.all(entries.map((e) =>
      uploadFile(e.file, {
        groupKey: uploadGroupKey,
        documentId: e.documentId,
        onDataChanged: markDataChanged,
        onProgress: (pct) => setPendingAttachments((prev) => prev.map((a) => a.id === e.id ? { ...a, progress: pct } : a)),
      })
    ))

    for (let i = 0; i < results.length; i++) {
      const r = results[i]
      const e = entries[i]
      if (r.ok) {
        setPendingAttachments((prev) => prev.map((a) => a.id === e.id ? {
          ...a,
          status: 'ready',
          progress: 100,
          doc_id: r.data.id,
          document_type: r.data.document_type,
          thumbnail_url: r.data.thumbnail_url,
          extracted_data: r.data.extracted_data,
          file_key: r.data.file_key,
        } : a))
      } else if (r.isDuplicate) {
        setPendingAttachments((prev) => prev.map((a) => a.id === e.id ? { ...a, status: 'error', error: 'Already imported' } : a))
      } else {
        setPendingAttachments((prev) => prev.map((a) => a.id === e.id ? { ...a, status: 'error', error: r.error || 'Upload failed' } : a))
      }
    }
    chat.inputRef.current?.focus()
  }, [chat.inputRef, uploadFile, markDataChanged])

  const uploadAndSend = useCallback(async (incomingFiles) => {
    const files = Array.from(incomingFiles || [])
    if (files.length === 0) return

    const entries = files.map((f) => {
      const icon = getFileIcon(f.name)
      const ext = (f.name || '').split('.').pop()?.toLowerCase()
      const canThumb = f.type?.startsWith('image/') || ext === 'pdf'
      const documentId = makeClientId()
      const previewUrl = f.type?.startsWith('image/') ? URL.createObjectURL(f) : null
      if (previewUrl) previewUrlsRef.current.add(previewUrl)
      const msgId = chat.injectUserMessage('', {
        _uploading: true,
        _fileName: f.name,
        _progress: 0,
        _fileIcon: icon,
        _thumbDoc: canThumb ? {
          id: documentId,
          thumbnail_url: `/documents/pending/${documentId}/thumbnail`,
          _previewUrl: previewUrl,
          _pendingThumbnail: true,
        } : null,
      })
      return { file: f, msgId, name: f.name, icon, documentId, previewUrl }
    })

    const uploadGroupKey = 'upload:chat-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8)
    const results = await Promise.all(entries.map((e) =>
      uploadFile(e.file, {
        groupKey: uploadGroupKey,
        documentId: e.documentId,
        onDataChanged: markDataChanged,
        onProgress: (pct) => chat.updateMessage(e.msgId, { _progress: pct }),
      })
    ))

    const okResults = []
    for (let i = 0; i < results.length; i++) {
      const r = results[i]
      const e = entries[i]
      if (r.ok) {
        okResults.push(r)
        chat.updateMessage(e.msgId, {
          _uploading: false,
          role: 'user',
          _fileName: e.name,
          _fileIcon: e.icon,
          attachments: [{
            doc_id: r.data.id,
            file_name: e.name,
            document_type: r.data.document_type,
          }],
          _doc: {
            id: r.data.id,
            document_type: r.data.document_type,
            thumbnail_url: r.data.thumbnail_url,
            extracted_data: r.data.extracted_data,
            file_key: r.data.file_key,
            _previewUrl: e.previewUrl,
          },
          content: `Uploaded ${e.name}`,
        })
      } else if (r.isDuplicate) {
        chat.updateMessage(e.msgId, {
          _uploading: false,
          role: 'user',
          _fileName: e.name,
          _fileIcon: e.icon,
          content: `${e.name} - already imported`,
        })
      } else {
        chat.updateMessage(e.msgId, {
          _uploading: false,
          role: 'user',
          _fileName: e.name,
          _fileIcon: e.icon,
          content: `${e.name} - upload failed: ${r.error || 'Unknown error'}`,
          isError: true,
        })
      }
      if (e.previewUrl) setTimeout(() => releasePreviewUrl(e.previewUrl), 45000)
    }

    if (okResults.length > 0) {
      const auto = buildAutoSendMessage(okResults)
      const latestChat = chatRef.current
      if (latestChat.loading || latestChat.streaming) {
        pendingAutoSendRef.current = auto
      } else {
        latestChat.doSend(auto.content, auto.opts)
      }
    }
  }, [chat, uploadFile, markDataChanged, releasePreviewUrl])

  const onDrop = useCallback((incomingFiles, _fileRejections, event) => {
    if (event?.type === 'drop') return uploadAndSend(incomingFiles)
    return uploadAsAttachments(incomingFiles)
  }, [uploadAndSend, uploadAsAttachments])

  const onPaste = useCallback((event) => {
    const items = event.clipboardData?.items
    if (!items) return
    const files = []
    for (const item of items) {
      if (item.kind === 'file') {
        const file = item.getAsFile()
        if (file) files.push(file)
      }
    }
    if (files.length > 0) {
      event.preventDefault()
      uploadAndSend(files)
    }
  }, [uploadAndSend])

  useEffect(() => {
    chatRef.current = chat
  }, [chat])

  useEffect(() => {
    if (chat.loading || chat.streaming) return
    if (!pendingAutoSendRef.current) return
    const auto = pendingAutoSendRef.current
    pendingAutoSendRef.current = null
    chat.doSend(auto.content, auto.opts)
  }, [chat.loading, chat.streaming, chat])

  useEffect(() => () => {
    for (const url of previewUrlsRef.current) URL.revokeObjectURL(url)
    previewUrlsRef.current.clear()
  }, [])

  return { onDrop, onPaste, pendingAttachments, removePendingAttachment, clearPendingAttachments }
}
