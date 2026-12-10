import { useEffect, useState } from 'react'
import { Link, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useStore } from './store'
import { modelKind } from './models'
import { size } from './lib/size'
import { useMetrics } from './hooks/useMetrics'
import { Page, PageHead } from './components/Page'
import ThemeToggle from './components/ThemeToggle'
import RunningTray from './components/RunningTray'
import MemoryGuardBanner from './components/MemoryGuardBanner'
import HfTokenModal from './components/HfTokenModal'
import HfAccessModal from './components/HfAccessModal'
import LaunchConflictModal from './components/LaunchConflictModal'
import { useAuth } from './auth'
import Account, { Avatar } from './pages/Account'
import Users from './pages/Users'
import Settings from './pages/Settings'
import Files from './pages/Files'
import Catalog from './pages/Catalog'
import Models from './pages/Models'
import Agents, { AgentIcon } from './pages/Agents'
import Installed from './pages/Installed'
import Repos from './pages/Repos'
import RepoDetail from './pages/RepoDetail'
import Engines from './pages/Engines'
import EngineDetail from './pages/EngineDetail'
import System from './pages/System'
import RecipeDetail from './pages/RecipeDetail'

// The menu, by who each thing is for: apps you open yourself; the models your
// agents run on and the agents that connect to them, side by side because one
// is turned on for the other; then what this Spark keeps, and the Hub itself.
// `tab`: in the phone's bottom bar; the rest are behind its "More". `full`: the
// name where the group's is not there to complete it (the icons' tooltips).
const NAV = [
  { title: 'For you', items: [
    { path: '/', label: 'Web apps', icon: StorefrontIcon, tab: true },
  ] },
  { title: 'For your agents', items: [
    { path: '/models', label: 'Models', full: 'Agent models', icon: ModelIcon, tab: true },
    { path: '/agents', label: 'Integrations', full: 'Agent integrations', icon: AgentIcon, tab: true },
  ] },
  { title: 'Storage', items: [
    { path: '/installed', label: 'Installed', icon: LibraryIcon },
    { path: '/files', label: 'My files', icon: FolderIcon, tab: true },
    { path: '/repos', label: 'Repos', icon: RepoIcon },
    { path: '/engines', label: 'Engines', icon: EngineIcon },
  ] },
  { title: 'Hub', items: [
    { path: '/system', label: 'System', icon: PulseIcon },
    { path: '/users', label: 'Users', icon: UsersIcon, admin: true },
    { path: '/settings', label: 'Settings', icon: SettingsIcon, admin: true },
    { path: '/about', label: 'About', icon: InfoIcon },
  ] },
]

// The pages with a list to search, and what their box says. No box elsewhere.
const SEARCH = {
  '/': 'Search apps',
  '/models': 'Search models',
  '/installed': 'Search installed',
  '/repos': 'Search repos',
  '/engines': 'Search engines',
}

const PAGE_TITLES = {
  '/': 'Web apps',
  '/models': 'Agent models',
  '/agents': 'Agent integrations',
  '/installed': 'Installed',
  '/repos': 'Repos',
  '/engines': 'Engines',
  '/system': 'System',
  '/about': 'About',
  '/account': 'Account',
  '/users': 'Users',
  '/settings': 'Settings',
  '/files': 'My files',
  '/upload': 'My files',
}

