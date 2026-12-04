import { useCallback, useEffect, useRef, useState } from 'react'

function readOrder(storageKey) {
  if (!storageKey || typeof localStorage === 'undefined') return []
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || '[]')
    return Array.isArray(saved) ? saved : []
  } catch {
    return []
  }
}

function writeOrder(storageKey, order) {
  if (!storageKey || typeof localStorage === 'undefined') return
  try {
    localStorage.setItem(storageKey, JSON.stringify(order))
  } catch {
    return
  }
}

export default function useDragReorder(storageKey) {
  const [order, setOrder] = useState([])
  const [dragKey, setDragKey] = useState('')
  const [dropKey, setDropKey] = useState('')
  const dragRef = useRef('')

  useEffect(() => {
    setOrder(readOrder(storageKey))
  }, [storageKey])

  const saveOrder = useCallback((next) => {
    setOrder(next)
    writeOrder(storageKey, next)
  }, [storageKey])

  const sortByOrder = useCallback((entries) => {
    if (order.length === 0) return [...entries].sort((a, b) => a.index - b.index)
    const pos = new Map(order.map((key, index) => [key, index]))
    return [...entries].sort((a, b) => {
      const ai = pos.has(a.key) ? pos.get(a.key) : Number.MAX_SAFE_INTEGER
      const bi = pos.has(b.key) ? pos.get(b.key) : Number.MAX_SAFE_INTEGER
      if (ai !== bi) return ai - bi
      return a.index - b.index
    })
  }, [order])

  const moveKey = (currentKeys, from, to) => {
    if (!from || !to || from === to) return
    const fromIndex = currentKeys.indexOf(from)
    const toIndex = currentKeys.indexOf(to)
    if (fromIndex < 0 || toIndex < 0) return
    const next = [...currentKeys]
    const [moved] = next.splice(fromIndex, 1)
    next.splice(toIndex, 0, moved)
    saveOrder(next)
  }

  const getReorderProps = (key, currentKeys, forward = {}) => ({
    dropProps: {
      onDragOver: (e) => {
        e.preventDefault()
        e.stopPropagation()
        setDropKey(key)
        forward.onDragOver?.(e)
      },
      onDragLeave: (e) => {
        e.stopPropagation()
        setDropKey((current) => (current === key ? '' : current))
        forward.onDragLeave?.(e)
      },
      onDrop: (e) => {
        e.preventDefault()
        e.stopPropagation()
        moveKey(currentKeys, dragRef.current || e.dataTransfer.getData('text/plain'), key)
        setDropKey('')
        forward.onDrop?.(e)
      },
    },
    dragHandleProps: {
      draggable: true,
      onDragStart: (e) => {
        e.stopPropagation()
        dragRef.current = key
        setDragKey(key)
        e.dataTransfer.effectAllowed = 'move'
        e.dataTransfer.setData('application/x-lifespan-tile', key)
        e.dataTransfer.setData('text/plain', key)
      },
      onDragEnd: (e) => {
        e.stopPropagation()
        dragRef.current = ''
        setDragKey('')
        setDropKey('')
      },
    },
    dragging: dragKey === key,
    dropTarget: dropKey === key && dragKey !== key,
  })

  return { order, saveOrder, sortByOrder, getReorderProps }
}
