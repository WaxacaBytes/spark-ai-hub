import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useStore } from '../store'

const SEEN_KEY = 'spark-ai-hub-memory-guard-seen'

// The memory guard stopped an app so the Spark would not run out of memory.
// Shown on every page until closed, because the point is that whoever opens
// the Hub next learns what was stopped and why, whatever page they land on.
export default function MemoryGuardBanner() {
  const events = useStore((s) => s.metrics?.memory_guard_events)
  const recipes = useStore((s) => s.recipes)
  const [seen, setSeen] = useState(() => {
    try { return localStorage.getItem(SEEN_KEY) || '' } catch { return '' }
  })

  const last = events?.length ? events[events.length - 1] : null
  if (!last || last.at <= seen) return null

  const name = recipes.find((r) => r.slug === last.slug)?.name || last.slug
  const close = () => {
    setSeen(last.at)
    try { localStorage.setItem(SEEN_KEY, last.at) } catch { /* closed for this visit only */ }
  }

  return (
    <div className="shrink-0 border-b border-outline-dim bg-error-surface px-4 py-2.5 sm:px-6">
      <div className="flex items-start gap-3">
        <span className="text-error text-base leading-6">⚠</span>
        <div className="min-w-0 flex-1 text-sm">
          <span className="font-label font-semibold text-error">Stopped to free memory: </span>
          <Link to={`/app/${encodeURIComponent(last.slug)}`} className="font-semibold text-text underline">{name}</Link>
          <span className="text-text-muted"> — {last.message}</span>
        </div>
        <button type="button" onClick={close} title="Close"
          className="shrink-0 cursor-pointer border-none bg-transparent text-lg leading-6 text-text-dim hover:text-text">
          ×
        </button>
      </div>
    </div>
  )
}
