import { useState, useCallback } from 'react'
import api, { extractApiError } from '../services/api'
import { logger } from '../services/logger'

const UPLOAD_CHANGE_SCOPES = ['documents', 'metrics', 'supplements', 'medications', 'diagnoses', 'stack', 'reports', 'insights', 'sources', 'scorecard', 'correlation', 'nuggets']

function resolveEndpoint(fileName, documentType) {
  const isWearable = documentType === 'wearable_export' ||
    (documentType === 'auto' && (fileName.toLowerCase().endsWith('.zip') || fileName.toLowerCase().endsWith('.db')))
  return {
    endpoint: '/documents/upload',
    timeout: isWearable ? 600000 : 120000,
    isWearable,
  }
}

export default function useFileUpload({ addToast, onFileComplete, onAllComplete } = {}) {
  const [uploading, setUploading] = useState(false)

  const uploadFile = useCallback(async (file, { documentType = 'auto', notes = '', onProgress, jobId, documentId, groupKey, onDataChanged } = {}) => {
    const uploadJobId = jobId || 'upload-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8)
    const uploadGroupKey = groupKey || `upload:${uploadJobId}`
    const formData = new FormData()
    formData.append('file', file)
    formData.append('document_type', documentType)
    formData.append('client_job_id', uploadJobId)
    if (documentId) formData.append('client_document_id', documentId)
    formData.append('upload_group_key', uploadGroupKey)
    if (notes) formData.append('notes', notes)

    const { endpoint, timeout, isWearable } = resolveEndpoint(file.name, documentType)

    addToast?.({
      id: uploadJobId,
      title: file.name,
      stage: 'Uploading',
      jobType: 'upload',
      groupKey: uploadGroupKey,
      variant: 'info',
      percent: 0,
      _active: true,
    })

    let lastToastPct = 0
    try {
      const res = await api.post(endpoint, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout,
        onUploadProgress: (e) => {
          if (e.total) {
            const pct = Math.round((e.loaded / e.total) * 100)
            const toastPct = Math.min(25, Math.round((e.loaded / e.total) * 25))
            if (toastPct !== lastToastPct) {
              lastToastPct = toastPct
              addToast?.({
                id: uploadJobId,
                title: file.name,
                stage: 'Uploading',
                jobType: 'upload',
                groupKey: uploadGroupKey,
                variant: 'info',
                percent: toastPct,
                _active: true,
              })
            }
            onProgress?.(pct, { file, jobId: uploadJobId, documentId, displayPercent: toastPct, stage: 'Uploading' })
          }
        },
      })

      const documentTypeLabel = (res.data?.document_type || 'document').replace(/_/g, ' ')
      addToast?.({
        id: uploadJobId,
        title: file.name,
        stage: `Stored as ${documentTypeLabel}`,
        jobType: 'upload',
        groupKey: uploadGroupKey,
        variant: 'success',
      })
      onDataChanged?.(UPLOAD_CHANGE_SCOPES)
      onFileComplete?.({ file, result: res.data, isWearable, success: true })
      return { ok: true, data: res.data, isWearable, file }
    } catch (err) {
      const status = err.response?.status
      let msg, variant = 'error'

      if (status === 409) {
        msg = `"${file.name}" already imported`
        variant = 'warning'
      } else if (err.code === 'ECONNABORTED' || err.code === 'ETIMEDOUT') {
        msg = `Upload timed out for ${file.name}`
      } else if (status === 413) {
        msg = extractApiError(err, `${file.name} is too large`)
      } else if (status === 429) {
        msg = err.friendlyMessage || extractApiError(err, 'Rate limit reached. Try again later.')
      } else {
        msg = extractApiError(err, `Upload failed for ${file.name}`)
      }

      if (status !== 409) logger.error('Upload failed', file.name, err)

      addToast?.({
        id: uploadJobId,
        title: file.name,
        stage: msg,
        jobType: 'upload',
        groupKey: uploadGroupKey,
        variant,
      })
      onFileComplete?.({ file, error: msg, success: false, isDuplicate: status === 409 })
      return { ok: false, error: msg, isDuplicate: status === 409, file }
    }
  }, [addToast, onFileComplete])

  const uploadFiles = useCallback(async (files, opts = {}) => {
    setUploading(true)
    const { onFileProgress, onDataChanged, groupKey, getFileOptions, ...rest } = opts
    const uploadGroupKey = groupKey || 'upload-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8)
    const normalizedGroupKey = uploadGroupKey.startsWith('upload:') ? uploadGroupKey : `upload:${uploadGroupKey}`
    const results = await Promise.all(files.map((f, index) => {
      const fileOptions = getFileOptions?.(f, index) || {}
      return (
      uploadFile(f, {
        ...rest,
        ...fileOptions,
        groupKey: normalizedGroupKey,
        onDataChanged,
        onProgress: (pct, meta) => onFileProgress?.(fileOptions.jobId || f.name, pct, f, meta),
      })
    )}))
    setUploading(false)
    onAllComplete?.(results)
    return results
  }, [uploadFile, onAllComplete])

  return { uploadFile, uploadFiles, uploading }
}
