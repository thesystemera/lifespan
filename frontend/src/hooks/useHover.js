import { useCallback, useEffect, useRef, useState } from 'react'

const ENTER_DELAY = 300

export default function useHover() {
  const [isHovered, setIsHovered] = useState(false)
  const timer = useRef(null)

  const onPointerEnter = useCallback((e) => {
    if (e?.pointerType && e.pointerType !== 'mouse') return
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setIsHovered(true), ENTER_DELAY)
  }, [])

  const onPointerLeave = useCallback(() => {
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setIsHovered(false), 80)
  }, [])

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current)
  }, [])

  return { isHovered, onPointerEnter, onPointerLeave }
}
