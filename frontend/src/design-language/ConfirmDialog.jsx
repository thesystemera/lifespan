import { BaseModal } from './BaseModal'
import { createCSSInjector } from './theme'

const CSS = `

.confirm-dialog h3{font-size:1.05rem;font-weight:600;margin-bottom:0.5rem;color:var(--text)}
.confirm-dialog p{font-size:0.9rem;color:var(--text-secondary);line-height:1.5;margin-bottom:1.25rem}
.confirm-actions{display:flex;gap:0.75rem;justify-content:flex-end}
.confirm-actions .btn-ghost{width:auto;padding:0.5rem 1rem;font-size:0.85rem}
.confirm-danger-btn{background:var(--danger);color:#fff;padding:0.5rem 1rem;font-size:0.85rem;border-radius:var(--radius);border:none;cursor:pointer;font-weight:600;transition:all var(--transition)}
.confirm-danger-btn:hover{background:#ef4444;transform:translateY(-1px)}
@media(max-width:768px){.confirm-actions{flex-direction:column-reverse}.confirm-actions .btn-ghost,.confirm-danger-btn{width:100%;text-align:center;padding:0.65rem 1rem}}
`

const inject = createCSSInjector(CSS)
export default function ConfirmDialog({ title, message, confirmLabel, cancelLabel, onConfirm, onCancel }) {
  inject()
  return (
    <BaseModal onClose={onCancel} title={title} maxWidth="380px" hideClose>
      <p>{message}</p>
      <div className="confirm-actions">
        <button className="btn-ghost" onClick={onCancel}>{cancelLabel || 'Cancel'}</button>
        <button className="confirm-danger-btn" onClick={onConfirm} autoFocus>{confirmLabel || 'Confirm'}</button>
      </div>
    </BaseModal>
  )
}
