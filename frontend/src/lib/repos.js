import { useEffect, useState } from 'react'

// "Qwen/Qwen3.5-4B", "https://huggingface.co/Qwen/Qwen3.5-4B/tree/main" -> "Qwen/Qwen3.5-4B"
export function parseRepo(text) {
  const t = text.trim().replace(/^https?:\/\/(www\.)?(huggingface\.co|hf\.co)\//, '').replace(/^models\//, '')
  const m = t.match(/^([A-Za-z0-9][\w.-]*)\/([A-Za-z0-9][\w.-]*)/)
  return m ? `${m[1]}/${m[2]}` : null
}

export function useRepos(fast) {
  const [data, setData] = useState(null)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let live = true
    fetch('/api/repos').then((r) => (r.ok ? r.json() : null)).then((d) => { if (live && d) setData(d) }).catch(() => {})
    return () => { live = false }
  }, [tick])
  const busy = data?.repos?.some((r) => r.job?.state === 'running')
  useEffect(() => {
    const timer = setInterval(() => setTick((t) => t + 1), busy || fast ? 3000 : 20000)
    return () => clearInterval(timer)
  }, [busy, fast])
  return data
}

export function params(n) {
  if (!n) return null
  if (n >= 1e9) return `${(n / 1e9).toFixed(n >= 1e10 ? 0 : 1)}B params`
  return `${Math.round(n / 1e6)}M params`
}

// "2026-08-01T09:11:32+00:00" -> "Aug 1, 2026"
export function when(iso) {
  if (!iso) return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}
