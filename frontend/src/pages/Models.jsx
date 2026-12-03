import { useMemo } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useStore } from '../store'
import { KINDS, displayName, groupModels, isAgentModel, modelKind } from '../models'
import ModelShelves from '../components/ModelShelves'
import Pills, { InstalledPill } from '../components/Pills'
import RecipeLogo from '../components/RecipeLogo'
import { byDefault } from '../components/RunningTray'
import { Empty, PageHead } from '../components/Page'

// Every model on offer, one kind at a time: what it makes is the first thing
// anyone knows about the model they want, its maker is not. Apps you open
// yourself are in Web apps; an agent is connected to the model launched here on
// the Agent integrations page. A search looks through every kind and shows each
// that has a match.

// What each kind can be sorted by. LLMs (null) have sorts of their own.
const SORTS = { llm: null, lora: ['lab', 'release', 'size'], audio: ['lab', 'release', 'size'], decision: ['lab', 'release', 'size'] }
const MEDIA_SORTS = ['lab', 'time', 'arena', 'release', 'params', 'size']

export default function Models({ search = '' }) {
  const recipes = useStore((s) => s.recipes)
  const [params, setParams] = useSearchParams()
  const q = search.trim().toLowerCase()
  const onlyInstalled = params.get('installed') === '1'
  const set = (kind, installed) => setParams({ ...(kind && { kind }), ...(installed && { installed: '1' }) }, { replace: true })

  const kinds = useMemo(() => KINDS.map((k) => {
    const models = recipes.filter((r) => modelKind(r) === k.id)
    const visible = models.filter((r) => (!onlyInstalled || r.installed)
      && (!q || r.name.toLowerCase().includes(q) || r.slug.includes(q) || r.tags.some((t) => t.includes(q))))
    return { ...k, models, visible, count: groupModels(visible, () => 0).length }
  }).filter((k) => k.count > 0), [recipes, q, onlyInstalled])

  const picked = kinds.find((k) => k.id === params.get('kind')) || kinds[0]
  const installedCount = useMemo(() => groupModels(recipes.filter((r) => modelKind(r) && r.installed), () => 0).length, [recipes])
  const ready = recipes.filter((r) => isAgentModel(r) && r.running && r.ready).sort(byDefault)
  const shown = q ? kinds : picked ? [picked] : []

  return (
    <div className="space-y-6 pb-14">
      <div className="space-y-5 px-4 pt-6 sm:px-6">
        <PageHead title="Agent models" about="Launch one here, then your agents use it." />
        {ready.length > 0 && <ReadyForAgents model={ready[0]} more={ready.length - 1} />}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          {!q && <Pills wrap options={kinds} value={picked?.id} onPick={(kind) => set(kind, onlyInstalled)} />}
          <InstalledPill count={installedCount} on={onlyInstalled} onToggle={() => set(params.get('kind'), !onlyInstalled)} />
        </div>
        {recipes.length > 0 && kinds.length === 0 && <Empty title={q ? 'No model matches' : 'No model installed yet'} />}
      </div>
      <div className="space-y-14">
        {shown.map((k) => (
          <ModelShelves
            key={k.id}
            models={k.models}
            visible={k.visible}
            title={q ? k.label : null}
            about={k.about}
            sorts={k.id in SORTS ? SORTS[k.id] : MEDIA_SORTS}
            media={k.id !== 'llm'}
          />
        ))}
      </div>
    </div>
  )
}

// The other half of this page: what is on here is what an agent connects to.
function ReadyForAgents({ model, more }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-3 rounded-2xl border border-primary/40 bg-surface px-4 py-3">
      <RecipeLogo recipe={model} className="h-10 w-10 rounded-xl p-1.5" />
      <div className="min-w-0 flex-1 basis-48">
        <div className="font-display text-[15px] font-bold leading-snug text-text">{displayName(model)}</div>
        <div className="text-xs text-text-muted">Ready for your agents{more > 0 && `, with ${more} more`}</div>
      </div>
      <Link to="/agents" className="btn btn-primary">Connect an agent</Link>
    </div>
  )
}
