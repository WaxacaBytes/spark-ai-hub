"""Repos: the Hub's own clones of Hugging Face model repos.

/api/repos is the Repos page: list, open (card, files, revisions, which apps
use it), clone, cancel, delete, and import weights an old app image already
holds. Reading is for every signed-in account; changing the store is for
admins, since it is the Spark's disk.

/hf is the same store spoken as the Hugging Face Hub API, so any agent or
script can load from it with `HF_ENDPOINT=<hub>/hf` and its Hub API key as
`HF_TOKEN` — huggingface_hub, transformers, diffusers and vLLM all honour it.
"""
from __future__ import annotations

import asyncio
import mimetypes

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from daemon.routers.auth import current_user, require_admin
from daemon.services import repo_card, repo_store
from daemon.services.registry_service import get_recipes
from daemon.services.docker_service import get_installed_slugs

router = APIRouter(tags=["repos"])


def _repo(org: str, name: str) -> str:
    repo = f"{org}/{name}"
    if not repo_store.valid_repo(repo):
        raise HTTPException(status_code=400, detail="Not a repo id (org/name).")
    return repo


async def _used_by(repo: str) -> list[dict]:
    """Every app and model in the catalog that loads this repo, installed first."""
    installed = await get_installed_slugs()
    apps = [{"slug": r.slug, "name": r.name, "installed": r.slug in installed,
             "uses_store": repo_store.uses_store(r.slug)}
            for r in get_recipes().values() if any(w.repo == repo for w in (r.weights or []))]
    return sorted(apps, key=lambda a: (not a["installed"], a["name"].lower()))


@router.get("/api/repos")
async def list_repos(user: dict = Depends(current_user)):
    repos = await asyncio.to_thread(repo_store.list_repos)
    have = {r["id"] for r in repos}
    installed = await get_installed_slugs()
    # Repos the installed apps were built from that are not cloned yet: the
    # first things worth keeping.
    suggested: dict[str, dict] = {}
    for r in get_recipes().values():
        if r.slug not in installed or r.lora:
            continue
        for w in r.weights or []:
            if w.repo not in have:
                entry = suggested.setdefault(w.repo, {"id": w.repo, "apps": [], "revision": None})
                entry["apps"].append(r.name)
                entry["revision"] = entry["revision"] or w.revision or None
    for r in repos:
        r["apps"] = await _used_by(r["id"])
        # Installed apps and agents loading it: none means only the store
        # keeps it, and its card says so.
        r["in_use"] = sum(1 for a in r["apps"] if a["installed"] and a["uses_store"])
        r["kind"] = _kind(r)
    return {
        "repos": repos,
        "suggested": [suggested[k] for k in sorted(suggested)],
        "free_bytes": repo_store.free_bytes(),
        "total_bytes": sum(r["bytes"] for r in repos),
        "can_edit": user.get("role") == "admin",
    }


def _kind(repo: dict) -> str:
    """The shelf a repo sits on in the Repos filters: LoRA when a LoRA recipe
    loads it or Hugging Face tags it one, else by its pipeline."""
    from daemon.services.registry_service import get_recipe
    if repo.get("adapter") or any((rec := get_recipe(s)) and rec.lora for s in repo_store.users_of(repo["id"])):
        return "lora"
    tag = repo.get("pipeline_tag") or ""
    for kind, words in (("3d", ("3d",)), ("video", ("video",)), ("image", ("image",)),
                        ("audio", ("audio", "speech", "music")), ("text", ("text",))):
        if any(w in tag for w in words) and not (kind == "image" and tag.endswith("to-text")):
            return kind
    return "other"


@router.get("/api/engines")
async def list_engines(user: dict = Depends(current_user)):
    """The engines (Docker images) apps run on, beside the repos."""
    from daemon.services import engine_store
    return {"engines": await engine_store.list_engines(), "can_edit": user.get("role") == "admin"}


@router.delete("/api/engines")
async def delete_engine(ref: str, user: dict = Depends(require_admin)):
    from daemon.services import engine_store
    try:
        await engine_store.delete(ref)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"deleted": ref}


