// Small pieces the Repos pages share: an org's avatar, a chip, a clone's progress.
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { size } from '../lib/size'
import { useStore } from '../store'
import KindTag from './KindTag'
import RecipeLogo from './RecipeLogo'

// The org's Hugging Face picture (or GitHub's, for an engine), kept by the Hub;
// else a coloured initial, the way Hugging Face shows an org without one. Same
// org, same colour, everywhere.
export function OrgAvatar({ org, source = 'hf', className = 'h-10 w-10 text-base' }) {
  const [failedOrg, setFailedOrg] = useState(null)
  if (failedOrg !== org) {
    return (
      <img
        src={`/api/repo-avatars/${encodeURIComponent(org)}${source === 'hf' ? '' : `?source=${source}`}`}
        alt=""
        onError={() => setFailedOrg(org)}
        className={`shrink-0 rounded-xl bg-surface-high object-cover ${className}`}
      />
    )
  }
  return <InitialAvatar name={org} className={className} />
}

// A coloured initial: same name, same colour, everywhere.
export function InitialAvatar({ name, className = 'h-10 w-10 text-base' }) {
  let h = 0
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360
  return (
    <span
      className={`flex shrink-0 items-center justify-center rounded-xl font-display font-bold text-white ${className}`}
      style={{ background: `linear-gradient(135deg, hsl(${h} 55% 42%), hsl(${(h + 40) % 360} 60% 30%))` }}
    >
      {name.slice(0, 1).toUpperCase()}
    </span>
  )
}

export function Chip({ children, tone = 'plain' }) {
  const tones = {
    plain: 'bg-surface-high text-text-muted',
    primary: 'bg-primary/15 text-primary',
    warning: 'bg-warning/15 text-warning',
  }
  return <span className={`whitespace-nowrap rounded-md px-2 py-0.5 font-label text-[11px] font-semibold ${tones[tone]}`}>{children}</span>
}

// The apps and models a repo or an engine serves, drawn as what they are: the
// thing you install and launch, with its logo, its kind and its state. The
// label says what the repo or engine is to them ("Model files for"). `max`
// keeps a card short: the rest are on the page `more` opens. Without it, it is
// that page's own list, in columns.
export function AppList({ label, apps, max, more }) {
  const recipes = useStore((s) => s.recipes)
  const rest = max ? apps.length - max : 0
  return (
    <div className={`min-w-0 ${max ? 'flex-1 rounded-xl bg-bg/50 p-3' : 'rounded-2xl bg-surface p-4'}`}>
      <p className="m-0 mb-1 font-display text-xs font-bold text-text-muted">{label}</p>
      <ul className={`m-0 grid list-none grid-cols-1 gap-x-10 p-0 ${max || apps.length === 1 ? '' : 'md:grid-cols-2'}`}>
        {apps.slice(0, max).map((a) => <AppRow key={a.slug} app={a} recipe={recipes.find((r) => r.slug === a.slug)} />)}
      </ul>
      {rest > 0 && (
        <Link to={more} className="relative z-10 mt-1 inline-block py-1 font-label text-xs font-semibold text-primary no-underline hover:underline">See {rest} more</Link>
      )}
    </div>
  )
}

function AppRow({ app, recipe }) {
  const installing = useStore((s) => s.installing[app.slug])
  const installRecipe = useStore((s) => s.installRecipe)
  const installed = recipe ? recipe.installed : app.installed
  return (
    <li className="relative z-10 flex min-w-0 items-center gap-3 py-1.5">
      <Link to={`/app/${app.slug}`} className="group flex min-w-0 flex-1 items-center gap-2.5 no-underline">
        {recipe && <RecipeLogo recipe={recipe} className="h-8 w-8 rounded-lg p-1" />}
        <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="min-w-0 text-sm font-semibold leading-snug text-text [overflow-wrap:anywhere] group-hover:underline">{app.name}</span>
          {recipe && <KindTag recipe={recipe} />}
        </span>
      </Link>
      {installing ? (
        <span className="shrink-0 font-label text-xs font-semibold text-secondary">Installing…</span>
      ) : installed ? (
        <span className={`shrink-0 font-label text-xs font-semibold ${recipe?.running ? 'text-primary' : 'text-text-dim'}`}>
          {recipe?.running ? (recipe.ready ? 'Running' : 'Starting…') : 'Installed'}
        </span>
      ) : (
        <button type="button" onClick={() => installRecipe(app.slug)}
          className="btn btn-sm btn-quiet">
          Install
        </button>
      )}
    </li>
  )
}

