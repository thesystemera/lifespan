import { memo, useMemo } from 'react'
import { Mic, Keyboard, Check, X, Upload, UserCog, Brain, Zap, Sparkles, Bookmark, Wrench, Archive } from 'lucide-react'
import MarkdownRenderer from '../design-language/MarkdownRenderer'
import DocThumbnail from '../design-language/DocThumbnail'
import { getStageMeta } from '../design-language/theme'

const EXAMPLES = [
  { label: '"How were my steps in 2024 vs 2025?"', text: 'How were my steps in 2024 vs 2025?' },
  { label: '"What supplements am I currently taking?"', text: 'What supplements am I currently taking?' },
  { label: '"I weighed 82.5 kg this morning"', text: 'I weighed 82.5 kg this morning' },
]

const METHOD_ICON = { voice: Mic, text: Keyboard }
const MAX_TOOL_DETAIL_CHARS = 1200
const VISIBLE_MESSAGE_ROLES = new Set(['user', 'assistant', 'boss'])

const ContextIntelligence = memo(function ContextIntelligence({ intelligence, status, skippedReason: _skippedReason, brainThinking = '', compact = false }) {
  if (!intelligence && !brainThinking && status !== 'checking' && status !== 'skipped') return null

  if (status === 'skipped') {
    return (
      <details className={`context-intelligence ${compact ? 'compact' : ''}`}>
        <summary title="Boss mode: Brain paused">
          <span className="context-route-icons">
            <UserCog size={13} className="context-route-icon boss" />
          </span>
          {!compact && <span>Brain route</span>}
          {!compact && <span className="context-source skipped">boss mode</span>}
        </summary>
        <div className="context-debug">
          <div className="context-intent">Brain paused — Boss has the plan for this turn.</div>
        </div>
      </details>
    )
  }

  const source = intelligence?.cache_hit ? 'cache hit' : intelligence ? 'live brain' : status === 'thinking' ? 'thinking' : 'checking cache'
  const sourceLabel = intelligence?.cache_hit ? 'Cached Brain' : intelligence ? 'Live Brain' : status === 'thinking' ? 'Brain thinking' : 'Checking Brain'
  const intelligenceLevel = String(intelligence?.intelligence_required || '').trim().toLowerCase()
  const levelIndex = { low: 1, medium: 2, high: 3 }[intelligenceLevel] || 0
  const needsThinking = intelligence?.needs_thinking !== false
  const memoryWorthy = intelligence?.memory_worthy === true
  const noToolsNeeded = intelligence?.no_tools_needed === true
  const title = [
    sourceLabel,
    intelligenceLevel ? `${intelligenceLevel} intelligence` : '',
    intelligence ? (needsThinking ? 'thinking on' : 'thinking off') : '',
    memoryWorthy ? 'memory hint' : '',
    noToolsNeeded ? 'tools off' : '',
  ].filter(Boolean).join(' · ')
  const hints = (intelligence?.tool_hints || [])
    .map((hint) => ({
      name: String(hint?.name || '').trim(),
      reason: String(hint?.reason || '').trim(),
    }))
    .filter((hint) => hint.name)
  const toolNames = (intelligence?.preferred_tools || [])
    .map((tool) => String(tool || '').trim())
    .filter(Boolean)
  const domains = (intelligence?.domains || []).map((item) => String(item || '').trim()).filter(Boolean)
  const entities = (intelligence?.entities || []).map((item) => String(item || '').trim()).filter(Boolean)
  const moodTone = [intelligence?.mood, intelligence?.tone].map((item) => String(item || '').trim()).filter(Boolean).join(' / ')
  const thinkingTail = String(brainThinking || '').split('\n').map((line) => line.trim()).filter(Boolean).pop() || ''
  const jsonText = intelligence ? JSON.stringify(intelligence, null, 2) : ''
  const debugRows = [
    ['Source', intelligence?.source],
    ['Cache hit', typeof intelligence?.cache_hit === 'boolean' ? String(intelligence.cache_hit) : ''],
    ['Intent', intelligence?.intent],
    ['Roadmap', intelligence?.roadmap],
    ['Intelligence', intelligence?.intelligence_required],
    ['Thinking', typeof intelligence?.needs_thinking === 'boolean' ? String(intelligence.needs_thinking) : ''],
    ['Tools', typeof intelligence?.no_tools_needed === 'boolean' ? (intelligence.no_tools_needed ? 'off (context)' : 'on') : ''],
    ['Memory hint', typeof intelligence?.memory_worthy === 'boolean' ? String(intelligence.memory_worthy) : ''],
    ['Memory type', intelligence?.memory_type],
    ['Mood / tone', moodTone],
    ['Domains', domains.join(', ')],
    ['Entities', entities.join(', ')],
    ['Confidence', intelligence?.confidence],
    ['Title', intelligence?.title],
    ['Summary', intelligence?.summary],
    ['Preferred tools', toolNames.join(', ')],
    ['Tool hints', hints.map((hint) => hint.reason ? `${hint.name}: ${hint.reason}` : hint.name).join('; ')],
  ].filter(([, value]) => String(value || '').trim())

  return (
    <details className={`context-intelligence ${compact ? 'compact' : ''}`}>
      <summary title={title}>
        <span className="context-route-icons">
          {intelligence?.cache_hit ? (
            <Brain size={13} className="context-route-icon hit" />
          ) : intelligence ? (
            <Zap size={13} className="context-route-icon live" />
          ) : (
            <Brain size={13} className="context-route-icon checking" />
          )}
          {levelIndex > 0 && (
            <span className={`context-level-bars ${intelligenceLevel}`} aria-label={`${intelligenceLevel} intelligence`}>
              {[1, 2, 3].map((bar) => <span key={bar} className={bar <= levelIndex ? 'active' : ''} />)}
            </span>
          )}
          {needsThinking && <Sparkles size={12} className="context-route-icon thinking" aria-label="Thinking" />}
          {memoryWorthy && <Bookmark size={12} className="context-route-icon memory" aria-label="Memory hint" />}
          {noToolsNeeded && <Wrench size={12} className="context-route-icon tools-off" aria-label="Tools disabled by context" />}
        </span>
        {!compact && <span>Brain route</span>}
        {!compact && <span className={`context-source ${intelligence?.cache_hit ? 'hit' : intelligence ? 'live' : 'checking'}`}>{source}</span>}
        {thinkingTail && (
          <span
            className="context-thinking-live"
            title={brainThinking}
            style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', opacity: 0.7, fontStyle: 'italic' }}
          >
            {thinkingTail}
          </span>
        )}
      </summary>
      <div className="context-debug">
        {jsonText && (
          <div className="context-debug-json" style={{ marginBottom: 6 }}>
            <button
              type="button"
              className="context-copy-json"
              onClick={(e) => { e.preventDefault(); e.stopPropagation(); navigator.clipboard?.writeText(jsonText) }}
              style={{ fontSize: 11, cursor: 'pointer', marginBottom: 4 }}
            >
              Copy JSON
            </button>
            <pre style={{ maxHeight: 220, overflow: 'auto', fontSize: 11, lineHeight: 1.4, whiteSpace: 'pre-wrap', wordBreak: 'break-word', margin: 0 }}>{jsonText}</pre>
          </div>
        )}
        {!intelligence && status === 'checking' && <div className="context-intent">Checking route...</div>}
        {brainThinking && (
          <div className="context-thinking">
            <span className="context-debug-label">Thinking</span>
            <div className="thinking-content"><MarkdownRenderer content={brainThinking} /></div>
          </div>
        )}
        {debugRows.map(([label, value]) => (
          <div key={label} className="context-debug-row">
            <span className="context-debug-label">{label}</span>
            <span className="context-debug-value">{value}</span>
          </div>
        ))}
        {toolNames.length > 0 && (
          <div className="context-tool-row">
            {toolNames.map((tool) => <span key={tool} className="tool-chip context-tool">{tool}</span>)}
          </div>
        )}
        {hints.length > 0 && (
          <div className="context-tool-row">
            {hints.map((hint) => (
              <span key={hint.name} className="tool-chip context-tool" title={hint.reason}>{hint.name}{hint.reason ? `: ${hint.reason}` : ''}</span>
            ))}
          </div>
        )}
      </div>
    </details>
  )
})

