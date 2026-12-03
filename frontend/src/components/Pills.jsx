// The switch beside the pills that keeps only what is already on this Spark.
export function InstalledPill({ count, on, onToggle }) {
  return (
    <div className="sm:border-l sm:border-outline sm:pl-3">
      <Pills options={[{ id: 'installed', label: 'Installed', count }]} value={on ? 'installed' : null} onPick={onToggle} />
    </div>
  )
}

// One pick out of a few: the Store's categories, the kinds of models. An
// option may carry how many it holds.
export default function Pills({ options, value, onPick, wrap = false }) {
  return (
    <div className={`flex gap-2 ${wrap ? 'flex-wrap' : 'overflow-x-auto'}`}>
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          aria-pressed={value === o.id}
          onClick={() => onPick(o.id)}
          className={`shrink-0 cursor-pointer whitespace-nowrap rounded-full border px-4 py-2 text-sm font-medium transition-all duration-200 ${
            value === o.id
              ? 'border-primary bg-primary text-primary-on shadow-md shadow-primary/15'
              : 'border-outline bg-transparent text-text-muted hover:border-text-dim hover:text-text'
          }`}
        >
          {o.label}{o.count != null && <span className="ml-1.5 text-xs tabular-nums opacity-70">{o.count}</span>}
        </button>
      ))}
    </div>
  )
}
