import asyncio
import re
import subprocess
from pathlib import Path

_ANSI_RE = re.compile(r'\x1b\[[^A-Za-z]*[A-Za-z]')
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from daemon.services.connect_service import request_origin
from daemon.services.docker_service import (
    get_installed_slugs,
    install_recipe,
    update_recipe,
    launch_recipe,
    stop_recipe,
    remove_recipe,
    purge_recipe,
    get_running_containers,
    get_container_name,
    mark_ready,
    clear_ready,
    is_ready,
    start_health_check,
    set_pending,
    clear_pending,
    get_pending,
    get_startup_error,
    clear_startup_error,
    get_any_container_name,
    get_last_failure_logs,
    is_recipe_running,
    memory_plan,
)
from daemon.routers.auth import current_user
from daemon.services.registry_service import get_recipe, get_recipe_dir, get_recipes
from daemon.models.container import ContainerInfo

router = APIRouter(tags=["containers"])

# Track active build tasks: slug -> {"lines": [...], "done": bool}
_builds: dict[str, dict] = {}


@router.post("/api/recipes/{slug}/install")
async def install(slug: str, request: Request, user: dict = Depends(current_user)):
    recipe = get_recipe(slug)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    # If already building (in-memory) or pending from a restored daemon state, no-op
    if (slug in _builds and not _builds[slug]["done"]) or get_pending(slug) == "installing":
        return {"status": "building", "slug": slug}

    set_pending(slug, "installing")
    clear_ready(slug)
    clear_startup_error(slug)
    _builds[slug] = {"lines": [], "done": False}

    async def _run_build():
        try:
            async for line in install_recipe(slug, api_key=user.get("api_key"),
                                             hub_url=request_origin(request)):
                _builds[slug]["lines"].append(line)
        except Exception as e:
            _builds[slug]["lines"].append(f"[error] {e}")
        finally:
            _builds[slug]["done"] = True
            clear_pending(slug)

    asyncio.create_task(_run_build())
    return {"status": "building", "slug": slug}


@router.post("/api/recipes/{slug}/update")
async def update(slug: str, request: Request, user: dict = Depends(current_user)):
    recipe = get_recipe(slug)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    clear_ready(slug)

    if slug in _builds and not _builds[slug]["done"]:
        return {"status": "building", "slug": slug}

    # Server-side state, as for install: every open Hub tab (and a reload)
    # sees the rebuild and its log, not only the tab that clicked Update.
    set_pending(slug, "installing")
    _builds[slug] = {"lines": [], "done": False}

    async def _run_update():
        try:
            async for line in update_recipe(slug, api_key=user.get("api_key"),
                                            hub_url=request_origin(request)):
                _builds[slug]["lines"].append(line)
        except Exception as e:
            _builds[slug]["lines"].append(f"[error] {e}")
        finally:
            _builds[slug]["done"] = True
            # `up -d` recreated the container at the end. The old one kept
            # serving through the build and may have been marked ready
            # meanwhile, so the new one must earn that afresh.
            clear_ready(slug)
            clear_pending(slug)
            if await is_recipe_running(slug):
                await start_health_check(slug)

    asyncio.create_task(_run_update())
    return {"status": "building", "slug": slug}


@router.get("/api/recipes/{slug}/build-status")
async def build_status(slug: str):
    build = _builds.get(slug)
    if not build:
        return {"status": "idle", "lines": []}
    return {
        "status": "done" if build["done"] else "building",
        "lines": build["lines"],
    }


@router.get("/api/recipes/{slug}/launch-plan")
async def launch_plan(slug: str):
    """The running LLMs to stop before `slug` fits in memory; none when it
    fits beside everything already up. Several LLMs run at once when they
    fit, so the Hub only asks to swap when they do not."""
    recipe = get_recipe(slug)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    stop: list[str] = []
    if recipe.is_llm:
        need, free, running = await memory_plan(slug)
        recipes = get_recipes()
        llms = sorted((o for o in running if recipes[o].is_llm), key=lambda o: recipes[o].memory_gb)
        if free < need:
            # The smallest model that frees enough on its own; failing that,
            # the largest ones until it fits.
            one = next((o for o in llms if free + recipes[o].memory_gb >= need), None)
            if one:
                stop = [one]
            else:
                for other in reversed(llms):
                    stop.append(other)
                    free += recipes[other].memory_gb
                    if free >= need:
                        break
    return {"stop": stop}


