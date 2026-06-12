import { useCallback, useEffect, useRef, useState } from 'react'

function canSpanHalf(tile) {
  const grid = tile?.parentElement
  if (!grid) return false
  const gridStyle = window.getComputedStyle(grid)
  const cols = gridStyle.gridTemplateColumns.split(' ').filter(Boolean)
  if (cols.length < 2) return false
  const gap = parseFloat(gridStyle.columnGap || gridStyle.gap || '0') || 0
  const gridRect = grid.getBoundingClientRect()
  const tileRect = tile.getBoundingClientRect()
  const colWidth = (gridRect.width - gap * (cols.length - 1)) / cols.length
  const colStep = colWidth + gap
  const colIndex = Math.max(0, Math.round((tileRect.left - gridRect.left) / colStep))
  return colIndex < cols.length - 1
}

export default function useTileHoverExpansion({ delay = 120 } = {}) {
  const [hoveredTile, setHoveredTile] = useState(null)
  const timer = useRef(null)
  const pointer = useRef({ x: 0, y: 0 })

  const clear = useCallback(() => {
    if (timer.current) clearTimeout(timer.current)
    timer.current = null
  }, [])

  const getHoverProps = useCallback((tileKey) => ({
    onPointerEnter: (e) => {
      clear()
      pointer.current = { x: e.clientX, y: e.clientY }
      if (canSpanHalf(e.currentTarget)) {
        setHoveredTile(tileKey)
      }
    },
    onPointerMove: (e) => {
      pointer.current = { x: e.clientX, y: e.clientY }
    },
    onPointerLeave: (e) => {
      const tile = e.currentTarget
      clear()
      timer.current = setTimeout(() => {
        const el = document.elementFromPoint(pointer.current.x, pointer.current.y)
        if (el && tile.contains(el)) return
        setHoveredTile((current) => current === tileKey ? null : current)
      }, delay)
    },
  }), [clear, delay])

  useEffect(() => clear, [clear])

  return {
    hoveredTile,
    getHoverProps,
    isHovered: useCallback((tileKey) => hoveredTile === tileKey, [hoveredTile]),
  }
}
