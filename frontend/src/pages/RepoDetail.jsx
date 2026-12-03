import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { size } from '../lib/size'
import { copyText } from '../lib/clipboard'
import { params, when } from '../lib/repos'
import { AppList, Chip, OrgAvatar, Progress } from '../components/RepoBits'
import { Empty, Page, Tabs, Trail } from '../components/Page'
import Repos from './Repos'

// One repo, the way its Hugging Face page shows it -- card, files, versions --
// served from the clone on this Spark. A repo that is not cloned is not
// shown as ours: only its row (size, a link to Hugging Face, Clone).

const TRAIL = [{ to: '/repos', label: 'Repos' }]

const TABS = [
  { id: 'card', label: 'Model card' },
  { id: 'files', label: 'Files' },
  { id: 'use', label: 'Load from code' },
]

export default function RepoDetail() {
  const { org, name, '*': rest = '' } = useParams()
  const id = `${org}/${name}`
  const navigate = useNavigate()
  const [tab, setTab] = useState(rest.startsWith('files') ? 'files' : 'card')
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [actionError, setActionError] = useState(null)
  const [confirmDelete, setConfirmDelete] = useState(false)

  const load = useCallback(() => {
    return fetch(`/api/repos/${id}`)
      .then(async (r) => {
        const d = await r.json().catch(() => ({}))
        if (!r.ok) throw new Error(d.detail || 'Could not open this repo.')
        setData(d); setError(null)
      })
      .catch((e) => setError(e.message))
  }, [id])

  useEffect(() => { load() }, [load])
  const running = data?.job?.state === 'running'
  useEffect(() => {
    if (!running) return undefined
    const timer = setInterval(load, 2500)
    return () => clearInterval(timer)
  }, [running, load])

  const act = async (method, url) => {
    setActionError(null)
    const r = await fetch(url, { method })
    if (!r.ok) setActionError((await r.json().catch(() => ({}))).detail || 'That did not work.')
    return r.ok
  }

  if (error) {
    return (
      <Page>
        <Trail steps={TRAIL} />
        <Empty title={id}>{error}</Empty>
      </Page>
    )
  }
  if (!data) return <div className="px-6 py-10 text-sm text-text-dim">Opening {id}…</div>

  if (!data.cloned) {
    // Not ours: no card, no files, nothing that passes for our copy. Its row
    // sits on top of the Repos page, so the rest of the page stays useful.
    return <Repos key={id} focus={id} onCloned={load} />
  }

  const meta = data.meta || {}

  return (
    <Page className="max-w-6xl">
      <Trail steps={TRAIL} />
      {/* ─── Title, like the top of a Hugging Face page ─── */}
      <header className="space-y-4">
        <div className="flex min-w-0 flex-wrap items-center gap-3">
          <OrgAvatar org={org} className="h-12 w-12 text-lg" />
          <div className="min-w-0 flex-1 basis-48">
            <p className="m-0 truncate font-label text-sm text-text-dim">{org}</p>
            <h1 className="m-0 font-display text-xl font-bold tracking-tight text-text [overflow-wrap:anywhere] sm:text-2xl">{name}</h1>
          </div>
          <span className="shrink-0 whitespace-nowrap font-display text-xl font-bold tabular-nums text-text sm:text-2xl">{size(data.bytes)}</span>
          <CloneAction data={data} act={act} reload={load}
            onDelete={() => setConfirmDelete(true)} />
        </div>
        <div className="flex flex-wrap gap-1.5">
          {meta.pipeline_tag && <Chip tone="primary">{meta.pipeline_tag}</Chip>}
          {meta.library_name && <Chip>{meta.library_name}</Chip>}
          {params(meta.parameters) && <Chip>{params(meta.parameters)}</Chip>}
          {meta.license && <Chip>{`License: ${meta.license}`}</Chip>}
          {data.revisions.some((r) => r.patterns) && <Chip tone="warning">Some files</Chip>}
          {!data.used_by.some((u) => u.installed && u.uses_store) && <Chip tone="warning">Not used</Chip>}
          {data.revisions.find((r) => r.sha === data.sha)?.gone_upstream && <Chip tone="warning">This version is gone from Hugging Face</Chip>}
        </div>
        {data.note && <p className="m-0 text-sm text-text-dim">{data.note}</p>}
        {running && <div className="max-w-md"><Progress job={data.job} /></div>}
        {data.job?.state === 'failed' && <p className="m-0 text-sm text-error">Clone failed: {data.job.error}</p>}
        {actionError && <p className="m-0 text-sm text-error">{actionError}</p>}
        {confirmDelete && (
          <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-error/40 bg-error-surface p-4">
            <p className="m-0 flex-1 text-sm text-text">Delete {id} from this Spark? This frees {size(data.bytes)}.</p>
            <button type="button" onClick={() => setConfirmDelete(false)} className="btn btn-quiet">Keep</button>
            <button
              type="button"
              onClick={async () => { if (await act('DELETE', `/api/repos/${id}`)) navigate('/repos'); else setConfirmDelete(false) }}
              className="btn btn-danger"
            >
              Delete
            </button>
          </div>
        )}
        {data.used_by.length > 0 && <AppList label="Model files for" apps={data.used_by} />}
      </header>

      {/* ─── Tabs ─── */}
      <Tabs tabs={TABS.map((t) => (t.id === 'files' ? { ...t, label: `Files ${data.files.length}` } : t))} value={tab} onPick={setTab} />

      {tab === 'card' && (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_280px]">
          {data.card_html
            ? <article className="model-card min-w-0" dangerouslySetInnerHTML={{ __html: data.card_html }} />
            : <p className="text-sm text-text-dim">This repo has no model card.</p>}
          <Details data={data} meta={meta} />
        </div>
      )}
      {tab === 'files' && <Files data={data} initial={rest.replace(/^files\/?/, '')} />}
      {tab === 'use' && <UseIt id={id} cloned={data.cloned} />}
    </Page>
  )
}

