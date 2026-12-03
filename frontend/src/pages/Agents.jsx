import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Page, PageHead } from '../components/Page'
import { useStore } from '../store'
import { useAuth } from '../auth'
import { useApiKey } from '../hooks/useApiKey'
import { useThemedLogo } from '../hooks/useThemedLogo'
import { copyText } from '../lib/clipboard'
import { hasSecret, maskIn } from '../lib/secret'
import { hubOrigin, openUrl } from '../lib/urls'
import { formatParams, isAgentModel, isMediaModel, speedLabel } from '../models'
import { formatContext } from '../components/ModelList'

// Everything an agent needs from this Spark, on one page: what is serving
// right now, and the two ways to connect (sah, or plain OpenAI/Anthropic
// settings). The models themselves are on the Agent models page.

const KIND_LABEL = {
  // "origin" is the address this page was actually loaded from. The daemon
  // only lists it when it is not one of the names the box can see on itself
  // -- i.e. when a tunnel or reverse proxy is in front.
  origin: 'This address',
  mdns: 'mDNS name',
  tailscale: 'Tailscale',
  ip: 'LAN IP',
}

// The Hub's MCP tools (daemon/routers/mcp.py), as what an agent can do.
const TOOLS = [
  { name: 'Images', about: 'Make and edit pictures' },
  { name: 'Video', about: 'Make and edit clips' },
  { name: '3D', about: 'Turn a picture into a 3D model' },
  { name: 'Music', about: 'Compose songs' },
  { name: 'Web search', about: 'Find things online' },
  { name: 'Web pages', about: 'Read a page' },
  { name: 'Decisions', about: 'Score, sort and check things' },
  { name: 'Files', about: 'Send files in and get them back' },
]

const AGENT_STORAGE_KEY = 'spark-ai-hub-agent'

function savedAgent() {
  try {
    return localStorage.getItem(AGENT_STORAGE_KEY)
  } catch {
    return null
  }
}

function saveAgent(id) {
  try {
    localStorage.setItem(AGENT_STORAGE_KEY, id)
  } catch {
    /* private window: the pick just isn't remembered */
  }
}

// What /v1/models answers right now: the running LLMs, default (starred,
// else largest) first. Refetched whenever the running models or their stars
// change.
function useServedModels(runningKey) {
  const [served, setServed] = useState(null)
  useEffect(() => {
    let alive = true
    fetch('/v1/models')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => alive && setServed(d?.data || []))
      .catch(() => alive && setServed([]))
    return () => { alive = false }
  }, [runningKey])
  return served
}

function useConnectInfo() {
  const [info, setInfo] = useState(null)
  useEffect(() => {
    let alive = true
    fetch('/api/system/connect')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => alive && setInfo(d))
      .catch(() => {})
    return () => { alive = false }
  }, [])
  return info
}

export default function Agents() {
  const recipes = useStore((s) => s.recipes)
  const authEnabled = useAuth((s) => s.authEnabled)
  const apiKey = useApiKey()
  const info = useConnectInfo()

  const models = useMemo(() => recipes.filter(isAgentModel), [recipes])
  const media = useMemo(() => recipes.filter(isMediaModel), [recipes])

  const runningKey = models
    .filter((r) => r.running || r.starting)
    .map((r) => `${r.slug}:${r.ready ? 1 : 0}${r.favorite ? ':star' : ''}`)
    .sort()
    .join(',')
  const served = useServedModels(runningKey)
  const starting = models.filter((r) => r.starting || (r.running && !r.ready))

  // The key the snippets carry. Copy hands over the real one; the screen
  // shows it masked behind a Show.
  const key = apiKey || (authEnabled ? 'YOUR_HUB_API_KEY' : 'not-needed')
  const modelId = served?.[0]?.id || 'default'

  const tools = media.filter((r) => r.running || r.starting)

  return (
    <Page>
      <PageHead title="Agent integrations" about="Connect Claude Code, Codex and others to the model you launched." />
      <ServingPanel served={served} starting={starting} recipes={recipes} />

      {/* Two things, each whole on the page: the agents that think with the
          model above, and the tools, which any agent can be given. */}
      <AgentsSection info={info} apiKey={apiKey} keyValue={key} modelId={modelId} hasModel={Boolean(served?.length)} />
      <ToolsSection info={info} apiKey={apiKey} keyValue={key} running={tools} />
    </Page>
  )
}

/* ─── Serving now ─── */

