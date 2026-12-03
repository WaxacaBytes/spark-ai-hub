import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useStore } from '../store'
import UninstallConfirm from '../components/UninstallConfirm'
import { KINDS, buildLabel, displayName, formatDuration, isAgentModel, isLora, isModel, kindInfo, kindOf, publishers, starredByLine } from '../models'
import { openUrl } from '../lib/urls'
import { copyText } from '../lib/clipboard'
import FavoriteTiles from '../components/FavoriteTiles'
import FavStar from '../components/FavStar'
import PosterCard from '../components/PosterCard'
import KindTag from '../components/KindTag'
import RecipeLogo from '../components/RecipeLogo'
import Pills from '../components/Pills'
import SortBar from '../components/SortBar'
import { Empty, Page, PageHead, SectionHead } from '../components/Page'
import { size } from '../lib/size'
import { useSort } from '../lib/sort'

// Everything on this Spark, in the order you ask about it: what is up right
// now, what the admin recommends launching, and everything installed with
// what it costs on disk and when it was last used.
//
// It replaced the Running page, whose one wide card per running app said
// only the name, and whose 90-odd identical "Stopped" cards said nothing at
// all -- not the build, not the size, and offered LoRAs a Launch button
// though a LoRA never runs on its own.

// The daemon's timestamps are UTC "YYYY-MM-DD HH:MM:SS".
function parseUtc(at) {
  return at ? new Date(`${at.replace(' ', 'T')}Z`) : null
}

const DAY = 86400e3

function lastUsedLabel(at, now) {
  const when = parseUtc(at)
  if (!when) return { text: '—', old: false }
  const today = new Date(now); today.setHours(0, 0, 0, 0)
  const days = Math.ceil((today - when) / DAY)
  const text = days <= 0 ? 'today'
    : days === 1 ? 'yesterday'
      : days < 60 ? `${days} days ago`
        : `${Math.round(days / 30)} months ago`
  return { text, old: days > 30 }
}

function uptime(at, now) {
  const when = parseUtc(at)
  if (!when) return null
  const min = Math.max(0, Math.floor((now - when) / 60e3))
  if (min < 60) return `${min} min`
  if (min < 48 * 60) return `${Math.floor(min / 60)} h ${min % 60} m`
  return `${Math.floor(min / 1440)} d`
}

function gb(value) {
  if (value == null) return null
  return value >= 100 ? `${Math.round(value)} GB` : `${value.toFixed(1)} GB`
}

// When each recipe was last used and since when each running one is up.
// Read here only, every 30 s and whenever what runs changes.
function useActivity(runningKey) {
  const [activity, setActivity] = useState({ last_used: {}, up_since: {} })
  useEffect(() => {
    let live = true
    const load = () => fetch('/api/recipes/activity')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => { if (live && d) setActivity(d) })
      .catch(() => {})
    load()
    const timer = setInterval(load, 30000)
    return () => { live = false; clearInterval(timer) }
  }, [runningKey])
  return activity
}

// The id each running LLM answers to at /v1, to copy into an agent.
function useServedIds(runningKey) {
  const [ids, setIds] = useState({})
  useEffect(() => {
    let live = true
    fetch('/v1/models')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!live) return
        const out = {}
        for (const m of d?.data || []) if (m.recipe && !out[m.recipe]) out[m.recipe] = m.id
        setIds({ ...out, _default: d?.data?.[0]?.recipe })
      })
      .catch(() => {})
    return () => { live = false }
  }, [runningKey])
  return ids
}

// A clock for uptimes and start progress: every second while something is
// starting, every minute otherwise.
function useNow(fast) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), fast ? 1000 : 60000)
    return () => clearInterval(timer)
  }, [fast])
  return now
}