function CloneAction({ data, act, reload, onDelete }) {
  const [busy, setBusy] = useState(false)
  if (!data.can_edit) return null
  const run = async (fn) => { setBusy(true); await fn(); await reload(); setBusy(false) }
  if (data.job?.state === 'running') {
    return <button type="button" disabled={busy} onClick={() => run(() => act('DELETE', `/api/repos/${data.id}/clone`))} className="btn btn-quiet">Cancel</button>
  }
  return (
    <div className="flex gap-2">
      <button type="button" disabled={busy} onClick={() => run(() => act('POST', `/api/repos/${data.id}/clone`))} className="btn btn-quiet">Update</button>
      <button type="button" onClick={onDelete} className="btn btn-danger">Delete</button>
    </div>
  )
}

function Row({ label, children }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1.5">
      <dt className="shrink-0 font-label text-xs text-text-dim">{label}</dt>
      <dd className="m-0 min-w-0 truncate text-right text-sm text-text">{children}</dd>
    </div>
  )
}

function Details({ data, meta }) {
  const base = Array.isArray(meta.base_model) ? meta.base_model[0] : meta.base_model
  return (
    <aside className="h-fit space-y-4 rounded-2xl bg-surface p-4 lg:sticky lg:top-4">
      <dl className="m-0 divide-y divide-outline-dim">
        <Row label="Version"><code className="font-mono text-xs">{data.sha?.slice(0, 10)}</code></Row>
        {data.revisions.length > 1 && <Row label="Versions kept">{data.revisions.length}</Row>}
        {data.cloned && <Row label="Cloned">{when(data.revisions[0]?.cloned_at || meta.cloned_at) || '—'}</Row>}
        {when(meta.last_modified) && <Row label="Updated on HF">{when(meta.last_modified)}</Row>}
        {meta.downloads != null && <Row label="Downloads">{meta.downloads.toLocaleString()}</Row>}
        {meta.likes != null && <Row label="Likes">{meta.likes.toLocaleString()}</Row>}
        {base && (
          <Row label="Base model">
            <Link to={`/repos/${base}`} className="text-primary no-underline">{base}</Link>
          </Row>
        )}
      </dl>
      <a href={`https://huggingface.co/${data.id}`} target="_blank" rel="noreferrer" className="block text-center font-label text-xs text-text-dim no-underline hover:text-text">
        Original on Hugging Face ↗
      </a>
    </aside>
  )
}