export default function App() {
  const recipes = useStore((s) => s.recipes)
  const fetchRecipes = useStore((s) => s.fetchRecipes)
  const setNavigate = useStore((s) => s.setNavigate)
  const metrics = useStore((s) => s.metrics)
  const user = useAuth((s) => s.user)
  const [search, setSearch] = useState('')
  const [wide, setWide] = useState(() => {
    try { return localStorage.getItem('spark-ai-hub-sidebar') === 'wide' } catch { return false }
  })
  const toggleWide = () => {
    setWide(!wide)
    try { localStorage.setItem('spark-ai-hub-sidebar', wide ? 'narrow' : 'wide') } catch { /* kept for this visit only */ }
  }
  const location = useLocation()
  const navigate = useNavigate()

  const isDetail = location.pathname.startsWith('/app/')
  const isRepo = location.pathname.startsWith('/repos/')
  const isEngine = location.pathname.startsWith('/engines/')
  // A section stays lit on its own sub-pages (a repo is under Repos).
  // An app's page is under the Store and a model's under Models.
  const opened = isDetail && recipes.find((r) => r.slug === decodeURIComponent(location.pathname.slice('/app/'.length)))
  const here = opened ? (modelKind(opened) ? '/models' : '/') : location.pathname
  const isActivePath = (path) => here === path || (path !== '/' && here.startsWith(`${path}/`))

  useMetrics()

  // Let store actions (selectRecipe, …) drive the router.
  useEffect(() => {
    setNavigate(navigate)
  }, [navigate, setNavigate])

  // Distinct per-tab titles so multiple browser tabs stay tellable apart.
  useEffect(() => {
    const slug = isDetail ? decodeURIComponent(location.pathname.slice('/app/'.length)) : null
    const name = slug ? (recipes.find((r) => r.slug === slug)?.name || slug)
      : isRepo ? location.pathname.split('/').slice(2, 4).join('/')
      : isEngine ? location.pathname.slice('/engines/'.length).split('@')[0] : PAGE_TITLES[location.pathname]
    document.title = name ? `${name} · Spark AI Hub` : 'Spark AI Hub'
  }, [location.pathname, isDetail, isRepo, isEngine, recipes])

  useEffect(() => {
    fetchRecipes()
    const interval = setInterval(fetchRecipes, 5000)
    return () => clearInterval(interval)
  }, [fetchRecipes])

  const groups = NAV.map((g) => ({ ...g, items: g.items.filter((i) => !i.admin || user?.role === 'admin') }))
  const items = groups.flatMap((g) => g.items)
  const searchPlaceholder = SEARCH[location.pathname]
  const [more, setMore] = useState(false)

  // Phones get the same app with the chrome moved: the sidebar becomes a tab
  // bar along the bottom (where a thumb reaches), and the header stacks the
  // running tray under the title instead of beside it.
  return (
    <div className="bg-bg text-text flex h-[100dvh] overflow-hidden transition-colors duration-300">
      {/* ─── Sidebar (tablet and up): icons, or icons with their names. The
           names need a laptop-wide window (lg); on a tablet the page keeps
           the room and the sidebar stays icons. ─── */}
      <aside className={`hidden w-[72px] items-center ${wide ? 'lg:w-[200px] lg:items-stretch lg:px-3' : ''} shrink-0 bg-sidebar-bg md:flex flex-col py-4 border-r border-outline-dim transition-[width] duration-200`}>
        {/* Logo */}
        <Link
          to="/"
          className="w-11 h-11 shrink-0 rounded-2xl bg-gradient-to-br from-[#152608] to-[#0A1404] flex items-center justify-center border-none cursor-pointer shadow-lg shadow-primary/20 hover:shadow-primary/40 transition-shadow mb-5 p-1.5"
          title="Spark AI Hub"
        >
          <img src="/brand/spark-ai-hub-mark.svg" alt="Spark AI Hub" className="w-full h-full" />
        </Link>

        {/* Nav: scrolls by itself when the window is too short for it. */}
        <nav className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pb-4 [mask-image:linear-gradient(black_calc(100%-16px),transparent)] [scrollbar-width:none]">
          {groups.map((g, i) => (
            <div key={g.title} className="flex flex-col gap-0.5">
              {/* Names where there is room for them, a line where there is not. */}
              {wide && <span className="hidden px-3 pb-1 font-label text-[10px] font-bold uppercase tracking-[0.14em] text-text-dim lg:block">{g.title}</span>}
              {i > 0 && <span className={`mx-2 mb-2 h-px bg-outline-dim ${wide ? 'lg:hidden' : ''}`} />}
              {g.items.map((item) => {
                const Icon = item.icon
                return (
                  <Link
                    key={item.path}
                    to={item.path}
                    title={item.full || item.label}
                    className={`relative h-10 [@media(max-height:940px)]:h-9 shrink-0 rounded-xl flex items-center border-none cursor-pointer no-underline sidebar-link ${
                      wide ? 'w-11 justify-center lg:w-auto lg:justify-start lg:gap-3 lg:px-3' : 'w-11 justify-center'
                    } ${isActivePath(item.path) ? 'active' : 'bg-transparent text-text-muted hover:text-text'}`}
                  >
                    <Icon className="w-5 h-5 shrink-0" />
                    {wide && <span className="hidden lg:inline text-sm font-semibold whitespace-nowrap">{item.label}</span>}
                  </Link>
                )
              })}
            </div>
          ))}
        </nav>

        {/* Bottom: Account + System gauges + Theme toggle */}
        <div className={`flex flex-col gap-3 mt-auto items-center ${wide ? 'lg:items-stretch' : ''}`}>
          {user && (
            <Link
              to="/account"
              title={`${user.name || user.email} — account & API key`}
              className={`flex min-w-0 items-center gap-3 rounded-2xl no-underline text-text transition-shadow ${wide ? 'lg:p-1 lg:pr-3' : ''} ${
                location.pathname === '/account'
                  ? 'ring-2 ring-primary/60'
                  : 'hover:ring-2 hover:ring-outline-dim'
              }`}
            >
              <Avatar user={user} size={36} />
              {wide && <span className="hidden lg:block truncate text-sm font-semibold">{user.name || user.email}</span>}
            </Link>
          )}
          {/* Stacked, the clocks need a tall window: in a short one the menu
              comes first, and they are on the System page. */}
          {metrics && (
            <div className={`flex flex-col items-center gap-1 [@media(max-height:940px)]:hidden ${wide ? 'lg:flex-row lg:justify-between lg:[@media(max-height:940px)]:flex' : ''}`}>
              <MiniGauge
                value={metrics.gpu_utilization}
                label="GPU"
                color="var(--tertiary)"
                onClick={() => navigate('/system')}
              />
              {/* Same clocks as the System page, showing the same numbers:
                  memory and disk in % used. */}
              <MiniGauge
                value={usedPct(metrics.ram_used_gb, metrics.ram_total_gb)}
                title={`Memory ${usedPct(metrics.ram_used_gb, metrics.ram_total_gb)}% used: ${Math.round(metrics.ram_used_gb)} GB of ${Math.round(metrics.ram_total_gb)} GB`}
                label="RAM"
                color="var(--tertiary)"
                onClick={() => navigate('/system')}
              />
              <MiniGauge
                value={usedPct(metrics.disk_used_gb, metrics.disk_total_gb)}
                title={`Disk ${usedPct(metrics.disk_used_gb, metrics.disk_total_gb)}% used: ${size(metrics.disk_used_gb * 1024 ** 3)} of ${size(metrics.disk_total_gb * 1024 ** 3)}`}
                label="DSK"
                color="var(--primary)"
                onClick={() => navigate('/system')}
              />
              {/* The ring fills toward the GPU's own limit, not toward 100 °C. */}
              <MiniGauge
                value={metrics.gpu_temp_headroom != null
                  ? Math.round((metrics.gpu_temperature / (metrics.gpu_temperature + Math.max(metrics.gpu_temp_headroom, 0))) * 100)
                  : Math.round(metrics.gpu_temperature)}
                text={`${Math.round(metrics.gpu_temperature)}°`}
                title={metrics.gpu_temp_headroom != null
                  ? `GPU ${metrics.gpu_temperature} °C, ${metrics.gpu_temp_headroom} °C below its limit`
                  : `GPU ${metrics.gpu_temperature} °C`}
                label="TMP"
                color={metrics.gpu_thermal_slowdown || (metrics.gpu_temp_headroom ?? 99) < 5
                  ? 'var(--error)'
                  : (metrics.gpu_temp_headroom ?? 99) < 15 ? 'var(--warning)' : 'var(--tertiary)'}
                onClick={() => navigate('/system')}
              />
            </div>
          )}
          <div className={`flex flex-col items-center gap-2 ${wide ? 'lg:flex-row lg:justify-between' : ''}`}>
            <ThemeToggle />
            <button
              type="button"
              onClick={toggleWide}
              title={wide ? undefined : 'Show section names'}
              className={`hidden lg:flex h-9 shrink-0 rounded-xl bg-surface-high items-center justify-center gap-1.5 cursor-pointer border-none text-text-dim transition-colors hover:bg-surface-highest hover:text-text ${wide ? 'px-3' : 'w-9'}`}
            >
              <ChevronIcon className={`w-4 h-4 transition-transform ${wide ? 'rotate-180' : ''}`} />
              {wide && <span className="text-xs font-semibold font-label whitespace-nowrap">Collapse</span>}
            </button>
          </div>
        </div>
      </aside>

      {/* ─── Main ─── */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Top Bar */}
        <header className="shrink-0 bg-surface-low/60 backdrop-blur-md border-b border-outline-dim">
          <div className="flex items-center gap-3 px-4 md:px-6 py-2.5 md:py-3">
            <Link to="/" className="flex items-center gap-2.5 shrink-0 no-underline text-text">
              <img src="/brand/spark-ai-hub-mark.svg" alt="" className="md:hidden w-8 h-8 rounded-xl bg-gradient-to-br from-[#152608] to-[#0A1404] p-1" />
              <span className="text-lg font-bold tracking-tight font-display">Spark AI Hub</span>
              <span className="hidden sm:inline text-[10px] text-text-dim font-medium font-label bg-surface-high px-2 py-0.5 rounded-md">v0.1</span>
            </Link>

            {/* What is running, always in view (beside the title from tablet up). */}
            <div className="hidden md:flex flex-1 min-w-0 mx-2">
              <RunningTray />
            </div>

            <div className="ml-auto md:ml-0 flex shrink-0 items-center gap-2">
              {searchPlaceholder && (
                <div className="relative">
                  <svg className="absolute left-2.5 md:left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-text-dim pointer-events-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <circle cx="11" cy="11" r="8" />
                    <line x1="21" y1="21" x2="16.65" y2="16.65" />
                  </svg>
                  <input
                    type="search"
                    placeholder={searchPlaceholder}
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    className="w-32 focus:w-44 sm:w-56 sm:focus:w-56 md:w-40 md:focus:w-56 lg:w-72 lg:focus:w-72 py-2 pl-8 md:pl-10 pr-1 md:pr-4 bg-surface-high rounded-xl text-text text-[13px] sm:text-sm outline-none border border-outline-dim focus:border-primary/40 focus:ring-2 focus:ring-primary/10 placeholder:text-text-dim transition-all"
                  />
                </div>
              )}
              <div className="md:hidden"><ThemeToggle /></div>
            </div>
          </div>

          {/* Phones: the tray gets its own scrolling row under the title. */}
          <div className="md:hidden overflow-x-auto px-4 pb-2.5 row-scroller">
            <RunningTray scroll />
          </div>
        </header>

        <MemoryGuardBanner />

        {/* Content */}
        <main className="flex-1 overflow-y-auto overflow-x-hidden pb-20 md:pb-0">
          <Routes>
            <Route path="/" element={<div className="animate-fadeIn"><Catalog search={search} /></div>} />
            <Route path="/models" element={<div className="animate-fadeIn"><Models search={search} /></div>} />
            <Route path="/agents" element={<Agents />} />
            <Route path="/installed" element={<div className="animate-fadeIn"><Installed search={search} /></div>} />
            <Route path="/library" element={<Navigate to="/installed" replace />} />
            <Route path="/running" element={<Navigate to="/installed" replace />} />
            <Route path="/repos" element={<div className="animate-fadeIn"><Repos search={search} /></div>} />
            <Route path="/engines" element={<div className="animate-fadeIn"><Engines search={search} /></div>} />
            <Route path="/engines/*" element={<EngineDetail key={location.pathname} />} />
            <Route path="/repos/:org/:name/*" element={<RepoDetail key={location.pathname.split('/').slice(2, 4).join('/')} />} />
            <Route path="/system" element={<div className="animate-fadeIn"><System /></div>} />
            <Route path="/about" element={<div className="animate-fadeIn"><About /></div>} />
            <Route path="/account" element={<Account />} />
            <Route path="/users" element={user?.role === 'admin' ? <Users /> : <Navigate to="/" replace />} />
            <Route path="/settings" element={user?.role === 'admin' ? <Settings /> : <Navigate to="/" replace />} />
            <Route path="/files" element={<Files />} />
            <Route path="/upload" element={<Navigate to="/files" replace />} />
            <Route path="/app/:slug" element={<RecipeDetail />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>

      {/* ─── Phones: the four places used most, and everything else by group. ─── */}
      {more && (
        <div className="fixed inset-0 z-40 bg-black/60 md:hidden" onClick={() => setMore(false)}>
          <div onClick={(e) => e.stopPropagation()}
            className="animate-slideUp absolute inset-x-0 bottom-0 max-h-[85dvh] space-y-5 overflow-y-auto rounded-t-3xl border-t border-outline-dim bg-sidebar-bg px-4 pb-[calc(5.5rem+env(safe-area-inset-bottom))] pt-5">
            {[...groups.map((g) => ({ ...g, items: g.items.filter((i) => !i.tab) })), { title: 'You', items: [{ path: '/account', label: 'Account', user }] }]
              .filter((g) => g.items.length > 0).map((g) => (
                <div key={g.title}>
                  <p className="m-0 mb-2 font-label text-[11px] font-bold uppercase tracking-[0.14em] text-text-dim">{g.title}</p>
                  <div className="grid grid-cols-2 gap-2">
                    {g.items.map((item) => (
                      <Link key={item.path} to={item.path} onClick={() => setMore(false)}
                        className={`flex items-center gap-3 rounded-2xl bg-surface px-4 py-3 text-sm font-semibold no-underline ${isActivePath(item.path) ? 'text-primary' : 'text-text'}`}>
                        {item.icon ? <item.icon className="h-5 w-5 shrink-0" /> : item.user && <Avatar user={item.user} size={20} />}
                        {item.label}
                      </Link>
                    ))}
                  </div>
                </div>
              ))}
          </div>
        </div>
      )}
      <nav className="md:hidden fixed inset-x-0 bottom-0 z-50 grid grid-cols-5 border-t border-outline-dim bg-sidebar-bg/95 backdrop-blur-md pb-[env(safe-area-inset-bottom)]">
        {items.filter((i) => i.tab).map((item) => {
          const Icon = item.icon
          return (
            <Link key={item.path} to={item.path} onClick={() => setMore(false)}
              className={`${TAB} ${!more && isActivePath(item.path) ? 'text-primary' : 'text-text-muted'}`}>
              <Icon className="h-6 w-6" />
              {item.label}
            </Link>
          )
        })}
        <button type="button" aria-expanded={more} onClick={() => setMore(!more)}
          className={`${TAB} cursor-pointer border-none bg-transparent ${more || location.pathname === '/account' || items.some((i) => !i.tab && isActivePath(i.path)) ? 'text-primary' : 'text-text-muted'}`}>
          <MoreIcon className="h-6 w-6" />
          More
        </button>
      </nav>
      <HfTokenModal />
      <HfAccessModal />
      <LaunchConflictModal />
    </div>
  )
}

const TAB = 'flex flex-col items-center gap-1 whitespace-nowrap py-2 font-label text-[11px] font-semibold no-underline'

function MoreIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
      <path d="M4 7h16M4 12h16M4 17h16" />
    </svg>
  )
}

