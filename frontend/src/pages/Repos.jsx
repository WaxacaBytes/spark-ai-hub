import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { size } from '../lib/size'
import { params, parseRepo, useRepos, when } from '../lib/repos'
import { time, useSort } from '../lib/sort'
import { Chip, ElsewhereRepo, OrgAvatar, Progress, StoreCard } from '../components/RepoBits'
import Pills from '../components/Pills'
import { Empty, Page, PageHead, SectionHead } from '../components/Page'
import { KINDS, modelKind } from '../models'
import { useStore } from '../store'
import SortBar from '../components/SortBar'

// Repos: the Spark's own copies of Hugging Face model repos. Each one opens
// like its page on Hugging Face (card, files, versions), served from the
// clone, so it is still here if the original ever disappears. Apps load their
// weights from these clones instead of keeping a copy each. A repo that is
// not cloned is shown as what it is, Hugging Face's: a link and Clone.
// The software those apps run on has its own page (Engines.jsx).

// A repo is the kind of model it is for, so its tag agrees with the models on
// its card. When those differ, or there are none, it is what Hugging Face says
// (routers/repos.py _kind).
function kindOfRepo(repo, recipes) {
  const models = new Set(recipes.filter((r) => repo.apps.some((a) => a.slug === r.slug)).map(modelKind).filter(Boolean))
  const id = repo.kind === 'lora' ? 'lora' : models.size === 1 ? [...models][0] : repo.kind === 'text' ? 'llm' : repo.kind
  return KINDS.find((k) => k.id === id) || KINDS.find((k) => k.id === 'other')
}

const SORTS = [
  { id: 'name', label: 'Name', asc: true, of: (r) => r.id.split('/')[1] },
  { id: 'author', label: 'Author', asc: true, of: (r) => r.id.split('/')[0] },
  { id: 'size', label: 'Size', of: (r) => r.bytes },
  { id: 'released', label: 'Released', of: (r) => time(r.created_at) },
  { id: 'updated', label: 'Updated', of: (r) => time(r.last_modified) },
  { id: 'added', label: 'Added', of: (r) => time(r.cloned_at) },
  { id: 'used', label: 'Most used', of: (r) => r.in_use },
]
// The date a card shows: the one the list is sorted by, else its release.
const dateOf = (r, sort) => {
  const [word, iso] = sort === 'updated' ? ['Updated', r.last_modified] : sort === 'added' ? ['Added', r.cloned_at] : ['Released', r.created_at]
  return when(iso) && `${word} ${when(iso)}`
}

export default function Repos({ search = '', focus = null, onCloned }) {
  const data = useRepos()
  const recipes = useStore((s) => s.recipes)
  const navigate = useNavigate()
  const [text, setText] = useState('')
  const [found, setFound] = useState(focus)
  const [filter, setFilter] = useState('all')
  const { apply, bar } = useSort('repos.sort', SORTS, 'size')
  const repo = parseRepo(text)
  const q = search.trim().toLowerCase()
  const matching = (data?.repos || []).filter((r) => !q || r.id.toLowerCase().includes(q))
    .map((r) => ({ ...r, is: kindOfRepo(r, recipes) }))
  const pills = [{ id: 'all', label: 'All', count: matching.length },
    ...KINDS.map((k) => ({ ...k, count: matching.filter((r) => r.is.id === k.id).length })),
    { id: 'unused', label: 'Not used', count: matching.filter((r) => r.in_use === 0).length }].filter((p) => p.count > 0)
  const picked = pills.some((p) => p.id === filter) ? filter : 'all'
  const repos = apply(matching.filter((r) => picked === 'all' || (picked === 'unused' ? r.in_use === 0 : r.is.id === picked)))
  const suggested = (data?.suggested || []).filter((r) => !q || r.id.toLowerCase().includes(q))

  return (
    <Page>
      <PageHead title="Repos" about="The files models are made of. To use a model, install it from the list on its card."
        note={data && `${data.repos.length} on this Spark · ${size(data.total_bytes || 0)} · ${size(data.free_bytes)} disk free`} />

      {data?.can_edit && (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (!repo) return
            // Ours: open it. Not ours: show it as Hugging Face's, with Clone.
            if (data?.repos.some((r) => r.id === repo)) navigate(`/repos/${repo}`)
            else setFound(repo)
          }}
          className="flex max-w-3xl gap-2"
        >
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Add a repo: paste its Hugging Face name or link"
            className="min-w-0 flex-1 rounded-xl border border-outline-dim bg-surface-high px-4 py-2 text-sm text-text outline-none placeholder:text-text-dim focus:border-primary/40"
          />
          <button
            type="submit"
            disabled={!repo}
            className="btn btn-primary"
          >
            Find
          </button>
        </form>
      )}
      {found && (
        <div className={data?.can_edit ? '-mt-5' : ''}>
          <ElsewhereRepo key={found} id={found} onCloned={onCloned} />
        </div>
      )}

      <section className="space-y-3">
        {matching.length > 0 && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
            <Pills wrap options={pills} value={picked} onPick={setFilter} />
            <div className="min-w-0 max-w-full md:ml-auto"><SortBar {...bar} /></div>
          </div>
        )}
        {!data ? null : repos.length === 0 ? (
          <Empty title={q ? 'No repo matches' : 'No repos yet'}>{!q && 'Installing a model brings its repos.'}</Empty>
        ) : (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 2xl:grid-cols-3">
            {repos.map((r) => <RepoCard key={r.id} repo={r} date={dateOf(r, bar.value)} />)}
          </div>
        )}
      </section>

      {suggested.length > 0 && (
        <section className="space-y-3">
          <SectionHead title="Not here yet" note="Installed apps use these" />
          <div className="grid grid-cols-1 gap-2 md:grid-cols-2 2xl:grid-cols-3">
            {suggested.map((s) => <ElsewhereRepo key={s.id} id={s.id} revision={s.revision} />)}
          </div>
        </section>
      )}

    </Page>
  )
}

function RepoCard({ repo, date }) {
  const [org, name] = repo.id.split('/')
  return (
    <StoreCard to={`/repos/${repo.id}`} avatar={<OrgAvatar org={org} />} org={org} name={name} bytes={repo.bytes}
      label="Model files for" apps={repo.apps}
      date={repo.job?.state !== 'running' && date}>
      {repo.job?.state === 'running' ? <Progress job={repo.job} /> : (
        <div className="flex flex-wrap gap-1.5">
          <Chip tone="primary">{repo.is.id === 'other' ? 'Other' : repo.is.one}</Chip>
          {params(repo.parameters) && <Chip>{params(repo.parameters)}</Chip>}
          {repo.partial && <Chip tone="warning">Some files</Chip>}
          {repo.job?.state === 'failed' && <Chip tone="warning">Clone failed</Chip>}
          {repo.in_use === 0 && <Chip tone="warning">Not used</Chip>}
        </div>
      )}
    </StoreCard>
  )
}