@router.post("/api/recipes/{slug}/launch")
async def launch(slug: str, request: Request, user: dict = Depends(current_user)):
    return await launch_app(slug, user, request_origin(request))


async def launch_app(slug: str, user: dict, hub_url: str | None) -> dict:
    """Launch `slug` for `user`; the Hub page and MCP start_model both come here.
    `hub_url` is the address the caller reached the Hub on."""
    recipe = get_recipe(slug)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    if recipe.lora:
        raise HTTPException(status_code=400, detail=(
            f"{recipe.name} is a LoRA: nothing of it runs. A render that asks for it "
            f"loads it into one of {', '.join(recipe.lora.bases)}."))
    set_pending(slug, "launching")
    clear_ready(slug)
    # Last launch's failure is history the moment a new one starts; leaving it
    # set would make a fresh attempt look like it had already failed.
    clear_startup_error(slug)
    # A build-type recipe whose image is missing gets built by `compose up`
    # itself, which can run for an hour. Record that output in the same place
    # install/update put theirs, so /ws/build and the log panel can show it
    # instead of leaving the user on "Waiting for container to start...".
    build_recipe = bool(recipe.docker and recipe.docker.build)
    on_line = None
    if build_recipe and not (slug in _builds and not _builds[slug]["done"]):
        _builds[slug] = {"lines": [], "done": False}
        on_line = _builds[slug]["lines"].append
    try:
        result = await launch_recipe(slug, on_line=on_line, api_key=user.get("api_key"),
                                     hub_url=hub_url)
    finally:
        if on_line is not None:
            _builds[slug]["done"] = True
    if result == "launched":
        # Start background health check (will clear_pending when ready)
        await start_health_check(slug)
        return {"status": "launched", "slug": slug}
    clear_pending(slug)
    raise HTTPException(status_code=500, detail=result)


@router.post("/api/recipes/{slug}/stop")
async def stop(slug: str):
    recipe = get_recipe(slug)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    set_pending(slug, "stopping")
    clear_ready(slug)
    clear_startup_error(slug)
    result = await stop_recipe(slug)
    clear_pending(slug)
    return {"status": result, "slug": slug}


async def _orphans(slug: str) -> list[dict]:
    """The repos in the store this recipe loads that no other installed recipe
    does: what uninstalling it leaves unused. Each with its size."""
    from daemon.services import repo_store
    recipe = get_recipe(slug)
    if not recipe or not repo_store.uses_store(slug):
        return []
    others = [s for s in await get_installed_slugs() if s != slug]
    out = []
    for repo in dict.fromkeys(w.repo for w in recipe.weights or []):
        if not repo_store.revisions(repo):
            continue
        users = repo_store.users_of(repo)
        still = [o for o in others if o in users]
        if not still:
            out.append({"id": repo, "bytes": repo_store.disk_bytes(repo)})
    return out


@router.get("/api/recipes/{slug}/uninstall-plan")
async def uninstall_plan(slug: str, user: dict = Depends(current_user)):
    """What Uninstall frees, and the weights it may also delete: repos only
    this recipe loads. They stay unless the user ticks them."""
    if not get_recipe(slug):
        raise HTTPException(status_code=404, detail="Recipe not found")
    from daemon.services import repo_store
    return {"repos": await _orphans(slug), "engines": await _orphan_engines(slug),
            "uses_store": repo_store.uses_store(slug),
            "can_delete_repos": user.get("role") == "admin"}


async def _orphan_engines(slug: str) -> list[dict]:
    """This recipe's engines on the Spark that no other installed recipe runs
    on: the other thing uninstalling it may delete. Each with its size."""
    from daemon.services import engine_store
    others = [s for s in await get_installed_slugs() if s != slug]
    return [{"ref": e["ref"], "bytes": e["unique_bytes"]} for e in await engine_store.list_engines()
            if any(a["slug"] == slug for a in e["apps"])
            and not any(a["slug"] in others for a in e["apps"])]


