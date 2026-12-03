import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useStore } from '../store'
import PosterCard from '../components/PosterCard'
import CardRow from '../components/CardRow'
import { byLab, byRelease } from '../components/ModelShelves'
import { APP_KINDS, appKinds, isLora, isModel, starredByLine } from '../models'
import Hero from '../components/Hero'
import { backdropFor } from '../covers'
import Pills, { InstalledPill } from '../components/Pills'
import { Empty } from '../components/Page'

// Web apps. Every model, and every LoRA, is on the Agent models page.
function getSectionId(recipe) {
  if ((recipe.source || 'community') === 'spark-ai-hub') return 'spark-ai-hub'
  return 'official'
}

export default function Catalog({ search = '' }) {
  const recipes = useStore((s) => s.recipes)
  const [category, setCategory] = useState('all')
  const [params, setParams] = useSearchParams()
  const onlyInstalled = params.get('installed') === '1'

  const apps = useMemo(() => recipes.filter((r) => !isModel(r) && !isLora(r)), [recipes])
  const found = useMemo(() => (r) => {
    const q = search.trim().toLowerCase()
    return !q || r.name.toLowerCase().includes(q) || r.tags.some((t) => t.includes(q))
  }, [search])
  const searched = useMemo(() => apps.filter((r) => found(r) && (!onlyInstalled || r.installed)), [apps, found, onlyInstalled])
  const pills = useMemo(() => [
    { id: 'all', label: 'All', count: searched.length },
    ...APP_KINDS.map((k) => ({ ...k, count: searched.filter((r) => appKinds(r).includes(k.id)).length })).filter((k) => k.count > 0 || k.id === category),
  ], [searched, category])
  const filtered = useMemo(() => searched.filter((r) => category === 'all' || appKinds(r).includes(category)), [searched, category])
  // A search for "qwen" here should not come back empty just because the
  // Qwen models are elsewhere: say how many are waiting on the Agent models page. The search
  // box is shared, so following the link keeps the query.
  const modelHits = useMemo(
    () => (search ? recipes.filter((r) => (isModel(r) || isLora(r)) && found(r)).length : 0),
    [recipes, found, search],
  )

  const shelves = useMemo(() => {
    const pick = (id) => filtered.filter((r) => getSectionId(r) === id)
    return {
      starred: filtered.filter((r) => r.favorite).sort(byRelease),
      spark: pick('spark-ai-hub').sort(byRelease),
      official: pick('official').sort(byRelease),
    }
  }, [filtered])

  // The banner: apps an admin starred, then the newest made for the Spark,
  // capped at five so the dots stay meaningful. What runs is in the top bar.
  const heroPicks = useMemo(() => [
    ...apps.filter((r) => r.favorite).sort(byRelease),
    ...apps.filter((r) => !r.favorite && getSectionId(r) === 'spark-ai-hub').sort(byRelease),
  ].filter(backdropFor).slice(0, 5), [apps])

  const isBrowsing = !search && category === 'all' && !onlyInstalled

  return (
    <div className="pb-14">
      {isBrowsing && heroPicks.length > 0 && <Hero picks={heroPicks} />}

      {/* ─── Category filters ─── */}
      <div className={`px-4 pb-2 sm:px-6 ${isBrowsing ? 'pt-2' : 'pt-6'}`}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Pills wrap options={pills} value={category} onPick={setCategory} />
          <InstalledPill count={apps.filter((r) => r.installed).length} on={onlyInstalled}
            onToggle={() => setParams(onlyInstalled ? {} : { installed: '1' }, { replace: true })} />
        </div>
      </div>

      {modelHits > 0 && (
        <div className="px-4 pt-3 sm:px-6">
          <Link
            to="/models"
            className="inline-flex items-center gap-2 rounded-xl border border-primary/30 bg-primary/10 px-3.5 py-2 text-xs font-semibold text-primary no-underline transition-colors hover:bg-primary/15"
          >
            {modelHits} match{modelHits > 1 ? 'es' : ''} in Agent models
            <span aria-hidden>→</span>
          </Link>
        </div>
      )}

      {/* Search and category filters collapse the shelves into a plain grid —
          scanning results sideways is worse than scanning them down. */}
      {!isBrowsing ? (
        (filtered.length > 0 || !modelHits) && <ResultsGrid recipes={filtered} search={search} />
      ) : (
        <div className="space-y-9 pt-4">
          {shelves.starred.length > 0 && (
            <CardRow
              title={<><span className="text-fav">★</span> Recommended on this Spark</>}
              note={starredByLine(shelves.starred)}
              wrap
            >
              {shelves.starred.map((r) => <PosterCard key={r.slug} recipe={r} />)}
            </CardRow>
          )}

          {shelves.spark.length > 0 && (
            <CardRow title="Made for the Spark" note="Built and tested on it by Spark AI Hub" wrap>
              {shelves.spark.map((r) => <PosterCard key={r.slug} recipe={r} />)}
            </CardRow>
          )}

          {shelves.official.length > 0 && (
            <CardRow title="From their makers" note="The original developers' own apps" wrap>
              {shelves.official.map((r) => <PosterCard key={r.slug} recipe={r} />)}
            </CardRow>
          )}

          
        </div>
      )}
    </div>
  )
}

function ResultsGrid({ recipes, search }) {
  const sorted = useMemo(() => [...recipes].sort(byLab), [recipes])
  if (sorted.length === 0) return <div className="px-4 pt-4 sm:px-6"><Empty title="No app matches" /></div>
  // The same posters as the shelves: an app looks the same wherever it is.
  return (
    <div className="pt-4">
      <CardRow
        title={`${sorted.length} ${sorted.length === 1 ? 'app' : 'apps'}`}
        note={search ? `for “${search}”` : null}
        wrap
      >
        {sorted.map((r) => <PosterCard key={r.slug} recipe={r} />)}
      </CardRow>
    </div>
  )
}
