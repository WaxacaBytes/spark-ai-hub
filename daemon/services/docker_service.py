from __future__ import annotations
import asyncio
import json
import time
from datetime import datetime, timezone
import os
import re
import secrets
import subprocess
from pathlib import Path
from typing import AsyncGenerator

_ANSI_RE = re.compile(r'\x1b\[[^A-Za-z]*[A-Za-z]')

import yaml
import aiohttp

from daemon.config import settings
from daemon.db import get_db
from daemon.services import engine_store, proxy_service, repo_store
from daemon.models.container import ContainerInfo
from daemon.services.registry_service import get_recipe_dir, get_recipe


# In-memory readiness cache: slug -> True
_ready_cache: dict[str, bool] = {}
# Track active health check tasks: slug -> Task
_health_tasks: dict[str, asyncio.Task] = {}
# Track in-flight actions to prevent wrong states during transitions
# slug -> "launching" | "stopping" | "installing"
_pending_actions: dict[str, str] = {}
# Why the last launch of a slug died, in words a user can act on. Set by the
# health check when a container exits before it ever answers, and by a failed
# install; cleared when the same slug is installed or launched again.
# slug -> message
_startup_errors: dict[str, str] = {}


def set_startup_error(slug: str, message: str):
    _startup_errors[slug] = message


def get_startup_error(slug: str) -> str | None:
    return _startup_errors.get(slug)


# The log tail of the last failed launch, kept because stopping the app runs
# `compose down`, which deletes the container and with it the only copy of the
# output that explains the failure. slug -> lines
_last_failure_logs: dict[str, list[str]] = {}


def clear_startup_error(slug: str):
    _startup_errors.pop(slug, None)
    _last_failure_logs.pop(slug, None)


def get_last_failure_logs(slug: str) -> list[str]:
    return _last_failure_logs.get(slug, [])


async def get_any_container_name(slug: str) -> str | None:
    """This recipe's container, running OR exited.

    get_container_name() goes through `docker compose ps`, which lists only
    running containers. That is right for "is it up?" and wrong for "why did
    it die?" -- it is what left the log view showing "Container not running"
    over a black screen at the exact moment there was something to read.
    """
    project = _compose_project(slug)
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "ps", "-a",
            "--filter", f"label=com.docker.compose.project={project}",
            "--format", "{{.Names}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        names = [n for n in stdout.decode().strip().splitlines() if n]
        return names[0] if names else None
    except Exception:
        return None


# ── Startup failure classification ──────────────────────────────────────────
# A container that exits during model load leaves its reason in a Python
# traceback that is hundreds of lines long, and the UI previously showed
# nothing at all: `compose up -d` returns 0 the moment the container is
# created, so a launch that dies 30 seconds later still read as "starting"
# until the 5-minute health check quietly gave up. The single most common
# cause on this box is by far the most confusing one -- the engine refuses to
# start because the driver reports less FREE memory than the recipe asked for,
# which on a unified-memory Spark usually means page cache and other apps, not
# a model that is genuinely too big. Name that case explicitly.

# vLLM: "Free memory on device cuda:0 (94.49/121.69 GiB) on startup is less
# than desired GPU memory utilization (0.93, 113.17 GiB)."
_VLLM_FREE_MEM_RE = re.compile(
    r"Free memory on device \S+ \(([\d.]+)/([\d.]+) GiB\) on startup is less "
    r"than desired GPU memory utilization \(([\d.]+), ([\d.]+) GiB\)"
)

# The generic allocator failure, once loading is already under way.
_CUDA_OOM_RE = re.compile(r"CUDA out of memory|torch\.OutOfMemoryError|cudaErrorMemoryAllocation")

# The KV cache check, which fails after weights are resident.
_KV_CACHE_RE = re.compile(
    r"To serve at least one request with the models's max seq len"
    r"|No available memory for the cache blocks"
)


def classify_startup_failure(logs: str) -> str | None:
    """Turn a dead container's logs into one actionable sentence.

    Returns None when the failure is not one we recognise, so the caller can
    fall back to showing the raw tail rather than inventing a cause.
    """
    m = _VLLM_FREE_MEM_RE.search(logs)
    if m:
        free, total, util, wanted = m.groups()
        short = float(wanted) - float(free)
        return (
            f"Not enough free memory to start. The engine asked for {wanted} GiB "
            f"({util} of {total} GiB) but only {free} GiB was free -- "
            f"{short:.2f} GiB short. CPU and GPU share one memory pool on this "
            f"machine, and this check counts only memory that is free right "
            f"now: cached file data and the driver's own reserve count against "
            f"it, so it can fail even with no other app running. Stop any other "
            f"running app, or lower GPU_MEMORY_UTILIZATION in this recipe's "
            f"docker-compose.yml."
        )
    if _KV_CACHE_RE.search(logs):
        return (
            "Not enough free memory for the context window. The weights loaded "
            "but there was no room left for the KV cache. Lower MAX_MODEL_LEN "
            "or MAX_NUM_SEQS in this recipe's docker-compose.yml, or stop "
            "another running app and launch again."
        )
    if _CUDA_OOM_RE.search(logs):
        return (
            "Ran out of memory while loading the model. This machine shares one "
            "memory pool between CPU and GPU, so other running apps count "
            "against it. Stop any other running app and launch again."
        )
    return None


# A registry turning the pull down. BuildKit: "failed to authorize: failed to
# fetch oauth token: denied: denied"; `compose pull`: "pull access denied",
# "unauthorized", or a bare "denied" after the manifest URL.
_REGISTRY_DENIED_RE = re.compile(
    r"failed to (?:authorize|fetch oauth token)|pull access denied"
    r"|unauthorized: authentication required|manifests/\S+\": denied",
    re.I,
)
# The registry host an image line names: "load metadata for ghcr.io/x/y",
# "FROM ghcr.io/x/y", "https://ghcr.io/v2/...". A bare "python:3.12" is
# Docker Hub and names no host.
_REGISTRY_HOST_RE = re.compile(
    r"(?:load metadata for |FROM |https://)([a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?)/", re.I
)
_NO_SPACE_RE = re.compile(r"no space left on device", re.I)