@router.delete("/api/recipes/{slug}")
async def remove(slug: str, remove_repos: list[str] = Query(default=[]),
                 remove_engines: list[str] = Query(default=[]),
                 user: dict = Depends(current_user)):
    """Uninstall. `remove_repos` also deletes those repos from the store, each
    only if no other installed recipe loads it, and `remove_engines` those
    engines (admins only: it is the Spark's disk, shared by every app).
    Engines not named stay, shown as Not used on the Engines page."""
    from daemon.services import repo_store
    recipe = get_recipe(slug)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    if (remove_repos or remove_engines) and user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only an admin can delete repos.")
    allowed = {r["id"] for r in await _orphans(slug)}
    set_pending(slug, "removing")
    clear_ready(slug)
    result = await remove_recipe(slug, set(remove_engines))
    clear_pending(slug)
    deleted = []
    if result == "removed":
        for repo in remove_repos:
            job = repo_store.job(repo)
            if repo in allowed and not (job and job["state"] == "running"):
                await asyncio.to_thread(repo_store.delete, repo)
                deleted.append(repo)
    return {"status": result, "slug": slug, "deleted_repos": deleted}


@router.post("/api/recipes/{slug}/purge")
async def purge(slug: str):
    recipe = get_recipe(slug)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    result = await purge_recipe(slug)
    return {"status": result, "slug": slug}


class ComposeBody(BaseModel):
    content: str


def _compose_file_for_slug(slug: str) -> Path:
    recipe_dir = get_recipe_dir(slug)
    if not recipe_dir:
        raise HTTPException(status_code=404, detail="Recipe not found")
    compose_file = recipe_dir / "docker-compose.yml"
    if not compose_file.is_file():
        raise HTTPException(status_code=404, detail="docker-compose.yml not found")
    return compose_file


