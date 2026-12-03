import { useState } from 'react'
import { appsLabel, authorOf, engineName, enginePath, runsModel, useEngines } from '../lib/engines'
import { when } from '../lib/repos'
import { useStore } from '../store'
import { time, useSort } from '../lib/sort'
import { size } from '../lib/size'
import { Chip, OrgAvatar, StoreCard } from '../components/RepoBits'
import Pills from '../components/Pills'
import { Empty, Page, PageHead } from '../components/Page'
import SortBar from '../components/SortBar'

const SORTS = [
  { id: 'name', label: 'Name', asc: true, of: (e) => engineName(e.ref).name },
  { id: 'author', label: 'Author', asc: true, of: authorOf },
  { id: 'size', label: 'Size', of: (e) => e.bytes },
  { id: 'released', label: 'Released', of: (e) => time(e.released) },
  { id: 'used', label: 'Most used', of: (e) => e.in_use },
]

// Engines: the software models run on, the other half of what fills the disk
// beside the repos. Each opens its own page: where it came from, what runs on
// it and, when nothing does, Delete. An app's own software (Langflow, its
// database) is not an engine: it is the app, and the Installed page shows that. Only
// what an uninstalled app left behind is listed, so it can be deleted.
export default function Engines({ search = '' }) {
  const data = useEngines()
  const recipes = useStore((s) => s.recipes)
  const diskFree = useStore((s) => s.metrics?.disk_free_gb)
  const [unusedOnly, setUnusedOnly] = useState(false)
  const { apply, bar } = useSort('engines.sort', SORTS, 'used')
  const q = search.trim().toLowerCase()
  const all = recipes.length ? (data?.engines || []).filter((e) => runsModel(e, recipes) || e.in_use === 0) : []
  const matching = all.filter((e) => !q || [e.ref, e.project, ...e.apps.map((a) => a.name)]
    .some((t) => t?.toLowerCase().includes(q)))
  const unused = matching.filter((e) => e.in_use === 0)
  const only = unusedOnly && unused.length > 0
  const engines = apply(only ? unused : matching)
  const pills = [{ id: 'all', label: 'All', count: matching.length }, { id: 'unused', label: 'Not used', count: unused.length }]

  return (
    <Page>
      <PageHead title="Engines" about="The software models run on. Installing a model brings its engine."
        note={all.length > 0 && [`${all.length} on this Spark`, diskFree != null && `${size(diskFree * 1024 ** 3)} disk free`].filter(Boolean).join(' · ')} />
      <section className="space-y-3">
      {matching.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
          {unused.length > 0 && <Pills wrap options={pills} value={only ? 'unused' : 'all'} onPick={(id) => setUnusedOnly(id === 'unused')} />}
          <div className="min-w-0 max-w-full md:ml-auto"><SortBar {...bar} /></div>
        </div>
      )}
      {data && recipes.length > 0 && engines.length === 0 && (
        <Empty title={q ? 'No engine matches' : 'No engines yet'}>{!q && 'Installing a model brings its engine.'}</Empty>
      )}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 2xl:grid-cols-3">
        {engines.map((e) => <EngineCard key={e.id} engine={e} label={appsLabel(e, recipes)} />)}
      </div>
      </section>
    </Page>
  )
}

function EngineCard({ engine, label }) {
  const { name, version } = engineName(engine.ref)
  const org = authorOf(engine)
  return (
    <StoreCard to={enginePath(engine.ref)} org={org} name={name} bytes={engine.bytes}
      label={label} apps={engine.apps}
      date={when(engine.released) && `Released ${when(engine.released)}`}
      avatar={<OrgAvatar org={engine.project?.split('/')[0] || org} source="github" />}>
      <div className="flex min-w-0 flex-wrap gap-1.5">
        <Chip tone="primary">{engine.source}</Chip>
        <Chip>{version}</Chip>
        {engine.in_use === 0 && <Chip tone="warning">Not used</Chip>}
      </div>
    </StoreCard>
  )
}