// A heartbeat: how this Spark is doing.
function PulseIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 12h4l3-8 4 16 3-8h4" />
    </svg>
  )
}

// A chip: the software that does the computing.
function EngineIcon(props) {
  return (
    <svg {...props} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="5" y="5" width="14" height="14" rx="2" />
      <rect x="9.5" y="9.5" width="5" height="5" rx="0.5" />
      <path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3" />
    </svg>
  )
}

function UsersIcon(props) {
  return (
    <svg {...props} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
      <circle cx="9" cy="7" r="4" />
      <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
      <path d="M16 3.13a4 4 0 0 1 0 7.75" />
    </svg>
  )
}

function SettingsIcon(props) {
  return (
    <svg {...props} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-2.86 2.86-.06-.06A1.7 1.7 0 0 0 15 19.4a1.7 1.7 0 0 0-1 1.56V21h-4v-.04A1.7 1.7 0 0 0 9 19.4a1.7 1.7 0 0 0-1.88.34l-.06.06-2.86-2.86.06-.06A1.7 1.7 0 0 0 4.6 15 1.7 1.7 0 0 0 3.04 14H3v-4h.04A1.7 1.7 0 0 0 4.6 9a1.7 1.7 0 0 0-.34-1.88L4.2 7.06 7.06 4.2l.06.06A1.7 1.7 0 0 0 9 4.6 1.7 1.7 0 0 0 10 3.04V3h4v.04A1.7 1.7 0 0 0 15 4.6a1.7 1.7 0 0 0 1.88-.34l.06-.06 2.86 2.86-.06.06A1.7 1.7 0 0 0 19.4 9a1.7 1.7 0 0 0 1.56 1H21v4h-.04A1.7 1.7 0 0 0 19.4 15z" />
    </svg>
  )
}

