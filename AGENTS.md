# Agent Instructions

## Principles

These bind every change to the Hub and its recipes. `MANIFEST.md` says what the Hub is; the rules live here.

### 1. Offline-First, Forever

Once you install an app, you must be able to launch it without an internet connection — **always, every time, forever.**

No silent model downloads at runtime. No missing weights discovered mid-session. No "please connect to the internet" errors after initial install. Everything an app needs to function is on the Spark once installation ends: its code in its image, its weights in the Repos store (Principle 2). Launch is instant, local, and guaranteed. The Hub itself works the same way: no page waits on the internet, and what needs it (a repo's size on Hugging Face, an org's picture) fills in later or says it can't be reached.

If a download fails because a server is unreachable or the connection drops, that is not something the hub works around: the install failed, and the user installs again. The hub never trades the offline-launch guarantee for download convenience.

### 2. Complete Container Isolation

Every app lives inside its own Docker container.

**Model weights live in the Repos store, never in an image.** Every weight file an app loads is a revision of a model repo the Hub clones once into `data/repos/<org>/<name>` (Hugging Face's own name, Hugging Face's cache layout inside, so a repo looks the same whether it came from Hugging Face or the user's Gitea). A recipe declares what it loads under `weights:` in `recipe.yaml` (repo, pinned revision, files or ignore patterns), and its compose mounts its view, `../../../data/app-weights/<slug>/…`, read-only. The view is hardlinks into the store, rebuilt from `recipe.yaml` before every launch, so it can never drift from what the recipe pins. Install clones what the store lacks; nothing is downloaded at launch. A repo is kept whole unless leaving files out saves more than 1 GB, so one marked "Some files" is always worth it. Two apps on one repo share one copy, and a repo that vanishes from Hugging Face is still here. When a model needs a file laid over a repo, the view does it, never the image: `into: <org>/<name>` on a `weights:` entry links that entry's files into another repo's folder (a stock MTP head into a fine-tune that dropped it, configs from the publisher's base repo, a sidecar shard), and a recipe's `overlay/<org>/<name>/…` files replace that repo's files in its view (a one-label `config.json` fix, a patched chat template, an index pointing at the sidecar). Overlay files are copied into the view, never written through a link, so the store's copy stays the publisher's. A recipe whose weights are *computed* from a repo (re-sliced, re-headed, distilled into a new file) has no store equivalent yet: it keeps that output in its image and says why in its compose. A LoRA recipe is only `recipe.yaml`: its file comes from the store (`lora.file: org/name/path`, `lora.convert` names the base family when the layer names need rewriting, done at install by `daemon/services/lora_keys.py`).

**Images carry code, not weights.** No `snapshot_download`/`hf_hub_download` stage in a Dockerfile or `dockerfile_inline`; a file that is not in any model repo (a tokenizer table, a font) may still be baked, if it is small. A recipe may declare volumes only for data the *user* creates — outputs, databases, uploads — and for its `app-weights` view; never for a cache of any kind. vLLM, SGLang, Triton and FlashInfer JIT, compile and autotune caches and `PYTHONPYCACHEPREFIX` all count, however small the volume and even if it is removed on uninstall. Boot-time work that needs the GPU cannot be baked at build time, so it stays per-boot; speed it up only with stateless flags or content baked into the image.

**Uninstall frees what the app alone used, and the user decides about the weights and the engine.** Removing an app removes its containers and view. Its repos and its engine (the image its compose names) stay unless the user ticks them in the Uninstall confirmation, which offers exactly those no other installed app or LoRA uses, with the disk each would free; one another installed app uses is never offered. Repos and engines each have their own page in the menu, with their source and the apps that use them, and one no installed app uses is marked "Not used" (with its own filter) and can be deleted there. An engine is an image that runs a model. An image only an app uses (Langflow, a database) is that app's own software, not an engine: the Library shows the app, and the Engines page lists its image only if an uninstall left it behind. Nothing occupies the disk unseen. A kept engine is written to `data/kept-engines.json`, which the orphan sweep honours.

This is why the cache is still forbidden: a cache outlives the thing it belongs to, and nothing points at it. The store is not a cache: every repo in it is named, listed, sized, and either used by an installed app or marked as not used.

Corollary: never reintroduce a hidden store — no HF cache volumes, no bind-mounted host caches outside `data/repos`, and no BuildKit `RUN --mount=type=cache` for weights.

