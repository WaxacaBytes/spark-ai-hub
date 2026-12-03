import Hint from './Hint'

// The "Sort" row every list that can be reordered uses. `desc` (when given)
// draws which way the picked one runs; picking it again turns it around. Too
// many for a phone scroll sideways, or take a second line with `wrap`.
export default function SortBar({ sorts, value, desc, onPick, wrap = false }) {
  return (
    <div className={`flex max-w-full items-center gap-1 rounded-xl border border-outline-dim bg-surface-high p-0.5 ${wrap ? 'flex-wrap' : 'row-scroller overflow-x-auto'}`}>
      <span className="shrink-0 px-2 font-label text-[10px] text-text-dim">Sort</span>
      {sorts.map((s) => {
        const on = s.id === value
        const button = (
          <button
            type="button"
            aria-pressed={on}
            onClick={() => onPick(s.id)}
            className={`shrink-0 cursor-pointer whitespace-nowrap rounded-lg px-2.5 py-1 text-[11px] font-semibold transition-all ${
              on ? 'bg-primary text-primary-on' : 'bg-transparent text-text-muted hover:text-text'
            }`}
          >
            {s.label}{on && desc !== undefined && (desc ? ' ↓' : ' ↑')}
          </button>
        )
        // What a sort ranks on, in full, on hover. A tap sorts.
        return s.note
          ? <Hint key={s.id} text={s.note} tap={false} className="shrink-0">{button}</Hint>
          : <span key={s.id} className="shrink-0">{button}</span>
      })}
    </div>
  )
}
