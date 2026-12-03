import { useEffect, useState } from 'react'
import { useStore } from '../store'
import { size } from '../lib/size'
import { kindOf } from '../models'

// "Uninstall X?" with the one decision it carries now that weights live in the
// Repos store and engines sit beside them: the repos only this app loads, and
// the engine only it runs on, stay unless they are ticked here. What another
// installed app still uses is never offered.
export default function UninstallConfirm({ recipe, name, notes = [], onClose }) {
  const removeRecipe = useStore((s) => s.removeRecipe)
  const removing = useStore((s) => !!s.removing[recipe.slug])
  const [plan, setPlan] = useState(null)
  const [picked, setPicked] = useState([])

  useEffect(() => {
    let live = true
    fetch(`/api/recipes/${recipe.slug}/uninstall-plan`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => { if (live) setPlan(d || { repos: [], engines: [] }) })
      .catch(() => { if (live) setPlan({ repos: [], engines: [] }) })
    return () => { live = false }
  }, [recipe.slug])

  // What an app runs on is its own software; a model's is an engine.
  const isApp = kindOf(recipe) === 'app'
  // One list: the repos by id, the engines by their image name.
  const items = [
    ...(plan?.repos || []).map((r) => ({ key: r.id, label: r.id, bytes: r.bytes, repo: true })),
    ...(plan?.engines || []).map((e) => ({ key: e.ref, label: `${isApp ? 'Software' : 'Engine'}: ${e.ref}`, bytes: e.bytes, repo: false })),
  ]
  const pickedBytes = items.filter((i) => picked.includes(i.key)).reduce((n, i) => n + i.bytes, 0)
  const toggle = (id) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]))

  return (
    <div className="mt-2 space-y-2 rounded-xl border border-error/30 bg-error-surface px-3 py-2 text-[12.5px] text-text">
      <p className="m-0 min-w-0">
        Uninstall <b>{name || recipe.name}</b>?
        {notes.filter(Boolean).map((n) => ` ${n}`)}
      </p>
      {items.length > 0 && (plan.can_delete_repos ? (
        <div className="space-y-1.5">
          <p className="m-0 text-text-muted">No other app uses these. Delete them too?</p>
          {items.map((i) => (
            <label key={i.key} className="flex min-w-0 cursor-pointer items-center gap-2">
              <input type="checkbox" checked={picked.includes(i.key)} onChange={() => toggle(i.key)}
                className="h-4 w-4 shrink-0 cursor-pointer accent-[var(--color-error)]" />
              <span className="min-w-0 [overflow-wrap:anywhere]">{i.label}</span>
              <span className="shrink-0 font-label text-text-dim">{size(i.bytes)}</span>
            </label>
          ))}
        </div>
      ) : (
        <p className="m-0 text-text-muted">{isApp ? 'Its software stays in Engines, marked Not used.' : 'Its weights stay in Repos and its engine in Engines.'}</p>
      ))}
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={removing || !plan}
          onClick={async () => {
            const repos = items.filter((i) => i.repo && picked.includes(i.key)).map((i) => i.key)
            const engines = items.filter((i) => !i.repo && picked.includes(i.key)).map((i) => i.key)
            await removeRecipe(recipe.slug, repos, engines)
            onClose()
          }}
          className="btn btn-sm btn-danger">
          {pickedBytes ? `Uninstall and free ${size(pickedBytes)}` : 'Uninstall'}
        </button>
        <button type="button" onClick={onClose}
          className="btn btn-sm btn-quiet">
          Keep
        </button>
      </div>
    </div>
  )
}
