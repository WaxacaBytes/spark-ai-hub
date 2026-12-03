import { useEffect, useState } from 'react'
import { SectionHead } from './Page'

// Where clones come from, in the order the Hub tries them. A repo keeps its
// org/name on every source, so moving from Hugging Face to your own Gitea is
// adding it here and putting it first.
export default function RepoSources() {
  const [list, setList] = useState(null)
  const [error, setError] = useState(null)
  const [form, setForm] = useState({ url: '', name: '', token: '' })

  useEffect(() => {
    fetch('/api/repos/sources').then((r) => (r.ok ? r.json() : null)).then((d) => d && setList(d.sources)).catch(() => {})
  }, [])

  const save = async (next) => {
    setError(null)
    const r = await fetch('/api/repos/sources', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sources: next }),
    })
    const d = await r.json().catch(() => ({}))
    if (!r.ok) { setError(d.detail || 'Could not save.'); return false }
    setList(d.sources)
    return true
  }
  if (!list) return null

  const move = (i, by) => {
    const next = [...list]
    const [item] = next.splice(i, 1)
    next.splice(i + by, 0, item)
    save(next)
  }
  const btn = 'btn btn-sm btn-quiet'

  return (
    <section className="flex flex-col gap-3">
      <SectionHead title="Where repos come from" />
      <p className="m-0 text-sm text-text-muted">The Hub asks them in this order when it downloads a model's files.</p>
      <ol className="m-0 list-none space-y-2 p-0">
        {list.map((s, i) => (
          <li key={s.id} className={`flex min-w-0 flex-wrap items-center gap-3 rounded-2xl bg-surface p-3 sm:flex-nowrap ${s.enabled ? '' : 'opacity-60'}`}>
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-surface-high font-display text-sm font-bold text-text">{i + 1}</span>
            <span className="min-w-0 flex-1 basis-48">
              <span className="block truncate text-sm font-semibold text-text">{s.name}</span>
              <span className="block truncate font-label text-[11px] text-text-dim">{s.url}{s.has_token ? ' · token saved' : ''}</span>
            </span>
            <span className="flex shrink-0 gap-1.5">
              <button type="button" className={btn} disabled={i === 0} onClick={() => move(i, -1)} aria-label="Earlier">↑</button>
              <button type="button" className={btn} disabled={i === list.length - 1} onClick={() => move(i, 1)} aria-label="Later">↓</button>
              <button type="button" className={btn} onClick={() => save(list.map((x) => (x.id === s.id ? { ...x, enabled: !x.enabled } : x)))}>
                {s.enabled ? 'Turn off' : 'Turn on'}
              </button>
              {s.kind !== 'huggingface' && (
                <button type="button" className="btn btn-sm btn-danger" onClick={() => save(list.filter((x) => x.id !== s.id))}>Remove</button>
              )}
            </span>
          </li>
        ))}
      </ol>
      <form
        onSubmit={async (e) => {
          e.preventDefault()
          if (await save([{ kind: 'git', ...form, enabled: true }, ...list])) setForm({ url: '', name: '', token: '' })
        }}
        className="flex flex-col gap-2 rounded-2xl border border-dashed border-outline p-3 md:flex-row"
      >
        <input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} placeholder="Your Gitea: http://nas.local:3000"
          className="min-w-0 flex-[2] rounded-xl border border-outline-dim bg-surface-high px-3 py-2.5 text-sm text-text outline-none placeholder:text-text-dim focus:border-primary/40" />
        <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Name (optional)"
          className="min-w-0 flex-1 rounded-xl border border-outline-dim bg-surface-high px-3 py-2.5 text-sm text-text outline-none placeholder:text-text-dim focus:border-primary/40" />
        <input value={form.token} onChange={(e) => setForm({ ...form, token: e.target.value })} placeholder="Token (optional)" type="password" autoComplete="off"
          className="min-w-0 flex-1 rounded-xl border border-outline-dim bg-surface-high px-3 py-2.5 text-sm text-text outline-none placeholder:text-text-dim focus:border-primary/40" />
        <button type="submit" disabled={!/^https?:\/\/\S+/.test(form.url)}
          className="btn btn-primary">
          Add
        </button>
      </form>
      {error && <p className="m-0 text-sm text-error">{error}</p>}
    </section>
  )
}