def _saved_registry_login(host: str) -> bool:
    """Whether Docker holds a login for `host` -- and so sends it, even for a
    public image, where a dead one gets the pull refused."""
    config = Path(os.environ.get("DOCKER_CONFIG", Path.home() / ".docker")) / "config.json"
    try:
        data = json.loads(config.read_text())
    except (OSError, ValueError):
        return False
    keys = {host, f"https://{host}"}
    if host in ("docker.io", "index.docker.io", "registry-1.docker.io"):
        keys.add("https://index.docker.io/v1/")
    return any(k in data.get("auths", {}) or k in data.get("credHelpers", {}) for k in keys)


def classify_install_failure(lines: list[str]) -> str:
    """Turn a failed build or pull into one sentence a user can act on.

    Unrecognised failures fall back to Docker's own last error line rather
    than an invented cause.
    """
    for i, line in enumerate(lines):
        if _REGISTRY_DENIED_RE.search(line):
            host = "docker.io"
            for prev in reversed(lines[:i + 1]):
                m = _REGISTRY_HOST_RE.search(prev)
                if m:
                    host = m.group(1).lower()
                    break
            if _saved_registry_login(host):
                return (
                    f"{host} turned down the login saved on this Spark: it has expired "
                    f"or been revoked, and Docker sends it even for public images. Run "
                    f"`docker logout {host}` on the Spark (or log in again with a "
                    f"current token), then install again."
                )
            return (
                f"{host} would not hand over the image: it is private or no longer "
                f"there. Log in on the Spark with `docker login {host}` as an account "
                f"that can read it, then install again."
            )
    if any(_NO_SPACE_RE.search(line) for line in lines):
        return (
            "The disk filled up during the build. Uninstall an app you are not "
            "using to free space, then install again."
        )
    errors = [ln for ln in lines if re.match(r"(?:failed to solve|error|#\d+ ERROR)", ln, re.I)]
    tail = errors[-1:] or [ln for ln in lines if ln.strip()][-3:]
    return f"The build stopped: {' '.join(tail)[:300] if tail else 'no output'}"


# How many times a container may be restarted before the launch counts as
# failed. Waiting for an "exited" state alone reports almost nothing: 132 of
# the recipes carry `restart: unless-stopped`, so docker puts a crashed
# container straight back to "running" and it is never at rest to be seen. A
# server that has died this many times before answering once is not starting.
_RESTART_LIMIT = 2