export default function Library({ search = '' }) {
  const recipes = useStore((s) => s.recipes)
  const installing = useStore((s) => s.installing)
  const updating = useStore((s) => s.updating)
  const metrics = useStore((s) => s.metrics)

  const busy = (r) => !!(installing[r.slug] || updating[r.slug])
  const up = recipes.filter((r) => busy(r) || r.running || r.starting)
  const runningKey = up.map((r) => `${r.slug}:${r.ready ? 1 : 0}${r.favorite ? ':star' : ''}`).sort().join(',')
  const activity = useActivity(runningKey)
  const served = useServedIds(runningKey)
  const now = useNow(up.some((r) => r.starting || (r.running && !r.ready)))

  const installed = recipes.filter((r) => r.installed)
  const starred = recipes.filter((r) => r.favorite && !(r.running || r.starting || busy(r)))
  const starredModels = starred.filter(isModel)
  const starredApps = starred.filter((r) => !isModel(r))
  const onDisk = installed.reduce((n, r) => n + (r.weights_gb || 0), 0)
  const memFree = metrics?.ram_total_gb ? Math.max(0, metrics.ram_total_gb - metrics.ram_used_gb) : null

  const order = { llm: 0, media: 1, app: 2 }
  const upSorted = [...up].sort((a, b) => order[kindOf(a)] - order[kindOf(b)] || a.name.localeCompare(b.name))

  return (
    <Page>
      <PageHead title="Library" about="Everything installed on this Spark. Launch it, open it or uninstall it here."
        note={[
          `${installed.length} installed`,
          onDisk > 0 && `${size(onDisk * 1e9)} of models`,
          metrics?.disk_free_gb != null && `${size(metrics.disk_free_gb * 1024 ** 3)} disk free`,
        ].filter(Boolean).join(' · ')} />

      <section className="space-y-3">
        <SectionHead title="Running now"
          note={[up.length > 0 && `${up.length}`, memFree != null && `${Math.round(memFree)} GB memory free`].filter(Boolean).join(' · ')} />
        {upSorted.length === 0 ? (
          <Empty title="Nothing is running">Launch something from the list below.</Empty>
        ) : (
          <div className="space-y-2">
            {upSorted.map((r) => (
              <RunningRow
                key={r.slug}
                recipe={r}
                building={busy(r)}
                updatingNow={!!updating[r.slug]}
                upSince={activity.up_since[r.slug]}
                servedId={served[r.slug]}
                isDefault={served._default === r.slug}
                now={now}
              />
            ))}
          </div>
        )}
      </section>

      {starred.length > 0 && (
        <section className="space-y-3">
          <SectionHead title={<><span className="text-fav">★</span> Recommended on this Spark</>} note={starredByLine(starred)} />
          {/* Each kind as it looks everywhere else: models as the tiles of
              Models, apps as the posters of the Store. */}
          {starredModels.length > 0 && <FavoriteTiles recipes={starredModels} />}
          {starredApps.length > 0 && (
            <div className="flex flex-wrap gap-3">
              {starredApps.map((r) => <PosterCard key={r.slug} recipe={r} />)}
            </div>
          )}
        </section>
      )}

      <Installed recipes={installed} lastUsed={activity.last_used} now={now} busy={busy} search={search} />
    </Page>
  )
}

/* ─── Running now ─── */

