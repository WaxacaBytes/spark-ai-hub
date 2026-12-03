import { useEffect } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate, Link } from 'react-router-dom'

// What every page is made of, so a title, a section or an empty list looks the
// same and sits in the same place wherever you are.

// `narrow`: forms and lists of settings, which a wide screen would stretch.
export function Page({ narrow = false, className = '', children, ...rest }) {
  return <div className={`animate-fadeIn space-y-8 px-4 py-6 pb-14 sm:px-6 ${narrow ? 'max-w-4xl' : ''} ${className}`} {...rest}>{children}</div>
}

// A page's title, how much it holds, and what those things are in one line.
export function PageHead({ title, note, about, action }) {
  return (
    <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
      <div className="min-w-0">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h1 className="m-0 font-display text-2xl font-bold tracking-tight text-text">{title}</h1>
          {note && <span className="font-label text-xs text-text-dim">{note}</span>}
        </div>
        {about && <p className="m-0 mt-1 text-sm text-text-muted">{about}</p>}
      </div>
      {action}
    </header>
  )
}

export function SectionHead({ title, note }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h2 className="m-0 font-display text-lg font-bold tracking-tight text-text">{title}</h2>
      {note && <span className="font-label text-xs text-text-dim">{note}</span>}
    </div>
  )
}

// An empty list: what is missing, and the way to fill it.
export function Empty({ title, children }) {
  return (
    <div className="rounded-2xl border border-dashed border-outline px-4 py-8 text-center">
      <p className="m-0 font-display text-sm font-semibold text-text">{title}</p>
      {children && <p className="m-0 mt-1 text-sm text-text-dim">{children}</p>}
    </div>
  )
}

// The top of anything opened from a list: back to where you were, and the
// menu entries it is listed under.
export function Trail({ steps }) {
  const navigate = useNavigate()
  const goBack = () => (window.history.length > 1 ? navigate(-1) : navigate(steps[steps.length - 1].to))
  return (
    <nav className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm font-medium">
      <button type="button" onClick={goBack}
        className="flex cursor-pointer items-center gap-1 border-none bg-transparent p-0 font-display text-sm font-medium text-text-muted hover:text-primary">
        <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="15 18 9 12 15 6" /></svg>
        Back
      </button>
      <span aria-hidden className="h-4 w-px bg-outline" />
      {steps.map((s, i) => (
        <span key={s.to} className="flex items-center gap-x-3">
          {i > 0 && <span aria-hidden className="text-text-dim">›</span>}
          <Link to={s.to} className="text-text-muted no-underline hover:text-primary">{s.label}</Link>
        </span>
      ))}
    </nav>
  )
}

// The parts of one thing, on its own page.
export function Tabs({ tabs, value, onPick }) {
  return (
    <div className="row-scroller flex gap-1 overflow-x-auto border-b border-outline-dim">
      {tabs.map((t) => (
        <button key={t.id} type="button" aria-pressed={value === t.id} onClick={() => onPick(t.id)}
          className={`-mb-px shrink-0 cursor-pointer whitespace-nowrap border-x-0 border-b-2 border-t-0 bg-transparent px-4 py-2.5 font-display text-sm font-semibold ${
            value === t.id ? 'border-primary text-text' : 'border-transparent text-text-dim hover:text-text'
          }`}>
          {t.label}
        </button>
      ))}
    </div>
  )
}

// Every pop-up, drawn over the whole window wherever it was opened from.
// Escape or a click beside it closes it. `actions` are its
// buttons, the main one last.
export function Modal({ title, about, width = 'max-w-md', onClose, actions, children }) {
  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm animate-fadeIn"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div role="dialog" aria-modal="true" aria-label={title}
        className={`max-h-full w-full overflow-y-auto rounded-2xl border border-outline-dim bg-surface p-5 shadow-2xl sm:p-6 ${width}`}>
        <h2 className="m-0 font-display text-lg font-bold tracking-tight text-text">{title}</h2>
        {about && <p className="m-0 mt-1 text-sm leading-relaxed text-text-muted">{about}</p>}
        <div className="mt-5">{children}</div>
        <div className="mt-6 flex flex-wrap justify-end gap-2">{actions}</div>
      </div>
    </div>,
    document.body,
  )
}