@router.get("/api/repos/sources")
async def get_sources(user: dict = Depends(current_user)):
    return {"sources": repo_store.public_sources(), "can_edit": user.get("role") == "admin"}


class SourcesBody(BaseModel):
    sources: list[dict]


@router.put("/api/repos/sources")
async def put_sources(body: SourcesBody, user: dict = Depends(require_admin)):
    try:
        return {"sources": repo_store.save_sources(body.sources), "can_edit": True}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/api/repo-avatars/{org}")
async def org_avatar(org: str, source: str = "hf", user: dict = Depends(current_user)):
    found = await asyncio.to_thread(repo_store.avatar, org, source)
    if not found:
        raise HTTPException(status_code=404, detail="No picture for this org.")
    # HF's generated avatars are SVG: never let one run script if opened directly.
    return FileResponse(found[0], media_type=found[1], headers={
        "Cache-Control": "private, max-age=86400",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})


@router.get("/api/repos/{org}/{name}")
async def get_repo(org: str, name: str, revision: str | None = None,
                   user: dict = Depends(current_user)):
    repo = _repo(org, name)
    used_by = await _used_by(repo)
    raw = f"/api/repos/{repo}/resolve/"
    page = f"/repos/{repo}/files/"
    revs = await asyncio.to_thread(repo_store.revisions, repo)
    if revs:
        snap = repo_store.snapshot_path(repo, revision) if revision else \
            repo_store.repo_dir(repo) / "snapshots" / revs[0]["sha"]
        if snap is None:
            raise HTTPException(status_code=404, detail="No such revision in this clone.")
        sha = snap.name
        readme = snap / "README.md"
        card = readme.read_text(errors="replace") if readme.is_file() else ""
        meta = repo_store.read_meta(repo)
        return {
            "id": repo, "cloned": True, "sha": sha,
            "meta": {k: v for k, v in meta.items() if k != "revisions"},
            "revisions": revs,
            "files": await asyncio.to_thread(repo_store.files, repo, sha),
            "card_html": repo_card.render(card, f"{raw}{sha}/", page),
            "bytes": repo_store.disk_bytes(repo),
            "job": repo_store.job(repo),
            "used_by": used_by,
            "free_bytes": repo_store.free_bytes(),
            "can_edit": user.get("role") == "admin",
        }
    # Not in the store: not ours to show. Only what Clone would take (the
    # whole repo at that version) and where the real one lives.
    base = {"id": repo, "cloned": False, "job": repo_store.job(repo), "used_by": used_by,
            "free_bytes": repo_store.free_bytes(), "can_edit": user.get("role") == "admin"}
    try:
        sha, total = await asyncio.to_thread(repo_store.remote_size, repo, revision)
    except Exception as e:  # noqa: BLE001
        if repo_store.hf_unreachable(e):
            # Offline: the row still shows; only its size waits for the network.
            return {**base, "sha": revision, "bytes": None, "on_hf": None,
                    "note": "Hugging Face can't be reached right now, so its size is unknown."}
        others = [s for s in repo_store.sources() if s["kind"] != "huggingface" and s.get("enabled", True)]
        if not others:
            raise HTTPException(status_code=404, detail=repo_store._hf_error(e, repo)) from e
        return {**base, "sha": revision, "bytes": None, "on_hf": False,
                "note": f"Not on Hugging Face. Clone tries {', '.join(s['name'] for s in others)}."}
    return {**base, "sha": sha, "bytes": total, "on_hf": True}


@router.get("/api/repos/{org}/{name}/resolve/{revision}/{path:path}")
async def repo_file(org: str, name: str, revision: str, path: str,
                    user: dict = Depends(current_user)):
    return _file_response(_repo(org, name), revision, path)


class CloneBody(BaseModel):
    revision: str | None = None
    files: list[str] | None = None
    source: str | None = None      # a source's id; default: the first that has it