function Files({ data, initial }) {
  const [dir, setDir] = useState(() => {
    const isFile = data.files.some((f) => f.path === initial)
    return isFile ? initial.split('/').slice(0, -1).join('/') : initial.replace(/\/$/, '')
  })
  const prefix = dir ? `${dir}/` : ''
  const here = new Map()
  for (const f of data.files) {
    if (!f.path.startsWith(prefix)) continue
    const rest = f.path.slice(prefix.length)
    const slash = rest.indexOf('/')
    if (slash === -1) here.set(rest, f)
    else {
      const sub = rest.slice(0, slash)
      const cur = here.get(`${sub}/`) || { dir: true, name: sub, size: 0, all: 0, count: 0, total: 0, date: null }
      // What is on this Spark; the rest of a partly cloned folder is only counted.
      cur.total += 1; cur.all += f.size
      if (f.here) { cur.count += 1; cur.size += f.size }
      if (f.date && (!cur.date || f.date > cur.date)) cur.date = f.date
      here.set(`${sub}/`, cur)
    }
  }
  const rows = [...here.entries()].sort(([a, x], [b, y]) => (y.dir ? 1 : 0) - (x.dir ? 1 : 0) || a.localeCompare(b))
  const crumbs = dir ? dir.split('/') : []
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1 font-label text-sm">
        <button type="button" onClick={() => setDir('')} className="cursor-pointer border-none bg-transparent p-0 text-primary">{data.id.split('/')[1]}</button>
        {crumbs.map((c, i) => (
          <span key={i} className="flex items-center gap-1">
            <span className="text-text-dim">/</span>
            <button type="button" onClick={() => setDir(crumbs.slice(0, i + 1).join('/'))} className="cursor-pointer border-none bg-transparent p-0 text-primary">{c}</button>
          </span>
        ))}
      </div>
      <table className="w-full table-fixed border-separate border-spacing-0 overflow-hidden rounded-2xl bg-surface text-sm">
        <thead>
          <tr className="font-label text-xs text-text-dim [&>th]:border-x-0 [&>th]:border-b [&>th]:border-t-0 [&>th]:border-solid [&>th]:border-outline-dim [&>th]:py-2.5 [&>th]:font-semibold">
            <th className="pl-4 pr-3 text-left">Name</th>
            <th className="w-24 px-3 text-right sm:w-32">Size</th>
            <th className="hidden w-36 pl-3 pr-4 text-right sm:table-cell">Updated</th>
          </tr>
        </thead>
        <tbody className="[&>tr:last-child>td]:border-b-0">
          {rows.map(([key, f]) => {
            const gone = data.cloned && (f.dir ? f.count === 0 : !f.here)
            const label = (
              <>
                <FileIcon kind={f.dir ? 'folder' : fileKind(key)} />
                <span className="min-w-0">
                  <span className="flex min-w-0 items-baseline gap-2">
                    <span className={`truncate font-semibold ${gone ? 'line-through' : ''}`}>{f.dir ? `${f.name}/` : key}</span>
                    {f.lfs && <span className="hidden font-label text-[10px] font-semibold text-text-dim sm:inline">LFS</span>}
                  </span>
                  {f.dir && <span className="block font-label text-xs text-text-dim">{f.count < f.total ? `${f.count} of ` : ''}{f.total} file{f.total > 1 ? 's' : ''}</span>}
                  <span className="block font-label text-xs text-text-dim sm:hidden">{ago(f.date)}</span>
                </span>
              </>
            )
            const cell = 'flex min-w-0 items-center gap-2.5 text-left text-sm no-underline'
            return (
              <tr key={key} className="[&>td]:border-x-0 [&>td]:border-b [&>td]:border-t-0 [&>td]:border-solid [&>td]:border-outline-dim [&>td]:py-2.5">
                <td className="pl-4 pr-3">
                  {f.dir ? (
                    <button type="button" onClick={() => setDir(prefix + f.name)} className={`${cell} w-full cursor-pointer border-none bg-transparent p-0 hover:text-primary ${gone ? 'text-text-dim' : 'text-text'}`}>{label}</button>
                  ) : f.here && data.cloned ? (
                    <a href={`/api/repos/${data.id}/resolve/${data.sha}/${f.path}`} target="_blank" rel="noreferrer" className={`${cell} text-text hover:text-primary`}>{label}</a>
                  ) : (
                    <span className={`${cell} ${gone ? 'text-text-dim' : 'text-text'}`}>{label}</span>
                  )}
                </td>
                <td className={`whitespace-nowrap px-3 text-right font-semibold tabular-nums ${gone ? 'text-text-dim' : 'text-text'}`}>{size((gone && f.dir ? f.all : f.size) || 1)}</td>
                <td className="hidden whitespace-nowrap pl-3 pr-4 text-right font-label text-xs text-text-dim sm:table-cell">{ago(f.date)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {data.cloned && data.files.some((f) => !f.here) && (
        <p className="m-0 font-label text-xs text-text-dim">Struck-through files were not cloned: the apps that use this repo don't need them.</p>
      )}
    </div>
  )
}

// Weights get their own icon: they are what a repo is for.
const WEIGHTS = /\.(safetensors|gguf|bin|pt|pth|ckpt|onnx|npz|h5|msgpack|exl3)$/i
const fileKind = (name) => (WEIGHTS.test(name) ? 'weights' : 'file')

function FileIcon({ kind }) {
  const common = { width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 2, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true }
  if (kind === 'folder') {
    return (
      <svg {...common} className="shrink-0 text-primary">
        <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" fill="currentColor" fillOpacity="0.15" />
      </svg>
    )
  }
  if (kind === 'weights') {
    // A stack of layers.
    return (
      <svg {...common} className="shrink-0 text-warning">
        <path d="M12 3 3 8l9 5 9-5z" fill="currentColor" fillOpacity="0.15" />
        <path d="m3 12 9 5 9-5" />
        <path d="m3 16 9 5 9-5" />
      </svg>
    )
  }
  return (
    <svg {...common} className="shrink-0 text-text-dim">
      <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" />
      <path d="M14 3v6h6" />
    </svg>
  )
}

// "3 days ago", the way Hugging Face dates its files: the last commit to it.
function ago(iso) {
  if (!iso) return ''
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  const units = [['year', 31536000], ['month', 2592000], ['day', 86400], ['hour', 3600], ['minute', 60]]
  for (const [unit, n] of units) {
    if (s >= n) {
      const v = Math.floor(s / n)
      return `${v} ${unit}${v > 1 ? 's' : ''} ago`
    }
  }
  return 'just now'
}

function Snippet({ title, code }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-3">
        <h3 className="m-0 font-display text-sm font-bold text-text">{title}</h3>
        <button
          type="button"
          onClick={async () => { await copyText(code); setCopied(true); setTimeout(() => setCopied(false), 1500) }}
          className="btn btn-sm btn-quiet"
        >
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre className="m-0 overflow-x-auto rounded-xl bg-surface-high p-4 font-mono text-xs leading-relaxed text-text">{code}</pre>
    </div>
  )
}

function UseIt({ id, cloned }) {
  if (!cloned) return <p className="text-sm text-text-dim">Clone it first: then any agent can load it from this Spark.</p>
  const hub = window.location.origin
  return (
    <div className="max-w-3xl space-y-6">
      <Snippet
        title="1. Point any Hugging Face library at this Spark"
        code={`export HF_ENDPOINT=${hub}/hf\nexport HF_TOKEN=<your Hub API key, from Account>`}
      />
      <Snippet
        title="2. Load it as usual"
        code={`from huggingface_hub import snapshot_download\npath = snapshot_download("${id}")`}
      />
    </div>
  )
}