def _get_default_compose_content(compose_file: Path) -> str:
    repo_root = compose_file.parents[3]
    rel_path = compose_file.relative_to(repo_root)
    proc = subprocess.run(
        ["git", "show", f"HEAD:{rel_path.as_posix()}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise HTTPException(status_code=404, detail="Default docker-compose.yml not available")
    return proc.stdout


@router.get("/api/recipes/{slug}/compose")
async def get_compose(slug: str):
    compose_file = _compose_file_for_slug(slug)
    content = compose_file.read_text()
    try:
        default_content = _get_default_compose_content(compose_file)
    except HTTPException:
        default_content = content
    return {
        "content": content,
        "default_content": default_content,
    }


@router.put("/api/recipes/{slug}/compose")
async def put_compose(slug: str, body: ComposeBody):
    compose_file = _compose_file_for_slug(slug)
    compose_file.write_text(body.content)
    return {"status": "saved"}


@router.post("/api/recipes/{slug}/compose/reset")
async def reset_compose(slug: str):
    compose_file = _compose_file_for_slug(slug)
    default_content = _get_default_compose_content(compose_file)
    compose_file.write_text(default_content)
    return {
        "status": "reset",
        "content": default_content,
    }


@router.get("/api/containers", response_model=list[ContainerInfo])
async def list_containers():
    return await get_running_containers()


@router.websocket("/ws/build/{slug}")
async def build_log_ws(websocket: WebSocket, slug: str):
    await websocket.accept()
    seen = 0
    try:
        # Wait for the build to exist (it may not have started yet)
        for _ in range(50):  # up to 5 seconds
            if slug in _builds:
                break
            await asyncio.sleep(0.1)

        if slug in _builds:
            # Normal path: stream from in-memory build log
            while True:
                build = _builds.get(slug)
                if not build:
                    await asyncio.sleep(0.3)
                    continue
                lines = build["lines"]
                while seen < len(lines):
                    await websocket.send_text(lines[seen])
                    seen += 1
                if build["done"]:
                    await websocket.send_text("[done]")
                    await websocket.close()
                    return
                await asyncio.sleep(0.3)
        else:
            # _builds was wiped (daemon restart). Builds do not survive a
            # restart, so there is nothing to reattach to.
            await websocket.send_text("[done]")
            await websocket.close()
            return
    except (WebSocketDisconnect, RuntimeError):
        pass


@router.websocket("/ws/logs/{slug}")
async def container_log_ws(websocket: WebSocket, slug: str):
    await websocket.accept()
    proc = None
    health_task = None
    try:
        # Poll briefly for the container to appear — during launch the
        # WS often connects before `docker compose up` finishes creating
        # the container. Bailing immediately would leave the user staring
        # at "Container not running" for the entire model-load window.
        container = None
        deadline_ticks = 60  # ~60s at 1s/tick
        announced_wait = False
        build_seen = 0
        while deadline_ticks > 0:
            # Running OR exited: a container that died during model load still
            # holds the only explanation of why, and resolving only running
            # ones is what used to black out the log panel precisely then.
            container = await get_any_container_name(slug)
            if container:
                break
            # If a build is running for this slug there IS something to show:
            # stream it here rather than a static line, and hold the door open
            # for as long as it runs. build_seen > 0 keeps a build that
            # finishes mid-wait streaming to its last line; a build that was
            # already done when we arrived is somebody else's history and is
            # left alone.
            build = _builds.get(slug)
            if build is not None and (not build["done"] or build_seen > 0):
                lines = build["lines"]
                while build_seen < len(lines):
                    await websocket.send_text(lines[build_seen])
                    build_seen += 1
                if not build["done"]:
                    deadline_ticks = 60
            elif not announced_wait:
                await websocket.send_text("[spark-ai-hub] Waiting for container to start...")
                announced_wait = True
            await asyncio.sleep(1)
            deadline_ticks -= 1
        if not container:
            # The app may have been stopped after a failed launch, which runs
            # `compose down` and deletes the container. The tail was preserved
            # before that happened, so show it instead of a bare
            # "Container not running" over an empty screen.
            saved = get_last_failure_logs(slug)
            if saved:
                for line in saved:
                    await websocket.send_text(line)
                err = get_startup_error(slug)
                if err:
                    await websocket.send_text(f"[spark-ai-hub:error] {err}")
            else:
                await websocket.send_text("[spark-ai-hub] Container not running")
            await websocket.close()
            return

        # The container appearing is what ends the loop above, so a build that
        # produced it still has its last lines ("#8 DONE", "Container Started")
        # unsent. Flush them before handing over to container logs.
        build = _builds.get(slug)
        if build is not None and build_seen > 0:
            lines = build["lines"]
            while build_seen < len(lines):
                await websocket.send_text(lines[build_seen])
                build_seen += 1

        # Start health check alongside log streaming
        await start_health_check(slug)

        async def _notify_when_ready():
            for _ in range(600):  # up to 10 minutes
                if is_ready(slug):
                    await websocket.send_text("[spark-ai-hub:ready]")
                    return
                # The health check stops the app when its container dies, so
                # `docker logs -f` below just ends with no explanation. Say
                # what happened on the same socket the user is already
                # watching, rather than only in the recipe list.
                err = get_startup_error(slug)
                if err:
                    await websocket.send_text(f"[spark-ai-hub:error] {err}")
                    return
                await asyncio.sleep(1)

        health_task = asyncio.create_task(_notify_when_ready())

        # `logging: driver: none` leaves nothing for `docker logs` to read, and
        # Docker's own error would be all the log panel shows. Say so plainly
        # and just deliver the ready (or error) verdict.
        inspect = await asyncio.create_subprocess_exec(
            "docker", "inspect", "-f", "{{.HostConfig.LogConfig.Type}}", container,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        driver, _ = await inspect.communicate()
        if driver.decode().strip() == "none":
            await websocket.send_text("[spark-ai-hub] This app keeps no logs: logging is "
                                      "turned off in its docker-compose.yml.")
            await health_task
            await websocket.close()
            return

        proc = await asyncio.create_subprocess_exec(
            "docker", "logs", "-f", "--tail", "200", container,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

        async for line in proc.stdout:
            text = line.decode(errors="replace").rstrip()
            # Handle carriage returns (progress bars): only keep last segment
            if '\r' in text:
                text = text.rsplit('\r', 1)[-1]
            if text:
                await websocket.send_text(text)

        # `docker logs -f` returns as soon as the container is gone. If the
        # health check has already worked out why, say so here -- otherwise
        # the stream simply stops mid-traceback with no verdict.
        err = get_startup_error(slug)
        if err:
            await websocket.send_text(f"[spark-ai-hub:error] {err}")
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if health_task and not health_task.done():
            health_task.cancel()
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
