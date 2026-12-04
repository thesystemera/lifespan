import { lazy, Suspense } from 'react'
import { Maximize2, GripVertical, Trash2 } from 'lucide-react'
import MarkdownRenderer from './MarkdownRenderer'
import TableRenderer from './TableRenderer'
import { createCSSInjector } from './theme'
import { ChartCardShell } from './ChartShell'

const CSS = `
.sp-card-shell{position:relative}
.sp-card-actions{position:absolute;top:.55rem;right:.55rem;z-index:3;display:flex;align-items:center;gap:.35rem}
.sp-card-action{width:28px;height:28px;border:1px solid var(--border-visible);border-radius:var(--radius-sm);background:rgba(15,23,42,.78);color:var(--text-secondary);display:inline-flex;align-items:center;justify-content:center;cursor:pointer;transition:background var(--transition),color var(--transition),border-color var(--transition)}
.sp-card-action:hover{background:var(--surface-raised);color:var(--text);border-color:var(--accent)}
.sp-card-action svg{pointer-events:none}
.sp-card-drag{cursor:grab}
.sp-card-drag:active{cursor:grabbing}
.sp-card-delete:hover{color:var(--danger);border-color:var(--danger);background:var(--danger-surface)}
.sp-reordering{opacity:.45}
.sp-drop-target{outline:2px dashed var(--accent);outline-offset:3px}
.sp-note-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1rem;position:relative}
.sp-note-title{font-size:.85rem;font-weight:600;color:var(--text);margin:0 5.9rem .5rem 0}
.sp-note-content{font-size:.8rem;color:var(--text-secondary);line-height:1.5}
.sp-note-content h1,.sp-note-content h2,.sp-note-content h3{font-size:.9rem;margin:.5rem 0 .25rem;color:var(--text)}
.sp-note-content ul,.sp-note-content ol{padding-left:1.25rem;margin:.25rem 0}
.sp-note-content p{margin:.25rem 0}
.sp-table-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1rem;position:relative}
.sp-table-title{font-size:.85rem;font-weight:600;color:var(--text);margin:0 5.9rem .5rem 0}
.sp-table-wrap{overflow-x:auto}
.sp-table-wrap .data-table{width:100%;font-size:.78rem}
`

const inject = createCSSInjector(CSS)
const ChartCard = lazy(() => import('./ChartCard'))

function CardActions({ onOpen, onRemove, dragHandleProps }) {
  if (!onOpen && !onRemove && !dragHandleProps) return null
  return (
    <div className="sp-card-actions">
      {dragHandleProps && (
        <button type="button" className="sp-card-action sp-card-drag" title="Drag to reorder" aria-label="Drag to reorder" {...dragHandleProps}>
          <GripVertical size={14} />
        </button>
      )}
      {onOpen && (
        <button type="button" className="sp-card-action" title="Open" aria-label="Open" onClick={(event) => { event.stopPropagation(); onOpen() }}>
          <Maximize2 size={14} />
        </button>
      )}
      {onRemove && (
        <button type="button" className="sp-card-action sp-card-delete" title="Remove" aria-label="Remove" onClick={(event) => { event.stopPropagation(); onRemove() }}>
          <Trash2 size={14} />
        </button>
      )}
    </div>
  )
}

function TableCard({ visual, onOpen, onRemove, reorder }) {
  const { columns = [], rows = [] } = visual
  if (!columns.length || !rows.length) return null
  return (
    <div className={`sp-table-card${reorder?.dragging ? ' sp-reordering' : ''}${reorder?.dropTarget ? ' sp-drop-target' : ''}`} {...(reorder?.dropProps || {})}>
      <CardActions onOpen={onOpen} onRemove={onRemove} dragHandleProps={reorder?.dragHandleProps} />
      <h4 className="sp-table-title">{visual.title}</h4>
      <div className="sp-table-wrap">
        <TableRenderer columns={columns} rows={rows} />
      </div>
    </div>
  )
}

function NoteCard({ visual, onOpen, onRemove, reorder }) {
  return (
    <div className={`sp-note-card${reorder?.dragging ? ' sp-reordering' : ''}${reorder?.dropTarget ? ' sp-drop-target' : ''}`} {...(reorder?.dropProps || {})}>
      <CardActions onOpen={onOpen} onRemove={onRemove} dragHandleProps={reorder?.dragHandleProps} />
      <h4 className="sp-note-title">{visual.title}</h4>
      <MarkdownRenderer content={visual.content} className="sp-note-content" />
    </div>
  )
}

function ChartVisual({ visual, onOpen, onRemove, height, reorder }) {
  return (
    <div className={`sp-card-shell${reorder?.dragging ? ' sp-reordering' : ''}${reorder?.dropTarget ? ' sp-drop-target' : ''}`} {...(reorder?.dropProps || {})}>
      <CardActions onOpen={onOpen} onRemove={onRemove} dragHandleProps={reorder?.dragHandleProps} />
      <Suspense fallback={<ChartCardShell title={visual.title} />}>
        <ChartCard visual={visual} height={height} />
      </Suspense>
    </div>
  )
}

export function getScratchPadVisual(extracted) {
  if (!extracted) return null
  return extracted.scratchpad_visual || extracted._scratchpad_visual || null
}

export function ScratchPadVisualDocument({ extracted }) {
  inject()
  const visual = getScratchPadVisual(extracted)
  if (!visual) return null
  return (
    <div className="scratchpad-document-view">
      <ScratchPadVisualCard visual={visual} expanded />
    </div>
  )
}

export default function ScratchPadVisualCard({ visual, onOpen, onRemove, expanded = false, reorder }) {
  inject()
  if (visual.type === 'chart') return <ChartVisual visual={visual} onOpen={onOpen} onRemove={onRemove} reorder={reorder} height={expanded ? 420 : 220} />
  if (visual.type === 'table') return <TableCard visual={visual} onOpen={onOpen} onRemove={onRemove} reorder={reorder} />
  if (visual.type === 'note') return <NoteCard visual={visual} onOpen={onOpen} onRemove={onRemove} reorder={reorder} />
  return null
}