// One thing kept on the disk: whose it is, what it is, its size always in the
// same corner with its date under it, and the apps it is for. The whole card
// opens `to`; the apps sit above it.
export function StoreCard({ to, avatar, org, name, bytes, date, label, apps, children }) {
  return (
    <article className="relative flex min-w-0 flex-col gap-3 rounded-2xl bg-surface p-4 transition-colors hover:bg-surface-high">
      <div className="flex min-w-0 items-start gap-3">
        {avatar}
        <div className="min-w-0 flex-1">
          <p className="m-0 truncate font-label text-xs text-text-dim">{org}</p>
          <Link to={to} className="line-clamp-2 font-display text-base font-bold leading-snug text-text no-underline [overflow-wrap:anywhere] after:absolute after:inset-0 after:rounded-2xl">{name}</Link>
        </div>
        <span className="shrink-0 whitespace-nowrap font-display text-lg font-bold leading-10 tabular-nums text-text">{size(bytes)}</span>
      </div>
      <div className="flex min-w-0 items-start gap-3">
        <div className="min-w-0 flex-1">{children}</div>
        {date && <span className="shrink-0 whitespace-nowrap font-label text-[11px] leading-5 text-text-dim">{date}</span>}
      </div>
      {apps.length > 0 && <AppList label={label} apps={apps} max={3} more={to} />}
    </article>
  )
}

export function Progress({ job }) {
  const pct = job.total_bytes ? Math.min(100, (job.done_bytes / job.total_bytes) * 100) : 0
  return (
    <div className="space-y-1">
      <div className="h-1.5 overflow-hidden rounded-full bg-surface-highest">
        <div className="h-full rounded-full bg-primary transition-[width] duration-700" style={{ width: `${pct}%` }} />
      </div>
      <p className="m-0 font-label text-[11px] text-text-dim">
        Cloning{job.source ? ` from ${job.source}` : ''} · {size(job.done_bytes)}{job.total_bytes ? ` of ${size(job.total_bytes)}` : ''}
      </p>
    </div>
  )
}

// A repo the store does not hold, shown as what it is: somebody else's repo
// on Hugging Face. Its picture, its size there, a link to it, and Clone. Never
// its card or files: those are only shown for what is ours.
export function ElsewhereRepo({ id, revision = null, onCloned }) {
  const [org, name] = id.split('/')
  const [info, setInfo] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const qs = revision ? `?revision=${encodeURIComponent(revision)}` : ''

  const load = useCallback(() => fetch(`/api/repos/${id}${qs}`)
    .then(async (r) => {
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(d.detail || 'Hugging Face does not have it.')
      setInfo(d); setError(null)
      if (d.cloned) onCloned?.()
    })
    .catch((e) => setError(e.message)), [id, qs, onCloned])

  useEffect(() => { load() }, [load])
  const running = info?.job?.state === 'running'
  useEffect(() => {
    if (!running) return undefined
    const timer = setInterval(load, 2500)
    return () => clearInterval(timer)
  }, [running, load])
  // A clone that just finished: the repo is ours now.
  useEffect(() => { if (info?.job?.state === 'done') onCloned?.() }, [info?.job?.state, onCloned])

  const act = async (method, url, body) => {
    setBusy(true); setError(null)
    const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) })
    if (!r.ok) setError((await r.json().catch(() => ({}))).detail || 'That did not work.')
    await load(); setBusy(false)
  }

  const known = info?.bytes != null
  const fits = known && info.bytes + 20e9 <= info.free_bytes
  const hf = `https://huggingface.co/${id}${revision ? `/tree/${revision}` : ''}`

  return (
    <div className="space-y-2 rounded-2xl bg-surface p-3">
      <div className="flex min-w-0 flex-wrap items-center gap-3">
        <OrgAvatar org={org} className="h-9 w-9 text-sm" />
        <span className="min-w-0 flex-1 basis-40">
          <span className="block text-sm text-text [overflow-wrap:anywhere]"><span className="text-text-dim">{org}/</span>{name}</span>
          <span className="block truncate font-label text-[11px] text-text-dim">
            {known ? `${size(info.bytes)} on Hugging Face` : info ? 'Size unknown' : '…'}
          </span>
        </span>
        {info?.cloned && !running ? (
          <Link to={`/repos/${id}`} className="btn btn-sm btn-quiet">Open</Link>
        ) : (<>
        {info?.on_hf !== false && (
          <a href={hf} target="_blank" rel="noreferrer" className="shrink-0 font-label text-xs text-text-dim no-underline hover:text-text">
            Hugging Face ↗
          </a>
        )}
        {info?.can_edit && (running ? (
          <button type="button" disabled={busy} onClick={() => act('DELETE', `/api/repos/${id}/clone`)} className="btn btn-sm btn-quiet">Cancel</button>
        ) : (
          <button
            type="button"
            disabled={busy || (known && !fits) || info.on_hf === null}
            onClick={() => act('POST', `/api/repos/${id}/clone`, { revision })}
            className="btn btn-sm btn-primary"
          >
            {!known ? 'Clone' : fits ? `Clone · ${size(info.bytes)}` : `Needs ${size(info.bytes)}`}
          </button>
        ))}
        </>)}
      </div>
      {running && <Progress job={info.job} />}
      {info?.used_by?.length > 0 && <AppList label="Model files for" apps={info.used_by} />}
      {info?.used_by?.length === 0 && <p className="m-0 text-xs text-text-dim">No app or model in the Store uses it. Clone only keeps its files.</p>}
      {info?.note && <p className="m-0 text-xs text-text-dim">{info.note}</p>}
      {info?.job?.state === 'failed' && <p className="m-0 text-xs text-error">Clone failed: {info.job.error}</p>}
      {error && <p className="m-0 text-xs text-error">{error}</p>}
    </div>
  )
}