Corollary: a build's base and intermediate images (the vLLM/llama.cpp/CUDA runtime a recipe is built `FROM`) are cache, even though `docker rmi` on the app's own image never touches them — Docker keeps them tagged in the local store indefinitely once pulled. An image earns a permanent place on disk only by being the exact image a currently-installed recipe runs, by being an engine the user chose to keep at uninstall, or by backing a container that exists right now (running or stopped) — nothing else, including a still-tagged image left over from a version an app no longer uses. Install and uninstall both end by removing everything that no longer qualifies. A stock image pinned by digest (`repo@sha256:…`) has no tag, so Docker calls it dangling once its app stops: the prune resolves every kept reference to an image id and never removes those (`docker image prune` alone deleted stopped apps' engines). The one exception is a base image two currently-installed recipes both still depend on — it stays, because removing it would strand a working app, not because keeping it is convenient.

### 3. DGX Spark Proven — Built Native, Not Ported

Every app in the hub is tested and verified to run on a single DGX Spark. Not "theoretically compatible" — **proven to run.**

Each setup is designed around the Spark's specific architecture and specifications: ARM64 (aarch64) CPU, NVIDIA GPU with CUDA, available VRAM, thermal envelope, and power budget. Every app is tuned to extract maximum performance from this exact hardware, as if the device existed solely to run that one app.

No x86 assumptions. No cloud-GPU presets. No configurations that waste the Spark's capabilities or exceed its limits.

**If it is not runnable out of the box, ask first.** Before proposing a recipe, check that a stock published arm64 image supports it. If only a custom build would work, say so and ask before starting one. A model too new for any published image usually gets one soon, so re-check the registry rather than building. The custom-built images already in the hub stay and are held to these same principles; this rule is about adding new ones.

### 4. One-Button Everything

Installing an app requires a single button: **Install.**
Launching an app requires a single button: **Launch.**

No terminal commands. No manual environment variables. No post-install setup wizards. Every configuration, dependency, and prerequisite is predefined and baked into the recipe. The user's only job is to click.

The same rule applies to companion tools and IDE integrations. If Spark AI Hub advertises support for a coding agent, desktop client, VS Code extension, MCP server, provider profile, or CLI wrapper, the hub-owned install or `sah` launcher must do the wiring. Users must not be asked to manually add MCP entries, hand-edit provider files, export environment variables, or launch the official client in a separate mode that bypasses the hub. External clients are only considered supported when the Hub can install, configure, select the active model for, and restore them through the same one-step experience.

Future client integrations follow the same contract: `sah <client>` is the non-invasive launcher, `sah <client> --install` makes the plain client use the Hub where a safe persistent config path exists, `sah <client> --restore` returns the client to its previous state, and `sah <client> --status` explains what is active. Persistent installs must create an exact backup before touching user configuration and must preserve unrelated user settings through a documented, schema-aware merge.

### 5. One Address for the Whole Hub

The Hub and every app it runs answer on **one port**. The UI, the API, the
OpenAI- and Anthropic-compatible endpoints, and each app at `/run/{slug}/` all
arrive on the same address.

Apps publish no host ports of their own. They share one Docker network, keep
whatever port suits them inside their container, and a proxy in front of them
routes by name. Nothing can collide, adding an app never claims a number, and
exposing the Hub to the internet — a Cloudflare Tunnel, a VPN, a reverse proxy
— means pointing one origin at one port, not tracking a port per app.

Apps have no accounts of their own, so the Hub's session guards them. Reaching
`/run/{slug}/` without signing in redirects to the sign-in page, whether the
request came over the LAN or through a tunnel.

### 6. Full Transparency

The entire Docker Compose configuration for every app is exposed in the interface. There are no hidden configurations, no secrets behind the scenes, no magic that the user cannot inspect or modify.

Users can see exactly what runs, how it runs, and change any parameter. The interface is a window into the container — not a black box.

### 7. Test the Way the User Does

All benchmarks, validation tests, and QA go through the Hub — the same path end users take.

The daemon API is that path, because it is what the UI calls. Drive the whole flow yourself through it: install, launch, verify. Never hand the clicking back to the user. The test is done when the app is visibly running in the Hub.

We do not test apps by SSH-ing or exec-ing into containers, by a bare `docker compose up`, or with helper containers outside the Hub. If a benchmark doesn't go through the Hub, it doesn't count.

### 8. Offline Validation Is Mandatory

Claiming an app works offline while the machine has internet access is not a valid test. Any verification of offline behavior must be performed with the network physically disabled or the container running with `--network none`.

The only accepted proof that an app launches offline is a successful launch in an environment where DNS resolution fails. If it hasn't been tested offline, it hasn't been tested.

### 9. Anyone Can Install It, From Nothing

Every app must install on a Spark that has only a fresh clone of this repo: another user's, or this one after a factory reset. Nothing a recipe needs may exist only on one machine.

- **The image** is either pulled from a public registry without signing in, or built by the recipe's own compose from public sources: a public base image and public code at a pinned commit. A `spark-ai-hub/<slug>` image is the second kind: no registry has it, so its build steps in this repo are the only way to get it back.
- **An image we make ourselves** is built by a public GitHub repo of ours and published publicly. A recipe never names an image that was only built or pushed by hand, or one still private.
- **The weights** are at a public repo and a pinned revision. Access terms the user accepts with their own Hugging Face account are fine. The copy in `data/repos` is a safety net for this Spark, never the only source: `data/` is not in git.
- **The files a build copies in** are committed. A recipe that is not pushed does not exist for anyone else.

Publishers delete things, so this is checked, not assumed. Run `tools/check_sources.py` before calling a recipe finished and before a push: it asks every registry, GitHub and Hugging Face, signed in to none of them, whether each image, commit and revision is still there. If one is gone, say so at once and find a new public source. That the app still runs here proves nothing.

## User-Visible Hub Changes

When changing anything that affects the Spark AI Hub interface, catalog, recipes, recipe metadata, installed/running app state, Docker Compose behavior, or API-visible data, do not call the work finished until the running Hub reflects the change.

Required completion checklist:

- Restart the Hub backend when recipe/catalog/interface state may be cached or stale.
- Verify the backend responds after restart, normally with `GET http://127.0.0.1:9000/api/recipes`.
- Verify expected recipes/apps are present or removed through the API.
- Verify no unintended model/app container is left running (LLMs share memory, not a port: `GET /v1/models` lists every one that is up).
- State in the final response whether the server was restarted and what was verified.

This is mandatory for Hub-facing work. The user expects to open the interface immediately after a task and see the completed changes.