function ServingPanel({ served, starting, recipes }) {
  const bySlug = useMemo(() => new Map(recipes.map((r) => [r.slug, r])), [recipes])
  const live = served || []
  const liveSlugs = new Set(live.map((m) => m.recipe))
  const pending = starting.filter((r) => !liveSlugs.has(r.slug))

  return (
    <div className="rounded-2xl border border-outline-dim bg-surface p-4">
      <div className="mb-3 flex items-center gap-2">
        <span className="relative flex h-2.5 w-2.5">
          {live.length > 0 && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-primary opacity-60" />}
          <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${live.length > 0 ? 'bg-primary' : 'bg-text-dim'}`} />
        </span>
        <h2 className="m-0 font-display text-lg font-bold tracking-tight text-text">Ready for agents</h2>
        <code className="hidden rounded-md bg-surface-high px-2 py-0.5 font-mono text-[11px] text-text-muted sm:block">/v1</code>
        {live.length + pending.length > 0 && <Link to="/models?kind=llm" className="btn btn-sm btn-quiet ml-auto">Change model</Link>}
      </div>

      {served === null ? (
        <p className="m-0 py-6 text-center text-sm text-text-dim">Asking the Hub…</p>
      ) : live.length === 0 && pending.length === 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed border-outline px-4 py-4">
          <p className="m-0 min-w-0 text-sm text-text-muted">No LLM is running. Launch one and your connected agents use it.</p>
          <Link to="/models?kind=llm" className="btn btn-primary">Choose an LLM</Link>
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {live.map((m, i) => (
            <ServedRow key={m.id} model={m} recipe={bySlug.get(m.recipe)} isDefault={i === 0} />
          ))}
          {pending.map((r) => (
            <ServedRow key={r.slug} recipe={r} pending />
          ))}
          <p className="m-0 mt-1 text-[11px] leading-5 text-text-dim">
            {live.length > 1
              ? 'A request goes to the model it names. Anything else goes to the default: the starred one, else the largest.'
              : 'Requests go here whatever model they name. Launch more and they run side by side when they fit.'}
          </p>
        </div>
      )}

    </div>
  )
}

const CAPABILITY_LABEL = { tools: 'Tools', vision: 'Vision', thinking: 'Thinking', video: 'Video' }

function ServedRow({ model, recipe, isDefault = false, pending = false }) {
  const selectRecipe = useStore((s) => s.selectRecipe)
  const logoUrl = useThemedLogo(recipe?.logo)
  const [logoFailed, setLogoFailed] = useState(false)
  const caps = (model?.capabilities || []).filter((c) => CAPABILITY_LABEL[c])
  const meta = [
    recipe?.params_b != null && formatParams(recipe),
    recipe && speedLabel(recipe),
    model?.max_model_len && `${formatContext(model.max_model_len)} ctx`,
  ].filter(Boolean)

  return (
    <button
      type="button"
      onClick={() => recipe && selectRecipe(recipe.slug)}
      className={`flex w-full cursor-pointer items-center gap-3 rounded-xl border bg-surface-high/60 px-3 py-2.5 text-left transition-colors hover:border-text-dim ${
        isDefault ? 'border-primary/40' : 'border-outline-dim'
      }`}
    >
      {logoUrl && !logoFailed ? (
        <img src={logoUrl} alt="" onError={() => setLogoFailed(true)} className="h-8 w-8 shrink-0 rounded-lg bg-surface p-1 object-contain" />
      ) : (
        <span className="h-8 w-8 shrink-0 rounded-lg bg-surface" />
      )}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          {recipe?.favorite && <span className="shrink-0 text-sm leading-none text-fav">★</span>}
          <span className="min-w-0 text-sm font-semibold leading-snug text-text">{recipe?.name || model?.id}</span>
          {isDefault && (
            <span className="shrink-0 rounded bg-primary px-1.5 py-0.5 font-label text-[9px] font-bold uppercase tracking-wide text-primary-on">
              Default
            </span>
          )}
          {pending && (
            <span className="shrink-0 rounded bg-warning/15 px-1.5 py-0.5 font-label text-[9px] font-bold uppercase tracking-wide text-warning">
              Starting
            </span>
          )}
        </div>
        <div className="mt-0.5 break-all font-mono text-[11px] text-text-dim">{model?.id || recipe?.slug}</div>
      </div>
      <div className="hidden shrink-0 flex-col items-end gap-1 sm:flex">
        {meta.length > 0 && <span className="font-label text-[10px] tabular-nums text-text-muted">{meta.join(' · ')}</span>}
        {caps.length > 0 && (
          <span className="flex gap-1">
            {caps.map((c) => (
              <span key={c} className="rounded-full bg-surface px-1.5 py-0.5 font-label text-[9px] text-text-muted">
                {CAPABILITY_LABEL[c]}
              </span>
            ))}
          </span>
        )}
      </div>
    </button>
  )
}

/* ─── Agents ─── */

// Which agent, answered by picking its logo, then numbered steps for that one
// and nothing else. Every tile is an app by its own name; one that is not
// listed is set up by hand, at the end of the list.

const OTHER = { id: 'other', name: 'Any other app' }
const OTHER_TOOLS = { id: 'mcp', name: 'Any other app' }

// Agents that are apps of this Hub: nothing to install on your computer, the
// app's recipe already wires itself to /v1 and /mcp when it launches. They
// stay in the Store too; this is the same recipe, reached from here.
const HUB_APPS = [{ id: 'openwebui', name: 'Open WebUI', kind: 'Hub', slug: 'ollama-openwebui' }]

function AgentsSection({ info, apiKey, keyValue, modelId, hasModel }) {
  const agents = info?.agents || []
  const [picked, setPicked] = useState(savedAgent)
  const choice = [...HUB_APPS, ...agents, OTHER].find((x) => x.id === picked)
    || agents.find((a) => a.id === 'claude') || agents[0]
  return (
    <PickApp
      title="Agents"
      about="They think with the model running on this Spark."
      loading={!info}
      groups={[
        { label: 'In the terminal', agents: agents.filter((a) => a.kind !== 'Desktop') },
        { label: 'Desktop apps', agents: agents.filter((a) => a.kind === 'Desktop') },
        { label: 'On this Spark', agents: HUB_APPS },
      ]}
      other={OTHER}
      selected={choice?.id}
      onPick={(id) => { setPicked(id); saveAgent(id) }}
    >
      {choice === OTHER ? (
        <OtherAppSteps info={info} apiKey={apiKey} keyValue={keyValue} modelId={modelId} hasModel={hasModel} />
      ) : choice?.kind === 'Hub' ? (
        <HubAppSteps agent={choice} />
      ) : choice ? (
        <SahSteps agent={choice} info={info} apiKey={apiKey} />
      ) : null}
    </PickApp>
  )
}

/* ─── Tools ─── */

// What an agent can do here, in plain words, then the apps that can be given
// those tools while they keep thinking with a model of their own.
function ToolsSection({ info, apiKey, keyValue, running }) {
  const selectRecipe = useStore((s) => s.selectRecipe)
  const [picked, setPicked] = useState(TOOL_APPS[0].id)
  const choice = [...TOOL_APPS, OTHER_TOOLS].find((x) => x.id === picked)
  const steps = { info, apiKey, keyValue }
  return (
    <PickApp
      title="Tools"
      about="What an agent can do on this Spark, besides thinking."
      top={(
        <>
          <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
            {TOOLS.map((x) => (
              <div key={x.name} className="rounded-2xl border border-outline-dim bg-surface px-4 py-3">
                <div className="text-sm font-semibold text-text">{x.name}</div>
                <div className="mt-0.5 text-xs leading-5 text-text-muted">{x.about}</div>
              </div>
            ))}
          </div>
          {running.length > 0 && (
            <div className="mt-3 flex flex-wrap items-center gap-1.5">
              <span className="mr-1 text-xs text-text-dim">Running for them now:</span>
              {running.map((r) => (
                <button key={r.slug} type="button" onClick={() => selectRecipe(r.slug)}
                  className="flex cursor-pointer items-center gap-1.5 rounded-full border border-outline-dim bg-surface-high/60 px-2.5 py-1 text-[11px] font-semibold text-text-muted transition-colors hover:border-text-dim hover:text-text">
                  <span className={`h-1.5 w-1.5 rounded-full ${r.running && r.ready ? 'bg-primary' : 'bg-warning animate-pulse'}`} />
                  {r.name}
                </button>
              ))}
            </div>
          )}
        </>
      )}
      loading={!info}
      groups={[{ label: 'Give them to an app, whatever model it uses', agents: TOOL_APPS }]}
      other={OTHER_TOOLS}
      selected={choice.id}
      onPick={setPicked}
    >
      {choice === OTHER_TOOLS ? <OtherToolsSteps {...steps} /> : <ToolAppSteps key={choice.id} app={choice} {...steps} />}
    </PickApp>
  )
}

// A titled section: logo tiles on one side, the steps of the picked one
// (`children`) on the other, below the tiles on a phone.
function PickApp({ title, about, top, loading, groups, other, selected, onPick, children }) {
  const stepsRef = useRef(null)
  const pick = (id) => {
    onPick(id)
    // Stacked layout: the steps are below the tiles, so bring them into view.
    if (window.matchMedia('(max-width: 1023px)').matches) {
      requestAnimationFrame(() => stepsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
    }
  }
  return (
    <section>
      <h2 className="m-0 font-display text-xl font-bold tracking-tight text-text">{title}</h2>
      <p className="m-0 mt-1 text-sm text-text-muted">{about}</p>
      {top && <div className="mt-4">{top}</div>}
      {loading ? (
        <p className="m-0 mt-6 text-sm text-text-dim">Loading…</p>
      ) : (
        <div className="mt-5 grid grid-cols-1 items-start gap-6 lg:grid-cols-2">
          <div className="flex flex-col gap-5">
            {groups.filter((g) => g.agents.length > 0).map((g) => (
              <TileGroup key={g.label} {...g} selected={selected} onPick={pick} />
            ))}
            <button type="button" onClick={() => pick(other.id)} aria-pressed={selected === other.id}
              className={`flex cursor-pointer items-center gap-3 rounded-2xl border px-4 py-3 text-left transition-all ${pickedLook(selected === other.id)}`}>
              <AgentLogo agent={other} size={36} />
              <span>
                <span className="block text-sm font-semibold text-text">{other.name}</span>
                <span className="block text-xs text-text-muted">Set it up by hand</span>
              </span>
            </button>
          </div>
          <div ref={stepsRef} className="scroll-mt-4 lg:sticky lg:top-4">{children}</div>
        </div>
      )}
    </section>
  )
}

const pickedLook = (on) => (on
  ? 'border-primary bg-primary/10 ring-2 ring-primary/40'
  : 'border-outline-dim bg-surface hover:border-text-dim hover:bg-surface-high')

function TileGroup({ label, agents, selected, onPick }) {
  return (
    <div>
      <div className="mb-2 text-sm font-semibold text-text-muted">{label}</div>
      <div className="grid grid-cols-3 gap-2 sm:grid-cols-4 xl:grid-cols-5">
        {agents.map((a) => (
          <button
            key={a.id}
            type="button"
            onClick={() => onPick(a.id)}
            aria-pressed={selected === a.id}
            className={`flex h-[96px] cursor-pointer flex-col items-center justify-center gap-2 rounded-2xl border px-2 text-center transition-all ${pickedLook(selected === a.id)}`}
          >
            <AgentLogo agent={a} size={36} />
            <span className={`line-clamp-2 text-[12px] font-semibold leading-tight ${selected === a.id ? 'text-text' : 'text-text-muted'}`}>
              {a.name}
            </span>
          </button>
        ))}
      </div>
    </div>
  )
}

function StepsCard({ agent, title, children }) {
  return (
    <div className="rounded-2xl border border-outline-dim bg-surface p-5 sm:p-6">
      <div className="mb-6 flex items-center gap-3">
        <AgentLogo agent={agent} size={44} />
        <h3 className="m-0 font-display text-xl font-bold tracking-tight text-text">{title}</h3>
      </div>
      <ol className="m-0 flex list-none flex-col gap-6 p-0">{children}</ol>
    </div>
  )
}

function BigStep({ n, title, sub, children }) {
  const done = n === '✓'
  return (
    <li className="flex gap-4">
      <span
        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full font-display text-sm font-bold ${
          done ? 'bg-primary text-primary-on' : 'bg-primary/15 text-primary ring-1 ring-primary/40'
        }`}
      >
        {n}
      </span>
      <div className="min-w-0 flex-1 pt-0.5">
        <div className="text-base font-semibold text-text">{title}</div>
        {sub && <p className="m-0 mt-0.5 text-sm leading-6 text-text-muted">{sub}</p>}
        {children && <div className="mt-3">{children}</div>}
      </div>
    </li>
  )
}