function MessageHeader({ role, MethodIcon, intelligence, status, skippedReason, brainThinking = '' }) {
  return (
    <div className="message-role">
      <span className="method-badge">{MethodIcon ? <MethodIcon size={12} /> : ''} {role === 'user' ? 'You' : 'Assistant'}</span>
      {role === 'assistant' && (
        <ContextIntelligence
          intelligence={intelligence}
          status={status}
          skippedReason={skippedReason}
          brainThinking={brainThinking}
          compact
        />
      )}
    </div>
  )
}

function toolArgSummary(args = {}) {
  const keys = Object.keys(args)
  if (keys.length === 0) return ''
  if (keys.length <= 2) return keys.join(', ')
  return `${keys.length} args`
}

function compactValue(value) {
  if (value == null) return value
  if (typeof value === 'string') return value.length > 240 ? `${value.slice(0, 240)}...` : value
  if (typeof value === 'number' || typeof value === 'boolean') return value
  if (Array.isArray(value)) {
    return {
      type: 'array',
      count: value.length,
      sample: value.slice(0, 2).map(compactValue),
    }
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value)
    return {
      type: 'object',
      keys: entries.map(([key]) => key).slice(0, 12),
      sample: Object.fromEntries(entries.slice(0, 5).map(([key, item]) => [key, compactValue(item)])),
    }
  }
  return String(value)
}