function RunningRow({ recipe, building, updatingNow, upSince, servedId, isDefault, now }) {
  const stopRecipe = useStore((s) => s.stopRecipe)
  const [stopping, setStopping] = useState(false)
  const [copied, setCopied] = useState(false)
  const kind = kindOf(recipe)
  const ready = recipe.running && recipe.ready
  const starting = !building && !ready
  const model = isModel(recipe)
  const sub = model ? [buildLabel(recipe), recipe.engine, publishers(recipe)].filter(Boolean).join(' · ') : recipe.author

  // How far along a start is, against how long this model took to get ready
  // when it was measured. Capped short of full: a start can run long.
  const elapsed = upSince ? (now - parseUtc(upSince)) / 1000 : null
  const progress = starting && recipe.load_seconds && elapsed != null
    ? Math.min(95, Math.max(4, (elapsed / recipe.load_seconds) * 100))
    : null
  const left = progress != null ? Math.max(0, recipe.load_seconds - elapsed) : null

  const stop = async () => {
    setStopping(true)
    await stopRecipe(recipe.slug)
    setStopping(false)
  }
  const copy = async () => {
    if (await copyText(servedId || recipe.slug)) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1400)
    }
  }

  return (
    <div className={`grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-4 gap-y-3 rounded-2xl border bg-surface px-4 py-3 lg:grid-cols-[auto_minmax(0,1fr)_auto_auto] ${
      isDefault ? 'border-primary/40' : 'border-outline-dim'
    }`}>
      <Link to={`/app/${recipe.slug}`} className="no-underline">
        <RecipeLogo recipe={recipe} className="h-11 w-11 rounded-xl p-1.5" />
      </Link>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <FavStar recipe={recipe} className="text-[14px]" />
          <Link to={`/app/${recipe.slug}`} className="font-display text-[15px] font-bold leading-snug text-text no-underline hover:underline">
            {model ? displayName(recipe) : recipe.name}
          </Link>
          <KindTag recipe={recipe} />
          {isDefault && <span className="font-label text-[10px] font-bold text-primary">/v1 default</span>}
        </div>
        <div className="mt-0.5 font-label text-[11px] text-text-dim">{sub}</div>
        {progress != null && (
          <div className="mt-2 h-1.5 max-w-xs overflow-hidden rounded-full bg-surface-highest">
            <div className="h-full rounded-full bg-warning transition-[width] duration-1000" style={{ width: `${progress}%` }} />
          </div>
        )}
      </div>

      <div className="col-span-2 flex flex-wrap items-end gap-x-5 gap-y-2 font-label tabular-nums lg:col-span-1 lg:justify-end">
        {building ? (
          <Figure value={updatingNow ? 'Updating…' : 'Building…'} label="log on its page" tone="text-secondary" />
        ) : starting ? (
          <Figure
            value={left != null ? (left > 0 ? `~${formatDuration(left)}` : 'any moment') : 'Starting…'}
            label={left != null ? `left of ${formatDuration(recipe.load_seconds)}` : 'loading'}
            tone="text-warning"
          />
        ) : (
          isAgentModel(recipe) && recipe.tokens_per_second != null && (
            <Figure value={recipe.tokens_per_second} label="tok/s writing" tone="text-primary" />
          )
        )}
        {recipe.memory_gb > 0 && <Figure value={gb(recipe.memory_gb)} label="holds" />}
        {ready && uptime(upSince, now) && <Figure value={uptime(upSince, now)} label="up" />}
      </div>

      <div className="col-span-2 flex flex-wrap items-center gap-2 lg:col-span-1 lg:justify-end">
        {ready && kind === 'app' && (
          <a href={openUrl(recipe)} target="_blank" rel="noreferrer" className="btn btn-sm btn-primary">
            Open ↗
          </a>
        )}
        {ready && kind === 'llm' && (
          <button type="button" onClick={copy}
            className="btn btn-sm btn-quiet">
            {copied ? 'Copied ✓' : 'Copy model id'}
          </button>
        )}
        {!building && (
          <button type="button" onClick={stop} disabled={stopping}
            className="btn btn-sm btn-quiet">
            {stopping ? 'Stopping…' : 'Stop'}
          </button>
        )}
      </div>
    </div>
  )
}

function Figure({ value, label, tone = 'text-text' }) {
  return (
    <div className="flex flex-col lg:items-end">
      <span className={`whitespace-nowrap font-display text-[16px] font-bold ${tone}`}>{value}</span>
      <span className="whitespace-nowrap text-[10px] uppercase tracking-wider text-text-dim">{label}</span>
    </div>
  )
}

/* ─── Installed ─── */

function nameOf(r) {
  return isModel(r) ? displayName(r) : r.name
}