/* ─── About Page ─── */
function About() {
  return (
    <Page narrow>
      <PageHead title="About" about="Spark AI Hub installs and runs AI apps and models on your NVIDIA DGX Spark, from the browser." />
      <div className="flex flex-col gap-4">
        <div className="bg-surface rounded-2xl p-5">
          <h3 className="font-semibold text-sm font-display m-0 mb-3">Links</h3>
          <div className="flex flex-col gap-2.5">
            <a
              href="https://github.com/WaxacaBytes/spark-ai-hub"
              target="_blank"
              rel="noreferrer"
              className="flex items-center gap-3 text-sm text-text hover:text-primary transition-colors no-underline"
            >
              <GitHubIcon className="w-5 h-5 text-text-dim" />
              <span>Source code on GitHub</span>
              <ExternalLinkIcon className="w-3.5 h-3.5 text-text-dim ml-auto" />
            </a>
            <a
              href="https://github.com/WaxacaBytes/spark-ai-hub/issues"
              target="_blank"
              rel="noreferrer"
              className="flex items-center gap-3 text-sm text-text hover:text-primary transition-colors no-underline"
            >
              <BugIcon className="w-5 h-5 text-text-dim" />
              <span>Report a problem</span>
              <ExternalLinkIcon className="w-3.5 h-3.5 text-text-dim ml-auto" />
            </a>
          </div>
        </div>

        <div className="bg-surface rounded-2xl p-5 text-center text-sm text-text-muted">
          Made with <span className="text-error" aria-label="love">♥</span> by{' '}
          <a
            href="https://github.com/WaxacaBytes"
            target="_blank"
            rel="noreferrer"
            className="font-semibold text-text hover:text-primary transition-colors no-underline"
          >
            WaxacaBytes
          </a>
        </div>
      </div>
    </Page>
  )
}

