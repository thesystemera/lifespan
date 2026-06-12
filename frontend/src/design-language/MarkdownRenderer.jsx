import { useMemo } from 'react'

function mdToHtml(md) {
  let html = md
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')

  const lines = html.split('\n')
  const out = []
  let inList = false
  let inTable = false
  let headerRow = null

  for (const line of lines) {
    let l = line

    if (/^### /.test(l)) {
      if (inList) { out.push('</ul>'); inList = false }
      if (inTable) { out.push('</tbody></table>'); inTable = false; headerRow = null }
      out.push('<h4>' + l.replace(/^### /, '') + '</h4>')
      continue
    }
    if (/^## /.test(l)) {
      if (inList) { out.push('</ul>'); inList = false }
      if (inTable) { out.push('</tbody></table>'); inTable = false; headerRow = null }
      out.push('<h3>' + l.replace(/^## /, '') + '</h3>')
      continue
    }
    if (/^# /.test(l)) {
      if (inList) { out.push('</ul>'); inList = false }
      if (inTable) { out.push('</tbody></table>'); inTable = false; headerRow = null }
      out.push('<h2>' + l.replace(/^# /, '') + '</h2>')
      continue
    }

    if (/^- /.test(l)) {
      if (inTable) { out.push('</tbody></table>'); inTable = false; headerRow = null }
      if (!inList) { inList = true; out.push('<ul>') }
      l = l.replace(/^- /, '')
      l = l.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      out.push('<li>' + l + '</li>')
      continue
    }

    // Table rows
    if (/^\|.+\|$/.test(l)) {
      if (inList) { out.push('</ul>'); inList = false }
      const cells = l.split('|').filter(c => c.trim())
      const isHeaderSep = cells.every(c => /^[-:]+$/.test(c.trim()))
      if (isHeaderSep) continue
      if (!inTable) {
        inTable = true
        headerRow = cells.map(c => c.trim())
        out.push('<table class="md-table"><thead><tr>' + headerRow.map(c => '<th>' + c + '</th>').join('') + '</tr></thead><tbody>')
      } else {
        out.push('<tr>' + cells.map(c => '<td>' + c.trim() + '</td>').join('') + '</tr>')
      }
      continue
    }

    if (inTable && l.trim() === '') {
      out.push('</tbody></table>'); inTable = false; headerRow = null
      out.push('<br/>')
      continue
    }

    if (inTable) {
      // Non-table line inside table — close it
      out.push('</tbody></table>'); inTable = false; headerRow = null
    }

    if (inList) { out.push('</ul>'); inList = false }

    if (l.trim() === '') {
      out.push('<br/>')
      continue
    }

    l = l.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    out.push('<p>' + l + '</p>')
  }

  if (inList) out.push('</ul>')
  if (inTable) out.push('</tbody></table>')

  return out.join('\n')
}

export default function MarkdownRenderer({ content, className, style }) {
  const html = useMemo(() => content ? mdToHtml(content) : '', [content])
  if (!content) return null
  return (
    <div
      className={className || 'markdown-content'}
      style={style}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  )
}