function Installed({ recipes, lastUsed, now, busy, search }) {
  const [filter, setFilter] = useState('all')
  const { apply, bar } = useSort('library.sort', [
    { id: 'used', label: 'Last used', of: (r) => lastUsed[r.slug] || null },
    { id: 'disk', label: 'Size', of: (r) => r.weights_gb },
    { id: 'name', label: 'Name', asc: true, of: nameOf },
  ], 'used')

  // A LoRA sits on the row of the model it loads into: it never runs on its
  // own, so it gets no row, no Launch and no count of its own. One whose
  // models are all uninstalled keeps a row, or it would vanish from view.
  const { rows, lorasOf } = useMemo(() => {
    const slugs = new Set(recipes.map((r) => r.slug))
    const lorasOf = {}
    const rows = []
    for (const r of recipes) {
      if (isLora(r)) {
        const bases = (r.lora?.bases || []).filter((b) => slugs.has(b))
        bases.forEach((b) => { (lorasOf[b] ||= []).push(r) })
        if (bases.length === 0) rows.push(r)
      } else {
        rows.push(r)
      }
    }
    return { rows, lorasOf }
  }, [recipes])

  const q = search.trim().toLowerCase()
  const matching = rows.filter((r) => !q || nameOf(r).toLowerCase().includes(q) || r.slug.includes(q)
    || (lorasOf[r.slug] || []).some((l) => l.name.toLowerCase().includes(q)))
  const kinds = [{ id: 'all', label: 'All', count: matching.length },
    ...KINDS.map((k) => ({ ...k, count: matching.filter((r) => kindInfo(r).id === k.id).length })).filter((k) => k.count > 0)]
  // A kind that a search or an uninstall emptied shows everything again.
  const picked = kinds.some((k) => k.id === filter) ? filter : 'all'
  const shown = apply(matching.filter((r) => picked === 'all' || kindInfo(r).id === picked))

  if (recipes.length === 0) {
    return (
      <section className="space-y-3">
        <SectionHead title="Installed" />
        <Empty title="Nothing installed yet">
          Pick an app in the <Link to="/" className="text-primary">Store</Link> or a model in <Link to="/models" className="text-primary">Models</Link>.
        </Empty>
      </section>
    )
  }

  return (
    <section className="space-y-3">
      <SectionHead title="Installed" />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <Pills wrap options={kinds} value={picked} onPick={setFilter} />
        <div className="min-w-0 max-w-full md:ml-auto"><SortBar {...bar} /></div>
      </div>

      <div>
        <div className={`${ROW_GRID} border-b border-outline-dim px-2 pb-1.5 font-label text-[9px] font-semibold uppercase tracking-wider text-text-dim`}>
          <span>Name</span>
          <span className="hidden sm:block">Kind</span>
          <span className="hidden sm:block">Last used</span>
          <span className="hidden text-right sm:block">Size</span>
          <span />
          <span />
        </div>
        {shown.length === 0 && (
          <p className="m-0 px-2 py-4 text-sm text-text-dim">Nothing installed matches “{search}”.</p>
        )}
        {shown.map((r) => (
          <InstalledRow
            key={r.slug}
            recipe={r}
            loras={lorasOf[r.slug] || []}
            used={lastUsedLabel(lastUsed[r.slug], now)}
            building={busy(r)}
          />
        ))}
      </div>
    </section>
  )
}

// Phones keep the name, the action and the menu; kind, last use and size
// move under the name.
const ROW_GRID = 'grid grid-cols-[minmax(0,1fr)_auto_28px] items-center gap-x-3 sm:grid-cols-[minmax(0,1fr)_64px_100px_72px_88px_28px]'

