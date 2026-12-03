import { useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { size } from '../lib/size'
import { useStore } from '../store'
import { appsLabel, authorOf, engineName, useEngines } from '../lib/engines'
import { AppList, Chip, OrgAvatar } from '../components/RepoBits'
import { Empty, Page, SectionHead, Trail } from '../components/Page'

const TRAIL = [{ to: '/engines', label: 'Engines' }]

// One engine: what it is, where this Spark (or anyone's) gets it from, and
// the apps that run on it.
export default function EngineDetail() {
  const ref = useParams()['*']
  const navigate = useNavigate()
  const data = useEngines()
  const recipes = useStore((s) => s.recipes)
  const [asking, setAsking] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  if (!data) return <div className="px-6 py-10 text-sm text-text-dim">Opening…</div>
  const engine = data.engines.find((e) => e.ref === ref)
  if (!engine) {
    return (
      <Page>
        <Trail steps={TRAIL} />
        <Empty title="This engine is not on this Spark">{ref}</Empty>
      </Page>
    )
  }

  const { name, version } = engineName(engine.ref)
  const org = authorOf(engine)
  const built = engine.made_from.length > 0
  const del = async () => {
    setBusy(true); setError(null)
    const r = await fetch(`/api/engines?ref=${encodeURIComponent(engine.ref)}`, { method: 'DELETE' }).catch(() => null)
    setBusy(false)
    if (r?.ok) navigate('/engines')
    else setError((await r?.json().catch(() => null))?.detail || 'Could not delete it')
  }

  return (
    <Page className="max-w-6xl">
      <Trail steps={TRAIL} />
      <header className="space-y-4">
        <div className="flex min-w-0 flex-wrap items-center gap-3">
          <OrgAvatar org={engine.project?.split('/')[0] || org} source="github" className="h-12 w-12 text-lg" />
          <div className="min-w-0 flex-1 basis-48">
            <p className="m-0 truncate font-label text-sm text-text-dim">{org}</p>
            <h1 className="m-0 font-display text-xl font-bold tracking-tight text-text [overflow-wrap:anywhere] sm:text-2xl">{name}</h1>
          </div>
          <span className="shrink-0 whitespace-nowrap font-display text-xl font-bold tabular-nums text-text sm:text-2xl">{size(engine.bytes)}</span>
          {data.can_edit && engine.in_use === 0 && !asking && (
            <button type="button" onClick={() => setAsking(true)} className="btn btn-danger">Delete</button>
          )}
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Chip tone="primary">{engine.source}</Chip>
          <Chip>{version}</Chip>
          {engine.in_use === 0 && <Chip tone="warning">Not used</Chip>}
        </div>
        {asking && (
          <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-error/40 bg-error-surface p-4">
            <p className="m-0 flex-1 basis-48 text-sm text-text">{`Delete it from this Spark? This frees ${size(engine.unique_bytes)}.`}</p>
            <button type="button" onClick={() => setAsking(false)} className="btn btn-quiet">Keep</button>
            <button type="button" disabled={busy} onClick={del} className="btn btn-danger">Delete</button>
          </div>
        )}
        {error && <p className="m-0 text-sm text-error">{error}</p>}
      </header>

      {engine.apps.length > 0
        ? <AppList label={appsLabel(engine, recipes)} apps={engine.apps} />
        : <p className="m-0 text-sm text-text-dim">No app in the Store runs on it any more.</p>}

      <Section title={built ? 'Built from' : 'Downloaded from'}>
        {built
          ? engine.made_from.map((s) => (
            <Source key={s.ref || s.name} url={s.url} name={s.name}
              kind={s.kind === 'image' ? 'Base image' : s.commit ? `Code · ${s.commit.slice(0, 8)}` : 'Code'} />
          ))
          : <Source url={engine.url} name={engine.ref.split('@')[0]} kind={engine.source} />}
        {!built && engine.project && (
          <Source url={`https://github.com/${engine.project}`} name={engine.project} kind="Its project" />
        )}
      </Section>
    </Page>
  )
}

function Section({ title, children }) {
  return (
    <section className="space-y-3">
      <SectionHead title={title} />
      <div className="grid grid-cols-1 gap-2">{children}</div>
    </section>
  )
}

function Source({ url, name, kind }) {
  const inside = (
    <>
      <span className="min-w-0 flex-1 basis-48 text-sm font-semibold text-text [overflow-wrap:anywhere]">{name}</span>
      <span className="shrink-0 font-label text-xs text-text-dim">{kind}{url ? ' ↗' : ''}</span>
    </>
  )
  const look = 'flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-2xl bg-surface p-3'
  return url
    ? <a href={url} target="_blank" rel="noreferrer" className={`${look} no-underline hover:bg-surface-high`}>{inside}</a>
    : <div className={look}>{inside}</div>
}