function SahSteps({ agent, info, apiKey }) {
  const isDesktop = agent.kind === 'Desktop'
  const installOnly = agent.command.endsWith('--install')
  return (
    <StepsCard agent={agent} title={`Use ${agent.name} with this Spark`}>
      <BigStep n="1" title="Install sah on your computer" sub="Only once per computer. sah is the small helper that connects your agents to this Spark.">
        <CopyCode text={info.commands.install} secret={apiKey} large />
        <p className="m-0 mt-2 text-xs leading-5 text-text-dim">
          It includes your personal key, so run it only on your own computers.
        </p>
        <details className="group mt-2">
          <summary className="cursor-pointer list-none text-xs font-semibold text-text-dim hover:text-text">
            <span className="inline-block transition-transform group-open:rotate-90">›</span>{' '}
            Already have sah? Point it at this Spark instead
          </summary>
          <div className="mt-2 flex flex-col gap-2">
            <CopyCode text={info.commands.set_hub} />
            {info.commands.set_key && <CopyCode text={info.commands.set_key} secret={apiKey} />}
          </div>
        </details>
      </BigStep>

      <BigStep
        n="2"
        title={installOnly ? `Connect ${agent.name}` : `Start ${agent.name}`}
        sub={installOnly
          ? `Run this once, then quit and reopen ${agent.name}.`
          : `Run this whenever you want to use ${agent.name}${isDesktop && !agent.command.endsWith(' .') ? '' : ' — in any folder you want it to work in'}.`}
      >
        <CopyCode text={agent.command} large />
      </BigStep>

      <BigStep
        n="✓"
        title="That's it"
        sub={`${agent.name} now runs on the models of this Spark. Every running model shows up in ${agent.name}'s own model menu, the largest first.`}
      >
        {agent.tools != null && (
          <p className="m-0 mb-2 text-sm leading-6 text-text-muted">
            {agent.tools
              ? <><b className="text-text">Tools included:</b> it can use everything under Tools, below.</>
              : <><b className="text-text">Tools not included:</b> add them with “Any other app” under Tools, below.</>}
          </p>
        )}
        <p className="m-0 text-xs leading-5 text-text-dim">{agentNote(agent)}</p>
      </BigStep>
    </StepsCard>
  )
}

