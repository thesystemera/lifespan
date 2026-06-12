import { createContext, useContext, useState, useCallback, useRef } from 'react'
import ConfirmDialog from '../design-language/ConfirmDialog'

const ConfirmContext = createContext(null)

export function ConfirmProvider({ children }) {
  const [state, setState] = useState({ open: false, title: '', message: '', confirmLabel: undefined, cancelLabel: undefined })
  const resolveRef = useRef(null)

  const confirm = useCallback(({ title = 'Confirm', message = 'Are you sure?', confirmLabel, cancelLabel } = {}) => {
    return new Promise((resolve) => {
      resolveRef.current = resolve
      setState({ open: true, title, message, confirmLabel, cancelLabel })
    })
  }, [])

  const handleConfirm = useCallback(() => {
    setState((s) => ({ ...s, open: false }))
    resolveRef.current?.(true)
  }, [])

  const handleCancel = useCallback(() => {
    setState((s) => ({ ...s, open: false }))
    resolveRef.current?.(false)
  }, [])

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {state.open && (
        <ConfirmDialog
          title={state.title}
          message={state.message}
          confirmLabel={state.confirmLabel}
          cancelLabel={state.cancelLabel}
          onConfirm={handleConfirm}
          onCancel={handleCancel}
        />
      )}
    </ConfirmContext.Provider>
  )
}

export function useConfirm() {
  const ctx = useContext(ConfirmContext)
  if (!ctx) throw new Error('useConfirm must be used within ConfirmProvider')
  return ctx
}
