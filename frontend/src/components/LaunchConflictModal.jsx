import { useState } from 'react'
import { useStore } from '../store'
import { Modal } from './Page'

// Models run side by side while they fit in memory. When the next one does not
// fit, launching it has to stop some of what is up, and stopping a running
// model is not something to discover after the fact, so it is confirmed first.
export default function LaunchConflictModal() {
  const request = useStore((s) => s.launchRequest)
  const confirmLaunch = useStore((s) => s.confirmLaunch)
  const cancelLaunch = useStore((s) => s.cancelLaunch)
  const recipes = useStore((s) => s.recipes)
  const [swapping, setSwapping] = useState(false)

  if (!request) return null

  const nameOf = (slug) => recipes.find((r) => r.slug === slug)?.name || slug
  const incoming = nameOf(request.slug)
  const outgoing = request.blockers.map(nameOf)

  const confirm = async () => {
    setSwapping(true)
    await confirmLaunch()
    setSwapping(false)
  }

  return (
    <Modal
      title="Stop what is running?"
      about="They don't fit in memory together."
      onClose={() => !swapping && cancelLaunch()}
      actions={<>
        <button type="button" onClick={cancelLaunch} disabled={swapping} className="btn btn-quiet">Cancel</button>
        <button type="button" onClick={confirm} disabled={swapping} className="btn btn-primary">
          {swapping ? 'Swapping…' : 'Stop and launch'}
        </button>
      </>}
    >
      {/* The swap, drawn rather than described — the names appear once, and
          the shape of the trade reads before the words do. */}
      <div className="flex items-start gap-3 rounded-xl bg-surface-high p-4">
        <Endpoint label="Stopping" name={outgoing.join(' and ')} dot="bg-text-dim" tone="text-text-muted" />
        <span aria-hidden className="shrink-0 self-center text-lg leading-none text-text-dim">→</span>
        <Endpoint label="Starting" name={incoming} dot="bg-primary" tone="text-text" />
      </div>
    </Modal>
  )
}

function Endpoint({ label, name, dot, tone }) {
  return (
    <div className="min-w-0 flex-1">
      <p className="m-0 flex items-center gap-1.5 font-label text-[10px] font-bold uppercase tracking-wider text-text-dim">
        <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
        {label}
      </p>
      <p className={`m-0 mt-0.5 text-sm font-semibold leading-snug [overflow-wrap:anywhere] ${tone}`}>{name}</p>
    </div>
  )
}