// A Hub app: install and launch it here, like from the Store, and it comes
// up already connected. Each step turns into a check once it is done.
function HubAppSteps({ agent }) {
  const recipe = useStore((s) => s.recipes.find((r) => r.slug === agent.slug))
  const building = useStore((s) => !!s.installing[agent.slug])
  const installRecipe = useStore((s) => s.installRecipe)
  const requestLaunch = useStore((s) => s.requestLaunch)
  if (!recipe) return null
  const installed = recipe.installed && !building
  const up = recipe.running && recipe.ready
  return (
    <StepsCard agent={agent} title={`Use ${agent.name} with this Spark`}>
      <BigStep
        n={installed ? '✓' : '1'}
        title={`Install ${agent.name}`}
        sub={installed ? 'Installed.' : 'Only once. It runs here on the Spark, so there is nothing to put on your computer.'}
      >
        {!installed && (
          <button type="button" className="btn btn-primary" disabled={building} onClick={() => installRecipe(agent.slug)}>
            {building ? 'Installing…' : 'Install'}
          </button>
        )}
      </BigStep>
      <BigStep
        n={up ? '✓' : '2'}
        title={up ? `${agent.name} is running` : `Launch ${agent.name}`}
        sub={up ? 'Open it in your browser.' : 'It starts already connected to this Spark.'}
      >
        {up ? (
          <a href={openUrl(recipe)} target="_blank" rel="noopener noreferrer" className="btn btn-primary no-underline">
            Open {agent.name} ↗
          </a>
        ) : (
          <button type="button" className="btn btn-primary" disabled={!installed || recipe.starting || recipe.running} onClick={() => requestLaunch(agent.slug)}>
            {recipe.starting || recipe.running ? 'Starting…' : 'Launch'}
          </button>
        )}
      </BigStep>
      <BigStep
        n="✓"
        title="That's it"
        sub={`Every running model shows up in ${agent.name}'s model menu, for everyone who signs in to it, with this Spark's image, video, music and web search tools switched on.`}
      />
    </StepsCard>
  )
}

