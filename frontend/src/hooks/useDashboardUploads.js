import { useState, useEffect, useCallback, useRef } from 'react'
import { useDropzone } from 'react-dropzone'
import { getFileIcon, DROPZONE_ACCEPT } from '../design-language/theme'
import { makeClientId } from '../utils/clientIds'
import { useProcessingActions, useProcessingJobs } from '../context/ProcessingContext'
import useFileUpload from './useFileUpload'

export function useDashboardUploads({ mergeDocument }) {
  const { addToast, markDataChanged } = useProcessingActions()
  const { activeJobs } = useProcessingJobs()
  const [uploadState, setUploadState] = useState(null)
  const [uploadResults, setUploadResults] = useState([])
  const [uploadResultsExiting, setUploadResultsExiting] = useState(false)
  const previewUrls = useRef(new Set())
  const uploadResultsRef = useRef([])
  const uploadBatch = useRef(0)

  const { uploadFiles } = useFileUpload({ addToast })

  useEffect(() => {
    setUploadState((prev) => {
      if (!prev) return prev
      const jobsById = new Map(activeJobs.filter((job) => job.jobType === 'upload').map((job) => [job.id, job]))
      if (jobsById.size === 0) return prev
      let changed = false
      const files = prev.files.map((entry) => {
        const job = jobsById.get(entry.id)
        if (!job) return entry
        const nextPct = Math.max(entry.pct || 0, job.percent ?? 0)
        const nextStage = job.stage || entry.stage || 'Processing'
        if (nextPct === entry.pct && nextStage === entry.stage) return entry
        changed = true
        return { ...entry, pct: nextPct, stage: nextStage }
      })
      return changed ? { ...prev, files } : prev
    })
  }, [activeJobs])

  useEffect(() => {
    uploadResultsRef.current = uploadResults
  }, [uploadResults])

  const revokePreviewUrl = useCallback((url) => {
    if (!url || !previewUrls.current.has(url)) return
    URL.revokeObjectURL(url)
    previewUrls.current.delete(url)
  }, [])

  const clearUploadResults = useCallback(() => {
    uploadResultsRef.current.forEach((entry) => revokePreviewUrl(entry._previewUrl))
    uploadResultsRef.current = []
    setUploadResults([])
  }, [revokePreviewUrl])

  const onDrop = useCallback(async (files) => {
    if (!files || files.length === 0) return
    const batchId = uploadBatch.current + 1
    uploadBatch.current = batchId
    const entries = files.map((f) => {
      const fi = getFileIcon(f.name)
      const ext = (f.name || '').split('.').pop()?.toLowerCase()
      const canThumb = f.type?.startsWith('image/') || ext === 'pdf'
      const documentId = makeClientId()
      const jobId = `upload-${documentId}`
      const previewUrl = f.type?.startsWith('image/') ? URL.createObjectURL(f) : null
      if (previewUrl) previewUrls.current.add(previewUrl)
      return {
        id: jobId,
        documentId,
        file: f,
        name: f.name,
        status: 'uploading',
        pct: 0,
        stage: 'Waiting',
        error: null,
        Icon: fi.icon,
        color: fi.color,
        label: fi.label,
        canThumb,
        thumbnail_url: canThumb ? `/documents/pending/${documentId}/thumbnail` : null,
        _previewUrl: previewUrl,
        _pendingThumbnail: canThumb,
      }
    })
    setUploadState({ files: entries, done: 0, errors: [], exiting: false })
    setUploadResultsExiting(false)
    clearUploadResults()
    const entryByFile = new Map(entries.map((entry) => [entry.file, entry]))

    const results = await uploadFiles(files, {
      onDataChanged: markDataChanged,
      getFileOptions: (file) => {
        const entry = entryByFile.get(file)
        return entry ? { jobId: entry.id, documentId: entry.documentId } : {}
      },
      onFileProgress: (entryId, pct, _file, meta) => {
        setUploadState((prev) => {
          if (!prev) return prev
          const displayPct = meta?.displayPercent ?? pct
          const stage = meta?.stage || 'Uploading'
          return { ...prev, files: prev.files.map((e) => e.id === entryId ? { ...e, pct: Math.max(e.pct || 0, displayPct), stage } : e) }
        })
      },
    })

    let done = 0
    const mapped = []
    for (const r of results) {
      const entry = entryByFile.get(r.file)
      if (r.ok || r.isDuplicate) {
        done++
        setUploadState((prev) => {
          if (!prev) return prev
          return { ...prev, files: prev.files.map((e) => e.id === entry?.id ? { ...e, status: 'done', pct: 100, stage: 'Complete' } : e), done }
        })
        if (r.ok && r.data?.id && r.data?.document_type) mergeDocument(r.data)
        mapped.push({ ...r.data, _kind: r.isWearable ? 'wearable' : 'document', _fileName: r.file?.name, _uploadKey: entry?.id, _previewUrl: entry?._previewUrl })
      } else {
        done++
        setUploadState((prev) => {
          if (!prev) return prev
          return {
            ...prev,
            files: prev.files.map((e) => e.id === entry?.id ? { ...e, status: 'error', error: r.error, stage: 'Failed' } : e),
            done,
            errors: [...prev.errors, r.error || 'Upload failed'],
          }
        })
      }
    }

    setUploadResults(mapped.reverse())
    setTimeout(() => {
      if (uploadBatch.current !== batchId) return
      setUploadState((prev) => prev ? { ...prev, exiting: true } : prev)
    }, 2300)
    setTimeout(() => {
      if (uploadBatch.current !== batchId) return
      setUploadState(null)
    }, 2800)
    setTimeout(() => {
      if (uploadBatch.current === batchId) setUploadResultsExiting(true)
    }, 44500)
    setTimeout(() => {
      if (uploadBatch.current === batchId) {
        clearUploadResults()
        setUploadResultsExiting(false)
      }
      entries.forEach((entry) => {
        revokePreviewUrl(entry._previewUrl)
      })
    }, 45000)
  }, [clearUploadResults, revokePreviewUrl, uploadFiles, markDataChanged, mergeDocument])

  const { getRootProps, getInputProps, isDragActive, open: openFilePicker } = useDropzone({
    onDrop,
    accept: DROPZONE_ACCEPT,
    multiple: true,
  })

  useEffect(() => () => {
    previewUrls.current.forEach((url) => URL.revokeObjectURL(url))
    previewUrls.current.clear()
    uploadResultsRef.current = []
  }, [])

  return { uploadState, uploadResults, uploadResultsExiting, getRootProps, getInputProps, isDragActive, openFilePicker }
}