async def _container_exit_info(slug: str) -> tuple[bool, str] | None:
    """(failed, why) for this recipe's containers, or None if unknown.

    Failed means either everything has exited with a non-zero code, or a
    container has crash-looped past `_RESTART_LIMIT`. `why` is the phrase for
    the message shown when the logs themselves are not recognisable.
    """
    project = _compose_project(slug)
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "ps", "-a",
            "--filter", f"label=com.docker.compose.project={project}",
            "--format", "{{.Names}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        names = [n for n in stdout.decode().strip().splitlines() if n]
        if not names:
            return None
        proc = await asyncio.create_subprocess_exec(
            "docker", "inspect",
            "--format", "{{.State.Status}}|{{.State.ExitCode}}|{{.RestartCount}}",
            *names,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        parsed = []
        for row in stdout.decode().strip().splitlines():
            fields = row.split("|")
            if len(fields) != 3:
                continue
            try:
                parsed.append((fields[0].strip(), int(fields[1]), int(fields[2])))
            except ValueError:
                continue
        if not parsed:
            return None

        # Crash-looping: docker keeps restarting it, so it is "running" or
        # "restarting" whenever we look, but it has already died repeatedly.
        for _, _, restarts in parsed:
            if restarts >= _RESTART_LIMIT:
                return True, f"it crashed and restarted {restarts} times"

        # A multi-service recipe is only "dead" once nothing is left alive:
        # a sidecar that exits 0 on purpose, or a container still restarting
        # under `restart: on-failure:N`, must not trip this.
        if any(status != "exited" for status, _, _ in parsed):
            return False, ""
        for _, code, _ in parsed:
            if code != 0:
                return True, f"exit code {code}"
        # Everything exited cleanly. That is not a crash worth reporting.
        return False, ""
    except Exception:
        return None


async def _container_logs_tail(slug: str, lines: int = 400) -> str:
    # NOT get_container_name(): that uses `docker compose ps`, which lists only
    # running containers, so it returns nothing for the exact case this
    # function exists to explain.
    container = await get_any_container_name(slug)
    if not container:
        return ""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "logs", "--tail", str(lines), container,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout, _ = await proc.communicate()
        return stdout.decode(errors="replace")
    except Exception:
        return ""


def mark_ready(slug: str):
    _ready_cache[slug] = True
    _pending_actions.pop(slug, None)


def clear_ready(slug: str):
    _ready_cache.pop(slug, None)
    if slug in _health_tasks:
        _health_tasks[slug].cancel()
        _health_tasks.pop(slug)


def is_ready(slug: str) -> bool:
    return _ready_cache.get(slug, False)


def set_pending(slug: str, action: str):
    _pending_actions[slug] = action
    invalidate_docker_lists()


def clear_pending(slug: str):
    _pending_actions.pop(slug, None)
    invalidate_docker_lists()


def get_pending(slug: str) -> str | None:
    return _pending_actions.get(slug)


async def start_health_check(slug: str):
    """Start a background health check task if one isn't already running."""
    if is_ready(slug):
        return
    if slug in _health_tasks and not _health_tasks[slug].done():
        return

    recipe = get_recipe(slug)
    if not recipe:
        return

    ui_port = recipe.ui.port if recipe.ui else 8080
    ui_path = recipe.ui.path if recipe.ui else "/"
    health_path = recipe.ui.health_path if recipe.ui and recipe.ui.health_path else ui_path
    proxied = bool(recipe.ui and recipe.ui.proxy)
    probe_headers = proxy_service.probe_headers() if proxied else {}

    async def _check():
        if proxied:
            # Poll through the front door, not the container. A proxied app
            # publishes no host port, and this also proves the /run/{slug}/
            # path the user is about to click actually serves -- not merely
            # that something inside the container is listening.
            url = f"{proxy_service.internal_url(slug)}{health_path}"
        else:
            url = f"http://127.0.0.1:{ui_port}{health_path}"
        # Up to 5 minutes of polling
        async with aiohttp.ClientSession() as session:
            for tick in range(300):
                await asyncio.sleep(1)
                try:
                    async with session.get(
                        url,
                        timeout=aiohttp.ClientTimeout(total=3),
                        headers=probe_headers,
                        # The probe route bypasses forward_auth, so a stopped
                        # app answers 502 rather than a sign-in redirect that
                        # would otherwise read as success.
                        allow_redirects=not proxied,
                    ) as resp:
                        if 200 <= resp.status < 400:
                            mark_ready(slug)
                            print(f"[health] {slug} is ready at {url} ({resp.status})")
                            return
                except Exception:
                    pass
                # A container that died is never going to answer, and waiting
                # out the full five minutes to say so is the whole complaint.
                # Poll the state every few seconds (not every tick -- this is
                # a `docker ps` per check) and report the moment it is gone.
                # Recipes that carry `restart: on-failure:N` are still
                # restarting at this point, which reads as a non-exited state,
                # so this only fires once docker has given up for good.
                if tick % 3 == 2:
                    info = await _container_exit_info(slug)
                    if info and info[0]:
                        await _report_startup_failure(slug, info[1])
                        return
        print(f"[health] {slug} health check timed out")

    _health_tasks[slug] = asyncio.create_task(_check())


async def _report_startup_failure(slug: str, why: str):
    """Record why a launch died, then take the app down.

    Leaving a dead container in place is what made this state so hard to read:
    the app still counted as installed-and-present, the UI still showed
    "starting", and the next launch attempt inherited the corpse. So the
    failure is classified first (the logs are only readable while the
    container still exists) and the app is stopped second.
    """
    # More than one health task can be watching the same slug (a launch starts
    # one, the catalog poll starts another), and each would otherwise classify
    # the same death and take the app down again.
    if get_startup_error(slug):
        return
    logs = await _container_logs_tail(slug)
    message = classify_startup_failure(logs)
    if message is None:
        tail = [ln for ln in logs.strip().splitlines() if ln.strip()][-3:]
        detail = " ".join(tail)[:300] if tail else "no output"
        message = f"The app stopped before it finished starting ({why}): {detail}"
    set_startup_error(slug, message)
    # `compose down` below deletes the container, so this is the last chance to
    # keep its output. Without it the log panel goes black right after the one
    # moment the user most needs to read it.
    _last_failure_logs[slug] = logs.strip().splitlines()[-400:]
    print(f"[health] {slug} failed to start: {message}")
    # NOT clear_ready(): it cancels the slug's health task, and that task is
    # the one running this function. Drop the cache entries by hand instead.
    _ready_cache.pop(slug, None)
    _health_tasks.pop(slug, None)
    set_pending(slug, "stopping")
    try:
        await stop_recipe(slug)
    finally:
        clear_pending(slug)



# ── Docker listing cache ────────────────────────────────────────────────────
# /api/recipes asks "does this recipe have leftovers?" for every catalog entry
# it has not installed, and each answer used to shell out to docker three or
# four times -- around 250 `docker` processes per poll, every 5 seconds, per
# open tab. The queries are global lists (all volumes, all images, images in
# use); only the membership test is per recipe. So run each list at most once
# every few seconds and match in Python.
#
# Concurrent callers share one in-flight run: every spawn blocks the event loop
# while Python forks the daemon and waits for the exec, so a burst of callers
# that all missed the cache used to stall the whole Hub.
_DOCKER_LIST_TTL = 3.0
_docker_lists: dict[str, tuple[float, list[str]]] = {}
_docker_inflight: dict[str, asyncio.Task] = {}
_docker_lists_gen = 0


async def _run_docker_lines(key: str, args: list[str], gen: int) -> list[str]:
    now = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        lines = stdout.decode(errors="replace").strip().splitlines()
    finally:
        if _docker_inflight.get(key) is asyncio.current_task():
            del _docker_inflight[key]
    # A run that started before an invalidation may predate the change.
    if gen == _docker_lists_gen:
        _docker_lists[key] = (now, lines)
    return lines


async def _docker_lines(key: str, args: list[str]) -> list[str]:
    cached = _docker_lists.get(key)
    if cached and time.monotonic() - cached[0] < _DOCKER_LIST_TTL:
        return cached[1]
    task = _docker_inflight.get(key)
    if task is None:
        task = asyncio.create_task(_run_docker_lines(key, args, _docker_lists_gen))
        _docker_inflight[key] = task
    # Shielded: one caller going away must not cancel the others' answer.
    return await asyncio.shield(task)


def invalidate_docker_lists():
    """Drop the cache after anything that adds or removes images, volumes or
    running containers."""
    global _docker_lists_gen
    _docker_lists_gen += 1
    _docker_lists.clear()
    _docker_inflight.clear()


def _compose_project(slug: str) -> str:
    return f"spark-ai-hub-{slug}"


def _compose_cmd(slug: str, recipe_dir: Path) -> list[str]:
    return [
        "docker", "compose",
        "-p", _compose_project(slug),
        "-f", str(recipe_dir / "docker-compose.yml"),
    ]


def _runtime_env_file(recipe_dir: Path) -> Path:
    return recipe_dir / ".env"


def _runtime_env_template_file(recipe_dir: Path) -> Path:
    return recipe_dir / ".env.example"


def _render_runtime_env(template_text: str) -> str:
    shared_secrets: dict[str, str] = {
        "minio_password": secrets.token_urlsafe(24),
    }
    generated_values = {
        "USER_AUTH_SECRET": secrets.token_urlsafe(48),
        "POSTGRES_PASSWORD": secrets.token_urlsafe(24),
        "OPENSEARCH_ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "MINIO_ROOT_PASSWORD": shared_secrets["minio_password"],
        "S3_AWS_SECRET_ACCESS_KEY": shared_secrets["minio_password"],
    }

    rendered_lines: list[str] = []
    for line in template_text.splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            rendered_lines.append(line)
            continue

        key, value = line.split("=", 1)
        if key in generated_values and not value.strip():
            value = generated_values[key]
        rendered_lines.append(f"{key}={value}")

    return "\n".join(rendered_lines) + "\n"


def ensure_runtime_env(recipe_dir: Path) -> tuple[Path | None, bool]:
    env_file = _runtime_env_file(recipe_dir)
    if env_file.is_file():
        return env_file, False

    template_file = _runtime_env_template_file(recipe_dir)
    if not template_file.is_file():
        return None, False

    env_file.write_text(_render_runtime_env(template_file.read_text()))
    env_file.chmod(0o600)
    return env_file, True


async def _stream_proc(cmd: list[str], cwd: str, env: dict | None = None) -> AsyncGenerator[tuple[str, int | None], None]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=cwd,
        env=env,
    )
    buf = b""
    while True:
        chunk = await proc.stdout.read(4096)
        if not chunk:
            break
        buf += chunk
        # Normalize CRLF then split on both \n and \r so tqdm progress lines
        # (which use \r without \n) are yielded immediately.
        buf = buf.replace(b"\r\n", b"\n")
        parts = buf.replace(b"\r", b"\n").split(b"\n")
        buf = parts[-1]  # keep incomplete trailing fragment
        for part in parts[:-1]:
            text = _ANSI_RE.sub('', part.decode(errors="replace")).strip()
            if text:
                yield text, None
    if buf:
        text = _ANSI_RE.sub('', buf.decode(errors="replace")).strip()
        if text:
            yield text, None
    await proc.wait()
    yield "", proc.returncode