function agentNote(agent) {
  const restore = `sah ${agent.id} --restore`
  if (agent.command.endsWith('--install') || agent.writes_config) {
    return `sah adds this Spark to ${agent.name}'s settings; ${restore} takes it back out.`
  }
  return `Nothing in ${agent.name}'s own settings is changed: quit it and it is back to normal.`
}

// Each vendor's own mark, from its own site (public/logos/agents/), or the
// lab's logo the Hub already ships. `fill`: the icon carries its own
// background and takes the whole chip; otherwise it sits padded on white.
const AGENT_LOGOS = {
  codex: { src: '/logos/openai.png' },
  chatgpt: { src: '/logos/openai.png' },
  qwen: { src: '/logos/qwen.png' },
  dsh: { src: '/logos/deepseek.png' },
  muse: { src: '/logos/meta.png' },
  pool: { src: '/logos/poolside.png' },
  hermes: { src: '/logos/agents/hermes.png', fill: true },
  'hermes-desktop': { src: '/logos/agents/hermes.png', fill: true },
  openclaw: { src: '/logos/agents/openclaw.png' },
  opencode: { src: '/logos/agents/opencode.png', fill: true },
  'opencode-desktop': { src: '/logos/agents/opencode.png', fill: true },
  omp: { src: '/logos/agents/omp.png', fill: true },
  cline: { src: '/logos/agents/cline.png' },
  droid: { src: '/logos/agents/droid.png', fill: true },
  pi: { src: '/logos/agents/pi.png' },
  kimi: { src: '/logos/agents/kimi.png', fill: true },
  vscode: { src: '/logos/agents/vscode.png' },
  zed: { src: '/logos/agents/zed.png', fill: true },
  cursor: { src: '/logos/agents/cursor.png', fill: true },
  lmstudio: { src: '/logos/agents/lmstudio.png', fill: true },
  goose: { src: '/logos/agents/goose.png', fill: true },
  openwebui: { src: '/logos/openwebui.png', fill: true },
}

function AgentLogo({ agent, size = 20 }) {
  const box = { width: size, height: size }
  const inner = { width: Math.round(size * 0.66), height: Math.round(size * 0.66) }
  const shell = `flex shrink-0 items-center justify-center overflow-hidden ${size >= 32 ? 'rounded-xl' : 'rounded-md'}`
  if (agent === OTHER || agent === OTHER_TOOLS) {
    return (
      <span className={`${shell} bg-surface-highest text-text-muted`} style={box}>
        <PlugIcon style={inner} />
      </span>
    )
  }
  const id = agent.logo || agent.id
  if (id.startsWith('claude')) {
    return <span className={`${shell} bg-white`} style={box}><ClaudeMark style={inner} className="text-[#D97757]" /></span>
  }
  if (id === 'copilot') {
    return <span className={`${shell} bg-white`} style={box}><GitHubMark style={inner} className="text-[#1F2328]" /></span>
  }
  const logo = AGENT_LOGOS[id]
  if (logo?.fill) {
    return <span className={shell} style={box}><img src={logo.src} alt="" className="h-full w-full object-cover" /></span>
  }
  if (logo) {
    return <span className={`${shell} bg-white`} style={box}><img src={logo.src} alt="" style={inner} className="object-contain" /></span>
  }
  // A client sah gains later shows its initial until its mark is added.
  return (
    <span className={`${shell} bg-surface-highest font-display font-bold text-text`} style={{ ...box, fontSize: size * 0.45 }}>
      {agent.name[0]}
    </span>
  )
}

/* ─── Way 2: plain OpenAI / Anthropic settings ─── */

const SNIPPETS = [
  {
    id: 'curl',
    label: 'curl',
    body: ({ base, key, model }) => `curl ${base}/v1/chat/completions \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "${model}",
    "messages": [{"role": "user", "content": "Hello from my agent"}]
  }'`,
  },
  {
    id: 'python',
    label: 'Python',
    body: ({ base, key, model }) => `from openai import OpenAI

client = OpenAI(base_url="${base}/v1", api_key="${key}")
reply = client.chat.completions.create(
    model="${model}",
    messages=[{"role": "user", "content": "Hello from my agent"}],
)
print(reply.choices[0].message.content)`,
  },
  {
    id: 'env',
    label: 'Env vars',
    body: ({ base, key }) => `# OpenAI-compatible clients
export OPENAI_BASE_URL=${base}/v1
export OPENAI_API_KEY=${key}

# Anthropic-compatible clients (Messages API)
export ANTHROPIC_BASE_URL=${base}
export ANTHROPIC_AUTH_TOKEN=${key}`,
  },
]

const mcpJson = ({ base, key }) => `{
  "mcpServers": {
    "sah": {
      "type": "http",
      "url": "${base}/mcp",
      "headers": { "Authorization": "Bearer ${key}" }
    }
  }
}`

