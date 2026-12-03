import { useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useStore } from '../store'
import { KINDS, groupModels, modelKind } from '../models'
import ModelShelves from '../components/ModelShelves'
import Pills from '../components/Pills'
import { Empty, PageHead } from '../components/Page'

// Every model on offer, one kind at a time: what it makes is the first thing
// anyone knows about the model they want, its maker is not. Apps are in the
// Store; connecting an agent to a model is the Agents page. A search looks
// through every kind and shows each that has a match.

// What each kind can be sorted by. LLMs (null) have sorts of their own.
const SORTS = { llm: null, lora: ['lab', 'release', 'size'], audio: ['lab', 'release', 'size'], decision: ['lab', 'release', 'size'] }
const MEDIA_SORTS = ['lab', 'time', 'arena', 'release', 'params', 'size']

export default function Models({ search = '' }) {
  const recipes = useStore((s) => s.recipes)
  const [params, setParams] = useSearchParams()
  const q = search.trim().toLowerCase()

  const kinds = useMemo(() => KINDS.map((k) => {
    const models = recipes.filter((r) => modelKind(r) === k.id)
    const visible = q ? models.filter((r) => r.name.toLowerCase().includes(q) || r.slug.includes(q) || r.tags.some((t) => t.includes(q))) : models
    return { ...k, models, visible, count: groupModels(visible, () => 0).length }
  }).filter((k) => k.count > 0), [recipes, q])

  const picked = kinds.find((k) => k.id === params.get('kind')) || kinds[0]
  const shown = q ? kinds : picked ? [picked] : []

  return (
    <div className="space-y-6 pb-14">
      <div className="space-y-5 px-4 pt-6 sm:px-6">
        <PageHead title="Models" about="Install a model and launch it. Your agents and apps can then use it." />
        {!q && <Pills wrap options={kinds} value={picked?.id} onPick={(kind) => setParams({ kind }, { replace: true })} />}
        {recipes.length > 0 && kinds.length === 0 && <Empty title="No model matches" />}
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
