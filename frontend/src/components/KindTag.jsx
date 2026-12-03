import { kindInfo } from '../models'

// The small tag that says what something is, in the words the Models page and
// every filter use: LLM, Image, Video, 3D, Audio, Decision, LoRA, or Web app.
const TONE = {
  app: 'bg-surface-highest text-text-muted',
  llm: 'bg-primary/15 text-primary',
  lora: 'bg-secondary/15 text-secondary',
}

export default function KindTag({ recipe }) {
  const kind = kindInfo(recipe)
  return (
    <span className={`shrink-0 rounded px-1 py-px font-label text-[9px] font-bold uppercase tracking-wide ${TONE[kind.id] || 'bg-tertiary/15 text-tertiary'}`}>
      {kind.one}
    </span>
  )
}
