import { useRef } from 'react'
import { DeleteButton } from '../design-language/Tile'
import DlTooltip from '../design-language/Tooltip'
import { createCSSInjector, getMood, getTone, getMoodColor, hexToRgba } from '../design-language/theme'
import { DURATION, EASING, initMotion } from '../design-language/motion'

const CSS = `
.conv-signals {
  display: inline-flex;
  gap: 2px;
  margin-left: auto;
  font-size: 0.75rem;
  flex-shrink: 0;
}
.conv-mood, .conv-tone {
  line-height: 1;
}
.conv-item {
  background: color-mix(in srgb, var(--mood-color, transparent) 100%, var(--surface));
  border-color: color-mix(in srgb, var(--mood-border, transparent) 100%, var(--border));
}
.conv-item.deleting {
  opacity: .52;
  filter: saturate(.65);
  cursor: wait;
}
@media (max-width: 768px) {
  .chat-sidebar:not(.embedded) {
    position: fixed;
    left: 0;
    top: 0;
    bottom: 0;
    z-index: 600;
    width: 280px;
    transform: translateX(-100%);
    transition: transform ${DURATION.normal}ms ${EASING.easeOut};
    padding-top: env(safe-area-inset-top, 0px);
    box-shadow: var(--shadow-lg);
  }
  .chat-sidebar.open:not(.embedded) {
    transform: translateX(0);
  }
  .chat-sidebar.embedded {
    width: 100%;
    border-right: none;
  }
}
`

const inject = createCSSInjector(CSS)


export default function ChatSidebar({
  conversations,
  activeConversationId,
  loadingConversations,
  onSelect,
  onNew,
  onDelete,
  isDeleting,
  extraBottom,
  open,
  onClose,
  embedded,
}) {
  inject()
  initMotion()
  const touchStart = useRef(null)

  const onTouchStart = (e) => {
    if (e.touches.length === 1) touchStart.current = { x: e.touches[0].clientX, y: e.touches[0].clientY }
  }
  const onTouchEnd = (e) => {
    if (!touchStart.current || !onClose) return
    const dx = (e.changedTouches[0]?.clientX || 0) - touchStart.current.x
    const dy = Math.abs((e.changedTouches[0]?.clientY || 0) - touchStart.current.y)
    if (dx > 80 && dx > dy * 2) onClose()
    touchStart.current = null
  }

  const onConversationKeyDown = (e, convId, deleting) => {
    if (deleting) return
    if (e.key !== 'Enter' && e.key !== ' ') return
    e.preventDefault()
    onSelect(convId)
  }

  return (
    <aside className={`chat-sidebar${open ? ' open' : ''}${embedded ? ' embedded' : ''}`} onTouchStart={onTouchStart} onTouchEnd={onTouchEnd}>
      <button className="btn-new-chat" onClick={onNew}>+ New Chat</button>
      <div className="chat-conversations">
        {loadingConversations ? (
          <p className="muted">Loading...</p>
        ) : conversations.length === 0 ? (
          <p className="muted">No conversations yet</p>
        ) : (
          conversations.map((conv) => {
            const deleting = !!isDeleting?.(conv.id)
            const mood = getMood(conv.mood)
            const tone = getTone(conv.tone)
            const moodColor = getMoodColor(conv.mood)
            const tooltipContent = conv.summary
              ? `${conv.summary}${mood ? ` · ${mood.emoji} ${mood.label}` : ''}${tone ? ` · ${tone.emoji} ${tone.label}` : ''}`
              : null
            return (
            <DlTooltip key={conv.id} content={tooltipContent} style={{ display: 'block', width: '100%' }}>
              <div
                className={`conv-item ${conv.id === activeConversationId ? 'active' : ''}${deleting ? ' deleting' : ''}`}
                style={moodColor ? { '--mood-color': hexToRgba(moodColor, 0.18), '--mood-border': hexToRgba(moodColor, 0.35) } : {}}
                onClick={() => { if (!deleting) onSelect(conv.id) }}
                onKeyDown={(e) => onConversationKeyDown(e, conv.id, deleting)}
                role="button"
                tabIndex={deleting ? -1 : 0}
                aria-current={conv.id === activeConversationId ? 'true' : undefined}
                aria-disabled={deleting ? 'true' : undefined}
              >
                <span className="conv-title">{deleting ? 'Deleting...' : conv.title || 'New conversation'}</span>
                {(mood || tone) && (
                  <span className="conv-signals">
                    {mood && <span className="conv-mood" title={mood.label}>{mood.emoji}</span>}
                    {tone && <span className="conv-tone" title={tone.label}>{tone.emoji}</span>}
                  </span>
                )}
                <span className="conv-date">
                  {conv.updated_at ? new Date(conv.updated_at).toLocaleDateString() : ''}
                </span>
                <DeleteButton
                  type="button"
                  className="conv-delete"
                  aria-label="Delete conversation"
                  title="Delete conversation"
                  onClick={(e) => {
                    e.preventDefault()
                    e.stopPropagation()
                    if (!deleting) onDelete(conv.id, e)
                  }}
                  disabled={deleting}
                />
              </div>
            </DlTooltip>
            )
          })
        )}
      </div>
      {extraBottom}
    </aside>
  )
}