/* ─── Mini Gauge for sidebar ─── */
function usedPct(used, total) {
  return total > 0 ? Math.round((used / total) * 100) : 0
}

function MiniGauge({ value, label, color, displayUnit = '%', text, title, onClick }) {
  const radius = 14
  const stroke = 3
  const circ = 2 * Math.PI * radius
  const pct = Math.min(Math.max(value, 0), 100)
  const offset = circ - (pct / 100) * circ

  return (
    <button
      type="button"
      onClick={onClick}
      title={`${title || `${label}: ${value}${displayUnit}`} — open System`}
      className="flex flex-col items-center bg-transparent border-none p-0 cursor-pointer hover:opacity-80 transition-opacity"
    >
      <svg width="36" height="36" viewBox="0 0 36 36">
        <circle cx="18" cy="18" r={radius} fill="none" stroke="var(--outline-dim)" strokeWidth={stroke} />
        <circle
          cx="18" cy="18" r={radius} fill="none"
          stroke={color} strokeWidth={stroke}
          strokeDasharray={circ} strokeDashoffset={offset}
          strokeLinecap="round"
          transform="rotate(-90 18 18)"
          className="gauge-ring"
        />
        <text x="18" y="19" textAnchor="middle" dominantBaseline="middle" fill="var(--text-muted)" fontSize="8" fontFamily="Space Grotesk" fontWeight="600">
          {text ?? `${value}${displayUnit}`}
        </text>
      </svg>
      <span className="text-[9px] text-text-dim font-label mt-0.5">{label}</span>
    </button>
  )
}