// Where this Spark can be reached. The page's own origin first: it is the one
// address known to work from where you are sitting. The others are what the
// Spark answers on besides.
function useAddresses(info) {
  const origin = hubOrigin()
  const addresses = useMemo(() => {
    const out = [{ url: origin, label: 'This page', note: 'The address you opened the Hub on.' }]
    for (const c of info?.candidates || []) {
      if (out.some((a) => a.url === c.url)) continue
      out.push({ url: c.url, label: KIND_LABEL[c.kind] || c.kind, note: c.note })
    }
    return out
  }, [info, origin])
  const [base, setBase] = useState(origin)
  return [addresses, addresses.find((a) => a.url === base) || addresses[0], setBase]
}

function AddressPicker({ addresses, address, onPick }) {
  if (addresses.length < 2) return null
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <span className="text-xs text-text-dim">Using it from somewhere else? Address:</span>
      <div className="flex flex-wrap gap-1 rounded-xl border border-outline-dim bg-surface-high p-0.5">
        {addresses.map((a) => (
          <button
            key={a.url}
            type="button"
            onClick={() => onPick(a.url)}
            title={a.note}
            className={`cursor-pointer rounded-lg px-2.5 py-1 text-[11px] font-semibold transition-all ${
              address.url === a.url ? 'bg-primary text-primary-on' : 'bg-transparent text-text-muted hover:text-text'
            }`}
          >
            {a.label}
          </button>
        ))}
      </div>
    </div>
  )
}

// One-click installs for the MCP clients that take one. Every link is the
// app's own URL scheme, so the config -- key included -- goes straight from
// this page to the app on this computer. The https "redirect" variants some of
// them also offer (vscode.dev, cursor.com) would carry the key through a third
// party's server, so they are not used.
//   Cursor     cursor.com/docs/mcp/install-links   base64 of the bare server object
//   VS Code    VS Code MCP developer guide          URL-encoded JSON with name + type
//   LM Studio  lmstudio.ai/docs/app/mcp/deeplink    base64 of the bare server object
//   Goose      block/goose deeplink.ts              url + header=KEY=VALUE params
const b64 = (obj) => encodeURIComponent(btoa(JSON.stringify(obj)))
const TOOL_APPS = [
  {
    id: 'mcp-cursor',
    logo: 'cursor',
    name: 'Cursor',
    link: ({ url, key }) => `cursor://anysphere.cursor-deeplink/mcp/install?name=sah&config=${
      b64({ url, headers: { Authorization: `Bearer ${key}` } })}`,
  },
  {
    id: 'mcp-vscode',
    logo: 'vscode',
    name: 'VS Code',
    link: ({ url, key }) => `vscode:mcp/install?${encodeURIComponent(JSON.stringify({
      name: 'sah', type: 'http', url, headers: { Authorization: `Bearer ${key}` },
    }))}`,
  },
  {
    id: 'mcp-lmstudio',
    logo: 'lmstudio',
    name: 'LM Studio',
    link: ({ url, key }) => `lmstudio://add_mcp?name=sah&config=${
      b64({ url, headers: { Authorization: `Bearer ${key}` } })}`,
  },
  {
    id: 'mcp-goose',
    logo: 'goose',
    name: 'Goose',
    link: ({ url, key }) => `goose://extension?name=${encodeURIComponent('Spark AI Hub')}`
      + `&url=${encodeURIComponent(url)}&timeout=900`
      + `&header=${encodeURIComponent(`Authorization=Bearer ${key}`)}`,
  },
  { id: 'mcp-claude', logo: 'claude', name: 'Claude' },
]

// Claude's connectors are called from Anthropic's cloud, so its link only works
// with an address the internet can reach over HTTPS -- the Hub's tunnel, when
// the page was opened through it. The link carries only the name and URL and
// no key: Claude signs in through the Hub's OAuth (routers/oauth.py), and the
// person approves it on the Hub's "Allow Claude?" page.
function claudeConnectorLink(url) {
  return 'https://claude.ai/customize/connectors?modal=add-custom-connector'
    + `&connectorName=${encodeURIComponent('Spark AI Hub')}&connectorUrl=${encodeURIComponent(url)}`
}

function ToolAppSteps({ app, info, apiKey, keyValue }) {
  const [addresses, address, setBase] = useAddresses(info)
  const [opened, setOpened] = useState(false)
  if (!app.link) return <ClaudeToolsSteps app={app} info={info} />

  const open = () => {
    setOpened(true)
    // Navigated from code rather than an <a href>, so the key-bearing link
    // never shows in the browser's status bar.
    window.location.assign(app.link({ url: `${address.url}/mcp`, key: keyValue }))
  }

  return (
    <StepsCard agent={app} title={`Add this Spark's tools to ${app.name}`}>
      <BigStep n="1" title={`Open ${app.name} from here`} sub="Everything is filled in, your key included.">
        <button type="button" onClick={open} className="btn btn-primary">Add to {app.name}</button>
        <AddressPicker addresses={addresses} address={address} onPick={setBase} />
        <details className="group mt-3" open={opened}>
          <summary className="cursor-pointer list-none text-xs font-semibold text-text-dim hover:text-text">
            <span className="inline-block transition-transform group-open:rotate-90">›</span>{' '}
            Nothing happened? Add it by hand
          </summary>
          <p className="m-0 mt-2 text-xs leading-5 text-text-dim">
            {app.name} isn't installed on this computer, or it is too old for one-click installs.
          </p>
          <div className="mt-3"><ToolSettings address={address} apiKey={apiKey} keyValue={keyValue} json /></div>
        </details>
      </BigStep>
      <BigStep n="2" title={`Accept it in ${app.name}`} sub="It asks before adding the tools." />
      <ToolsReady name={app.name} />
    </StepsCard>
  )
}