@router.post("/api/repos/{org}/{name}/clone")
async def clone_repo(org: str, name: str, body: CloneBody | None = None,
                     user: dict = Depends(require_admin)):
    body = body or CloneBody()
    try:
        return await repo_store.clone(_repo(org, name), body.revision, body.files or None,
                                      by=user.get("email") or user.get("name"), source=body.source)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.delete("/api/repos/{org}/{name}/clone")
async def cancel_clone(org: str, name: str, user: dict = Depends(require_admin)):
    repo = _repo(org, name)
    if not await repo_store.cancel(repo):
        repo_store.dismiss(repo)
    return {"cancelled": repo}


@router.delete("/api/repos/{org}/{name}")
async def delete_repo(org: str, name: str, revision: str | None = None,
                      user: dict = Depends(require_admin)):
    repo = _repo(org, name)
    installed = await get_installed_slugs()
    blocking = [s for s in repo_store.users_of(repo) if s in installed]
    if blocking:
        raise HTTPException(status_code=409, detail=(
            "Installed apps load their weights from this repo: "
            + ", ".join(get_recipes()[s].name for s in blocking) + ". Uninstall them first."))
    if (j := repo_store.job(repo)) and j["state"] == "running":
        raise HTTPException(status_code=409, detail="It is still cloning: cancel that first.")
    await asyncio.to_thread(repo_store.delete, repo, revision)
    return {"deleted": repo, "revision": revision}


class ImportBody(BaseModel):
    image: str
    path: str
    repo: str
    revision: str | None = None
    layout: str = "cache"          # "cache" | "dir"
    prefix: str = ""               # dir: the repo subfolder the image holds


@router.post("/api/repos/import")
async def import_repo(body: ImportBody, user: dict = Depends(require_admin)):
    if body.layout not in ("cache", "dir"):
        raise HTTPException(status_code=400, detail="layout is cache or dir.")
    try:
        return await repo_store.import_from_image(body.image, body.path, body.repo, body.revision,
                                                  body.layout, by=user.get("email"), prefix=body.prefix)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


# ── /hf: the store as the Hugging Face Hub API ──────────────────────────────

def _file_response(repo: str, revision: str, path: str, head: bool = False):
    real = repo_store.resolve_file(repo, revision, path)
    if real is None:
        return JSONResponse({"error": f"{repo}@{revision}: no file {path}"}, status_code=404,
                            headers={"X-Error-Code": "EntryNotFound"})
    snap = repo_store.snapshot_path(repo, revision)
    etag = repo_store.blob_etag(real)
    headers = {
        "ETag": f'"{etag}"',
        "X-Repo-Commit": snap.name if snap else "",
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=31536000, immutable",
    }
    media = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if head:
        headers["Content-Length"] = str(real.stat().st_size)
        return Response(status_code=200, headers=headers, media_type=media)
    return FileResponse(real, headers=headers, media_type=media)


def _hf_not_found(repo: str):
    return JSONResponse({"error": f"Repository {repo} is not cloned on this Hub."},
                        status_code=404, headers={"X-Error-Code": "RepoNotFound"})


@router.get("/hf/api/models/{org}/{name}")
@router.get("/hf/api/models/{org}/{name}/revision/{revision:path}")
async def hf_model_info(org: str, name: str, revision: str | None = None):
    repo = _repo(org, name)
    info = await asyncio.to_thread(repo_store.hf_model_info, repo, revision or "main")
    if info is None and not revision:
        info = await asyncio.to_thread(repo_store.hf_model_info, repo, None)
    return info if info is not None else _hf_not_found(repo)


@router.api_route("/hf/{org}/{name}/resolve/{revision}/{path:path}", methods=["GET", "HEAD"])
async def hf_resolve(request: Request, org: str, name: str, revision: str, path: str):
    repo = _repo(org, name)
    if repo_store.snapshot_path(repo, revision) is None:
        # Asked for "main" of a clone that was taken by sha: serve the newest.
        if revision == "main" and repo_store.revisions(repo):
            revision = repo_store.revisions(repo)[0]["sha"]
        else:
            return _hf_not_found(repo)
    return _file_response(repo, revision, path, head=request.method == "HEAD")