async def _prune_build_cache() -> str:
    """Drop BuildKit's copy of whatever a build downloaded.

    Weights are baked into the image, so once a build finishes the builder's
    cache holds a second copy of the same bytes — outside the image, where
    `docker rmi` cannot reach it. Left alone it doubles the disk cost of every
    build-type install, and an uninstalled recipe strands its weights there
    forever, invisible to the Hub. That is exactly the "cache outlives the
    thing it belongs to" failure the manifest forbids, so the Hub trades a
    re-download on reinstall for the promise that removing an app removes
    every byte it consumed. Records still in use by a concurrent build are
    in-use and survive the prune.
    """
    proc = await asyncio.create_subprocess_exec(
        "docker", "builder", "prune", "-a", "-f",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    text = (out or b"").decode(errors="replace").strip()
    for line in reversed(text.splitlines()):
        if line.lower().startswith("total:"):
            return line.strip()
    return "reclaimed 0B"


async def _prune_orphaned_images() -> str:
    """Remove every locally-cached Docker image the Hub no longer needs.

    A build pulls base/intermediate images (the vLLM/llama.cpp/CUDA runtime a
    recipe is built FROM) as a side effect, and Docker keeps them tagged in
    the local image store indefinitely once pulled -- nothing else in this
    file ever cleans them up. Left alone they are exactly the "cache outlives
    the thing it belongs to" failure _prune_build_cache() exists to prevent,
    just one layer up: an uninstalled recipe strands its base image forever,
    and every fresh install grows the store instead of costing a clean
    re-download. An image is kept only if it is the exact `image:` of a
    currently-installed recipe, or is referenced by any existing container
    (running or stopped) -- the latter protects anything outside the Hub's
    own management (e.g. a manually-run app) without needing to know its
    name. Everything else, including plain dangling layers, is removed.
    A recipe still installing counts as installed: its image is built before
    its installed_recipes row is written, so a concurrent install's prune in
    that window would otherwise delete it (seen with two LoRAs installed
    together). Images that fail to remove are skipped, not an error.
    """
    keep: set[str] = set()
    installing = {slug for slug, action in _pending_actions.items() if action == "installing"}
    for slug in await get_installed_slugs() | installing:
        keep.update(_parse_compose_images(slug))
    # Engines someone chose to keep at uninstall (engine_store): kept until
    # they are deleted from the Engines page.
    keep.update(engine_store.kept())

    proc = await asyncio.create_subprocess_exec(
        "docker", "ps", "-a", "--format", "{{.Image}}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    keep.update(
        line.strip() for line in out.decode(errors="replace").splitlines() if line.strip()
    )

    proc = await asyncio.create_subprocess_exec(
        "docker", "images", "--format", "{{.Repository}}:{{.Tag}}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    all_images = [
        line.strip() for line in out.decode(errors="replace").splitlines() if line.strip()
    ]

    removed = 0
    for image in all_images:
        if "<none>" in image or image in keep:
            continue
        proc = await asyncio.create_subprocess_exec(
            "docker", "rmi", "-f", image,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        rc = await proc.wait()
        if rc == 0:
            removed += 1

    # Untagged images next. Not `docker image prune`: a stock image pinned by
    # digest (`lmsysorg/sglang@sha256:...`) is pulled without a tag, so Docker
    # calls it dangling the moment its app is stopped, and that sweep deleted
    # the engines of stopped apps (2026-12-02: Qwen-Image-2.1, its Turbo and
    # MiniMax-H3-Image), each a 30 GB re-pull on the next Launch. An untagged
    # image goes only if no kept reference resolves to it.
    kept_ids: set[str] = set()
    refs = sorted(r for r in keep if r)
    if refs:
        proc = await asyncio.create_subprocess_exec(
            "docker", "image", "inspect", "-f", "{{.Id}}", *refs,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        kept_ids = {ln.strip() for ln in out.decode(errors="replace").splitlines() if ln.strip()}
    proc = await asyncio.create_subprocess_exec(
        "docker", "images", "-q", "--no-trunc", "--filter", "dangling=true",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    dangling = 0
    for image_id in dict.fromkeys(out.decode(errors="replace").split()):
        if image_id in kept_ids:
            continue
        proc = await asyncio.create_subprocess_exec(
            "docker", "rmi", image_id,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        if await proc.wait() == 0:
            dangling += 1
    return f"removed {removed} orphaned image(s) and {dangling} untagged"


async def install_recipe(slug: str, api_key: str | None = None,
                         hub_url: str | None = None) -> AsyncGenerator[str, None]:
    recipe_dir = get_recipe_dir(slug)
    if not recipe_dir:
        yield f"[error] Recipe directory not found for {slug}"
        return

    compose_file = recipe_dir / "docker-compose.yml"
    if repo_store.is_store_lora(slug):
        async for line in _install_store_lora(slug):
            yield line
        return
    if not compose_file.is_file():
        yield f"[error] docker-compose.yml not found in {recipe_dir}"
        return

    runtime_env_file, created_env = ensure_runtime_env(recipe_dir)
    if _runtime_env_template_file(recipe_dir).is_file() and runtime_env_file is None:
        yield f"[error] Failed to prepare runtime env for {slug}"
        return
    if created_env and runtime_env_file:
        yield f"[spark-ai-hub] Generated runtime config at {runtime_env_file}"

    recipe = get_recipe(slug)
    build_recipe = bool(recipe and recipe.docker and recipe.docker.build)

    yield f"[spark-ai-hub] Starting install for {slug}..."

    # A recipe that mounts its view of the Repos store gets its weights from
    # there: clone whatever the store lacks, then link the app's view.
    if repo_store.uses_store(slug):
        async for line in repo_store.ensure_for_recipe(slug):
            yield line
            if line.startswith("[error]"):
                set_startup_error(slug, line[len("[error] "):])
                return

    # Install acquires the app artifact and nothing else: weights are baked
    # into the image at build time, so there is no separate download phase.
    # A build does leave a second copy in BuildKit's cache, which is pruned
    # below once the image holds them.
    if build_recipe:
        cmd = _compose_cmd(slug, recipe_dir) + ["build"]
    else:
        cmd = _compose_cmd(slug, recipe_dir) + ["pull"]
    yield f"[spark-ai-hub] Running: {' '.join(cmd)}"
    rc = None
    output: list[str] = []
    # _launch_env() carries the auto-detected HF token, which the build needs
    # to pull gated checkpoints.
    async for text, code in _stream_proc(cmd, str(recipe_dir), env=_launch_env(api_key, hub_url)):
        if text:
            output.append(text)
            yield text
        if code is not None:
            rc = code
    if rc != 0:
        yield f"[spark-ai-hub] Install failed with exit code {rc}"
        yield f"[spark-ai-hub] Build cache {await _prune_build_cache()}"
        yield f"[spark-ai-hub] Pruning orphaned images... {await _prune_orphaned_images()}"
        # The reason goes on the recipe (the page's banner, the cards) and
        # last in the log, where the panel is scrolled to.
        message = classify_install_failure(output)
        set_startup_error(slug, message)
        yield f"[spark-ai-hub] {message}"
        return

    if build_recipe:
        yield "[spark-ai-hub] Pruning build cache (the image now holds the weights)..."
        yield f"[spark-ai-hub] Build cache {await _prune_build_cache()}"

    db = await get_db()
    try:
        await db.execute(
            "INSERT OR REPLACE INTO installed_recipes (slug, status, compose_project) VALUES (?, 'installed', ?)",
            (slug, _compose_project(slug)),
        )
        await db.commit()
    finally:
        await db.close()

    # Every install ends by removing whatever base/intermediate images the
    # local store accumulated that no installed recipe needs anymore (MANIFEST
    # Principle 2) -- runs for pull-type recipes too, since a bumped `image:`
    # tag orphans the old pull the same way a rebuilt base image would.
    yield f"[spark-ai-hub] Pruning orphaned images... {await _prune_orphaned_images()}"
    yield f"[spark-ai-hub] {slug} installed successfully!"


async def _install_store_lora(slug: str) -> AsyncGenerator[str, None]:
    """A LoRA that loads from the Repos store: nothing to build or pull. Its
    repo is cloned if the store lacks it, the adapter readied in its view
    (rewritten for its base when the recipe says `convert`), and that is the
    install. No image, no container."""
    yield f"[spark-ai-hub] Starting install for {slug}..."
    async for line in repo_store.ensure_for_recipe(slug):
        yield line
        if line.startswith("[error]"):
            set_startup_error(slug, line[len("[error] "):])
            return
    db = await get_db()
    try:
        await db.execute(
            "INSERT OR REPLACE INTO installed_recipes (slug, status, compose_project) VALUES (?, 'installed', ?)",
            (slug, _compose_project(slug)),
        )
        await db.commit()
    finally:
        await db.close()
    # An older LoRA image this recipe used to build is now orphaned.
    yield f"[spark-ai-hub] Pruning orphaned images... {await _prune_orphaned_images()}"
    yield f"[spark-ai-hub] {slug} installed successfully!"


async def update_recipe(slug: str, api_key: str | None = None,
                        hub_url: str | None = None) -> AsyncGenerator[str, None]:
    recipe_dir = get_recipe_dir(slug)
    if not recipe_dir:
        yield f"[error] Recipe directory not found for {slug}"
        return
    if repo_store.is_store_lora(slug):
        async for line in _install_store_lora(slug):
            yield line
        return

    compose_file = recipe_dir / "docker-compose.yml"
    if not compose_file.is_file():
        yield f"[error] docker-compose.yml not found in {recipe_dir}"
        return

    runtime_env_file, created_env = ensure_runtime_env(recipe_dir)
    if _runtime_env_template_file(recipe_dir).is_file() and runtime_env_file is None:
        yield f"[error] Failed to prepare runtime env for {slug}"
        return
    if created_env and runtime_env_file:
        yield f"[spark-ai-hub] Generated runtime config at {runtime_env_file}"

    if repo_store.uses_store(slug):
        async for line in repo_store.ensure_for_recipe(slug):
            yield line
            if line.startswith("[error]"):
                return

    recipe = get_recipe(slug)
    build_recipe = bool(recipe and recipe.docker and recipe.docker.build)
    # An update replaces the image. Only what was running is recreated on it:
    # a stopped app stays stopped, and a LoRA image has nothing in it to start.
    running = not (recipe and recipe.lora) and await is_recipe_running(slug)

    if build_recipe:
        yield f"[spark-ai-hub] Rebuilding local image for {slug}..."
        up_cmd = _compose_cmd(slug, recipe_dir) + (["up", "-d", "--build"] if running else ["build"])
        yield f"[spark-ai-hub] Running: {' '.join(up_cmd)}"

        # Same env as install: the rebuild re-runs the weights stage, and a
        # gated checkpoint 401s without the auto-detected HF token.
        proc = await asyncio.create_subprocess_exec(
            *up_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(recipe_dir),
            env=_launch_env(api_key, hub_url),
        )

        async for line in proc.stdout:
            text = line.decode(errors="replace").rstrip()
            if '\r' in text:
                text = text.rsplit('\r', 1)[-1]
            if text:
                yield text

        await proc.wait()

        if proc.returncode == 0:
            yield "[spark-ai-hub] Pruning build cache (the image now holds the weights)..."
            yield f"[spark-ai-hub] Build cache {await _prune_build_cache()}"
            # The rebuild may have left the previous version's image (and its
            # base images) orphaned -- clean up per MANIFEST Principle 2.
            yield f"[spark-ai-hub] Pruning orphaned images... {await _prune_orphaned_images()}"
            yield f"[spark-ai-hub] {slug} rebuilt successfully!"
        else:
            yield f"[spark-ai-hub] Rebuild failed with exit code {proc.returncode}"
            yield f"[spark-ai-hub] Build cache {await _prune_build_cache()}"
            yield f"[spark-ai-hub] Pruning orphaned images... {await _prune_orphaned_images()}"
        return

    # Phase 1: Pull latest images
    yield f"[spark-ai-hub] Pulling latest images for {slug}..."
    pull_cmd = _compose_cmd(slug, recipe_dir) + ["pull"]
    yield f"[spark-ai-hub] Running: {' '.join(pull_cmd)}"

    proc = await asyncio.create_subprocess_exec(
        *pull_cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(recipe_dir),
        env=_launch_env(api_key, hub_url),
    )

    async for line in proc.stdout:
        text = line.decode(errors="replace").rstrip()
        if '\r' in text:
            text = text.rsplit('\r', 1)[-1]
        if text:
            yield text

    await proc.wait()

    if proc.returncode != 0:
        yield f"[spark-ai-hub] Pull failed with exit code {proc.returncode}"
        return
    if not running:
        yield f"[spark-ai-hub] Pruning orphaned images... {await _prune_orphaned_images()}"
        yield f"[spark-ai-hub] {slug} updated successfully!"
        return

    # Phase 2: Recreate containers with new images
    yield f"[spark-ai-hub] Recreating containers for {slug}..."
    up_cmd = _compose_cmd(slug, recipe_dir) + ["up", "-d"]
    yield f"[spark-ai-hub] Running: {' '.join(up_cmd)}"

    proc = await asyncio.create_subprocess_exec(
        *up_cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(recipe_dir),
        env=_launch_env(api_key, hub_url),
    )

    async for line in proc.stdout:
        text = line.decode(errors="replace").rstrip()
        if '\r' in text:
            text = text.rsplit('\r', 1)[-1]
        if text:
            yield text

    await proc.wait()

    if proc.returncode == 0:
        yield f"[spark-ai-hub] Pruning orphaned images... {await _prune_orphaned_images()}"
        yield f"[spark-ai-hub] {slug} updated successfully!"
    else:
        yield f"[spark-ai-hub] Update failed with exit code {proc.returncode}"


def _launch_env(api_key: str | None = None, hub_url: str | None = None) -> dict:
    """Environment for container launches.

    Carries the auto-detected HF token, and `SAH_API_KEY` — the key of the
    account that asked for the launch. Recipes whose app talks back to the
    Hub's own `/v1` or `/mcp` (Open WebUI, for one) read it as
    `${SAH_API_KEY:-not-needed}` in their compose file, so the app comes up
    already able to see the running models instead of waiting for someone to
    paste a key into its settings. The app is then bound to that account: its
    usage is logged there and its generated media is private to it.

    `SAH_HUB_URL` is where that app should call the Hub: the address of the
    person who pressed Launch, which is the same hostname their "Open" link
    for the app carries (frontend/src/lib/urls.js). Every URL the Hub prints
    about itself is built from the address it was asked on, so an app that
    asks on the docker bridge address gets pictures linked to that address —
    which exists only inside Docker, and is a broken image in the app's chat.
    """
    from daemon.services import hf_token
    env = {**os.environ}
    if not env.get("HF_TOKEN"):
        token = hf_token.read_token()
        if token:
            env["HF_TOKEN"] = token
    if api_key:
        env["SAH_API_KEY"] = api_key
    if hub_url:
        env["SAH_HUB_URL"] = hub_url.rstrip("/")
    return env


async def launch_recipe(slug: str, on_line=None, api_key: str | None = None,
                        hub_url: str | None = None) -> str:
    recipe_dir = get_recipe_dir(slug)
    if not recipe_dir:
        return f"Recipe directory not found for {slug}"

    runtime_env_file, _ = ensure_runtime_env(recipe_dir)
    if _runtime_env_template_file(recipe_dir).is_file() and runtime_env_file is None:
        return f"Failed to prepare runtime env for {slug}"

    # The shared app network has to exist before compose attaches to it: the
    # recipes declare it `external: true` precisely so that tearing one app
    # down cannot delete the network the others are still on.
    await proxy_service.ensure_network()

    # The app's weights are its view of the Repos store, relinked on every
    # launch so it always matches what recipe.yaml pins.
    if repo_store.uses_store(slug):
        try:
            await asyncio.to_thread(repo_store.build_view, slug)
        except ValueError as e:
            return str(e)

    cmd = _compose_cmd(slug, recipe_dir) + ["up", "-d"]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(recipe_dir),
        env=_launch_env(api_key, hub_url),
    )
    # Read line by line rather than to EOF: `compose up -d` builds the image
    # inline when it is missing, and on a weights-in-image recipe that is an
    # hour of output the caller needs to see. on_line lets the router mirror it
    # into the build log the UI streams; the full text is still returned.
    chunks: list[bytes] = []
    async for raw in proc.stdout:
        chunks.append(raw)
        if on_line is not None:
            text = raw.decode(errors="replace").rstrip()
            if '\r' in text:
                text = text.rsplit('\r', 1)[-1]
            if text:
                try:
                    on_line(text)
                except Exception:
                    pass
    output = b"".join(chunks)
    await proc.wait()
    invalidate_docker_lists()

    if proc.returncode == 0:
        db = await get_db()
        try:
            # An upsert, so the launch is recorded (the last use of an app)
            # without resetting when the recipe was installed.
            await db.execute(
                """INSERT INTO installed_recipes (slug, status, compose_project, launched_at)
                   VALUES (?, 'installed', ?, datetime('now'))
                   ON CONFLICT(slug) DO UPDATE SET status = 'installed',
                       compose_project = excluded.compose_project, launched_at = excluded.launched_at""",
                (slug, _compose_project(slug)),
            )
            await db.commit()
        finally:
            await db.close()
        # `compose up` builds the image itself when it is missing, and that
        # build leaves BuildKit holding a second copy of everything it pulled
        # -- 240 GB after one weights-in-image recipe. install/update prune
        # after building; this path did not, so a launch-triggered build
        # silently re-introduced the leak MANIFEST principle 2 exists to stop.
        text = output.decode(errors="replace")
        if "Built" in text or "DONE" in text:
            await _prune_build_cache()
        return "launched"
    return output.decode(errors="replace")


async def stop_recipe(slug: str) -> str:
    recipe_dir = get_recipe_dir(slug)
    if not recipe_dir:
        return f"Recipe directory not found for {slug}"

    cmd = _compose_cmd(slug, recipe_dir) + ["down"]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(recipe_dir),
    )
    await proc.wait()
    invalidate_docker_lists()
    return "stopped" if proc.returncode == 0 else "failed"


async def remove_recipe(slug: str, delete_engines: set[str] | None = None) -> str:
    """Uninstall. Its engines no other installed app runs on are deleted when
    named in `delete_engines`, else kept (engine_store), as its repos are."""
    recipe_dir = get_recipe_dir(slug)
    if not recipe_dir:
        return f"Recipe directory not found for {slug}"
    if repo_store.is_store_lora(slug):
        # No container, no image: only its view, and the record.
        repo_store.drop_view(slug)
        db = await get_db()
        try:
            await db.execute("DELETE FROM installed_recipes WHERE slug = ?", (slug,))
            await db.commit()
        finally:
            await db.close()
        return "removed"

    # Figure out which images are exclusive to this recipe. We must NOT use
    # `docker compose down --rmi all` blindly: several recipes share a runtime
    # base image (e.g. the llama.cpp `full-cuda13-*` image is reused across GGUF
    # recipes), and removing it would break the offline-launch guarantee of the
    # other still-installed recipes. Only remove images no other installed
    # recipe references.
    own_images = set(_parse_compose_images(slug))
    shared_images: set[str] = set()
    for other_slug in await get_installed_slugs():
        if other_slug == slug:
            continue
        shared_images.update(_parse_compose_images(other_slug))
    removable_images = own_images - shared_images

    cmd = _compose_cmd(slug, recipe_dir) + ["down", "--volumes"]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(recipe_dir),
    )
    await proc.wait()
    invalidate_docker_lists()

    if proc.returncode == 0:
        delete_engines = removable_images & (delete_engines or set())
        engine_store.keep(removable_images - delete_engines)
        engine_store.forget(delete_engines)
        for image in delete_engines:
            rmi_proc = await asyncio.create_subprocess_exec(
                "docker", "rmi", "-f", image,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await rmi_proc.communicate()
        for volume in await _find_project_volumes(slug):
            vol_proc = await asyncio.create_subprocess_exec(
                "docker", "volume", "rm", "-f", volume,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await vol_proc.communicate()
        # The image is gone, but a build-type recipe also left its weights in
        # BuildKit's cache, which `docker rmi` never touches. Drop it so the
        # uninstall really does free every byte the recipe consumed.
        await _prune_build_cache()
        # Its view of the Repos store is only links; the repos stay.
        repo_store.drop_view(slug)
        db = await get_db()
        try:
            await db.execute("DELETE FROM installed_recipes WHERE slug = ?", (slug,))
            await db.commit()
        finally:
            await db.close()
        # Its engines go only when asked (above); its base/intermediate images
        # (still tagged, now unreferenced) are a separate leak that a plain
        # `docker rmi` never reaches. Sweep those (MANIFEST Principle 2).
        await _prune_orphaned_images()
        return "removed"
    return "failed"


async def get_running_containers() -> list[ContainerInfo]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "ps", "--filter", "label=com.docker.compose.project",
            "--format", '{{.Names}}\t{{.Status}}\t{{.Image}}\t{{.Ports}}',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
    except Exception:
        return []

    containers = []
    for line in stdout.decode().strip().splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        name = parts[0] if len(parts) > 0 else ""
        status = parts[1] if len(parts) > 1 else ""
        image = parts[2] if len(parts) > 2 else ""
        ports_str = parts[3] if len(parts) > 3 else ""
        containers.append(ContainerInfo(
            name=name,
            status=status,
            image=image,
            ports=_parse_ports(ports_str),
        ))
    return containers


def _parse_ports(ports_str: str) -> dict[str, int | None]:
    ports = {}
    if not ports_str:
        return ports
    for mapping in ports_str.split(", "):
        if "->" in mapping:
            host_part, container_part = mapping.split("->")
            host_port = host_part.rsplit(":", 1)[-1]
            container_port = container_part.split("/")[0]
            ports[container_port] = int(host_port)
    return ports


async def get_project_for_slug(slug: str) -> str | None:
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT compose_project FROM installed_recipes WHERE slug = ?", (slug,)
        )
        row = await cursor.fetchone()
        return row["compose_project"] if row else None
    finally:
        await db.close()


async def is_recipe_running(slug: str) -> bool:
    # One `docker ps` answers this for every recipe; /api/recipes asks it once
    # per installed recipe on every poll.
    try:
        running = await _docker_lines("running_projects", [
            "docker", "ps", "--format", '{{.Label "com.docker.compose.project"}}',
        ])
    except Exception:
        return False
    return _compose_project(slug) in running


async def up_since() -> dict[str, str]:
    """When each running recipe's containers were created -- by its launch,
    since stopping removes them -- as UTC "YYYY-MM-DD HH:MM:SS", the
    database's own format. A recipe of several containers counts from its
    first."""
    try:
        lines = await _docker_lines("running_created", [
            "docker", "ps", "--format", '{{.Label "com.docker.compose.project"}}\t{{.CreatedAt}}',
        ])
    except Exception:
        return {}
    prefix = _compose_project("")
    out: dict[str, str] = {}
    for line in lines:
        project, _, created = line.partition("\t")
        if not project.startswith(prefix):
            continue
        try:
            # "2026-10-20 15:50:50 -0600 MDT": the zone name is redundant.
            at = datetime.strptime(created.rsplit(" ", 1)[0], "%Y-%m-%d %H:%M:%S %z")
        except ValueError:
            continue
        at = at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        slug = project[len(prefix):]
        out[slug] = min(at, out.get(slug, at))
    return out


async def get_container_name(slug: str) -> str | None:
    project = _compose_project(slug)
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "compose", "-p", project, "ps",
            "--format", "{{.Names}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        names = stdout.decode().strip().splitlines()
        return names[0] if names else None
    except Exception:
        return None


async def get_installed_slugs() -> set[str]:
    db = await get_db()
    try:
        cursor = await db.execute("SELECT slug FROM installed_recipes")
        rows = await cursor.fetchall()
        return {row["slug"] for row in rows}
    finally:
        await db.close()


def available_memory_gb(field: str = "MemAvailable") -> float:
    """GiB of /proc/meminfo's `field`: what is free for a new app, or with
    "MemTotal" all the memory CPU and GPU share."""
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith(f"{field}:"):
                return int(line.split()[1]) / 2**20
    return 0.0


async def memory_plan(slug: str | None = None) -> tuple[float, float, list[str]]:
    """(GiB `slug` needs, GiB free for it, other apps up or starting).

    An app still loading has not taken all of its memory yet, so its share is
    counted as spoken for. With no slug: (0, GiB free for anything, apps up).
    """
    from daemon.services.registry_service import get_recipes

    recipes = get_recipes()
    loading, running = 0.0, []
    for other in sorted(await get_installed_slugs()):
        if other == slug or other not in recipes:
            continue
        if not await is_recipe_running(other) and get_pending(other) != "launching":
            continue
        if not is_ready(other):
            loading += recipes[other].memory_gb
        running.append(other)
    need = recipes[slug].memory_gb if slug else 0.0
    return need, available_memory_gb() - loading, running


def _parse_compose_images(slug: str) -> list[str]:
    """Parse docker-compose.yml to extract image names."""
    recipe_dir = get_recipe_dir(slug)
    if not recipe_dir:
        return []
    compose_file = recipe_dir / "docker-compose.yml"
    if not compose_file.is_file():
        return []

    with open(compose_file) as f:
        data = yaml.safe_load(f)

    images = []
    for svc in (data.get("services") or {}).values():
        img = svc.get("image")
        if img:
            images.append(img)
    return images


async def _find_project_volumes(slug: str) -> list[str]:
    """Find Docker volumes belonging to any spark-ai-hub compose project for this slug."""
    # Try both the current project name and common historical variants
    project = _compose_project(slug)
    # Also check without the trailing slug suffix parts (e.g. spark-ai-hub-hunyuan3d vs spark-ai-hub-hunyuan3d-spark)
    prefixes = {project + "_"}
    base = slug.rsplit("-", 1)[0] if "-" in slug else slug
    # ...but only if `base` is not itself a real, separate recipe. Otherwise a
    # slug like `vllm-qwen36-27b-nvfp4-dflash` would match — and delete — the
    # cache volume of its sibling recipe `vllm-qwen36-27b-nvfp4`.
    if base != slug and get_recipe_dir(base) is None:
        prefixes.add(f"spark-ai-hub-{base}_")

    all_volumes = await _docker_lines("volumes", ["docker", "volume", "ls", "-q"])

    matched = []
    for v in all_volumes:
        if any(v.startswith(p) for p in prefixes):
            matched.append(v)
    return matched


async def _find_project_images(slug: str) -> list[str]:
    """Find Docker images that were used by a spark-ai-hub compose project for this slug.

    Only matches images that are not currently used by any running container,
    to avoid removing images used by non-Spark AI Hub containers.
    """
    compose_images = _parse_compose_images(slug)
    if not compose_images:
        return []

    # Get images currently in use by running containers
    in_use = set(await _docker_lines("ps_images", ["docker", "ps", "--format", "{{.Image}}"]))
    # Every image on the box, as repo:tag -- the same form `docker images -q
    # <img>` used to be asked about one at a time.
    present = set(await _docker_lines(
        "images", ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"]
    ))

    matched = []
    for img in compose_images:
        # docker implies :latest when a reference carries no tag.
        ref = img if ":" in img.rsplit("/", 1)[-1] else f"{img}:latest"
        if ref in present and img not in in_use:
            matched.append(img)

    return matched


async def has_recipe_leftovers(slug: str) -> bool:
    """Check if any Docker images or volumes from a recipe still exist."""
    volumes = await _find_project_volumes(slug)
    if volumes:
        return True

    images = await _find_project_images(slug)
    if images:
        return True

    return False


async def purge_recipe(slug: str) -> str:
    """Remove all leftover Docker images and volumes for a recipe."""
    errors = []
    invalidate_docker_lists()

    volumes = await _find_project_volumes(slug)
    for vol in volumes:
        proc = await asyncio.create_subprocess_exec(
            "docker", "volume", "rm", "-f", vol,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            err = stderr.decode().strip()
            if err and "No such volume" not in err:
                errors.append(err)

    images = await _find_project_images(slug)
    for img in images:
        proc = await asyncio.create_subprocess_exec(
            "docker", "rmi", "-f", img,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            err = stderr.decode().strip()
            if err and "No such image" not in err:
                errors.append(err)

    # Purge is the "make sure nothing was left" button -- also sweep any
    # base/intermediate images this recipe orphaned (MANIFEST Principle 2).
    await _prune_orphaned_images()
    return "purged" if not errors else f"partial: {'; '.join(errors)}"