function ClaudeToolsSteps({ app, info }) {
  const publicUrl = info?.external_origin && window.location.protocol === 'https:' ? `${hubOrigin()}/mcp` : null
  return (
    <StepsCard agent={app} title="Add this Spark's tools to Claude">
      <BigStep
        n="1"
        title="Open Claude's connectors"
        sub={publicUrl
          ? 'The name and address are filled in. Keep the rest as it is and click Add.'
          : "Claude connects from the internet, so it can't reach this address. Open this page at the Hub's public HTTPS address to add it."}
      >
        <button type="button" disabled={!publicUrl} className="btn btn-primary"
          onClick={() => window.open(claudeConnectorLink(publicUrl), '_blank', 'noopener')}>
          Add to Claude
        </button>
      </BigStep>
      <BigStep n="2" title="Click Connect, then Allow" sub="Claude opens this Hub: sign in if asked. There is no key to paste." />
      <ToolsReady name="Claude" note="It works in Claude Desktop too, on the same account." />
    </StepsCard>
  )
}

function OtherToolsSteps({ info, apiKey, keyValue }) {
  const [addresses, address, setBase] = useAddresses(info)
  return (
    <StepsCard agent={OTHER_TOOLS} title="Add this Spark's tools to any app">
      <BigStep n="1" title="Open your app's MCP settings" sub="Look for “MCP servers”, “Connectors” or “Tools”." />
      <BigStep n="2" title="Paste these settings">
        <ToolSettings address={address} apiKey={apiKey} keyValue={keyValue} json />
        <AddressPicker addresses={addresses} address={address} onPick={setBase} />
      </BigStep>
      <ToolsReady name="Your app" note="Give tool calls at least 900 seconds: a video takes minutes." />
    </StepsCard>
  )
}

// The Hub's MCP server, as an app's own settings ask for it.
function ToolSettings({ address, apiKey, keyValue, json = false }) {
  return (
    <>
      <div className="overflow-hidden rounded-xl border border-outline-dim">
        <SettingRow label="URL" value={`${address.url}/mcp`} />
        <SettingRow label="Header" value={`Authorization: Bearer ${keyValue}`} secret={apiKey} />
        <SettingRow label="Transport" value="Streamable HTTP" />
      </div>
      {json && (
        <>
          <div className="mt-4 mb-2 text-xs font-semibold text-text-muted">Or paste it as JSON</div>
          <CopyCode text={mcpJson({ base: address.url, key: keyValue })} secret={apiKey} multiline />
        </>
      )}
    </>
  )
}

function ToolsReady({ name, note }) {
  return (
    <BigStep n="✓" title="That's it" sub={`${name} can now use every tool above.`}>
      {note && <p className="m-0 text-xs leading-5 text-text-dim">{note}</p>}
    </BigStep>
  )
}

function OtherAppSteps({ info, apiKey, keyValue, modelId, hasModel }) {
  const [addresses, address, setBase] = useAddresses(info)
  const [snippetId, setSnippetId] = useState('curl')
  const snippet = SNIPPETS.find((s) => s.id === snippetId)
  const values = { base: address.url, key: keyValue, model: modelId }

  return (
    <StepsCard agent={OTHER} title="Use any other app with this Spark">
      <BigStep
        n="1"
        title="Open your app's model settings"
        sub="Look for “OpenAI-compatible”, “Custom provider” or “Base URL”. No installer needed."
      />

      <BigStep n="2" title="Paste these three settings">
        <div className="overflow-hidden rounded-xl border border-outline-dim">
          <SettingRow label="Base URL" value={`${address.url}/v1`} />
          <SettingRow label="API key" value={keyValue} secret={apiKey} />
          <SettingRow
            label="Model"
            value={modelId}
            hint={hasModel ? 'The model running now.' : 'Any name works: the Hub uses the largest model running.'}
          />
        </div>
        <AddressPicker addresses={addresses} address={address} onPick={setBase} />
      </BigStep>

      <BigStep n="✓" title="That's it" sub="The app now thinks with the model running on this Spark. To give it the tools too, add them under Tools, below.">
        <details className="group">
          <summary className="cursor-pointer list-none text-xs font-semibold text-text-dim hover:text-text">
            <span className="inline-block transition-transform group-open:rotate-90">›</span>{' '}
            More: Anthropic apps and code examples
          </summary>
          <div className="mt-3 overflow-hidden rounded-xl border border-outline-dim">
            <SettingRow label="Anthropic" value={address.url} hint="Base URL for apps that speak Anthropic's Messages API." />
          </div>
          <div className="mt-3 mb-2 flex flex-wrap gap-1">
            {SNIPPETS.map((s) => (
              <button
                key={s.id}
                type="button"
                onClick={() => setSnippetId(s.id)}
                className={`cursor-pointer rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition-all ${
                  snippetId === s.id
                    ? 'border-text-dim bg-surface-highest text-text'
                    : 'border-transparent bg-transparent text-text-dim hover:text-text'
                }`}
              >
                {s.label}
              </button>
            ))}
          </div>
          <CopyCode text={snippet.body(values)} secret={apiKey} multiline />
        </details>
      </BigStep>
    </StepsCard>
  )
}