function compactToolResult(result) {
  if (!result) return null
  return {
    tool: result.tool,
    status: result.status,
    error: result.error,
    result: compactValue(result.result),
  }
}

function stringifyPreview(value) {
  const text = JSON.stringify(compactValue(value), null, 2)
  if (!text || text.length <= MAX_TOOL_DETAIL_CHARS) return text
  return `${text.slice(0, MAX_TOOL_DETAIL_CHARS)}\n...`
}

function thinkingTitle(text = '') {
  const headings = String(text || '')
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line && (/^\*\*.+\*\*\.?$/.test(line) || /^#{1,4}\s+/.test(line)))
  const heading = headings.at(-1) || String(text || '')
    .split('\n')
    .map((line) => line.trim())
    .find(Boolean)
  if (!heading) return 'Thinking'
  return heading
    .replace(/^\*\*(.*?)\*\*\.?$/, '$1')
    .replace(/^#+\s*/, '')
    .replace(/[*_`]/g, '')
    .slice(0, 80)
}

function ToolChip({ call, result, running, compressed, compressedSummary }) {
  const args = call?.arguments || call?.args || {}
  const argsStr = toolArgSummary(args)
  const ok = result?.status === 'ok'
  const failed = result?.status === 'error'
  let stateClass = 'done'
  let StatusIcon = null
  if (running) {
    stateClass = 'running'
  } else if (failed) {
    stateClass = 'failed'
    StatusIcon = X
  } else if (ok) {
    StatusIcon = Check
  }
  if (compressed && !running) {
    stateClass += ' compressed'
  }
  const title = compressed
    ? (compressedSummary ? `Compressed by a later tool call — summary: ${compressedSummary}` : 'Compressed by a later tool call')
    : undefined
  return (
    <span className={`tool-chip ${stateClass}`} title={title}>
      {compressed ? <Archive size={12} /> : (StatusIcon && <StatusIcon size={12} />)}
      {call?.name || result?.tool || 'tool'}{argsStr ? ` · ${argsStr}` : ''}{running ? '...' : ''}
      {result?.error && <span className="tool-error-msg">{result.error}</span>}
    </span>
  )
}

function _collectCompressionMap(events) {
  const map = new Map()
  for (const ev of (events || [])) {
    if (ev?.type !== 'tool') continue
    const calls = ev.calls || []
    for (const call of calls) {
      const args = call?.arguments || call?.args || {}
      const dw = args?._done_with
      if (!dw) continue
      if (Array.isArray(dw)) {
        for (const name of dw) if (name && !map.has(String(name))) map.set(String(name), '')
      } else if (typeof dw === 'string') {
        if (!map.has(dw)) map.set(dw, '')
      } else if (typeof dw === 'object') {
        for (const [name, summary] of Object.entries(dw)) {
          if (name) map.set(String(name), summary ? String(summary) : '')
        }
      }
    }
  }
  return map
}

function StreamingEvents({ events }) {
  if (!events?.length) return null
  const renderable = events.filter((e) => e.type !== 'context_thinking')
  const ordered = [
    ...renderable.filter((e) => e.voice_filler),
    ...renderable.filter((e) => !e.voice_filler),
  ]
  const compressionMap = _collectCompressionMap(events)
  return (
    <div className="message-stream-events">
      {ordered.map((event) => {
        if (event.type === 'text') {
          return (
            <div key={event.id} className="stream-event-row text">
              <div className="stream-event-bubble stream-text-segment message-content">
                <MarkdownRenderer content={event.text} />
              </div>
            </div>
          )
        }
        if (event.type === 'speech') {
          return (
            <div key={event.id} className="stream-event-row speech">
              <div className="stream-event-bubble stream-speech-segment message-content">
                <MarkdownRenderer content={event.text} />
              </div>
            </div>
          )
        }
        if (event.type === 'thinking') {
          const title = thinkingTitle(event.text)
          const thinkingMeta = getStageMeta('thinking')
          const ThinkIcon = thinkingMeta?.icon
          return (
            <div key={event.id} className="stream-event-row thinking">
              <details className="stream-event-bubble stream-thinking-segment thinking-block">
                <summary>{ThinkIcon && <ThinkIcon size={14} className="stream-event-icon" style={{ color: thinkingMeta?.color }} />}<span>Thinking</span><strong key={title}>{title}</strong></summary>
                <div className="thinking-content"><MarkdownRenderer content={event.text} /></div>
              </details>
            </div>
          )
        }
        if (event.type === 'tool') {
          const calls = event.calls?.length ? event.calls : (event.results || []).map((result) => ({ name: result.tool }))
          return (
            <div key={event.id} className="stream-event-row tool">
              <details className="stream-event-bubble stream-tool-card" open={event.status === 'running'}>
                <summary>
                  {calls.map((call, i) => {
                    const compressed = call?.name && compressionMap.has(call.name)
                    return (
                      <ToolChip
                        key={`${call.name || 'tool'}-${i}`}
                        call={call}
                        result={event.results?.[i]}
                        running={event.status === 'running'}
                        compressed={compressed}
                        compressedSummary={compressed ? compressionMap.get(call.name) : undefined}
                      />
                    )
                  })}
                </summary>
                <div className="stream-tool-detail">
                  {calls.map((call, i) => {
                    const result = event.results?.[i]
                    const args = call.arguments || call.args
                    return (
                      <div key={`${call.name || 'tool'}-${i}-detail`} className="stream-tool-detail-row">
                        <code>{call.name || result?.tool || 'tool'}</code>
                        {args && <pre>{stringifyPreview(args)}</pre>}
                        {result && <pre>{stringifyPreview(compactToolResult(result))}</pre>}
                      </div>
                    )
                  })}
                </div>
              </details>
            </div>
          )
        }
        if (event.type === 'error') {
          return (
            <div key={event.id} className="stream-event-row error">
              <div className="stream-event-bubble tool-error">{event.message}</div>
            </div>
          )
        }
        if (event.type === 'notice') {
          return (
            <div key={event.id} className="stream-event-row notice">
              <div className="stream-event-bubble message-content muted">{event.message}</div>
            </div>
          )
        }
        return null
      })}
    </div>
  )
}

const MessageItem = memo(function MessageItem({ msg, onDocClick }) {
  if (msg.role === 'boss') {
    return (
      <div className="chat-message boss">
        <div className="message-bubble boss-bubble">
          <div className="message-role">
            <span className="method-badge"><UserCog size={12} /> Boss</span>
          </div>
          <div className="message-content">
            <MarkdownRenderer content={msg.content} />
          </div>
        </div>
      </div>
    )
  }

  if (msg._uploading) {
    const FileIcon = msg._fileIcon?.icon
    return (
      <div className="chat-message user upload-bubble-container">
        <div className="message-bubble upload-bubble">
          <div className="upload-bubble-badge" style={{ color: msg._fileIcon?.color }}>
            {msg._thumbDoc ? (
              <DocThumbnail document={msg._thumbDoc} size="sm" fill poll />
            ) : (
              FileIcon ? <FileIcon size={18} /> : <Upload size={18} />
            )}
          </div>
          <div className="upload-bubble-info">
            <span className="upload-bubble-name">{msg._fileName || 'File'}</span>
            <span className="upload-bubble-pct">{msg._progress != null ? `${msg._progress}%` : '...'}</span>
          </div>
          <div className="upload-progress-track">
            <div className="upload-progress-fill" style={{ width: `${msg._progress || 0}%` }} />
            <div className="upload-progress-shimmer" />
          </div>
        </div>
      </div>
    )
  }

  const MethodIcon = METHOD_ICON[msg.input_method]

  return (
    <div className={`chat-message ${msg.role} ${msg.isError ? 'error' : ''} ${msg.input_method || ''}`}>
      <div className="message-bubble">
        <MessageHeader
          role={msg.role}
          MethodIcon={MethodIcon}
          intelligence={msg.context_intelligence}
          status={msg._context_intelligence_status}
          skippedReason={msg._context_intelligence_skipped_reason}
        />
        {msg.attachments && msg.attachments.length > 0 && (
          <div className="chat-attachments-row">
            {msg.attachments.map((a, i) => (
              <div key={a.doc_id || i} className="chat-file-card" onClick={() => onDocClick?.(msg)} style={{ cursor: 'pointer' }}>
                <DocThumbnail document={{ id: a.doc_id, document_type: a.document_type, thumbnail_url: `/documents/${a.doc_id}/thumbnail` }} size="sm" />
                <div className="chat-file-info">
                  <span className="chat-file-name">{a.file_name}</span>
                  {a.document_type && <span className="chat-file-cat">{a.document_type}</span>}
                </div>
              </div>
            ))}
          </div>
        )}
        {msg.content && (
          <div className="message-content">
            <MarkdownRenderer content={msg.content} />
          </div>
        )}
        {!msg.content && msg.tool_calls && msg.tool_calls.length > 0 && (
          <div className="message-content muted">Called tools: {msg.tool_calls.map((tc) => tc.name).join(', ')}</div>
        )}
        {msg.tool_calls && msg.tool_calls.length > 0 && (
          <details className="tool-calls">
            <summary>Used {msg.tool_calls.length} tool{msg.tool_calls.length > 1 ? 's' : ''}</summary>
            <ul>
              {msg.tool_calls.map((tc, i) => {
                const args = tc.arguments || tc.args || {}
                const argKeys = Object.keys(args)
                return (
                  <li key={tc.name + '-' + i}>
                    <code>{tc.name}</code>
                    {argKeys.length > 0 && (
                      <span className="tool-args">{argKeys.map(k => <span key={k} className="tool-arg"><em>{k}</em>: {stringifyPreview(args[k])}</span>)}</span>
                    )}
                  </li>
                )
              })}
            </ul>
          </details>
        )}
      </div>
    </div>
  )
}, (prev, next) => prev.msg === next.msg && prev.onDocClick === next.onDocClick)

function sameSources(prev, next) {
  const a = prev.item.sources
  const b = next.item.sources
  if (a.length !== b.length) return false
  return a.every((source, index) => source === b[index])
}

const StreamTurnItem = memo(function StreamTurnItem({ item }) {
  const events = item.events || item._stream_events || []
  const brainThinking = events
    .filter((e) => e.type === 'context_thinking')
    .map((e) => e.text)
    .filter(Boolean)
    .join('\n\n')
  return (
    <div className="chat-stream-turn">
      <div className="stream-turn-header">
        <MessageHeader
          role="assistant"
          intelligence={item.context_intelligence}
          status={item._context_intelligence_status}
          skippedReason={item._context_intelligence_skipped_reason}
          brainThinking={brainThinking}
        />
      </div>
      <StreamingEvents events={events} />
    </div>
  )
}, sameSources)

function chatVisibleMessages(messages) {
  const grouped = []

  const pushStreamTurn = (turnId, events, meta, sources) => {
    const last = grouped[grouped.length - 1]
    if (last?._kind === 'stream_turn' && last.id === turnId) {
      last.events.push(...events)
      last.sources.push(...sources)
      last.context_intelligence = last.context_intelligence || meta?.context_intelligence
      last._context_intelligence_status = last._context_intelligence_status || meta?._context_intelligence_status
      last._context_intelligence_skipped_reason = last._context_intelligence_skipped_reason || meta?._context_intelligence_skipped_reason
      return
    }
    grouped.push({
      _kind: 'stream_turn',
      id: turnId,
      events: [...events],
      sources: [...sources],
      context_intelligence: meta?.context_intelligence,
      _context_intelligence_status: meta?._context_intelligence_status,
      _context_intelligence_skipped_reason: meta?._context_intelligence_skipped_reason,
    })
  }

  let i = 0
  while (i < messages.length) {
    const msg = messages[i]

    if (msg._stream_events?.length) {
      pushStreamTurn(msg._stream_turn_id || msg.id, msg._stream_events, msg, [msg])
      i += 1
      continue
    }

    if (msg.role === 'tool') { i += 1; continue }

    if (msg.role === 'assistant') {
      let j = i
      const run = []
      while (
        j < messages.length &&
        (messages[j].role === 'assistant' || messages[j].role === 'tool') &&
        !messages[j]._stream_events?.length
      ) {
        run.push(messages[j])
        j += 1
      }
      const hasTools = run.some((r) => r.role === 'assistant' && r.tool_calls?.length)
      if (!hasTools) {
        for (const r of run) {
          if (r.role === 'assistant' && (r.content || r.attachments?.length || r._uploading)) grouped.push(r)
        }
        i = j
        continue
      }
      const events = []
      let meta = null
      for (let k = 0; k < run.length; k += 1) {
        const r = run[k]
        if (r.role !== 'assistant') continue
        if (r.context_intelligence) meta = r
        if (r.content) {
          events.push({
            id: `history-text-${r.id}`,
            type: r.input_method === 'voice' ? 'speech' : 'text',
            text: r.content,
          })
        }
        if (r.tool_calls?.length) {
          const next = run[k + 1]
          const results = next?.role === 'tool' ? next.tool_results : r.tool_results
          events.push({
            id: `history-tool-${r.id}`,
            type: 'tool',
            calls: r.tool_calls,
            status: 'done',
            results: (results || []).map(compactToolResult),
          })
        }
      }
      pushStreamTurn(run[0].id, events, meta, run)
      i = j
      continue
    }

    if (!VISIBLE_MESSAGE_ROLES.has(msg.role) && !msg._uploading) { i += 1; continue }
    if (msg.content || msg.attachments?.length || msg._uploading || msg.tool_calls?.length) {
      grouped.push(msg)
    }
    i += 1
  }
  return grouped
}

export default function ChatMessages({
  messages,
  streaming,
  loading,
  messagesEndRef,
  onExampleClick,
  onDocClick,
  hasOlder = false,
  loadingOlder = false,
  onLoadOlder,
}) {
  const visibleMessages = useMemo(() => chatVisibleMessages(messages), [messages])

  return (
    <div className="chat-messages">
      {hasOlder && onLoadOlder && (
        <button type="button" className="btn-ghost chat-load-older" onClick={onLoadOlder} disabled={loadingOlder}>
          {loadingOlder ? 'Loading earlier messages...' : 'Load earlier messages'}
        </button>
      )}
      {messages.length === 0 && !streaming && (
        <div className="chat-empty">
          <h2>Health Assistant</h2>
          <p>Ask me anything about your health data. I can query your metrics, documents, supplements, and emails.</p>
          <div className="chat-examples">
            {EXAMPLES.map((ex) => (
              <button key={ex.label} onClick={() => onExampleClick(ex.text)}>{ex.label}</button>
            ))}
          </div>
        </div>
      )}

      {visibleMessages.map((msg) => (
        msg._kind === 'stream_turn'
          ? <StreamTurnItem key={msg.id} item={msg} />
          : <MessageItem key={msg.id} msg={msg} onDocClick={onDocClick} />
      ))}

      {loading && !streaming && (
        <div className="chat-message assistant">
          <div className="message-bubble">
            <div className="message-role">Assistant</div>
            <span className="typing-indicator"><span /><span /><span /></span>
          </div>
        </div>
      )}
      <div ref={messagesEndRef} />
    </div>
  )
}
