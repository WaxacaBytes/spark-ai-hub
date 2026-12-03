import { coverInfo, originalFor } from '../covers'
import { Modal } from './Page'

// "About this picture": the picture, and what it is. The description travels
// with the recipe, so a recipe added later describes its own artwork.
export default function CoverInfoModal({ recipe, onClose }) {
  const info = coverInfo(recipe)
  return (
    <Modal title="About this picture" width="max-w-3xl" onClose={onClose}
      actions={<button type="button" onClick={onClose} className="btn btn-quiet">Close</button>}>
      {/* The original source file, never a rendered crop. `object-contain`
          plus a viewport cap scales it down to fit but never cuts it. */}
      <img src={originalFor(recipe)} alt=""
        className="max-h-[60vh] w-full rounded-xl bg-surface-high object-contain" />
      <p className="m-0 mt-4 text-sm leading-relaxed text-text-muted">
        {info?.caption || 'No description of this picture.'}
      </p>
      {info?.credit && (
        <p className="m-0 mt-2 text-xs text-text-dim">
          {info.credit}
          {info.source && (
            <>
              {' · '}
              <a href={info.source} target="_blank" rel="noreferrer" className="text-primary no-underline hover:underline">Source ↗</a>
            </>
          )}
        </p>
      )}
    </Modal>
  )
}