/* ─── Icons ─── */
function ChevronIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="9 6 15 12 9 18" />
    </svg>
  )
}

function StorefrontIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3" y="3" width="7" height="7" rx="1.5" />
      <rect x="14" y="3" width="7" height="7" rx="1.5" />
      <rect x="3" y="14" width="7" height="7" rx="1.5" />
      <rect x="14" y="14" width="7" height="7" rx="1.5" />
    </svg>
  )
}

// A small network of nodes: a model.
function ModelIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="5" cy="6" r="2.2" />
      <circle cx="5" cy="18" r="2.2" />
      <circle cx="12" cy="12" r="2.2" />
      <circle cx="19" cy="6" r="2.2" />
      <circle cx="19" cy="18" r="2.2" />
      <path d="M6.7 7.5l3.6 3M6.7 16.5l3.6-3M13.7 10.5l3.6-3M13.7 13.5l3.6 3" />
    </svg>
  )
}

// Books on a shelf: what you keep, beside the Store where you get it.
function LibraryIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <rect x="4" y="4" width="4" height="16" rx="1" />
      <rect x="10" y="4" width="4" height="16" rx="1" />
      <path d="M16.5 5.2l3.3-.9 3.2 14.8-3.3.9z" />
    </svg>
  )
}

// A box with a lid: a repo you keep, cloned onto this Spark.
function RepoIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 8l-9-5-9 5 9 5 9-5z" />
      <path d="M3 8v8l9 5 9-5V8" />
      <path d="M12 13v8" />
    </svg>
  )
}

function FolderIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
    </svg>
  )
}

function InfoIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" />
      <line x1="12" y1="16" x2="12" y2="12" />
      <line x1="12" y1="8" x2="12.01" y2="8" />
    </svg>
  )
}

function GitHubIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="currentColor">
      <path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0 0 24 12c0-6.63-5.37-12-12-12z" />
    </svg>
  )
}

function BugIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M8 2l1.88 1.88M14.12 3.88L16 2M9 7.13v-1a3 3 0 0 1 6 0v1" />
      <path d="M12 20c-3.3 0-6-2.7-6-6v-3a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v3c0 3.3-2.7 6-6 6z" />
      <path d="M6 13H2M22 13h-4M6 17H3M21 17h-3" />
    </svg>
  )
}

function ExternalLinkIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
      <polyline points="15 3 21 3 21 9" />
      <line x1="10" y1="14" x2="21" y2="3" />
    </svg>
  )
}
