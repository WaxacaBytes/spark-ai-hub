import { useState } from 'react'

const compare = (a, b) => (typeof a === 'string' ? a.localeCompare(b, undefined, { sensitivity: 'base', numeric: true }) : a - b)

// Sorts a list by the picked sort, remembered on this browser under `key`.
// A sort is { id, label, of, asc }: what it reads from an item, and whether it
// starts A to Z instead of most first. What has no value goes last either
// way, and equals go by the first sort given. `bar` is for <SortBar>.
export function useSort(key, sorts, first) {
  const [picked, setPicked] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(key))
      if (sorts.some((s) => s.id === saved?.id)) return saved
    } catch { /* the default, then */ }
    return { id: first, desc: !sorts.find((s) => s.id === first).asc }
  })
  const pick = (id) => {
    const next = { id, desc: id === picked.id ? !picked.desc : !sorts.find((s) => s.id === id).asc }
    setPicked(next)
    try { localStorage.setItem(key, JSON.stringify(next)) } catch { /* kept for this visit only */ }
  }
  const { of } = sorts.find((s) => s.id === picked.id)
  const apply = (list) => [...list].sort((a, b) => {
    const [x, y] = [of(a), of(b)]
    if (x == null || y == null) return (x == null) - (y == null) || compare(sorts[0].of(a), sorts[0].of(b))
    return (picked.desc ? compare(y, x) : compare(x, y)) || compare(sorts[0].of(a), sorts[0].of(b))
  })
  return { apply, bar: { sorts, value: picked.id, desc: picked.desc, onPick: pick } }
}

// A date to sort by.
export const time = (iso) => Date.parse(iso) || null