function InstalledRow({ recipe, loras, used, building }) {
  const requestLaunch = useStore((s) => s.requestLaunch)
  const removing = useStore((s) => !!s.removing?.[recipe.slug])
  const [confirming, setConfirming] = useState(false)
  const model = isModel(recipe)
  const name = nameOf(recipe)
  const sub = model ? [buildLabel(recipe), recipe.engine, publishers(recipe)].filter(Boolean).join(' · ') : recipe.author
  const disk = gb(recipe.weights_gb)
  const phoneFacts = [used.text !== '—' && used.text, disk].filter(Boolean)

  const action = building ? (
    <span className="font-label text-[11px] font-semibold text-secondary">Building…</span>
  ) : removing ? (
    <span className="font-label text-[11px] text-text-dim">Removing…</span>
  ) : recipe.running && recipe.ready ? (
    <span className="flex items-center justify-end gap-1.5 font-label text-[11px] font-bold text-primary">
      <span className="h-1.5 w-1.5 rounded-full bg-primary" />Running
    </span>
  ) : recipe.running || recipe.starting ? (
    <span className="font-label text-[11px] font-semibold text-warning">Starting…</span>
  ) : isLora(recipe) ? (
    <span className="font-label text-[11px] text-text-dim">LoRA</span>
  ) : (
    <button type="button" onClick={() => requestLaunch(recipe.slug)} className="btn btn-sm btn-primary">
      Launch
    </button>
  )

  return (
    <div className={`border-b border-outline-dim px-2 py-2.5 ${recipe.favorite ? 'bg-fav/5' : ''}`}>
      <div className={ROW_GRID}>
        <div className="flex min-w-0 items-center gap-3">
          <Link to={`/app/${recipe.slug}`} className="no-underline">
            <RecipeLogo recipe={recipe} className="h-8 w-8 rounded-lg p-1" />
          </Link>
          <div className="min-w-0">
            <div className="flex min-w-0 items-center gap-1.5">
              <FavStar recipe={recipe} />
              <Link to={`/app/${recipe.slug}`} className="min-w-0 font-label text-[13px] font-bold text-text no-underline hover:underline">
                {name}
              </Link>
            </div>
            <div className="font-label text-[10.5px] text-text-dim">
              {sub}
              {/* What the wide columns say, on a phone. */}
              {phoneFacts.length > 0 && (
                <span className="sm:hidden">{sub ? ' · ' : ''}{phoneFacts.join(' · ')}</span>
              )}
            </div>
          </div>
        </div>
        <span className="hidden sm:block"><KindTag recipe={recipe} /></span>
        <span className={`hidden font-label text-[12px] sm:block ${used.old ? 'text-warning' : 'text-text-muted'}`}>{used.text}</span>
        <span className="hidden text-right font-label text-[12px] tabular-nums text-text-muted sm:block">{disk ?? '—'}</span>
        <span className="flex justify-end">{action}</span>
        <button
          type="button"
          aria-label={`More for ${name}`}
          aria-expanded={confirming}
          onClick={() => setConfirming(!confirming)}
          className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-lg border border-outline-dim bg-transparent text-[15px] leading-none text-text-dim hover:border-text-dim hover:text-text"
        >
          ⋯
        </button>
      </div>

      {loras.length > 0 && (
        <div className="mt-2 flex flex-wrap items-center gap-1.5 sm:pl-11">
          <span className="mr-0.5 font-label text-[9px] font-bold uppercase tracking-wider text-text-dim">LoRAs {loras.length}</span>
          {loras.map((l) => (
            <Link key={l.slug} to={`/app/${l.slug}`}
              className="rounded-md border border-outline-dim bg-surface px-2 py-0.5 font-label text-[10.5px] text-text-muted no-underline hover:border-text-dim hover:text-text">
              {loraLabel(l, recipe)}
            </Link>
          ))}
        </div>
      )}

      {confirming && (
        <UninstallConfirm recipe={recipe} name={name}
          notes={[recipe.running && 'It stops first.',
            loras.length > 0 && `Its ${loras.length} LoRA${loras.length > 1 ? 's' : ''} stay installed.`].filter(Boolean)}
          onClose={() => setConfirming(false)} />
      )}
    </div>
  )
}

// "LTX-2.5 Day-to-Night IC-LoRA" under LTX-2.5 reads as "Day-to-Night IC-LoRA":
// the row already names the model.
function loraLabel(lora, base) {
  const words = base.name.split(/\s+/)
  let name = lora.name
  for (let n = words.length; n > 0; n -= 1) {
    const prefix = words.slice(0, n).join(' ')
    if (name.startsWith(`${prefix} `)) { name = name.slice(prefix.length + 1); break }
  }
  return name
}
