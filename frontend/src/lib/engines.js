import { useCallback, useEffect, useState } from 'react'
import { kindOf } from '../models'

export function useEngines() {
  const [data, setData] = useState(null)
  const load = useCallback(() => {
    fetch('/api/engines').then((r) => (r.ok ? r.json() : null)).then((d) => d && setData(d)).catch(() => {})
  }, [])
  useEffect(load, [load])
  return data
}

// "lmsysorg/sglang:v0.5.19-cu130" -> namespace, name and the version it is.
export function engineName(ref) {
  const at = ref.indexOf('@')
  const path = at >= 0 ? ref.slice(0, at) : ref
  const colon = path.lastIndexOf(':') > path.lastIndexOf('/') ? path.lastIndexOf(':') : -1
  const repo = colon >= 0 ? path.slice(0, colon) : path
  const version = at >= 0 ? ref.slice(at + 1, at + 20) : colon >= 0 ? path.slice(colon + 1) : 'latest'
  const parts = repo.split('/')
  if (parts.length > 2 || (parts.length === 2 && /[.:]/.test(parts[0]))) parts.shift()
  return { org: parts.length > 1 ? parts[0] : 'library', name: parts[parts.length - 1], version }
}

// Its own page. The name holds slashes, so it is the rest of the address.
export const enginePath = (ref) => `/engines/${ref}`

// Whose it is. One built here is named after the Hub, so its project says.
export const authorOf = (e) => (e.ref.startsWith('spark-ai-hub/') && e.project?.split('/')[0]) || engineName(e.ref).org

// An engine runs a model. An image only apps use (Langflow, its database) is
// the app's own software, not an engine.
export const runsModel = (e, recipes) => e.apps.some((a) => recipes.some((r) => r.slug === a.slug && kindOf(r) !== 'app'))
export const appsLabel = (e, recipes) => (runsModel(e, recipes) ? 'Engine for' : e.in_use ? 'Software of' : 'Left over from')
