import { useCallback, useEffect, useRef, useState } from 'react'

const CLOSE_DELAY_MS = 120

export default function useTileHoverExpansion() {
  const [hoveredTile, setHoveredTile] = useState(null)
  const closeTimer = useRef(null)

  const cancelClose = useCallback(() => {
    if (closeTimer.current) {
      clearTimeout(closeTimer.current)
      closeTimer.current = null
    }
  }, [])

  useEffect(() => cancelClose, [cancelClose])

  const getHoverProps = useCallback((tileKey) => ({
    onPointerEnter: (e) => {
      if (e.pointerType && e.pointerType !== 'mouse') return
      cancelClose()
      setHoveredTile(tileKey)
    },
    onPointerLeave: (e) => {
      if (e.pointerType && e.pointerType !== 'mouse') return
      cancelClose()
      closeTimer.current = setTimeout(() => {
        closeTimer.current = null
        setHoveredTile((current) => (current === tileKey ? null : current))
      }, CLOSE_DELAY_MS)
    },
  }), [cancelClose])

  return {
    hoveredTile,
    getHoverProps,
    isHovered: useCallback((tileKey) => hoveredTile === tileKey, [hoveredTile]),
  }
}
