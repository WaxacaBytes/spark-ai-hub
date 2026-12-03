import { create } from 'zustand'

// Only recipes that publish the same host port conflict here. Models share no
// port -- several run at once when they fit in memory, and the backend's
// launch plan names the ones to stop when they do not.
function conflictsWith(target, other) {
  // Proxied apps publish nothing to the host and are told apart by container
  // name, so their ui.port is an internal number -- 14 of them say 7860. Only
  // recipes that still publish a host port can contend for one.
  if (target.app_url || other.app_url) return false
  const port = target.ui?.port
  return port != null && other.ui?.port === port
}

// Set on the page at once, so the sign-in screen has the theme too.
const getInitialTheme = () => {
  const theme = localStorage.getItem('spark-ai-hub-theme') === 'light' ? 'light' : 'dark'
  document.documentElement.setAttribute('data-theme', theme)
  return theme
}

export const useStore = create((set, get) => ({
  recipes: [],
  metrics: null,
  buildLogs: {},
  installing: {},  // slug -> true
  updating: {},    // slug -> true
  removing: {},    // slug -> true
  purging: {},     // slug -> true
  _inFlight: {},  // slug -> { starting, running, ready, installed } overrides during transitions
  _ws: null,
  // Router navigate(), registered by App. Which recipe is open lives in the
  // URL (/app/:slug), not here — that's what makes Back and new tabs work.
  _navigate: null,
  containerLogs: {},
  // slug -> true when the last install attempt failed; used to keep build
  // logs visible (instead of flashing back to "Container not running") until
  // the user retries.
  lastInstallFailed: {},
  // When non-null, a global modal prompts for an HF token before the
  // pending action (`install` or `launch`) on the given slug proceeds.
  hfTokenRequest: null,
  // When non-null, a global modal explains that the recipe's weights are
  // behind a HuggingFace terms gate the token holder has not accepted yet:
  // { slug, action, repos: [{ repo_id, url }] }.
  hfAccessRequest: null,
  // When non-null, a global modal asks to stop what is already running
  // before launching: { slug, blockers: [slug] }.
  launchRequest: null,
  _logWs: null,
  theme: getInitialTheme(),

  toggleTheme: () => {
    const next = get().theme === 'dark' ? 'light' : 'dark'
    localStorage.setItem('spark-ai-hub-theme', next)
    document.documentElement.setAttribute('data-theme', next)
    set({ theme: next })
  },

  setRecipes: (recipes) => set({ recipes }),
  setMetrics: (metrics) => set({ metrics }),

  setNavigate: (navigate) => set({ _navigate: navigate }),

  selectRecipe: (slug) => {
    get()._navigate?.(`/app/${slug}`)
  },

  connectLogs: (slug) => {
    get().disconnectLogs()
    const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(`${wsProto}//${location.host}/ws/logs/${slug}`)
    set({
      _logWs: ws,
      containerLogs: { ...get().containerLogs, [slug]: [] },
    })

    ws.onmessage = (e) => {
      if (e.data === '[spark-ai-hub:ready]') {
        // Backend marked it ready; refetch so recipe.ready updates everywhere
        get().fetchRecipes()
        return
      }
      if (e.data.startsWith('[spark-ai-hub:error]')) {
        // The launch died and the backend already stopped the app. Refetch so
        // recipe.error lands on the card, and put the reason in the log panel
        // the user is looking at rather than only in the banner above it.
        const msg = e.data.slice('[spark-ai-hub:error]'.length).trim()
        get().fetchRecipes()
        set((s) => ({
          containerLogs: {
            ...s.containerLogs,
            [slug]: [...(s.containerLogs[slug] || []), `[spark-ai-hub] ${msg}`],
          },
        }))
        return
      }
      set((s) => {
        const prev = s.containerLogs[slug] || []
        const line = e.data
        // Detect progress lines (e.g. "50% Completed | 2/4", "Downloading: 45%")
        const isProgress = /\d+%/.test(line) && (/\|/.test(line) || /it\/s/.test(line) || /Completed/.test(line) || /Downloading/.test(line))
        if (isProgress) {
          // Find last progress line with same prefix (text before the percentage)
          const prefix = line.match(/^(.*?)\d+%/)?.[1] || ''
          const idx = prev.findLastIndex((l) => l.startsWith(prefix) && /\d+%/.test(l))
          if (idx >= 0) {
            const updated = [...prev]
            updated[idx] = line
            return { containerLogs: { ...s.containerLogs, [slug]: updated } }
          }
        }
        return { containerLogs: { ...s.containerLogs, [slug]: [...prev, line] } }
      })
    }

    ws.onerror = () => {
      console.warn('Container log WebSocket error')
    }

    ws.onclose = () => {
      set({ _logWs: null })
    }
  },

  resolveHfToken: async (token) => {
    const req = get().hfTokenRequest
    if (!req) return { ok: false, error: 'No pending request' }
    try {
      const res = await fetch('/api/system/hf-token', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: token.trim() }),
      })
      if (!res.ok) return { ok: false, error: 'Failed to save token' }
    } catch {
      return { ok: false, error: 'Failed to save token' }
    }
    set({ hfTokenRequest: null })
    if (req.action === 'install') {
      get().installRecipe(req.slug)
    } else if (req.action === 'launch') {
      get().requestLaunch(req.slug)
    }
    return { ok: true }
  },

  cancelHfToken: () => set({ hfTokenRequest: null }),

  // True when the stored token can actually download the recipe's gated repos.
  // A token opens a private repo; it does not open a terms gate — that needs
  // the account behind it to have accepted the repo's agreement on the web,
  // which nobody can do on the user's behalf. Returns false having raised the
  // modal, so callers stop where they would have started an hour-long build
  // that ends in a 403 on the weights stage.
  ensureHfAccess: async (slug, action) => {
    const recipe = get().recipes.find((r) => r.slug === slug)
    if (!recipe?.gated_repos?.length) return true
    try {
      const res = await fetch(`/api/system/hf-access/${slug}`)
      if (!res.ok) return true
      const { ok, account, repos } = await res.json()
      if (ok) return true
      // Every repo, accepted or not: the dialog ticks off each as it opens.
      set({ hfAccessRequest: { slug, action, account, repos } })
      return false
    } catch (e) {
      // Never let the pre-flight itself be what blocks an install.
      console.warn('HF access check failed, proceeding anyway:', e)
      return true
    }
  },

  // Re-run the check after the user has accepted the terms in the other tab,
  // and carry on into the action they originally asked for.
  recheckHfAccess: async () => {
    const req = get().hfAccessRequest
    if (!req) return { ok: false, error: 'No pending request' }
    try {
      const res = await fetch(`/api/system/hf-access/${req.slug}`)
      if (!res.ok) return { ok: false, error: 'Access check failed' }
      const { ok, account, repos } = await res.json()
      if (!ok) {
        set({ hfAccessRequest: { ...req, account: account ?? req.account, repos } })
        return { ok: false }
      }
    } catch {
      return { ok: false, error: 'Access check failed' }
    }
    set({ hfAccessRequest: null })
    if (req.action === 'install') {
      get().installRecipe(req.slug)
    } else if (req.action === 'launch') {
      get().launchOrSwap(req.slug)
    }
    return { ok: true }
  },

  cancelHfAccess: () => set({ hfAccessRequest: null }),


  disconnectLogs: () => {
    const ws = get()._logWs
    if (ws && ws.readyState <= 1) {
      ws.close()
    }
    set({ _logWs: null })
  },

  addBuildLine: (slug, line) => set((s) => {
    const prev = s.buildLogs[slug] || []

    // Docker layer progress: " <hash> Downloading/Extracting/..."
    const layerMatch = line.match(/^\s*([0-9a-f]{12})\s+(Downloading|Extracting|Verifying|Waiting|Pull complete|Already exists|Download complete|Pulling fs layer)/)
    if (layerMatch) {
      const idx = prev.findLastIndex((l) => l.includes(layerMatch[1]))
      if (idx >= 0) {
        const updated = [...prev]; updated[idx] = line
        return { buildLogs: { ...s.buildLogs, [slug]: updated } }
      }
    }

    // tqdm-style progress: "Fetching N files: X%|..." — replace last line with same prefix
    const tqdmMatch = line.match(/^(.+?:\s+)\d+%\|/)
    if (tqdmMatch) {
      const prefix = tqdmMatch[1]
      const idx = prev.findLastIndex((l) => l.startsWith(prefix) && /\d+%\|/.test(l))
      if (idx >= 0) {
        const updated = [...prev]; updated[idx] = line
        return { buildLogs: { ...s.buildLogs, [slug]: updated } }
      }
    }

    // [progress] lines — replace the last one
    if (line.startsWith('[progress]')) {
      const idx = prev.findLastIndex((l) => l.startsWith('[progress]'))
      if (idx >= 0) {
        const updated = [...prev]; updated[idx] = line
        return { buildLogs: { ...s.buildLogs, [slug]: updated } }
      }
    }

    return { buildLogs: { ...s.buildLogs, [slug]: [...prev, line] } }
  }),

  fetchRecipes: async () => {
    try {
      const res = await fetch(`/api/recipes?t=${Date.now()}`)
      if (!res.ok) return
      const fresh = await res.json()
      const inFlight = get()._inFlight
      const currentInstalling = get().installing

      // Sync installing state with the server:
      // - If server says installing but we lost frontend state (hard refresh): restore it.
      //   Don't try to reconnect the build WebSocket — build log data is gone after a
      //   daemon restart. The server's _pending_actions is the source of truth; we just
      //   show the spinner and wait for the next poll to clear it.
      // - If server says NOT installing but we still have it in the store: clear it.
      //   This handles both successful completion and failures detected after a restore.
      // Restore installing state after a hard refresh.
      // If server says installing but we lost frontend state: reconnect WebSocket.
      // If server says NOT installing but we have it in the store: clear it.
      const installingPatch = {}
      for (const r of fresh) {
        if (r.installing && !currentInstalling[r.slug]) {
          installingPatch[r.slug] = true
          // Reconnect build WebSocket — backend now streams docker logs as fallback
          const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:'
          const ws = new WebSocket(`${wsProto}//${location.host}/ws/build/${r.slug}`)
          const slug = r.slug
          ws.onmessage = (e) => {
            if (e.data === '[done]') {
              set((s) => { const { [slug]: _, ...rest } = s.installing; return { installing: rest } })
              get().fetchRecipes()
              return
            }
            get().addBuildLine(slug, e.data)
          }
          ws.onerror = () => { /* fetchRecipes polling will sync state */ }
          ws.onclose = () => { /* fetchRecipes polling will sync state */ }
        }
      }
      const slugesToClear = Object.keys(currentInstalling).filter(
        slug => !fresh.find(r => r.slug === slug)?.installing
      )
      if (Object.keys(installingPatch).length > 0 || slugesToClear.length > 0) {
        set((s) => {
          const next = { ...s.installing, ...installingPatch }
          for (const slug of slugesToClear) delete next[slug]
          return { installing: next }
        })
      }

      // Overlay in-flight state so polling can't flash wrong states
      const merged = fresh.map(r => inFlight[r.slug] ? { ...r, ...inFlight[r.slug] } : r)
      set({ recipes: merged })
    } catch (e) {
      console.error('Failed to fetch recipes:', e)
    }
  },

  installRecipe: async (slug) => {
    const recipe = get().recipes.find((r) => r.slug === slug)
    if (recipe?.requires_hf_token) {
      try {
        const res = await fetch('/api/system/hf-token')
        const { has_token } = await res.json()
        if (!has_token) {
          set({ hfTokenRequest: { slug, action: 'install' } })
          return
        }
      } catch (e) {
        console.warn('HF token check failed, proceeding anyway:', e)
      }
    }
    if (!(await get().ensureHfAccess(slug, 'install'))) return

    set((s) => {
      const failed = { ...s.lastInstallFailed }
      delete failed[slug]
      return {
        installing: { ...s.installing, [slug]: true },
        buildLogs: { ...s.buildLogs, [slug]: [] },
        lastInstallFailed: failed,
      }
    })

    try {
      await fetch(`/api/recipes/${slug}/install`, { method: 'POST' })
    } catch (e) {
      console.error('Install POST failed:', e)
      set((s) => { const { [slug]: _, ...rest } = s.installing; return { installing: rest } })
      return
    }

    // Connect WebSocket for live log streaming
    const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(`${wsProto}//${location.host}/ws/build/${slug}`)
    set({ _ws: ws })

    ws.onmessage = (e) => {
      if (e.data === '[done]') {
        const lines = get().buildLogs[slug] || []
        const failed = lines.some((l) => /Install failed with exit code/i.test(l))
        set((s) => {
          const { [slug]: _, ...restInstalling } = s.installing
          return {
            installing: restInstalling,
            lastInstallFailed: failed
              ? { ...s.lastInstallFailed, [slug]: true }
              : s.lastInstallFailed,
          }
        })
        get().fetchRecipes()
        return
      }
      get().addBuildLine(slug, e.data)
    }

    ws.onerror = () => {
      console.warn('Build WebSocket error, falling back to polling')
      get()._pollBuildStatus(slug)
    }

    ws.onclose = () => {
      if (get().installing[slug]) {
        get()._pollBuildStatus(slug)
      }
    }
  },

  updateRecipe: async (slug) => {
    set((s) => ({ updating: { ...s.updating, [slug]: true }, buildLogs: { ...s.buildLogs, [slug]: [] } }))

    try {
      await fetch(`/api/recipes/${slug}/update`, { method: 'POST' })
    } catch (e) {
      console.error('Update POST failed:', e)
      set((s) => { const { [slug]: _, ...rest } = s.updating; return { updating: rest } })
      return
    }

    const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(`${wsProto}//${location.host}/ws/build/${slug}`)

    ws.onmessage = (e) => {
      if (e.data === '[done]') {
        set((s) => { const { [slug]: _, ...rest } = s.updating; return { updating: rest } })
        get().fetchRecipes()
        setTimeout(() => get().connectLogs(slug), 1000)
        return
      }
      get().addBuildLine(slug, e.data)
    }

    ws.onerror = () => {
      console.warn('Update WebSocket error, falling back to polling')
      get()._pollBuildStatus(slug, 'updating')
    }

    ws.onclose = () => {
      if (get().updating[slug]) {
        get()._pollBuildStatus(slug, 'updating')
      }
    }
  },

  _pollBuildStatus: async (slug, stateKey = 'installing') => {
    const poll = async () => {
      try {
        const res = await fetch(`/api/recipes/${slug}/build-status`)
        if (!res.ok) return
        const data = await res.json()
        set((s) => ({
          buildLogs: { ...s.buildLogs, [slug]: data.lines },
        }))
        if (data.status === 'done') {
          set((s) => { const { [slug]: _, ...rest } = s[stateKey]; return { [stateKey]: rest } })
          get().fetchRecipes()
        } else {
          setTimeout(poll, 1000)
        }
      } catch {
        set({ [stateKey]: null })
      }
    }
    poll()
  },

  // Launch from a catalog tile: check the gated-asset token the way the detail
  // page does, then confirm before evicting whatever is already running.
  requestLaunch: async (slug) => {
    const recipe = get().recipes.find((r) => r.slug === slug)
    if (!recipe) return
    if (recipe.requires_hf_token) {
      try {
        const res = await fetch('/api/system/hf-token')
        const { has_token } = await res.json()
        if (!has_token) {
          set({ hfTokenRequest: { slug, action: 'launch' } })
          return
        }
      } catch (e) {
        console.warn('HF token check failed, proceeding anyway:', e)
      }
    }
    if (!(await get().ensureHfAccess(slug, 'launch'))) return
    await get().launchOrSwap(slug)
  },

  // Launch, or first confirm stopping whatever it cannot run beside.
  launchOrSwap: async (slug) => {
    const recipe = get().recipes.find((r) => r.slug === slug)
    if (!recipe) return
    const blockers = new Set(get().recipes
      .filter((r) => r.slug !== slug && (r.running || r.starting) && conflictsWith(recipe, r))
      .map((r) => r.slug))
    try {
      const res = await fetch(`/api/recipes/${slug}/launch-plan`)
      if (res.ok) (await res.json()).stop.forEach((s) => blockers.add(s))
    } catch (e) {
      console.warn('Launch plan failed, launching anyway:', e)
    }
    if (blockers.size > 0) {
      set({ launchRequest: { slug, blockers: [...blockers] } })
      return
    }
    await get().launchRecipe(slug)
  },

  confirmLaunch: async () => {
    const req = get().launchRequest
    if (!req) return
    set({ launchRequest: null })
    for (const blocker of req.blockers) {
      await get().stopRecipe(blocker)
    }
    await get().launchRecipe(req.slug)
  },

  cancelLaunch: () => set({ launchRequest: null }),

  launchRecipe: async (slug) => {
    const override = { starting: true, running: false, ready: false }
    set({
      _inFlight: { ...get()._inFlight, [slug]: override },
      recipes: get().recipes.map(r => r.slug === slug ? { ...r, ...override } : r),
    })
    try {
      await fetch(`/api/recipes/${slug}/launch`, { method: 'POST' })
    } catch (e) {
      console.error('Launch failed:', e)
    } finally {
      set({ _inFlight: { ...get()._inFlight, [slug]: undefined } })
      await get().fetchRecipes()
    }
  },

  // Star or unstar a build as the one to use on this Spark (admins only;
  // the daemon refuses anyone else).
  setFavorite: async (slug, on) => {
    const favorite = on ? { by: '', at: '' } : null
    set({ recipes: get().recipes.map(r => r.slug === slug ? { ...r, favorite } : r) })
    try {
      await fetch(`/api/recipes/${slug}/favorite`, { method: on ? 'PUT' : 'DELETE' })
    } catch (e) {
      console.error('Favorite failed:', e)
    } finally {
      await get().fetchRecipes()
    }
  },

  stopRecipe: async (slug) => {
    const override = { running: false, ready: false, starting: false }
    set({
      _inFlight: { ...get()._inFlight, [slug]: override },
      recipes: get().recipes.map(r => r.slug === slug ? { ...r, ...override } : r),
    })
    try {
      await fetch(`/api/recipes/${slug}/stop`, { method: 'POST' })
    } catch (e) {
      console.error('Stop failed:', e)
    } finally {
      set({ _inFlight: { ...get()._inFlight, [slug]: undefined } })
      await get().fetchRecipes()
    }
  },

  // removeRepos: repos in the store only this recipe loaded, to delete too.
  removeRecipe: async (slug, removeRepos = [], removeEngines = []) => {
    const override = { installed: false, running: false, ready: false, starting: false }
    set((s) => ({
      removing: { ...s.removing, [slug]: true },
      _inFlight: { ...s._inFlight, [slug]: override },
      recipes: s.recipes.map(r => r.slug === slug ? { ...r, ...override } : r),
    }))
    try {
      const qs = [
        ...removeRepos.map((r) => `remove_repos=${encodeURIComponent(r)}`),
        ...removeEngines.map((e) => `remove_engines=${encodeURIComponent(e)}`),
      ].join('&')
      const res = await fetch(`/api/recipes/${slug}${qs ? `?${qs}` : ''}`, { method: 'DELETE' })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
    } catch (e) {
      console.error('Remove failed:', e)
    } finally {
      set((s) => {
        const { [slug]: _, ...rest } = s.removing
        return { removing: rest, _inFlight: { ...s._inFlight, [slug]: undefined } }
      })
      await get().fetchRecipes()
    }
  },

  purgeRecipe: async (slug) => {
    set((s) => ({ purging: { ...s.purging, [slug]: true } }))
    try {
      const res = await fetch(`/api/recipes/${slug}/purge`, { method: 'POST' })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
    } catch (e) {
      console.error('Purge failed:', e)
    } finally {
      set((s) => { const { [slug]: _, ...rest } = s.purging; return { purging: rest } })
      await get().fetchRecipes()
    }
  },
}))