function SettingRow({ label, value, secret, hint }) {
  return (
    <div className="flex items-start gap-3 border-b border-outline-dim bg-surface-high/40 px-3 py-3 last:border-b-0">
      <span className="w-20 shrink-0 pt-1 text-xs font-semibold text-text-muted">{label}</span>
      <div className="min-w-0 flex-1">
        <CopyCode text={value} secret={secret} bare />
        {hint && <p className="m-0 mt-1 text-xs leading-5 text-text-dim">{hint}</p>}
      </div>
    </div>
  )
}

// Copy-to-clipboard code with the viewer's key masked on screen. Copy always
// takes the real text; if the clipboard is unavailable the text is revealed
// and selected so Ctrl/Cmd+C hands over the working value, not the dots.
function CopyCode({ text, secret, multiline = false, bare = false, large = false }) {
  const [state, setState] = useState('idle') // idle | copied | failed
  const [shown, setShown] = useState(false)
  const codeRef = useRef(null)
  const carries = hasSecret(text, secret)
  const display = maskIn(text, secret, shown)

  const copy = async () => {
    if (await copyText(text)) {
      setState('copied')
      setTimeout(() => setState('idle'), 1500)
      return
    }
    setShown(true)
    const el = codeRef.current
    if (el) {
      const range = document.createRange()
      range.selectNodeContents(el)
      const sel = window.getSelection()
      sel.removeAllRanges()
      sel.addRange(range)
    }
    setState('failed')
    setTimeout(() => setState('idle'), 3000)
  }

  const label = state === 'copied' ? 'Copied' : state === 'failed' ? '⌘/Ctrl+C' : 'Copy'
  const small = 'shrink-0 cursor-pointer rounded-lg border px-2 py-1 font-label text-[10px] font-semibold transition-colors'

  if (bare) {
    return (
      <div className="flex items-center gap-1.5">
        <code ref={codeRef} className="min-w-0 flex-1 truncate font-mono text-[13px] text-text" title={shown || !carries ? text : undefined}>
          {display}
        </code>
        {carries && (
          <button onClick={() => setShown(!shown)} className={`${small} border-outline-dim bg-transparent text-text-dim hover:text-primary`}>
            {shown ? 'Hide' : 'Show'}
          </button>
        )}
        <button onClick={copy} className={`${small} border-outline-dim bg-surface text-text-muted hover:border-primary hover:text-primary`}>
          {label}
        </button>
      </div>
    )
  }

  return (
    <div className={`relative rounded-xl border border-outline-dim bg-surface-low ${multiline ? 'flex flex-col-reverse sm:block' : 'flex items-center'}`}>
      <code
        ref={codeRef}
        className={`block min-w-0 flex-1 overflow-x-auto px-3 font-mono text-text ${large ? 'py-3.5 text-sm' : 'py-2.5 text-xs'} ${
          multiline ? 'whitespace-pre leading-5 sm:pr-28' : 'whitespace-nowrap'
        }`}
      >
        {display}
      </code>
      <div className={`flex shrink-0 gap-1.5 ${multiline ? 'justify-end border-b border-outline-dim px-2 py-1.5 sm:absolute sm:right-2 sm:top-2 sm:border-0 sm:p-0' : 'pr-2'}`}>
        {carries && (
          <button
            onClick={() => setShown(!shown)}
            title={shown ? 'Hide your API key' : 'Reveal your API key'}
            className={`${small} border-outline-dim bg-surface-low text-text-dim hover:text-primary`}
          >
            {shown ? 'Hide' : 'Show'}
          </button>
        )}
        <button onClick={copy} className={`${small} border-transparent bg-primary text-primary-on hover:opacity-90 ${large ? 'px-3 py-1.5 text-xs' : ''}`}>
          {label}
        </button>
      </div>
    </div>
  )
}

/* ─── Marks ─── */

export function AgentIcon({ className }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <rect x="4" y="7" width="16" height="12" rx="3" />
      <path d="M12 3v4" />
      <circle cx="12" cy="3" r="0.5" fill="currentColor" />
      <path d="M9 12v1.5M15 12v1.5" />
      <path d="M1.5 12v3M22.5 12v3" />
    </svg>
  )
}

function PlugIcon({ style }) {
  return (
    <svg style={style} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-label="Any app">
      <path d="M9 2v6M15 2v6" />
      <path d="M6 8h12v4a6 6 0 0 1-12 0z" />
      <path d="M12 18v4" />
    </svg>
  )
}

// Anthropic/Claude-style radial burst mark.
function ClaudeMark({ className, style }) {
  return (
    <svg className={className} style={style} viewBox="0 0 24 24" fill="currentColor" aria-label="Claude">
      <g transform="translate(12 12)">
        {[0, 45, 90, 135, 180, 225, 270, 315].map((deg) => (
          <rect key={deg} x="-1" y="-10" width="2" height="9" rx="1" transform={`rotate(${deg})`} />
        ))}
      </g>
    </svg>
  )
}

function GitHubMark({ className, style }) {
  return (
    <svg className={className} style={style} viewBox="0 0 24 24" fill="currentColor" aria-label="GitHub">
      <path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0 0 24 12c0-6.63-5.37-12-12-12z" />
    </svg>
  )
}
