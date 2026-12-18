"""The Hub's own model repos: clones of Hugging Face repos kept on the Spark.

Each repo lives under its Hugging Face name, like a git clone:
`data/repos/MiniMaxAI/MiniMax-Music3/` holds the repo's files at its current
revision. Inside it, `.hf/` is a Hugging Face hub cache of that one repo
(`models--org--name/{blobs,snapshots,refs}`): every revision kept, a file
shared by two revisions stored once, the visible files being hardlinks into
it. Beside the cache the Hub keeps `.hub.json`: what Hugging Face said about
the repo when it was cloned (card data, tags, licence, every file with its
size and hash, per revision), so the repo still shows whole — and still
installs — if it ever disappears from Hugging Face. Deleting the folder
frees every byte the repo holds.

Apps never download weights of their own. A recipe lists the repos it needs in
recipe.yaml `weights:` and mounts `data/app-weights/<slug>/` read-only. That
folder is the app's view of the store, rebuilt by the Hub before every launch:
only the revisions and files the recipe pins, as hardlinks into the store, so
it costs no disk. It has two shapes side by side, for the two ways engines
look for weights:

    hub/models--org--name/{refs/main, snapshots/<sha>/...}   HF cache layout
    org/name/...                                             a plain checkout

Install clones whatever the store is missing; uninstall drops the view; the
repo itself stays until someone deletes it on the Repos page.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from daemon.config import settings
from daemon.services.repo_git_fetch import matches, to_fetch, whole_if_close

REPOS_DIR = settings.data_dir / "repos"
VIEWS_DIR = settings.data_dir / "app-weights"
REPO_ID = re.compile(r"^[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*$")
SHA = re.compile(r"^[0-9a-f]{40}$")
META = ".hub.json"
# Never fill the disk to the last byte: a clone must leave this much behind.
DISK_FLOOR = 20 * 1024**3

_jobs: dict[str, dict] = {}            # repo -> live clone/import job
_procs: dict[str, asyncio.subprocess.Process] = {}
_sizes: dict[str, tuple[float, int]] = {}  # repo -> (blobs mtime, bytes)


# ── paths ───────────────────────────────────────────────────────────────────

def valid_repo(repo: str) -> bool:
    return bool(REPO_ID.match(repo)) and ".." not in repo


def home(repo: str) -> Path:
    """data/repos/<org>/<name>: the repo's files, as Hugging Face names them."""
    org, name = repo.split("/", 1)
    return REPOS_DIR / org / name


def cache_root(repo: str) -> Path:
    return home(repo) / ".hf"


def repo_dir(repo: str) -> Path:
    """The repo's Hugging Face cache folder (blobs, snapshots, refs)."""
    org, name = repo.split("/", 1)
    return cache_root(repo) / f"models--{org}--{name}"


def checkout(repo: str) -> None:
    """Make the repo's folder show the files of its current revision (main,
    or the newest cloned), as hardlinks into its cache."""
    sha = _pinned_sha(repo, "main")
    if sha is None:
        revs = revisions(repo)
        sha = revs[0]["sha"] if revs else None
    top = home(repo)
    for entry in list(top.iterdir()) if top.is_dir() else []:
        if entry.name == ".hf":
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    if sha is None:
        return
    snap = repo_dir(repo) / "snapshots" / sha
    for src in snap.rglob("*"):
        if src.is_dir():
            continue
        real = os.path.realpath(src)
        if os.path.isfile(real):
            dst = top / src.relative_to(snap)
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.link(real, dst)


def view_dir(slug: str) -> Path:
    return VIEWS_DIR / slug


def all_repo_ids() -> list[str]:
    out = []
    if REPOS_DIR.is_dir():
        for org in sorted(REPOS_DIR.iterdir()):
            if org.name.startswith(".") or not org.is_dir():
                continue
            for name in sorted(org.iterdir()):
                if (name / ".hf").is_dir() and valid_repo(f"{org.name}/{name.name}"):
                    out.append(f"{org.name}/{name.name}")
    return out


# ── metadata ────────────────────────────────────────────────────────────────

def read_meta(repo: str) -> dict:
    try:
        return json.loads((repo_dir(repo) / META).read_text())
    except (OSError, ValueError):
        return {}


def _write_meta(repo: str, meta: dict) -> None:
    path = repo_dir(repo) / META
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=1, default=str))
    tmp.replace(path)


def _iso(value) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _info_to_meta(info) -> dict:
    """What we keep of a huggingface_hub ModelInfo: everything the repo page
    shows, so it renders the same with Hugging Face gone."""
    card = info.card_data.to_dict() if getattr(info, "card_data", None) else {}
    st = getattr(info, "safetensors", None)
    return {
        "id": info.id,
        "author": info.author or info.id.split("/")[0],
        "pipeline_tag": info.pipeline_tag,
        "library_name": info.library_name,
        "tags": list(info.tags or []),
        "license": card.get("license"),
        "base_model": card.get("base_model"),
        "card_data": card,
        "downloads": info.downloads,
        "likes": info.likes,
        "gated": info.gated,
        "created_at": _iso(info.created_at),
        "last_modified": _iso(info.last_modified),
        "parameters": getattr(st, "total", None) if st else None,
    }


def _siblings(info) -> list[dict]:
    out = []
    for s in info.siblings or []:
        lfs = s.lfs
        out.append({
            "path": s.rfilename,
            "size": (lfs.size if lfs else s.size) or 0,
            "lfs": bool(lfs),
            # The blob's name in the cache: an LFS file is named by its
            # sha256, any other by its git blob id.
            "blob": (lfs.sha256 if lfs else s.blob_id),
        })
    return out


# ── listing ─────────────────────────────────────────────────────────────────

def _dir_bytes(folder: Path) -> int:
    total = 0
    try:
        for entry in os.scandir(folder):
            if entry.is_file(follow_symlinks=False):
                total += entry.stat(follow_symlinks=False).st_size
    except OSError:
        pass
    return total


def disk_bytes(repo: str) -> int:
    """Bytes the repo holds on disk: its blobs, each counted once."""
    blobs = repo_dir(repo) / "blobs"
    try:
        mtime = blobs.stat().st_mtime
    except OSError:
        return 0
    cached = _sizes.get(repo)
    if cached and cached[0] == mtime and repo not in _jobs:
        return cached[1]
    size = _dir_bytes(blobs)
    _sizes[repo] = (mtime, size)
    return size


def revisions(repo: str) -> list[dict]:
    """The revisions on disk, newest first, with the files each has."""
    meta = read_meta(repo)
    known = meta.get("revisions", {})
    snaps = repo_dir(repo) / "snapshots"
    refs = {}
    refs_dir = repo_dir(repo) / "refs"
    if refs_dir.is_dir():
        for ref in refs_dir.rglob("*"):
            if ref.is_file():
                refs.setdefault(ref.read_text().strip(), []).append(str(ref.relative_to(refs_dir)))
    out = []
    if snaps.is_dir():
        for snap in snaps.iterdir():
            rev = known.get(snap.name, {})
            out.append({
                "sha": snap.name,
                "refs": refs.get(snap.name, []),
                "cloned_at": rev.get("cloned_at"),
                "patterns": rev.get("files"),
                "complete": rev.get("complete", False),
                "gone_upstream": rev.get("gone_upstream", False),
            })
    out.sort(key=lambda r: r.get("cloned_at") or "", reverse=True)
    return out


def _summary(repo: str) -> dict:
    meta = read_meta(repo)
    revs = revisions(repo)
    return {
        "id": repo,
        "author": meta.get("author") or repo.split("/")[0],
        "pipeline_tag": meta.get("pipeline_tag"),
        "library_name": meta.get("library_name"),
        "license": meta.get("license"),
        "parameters": meta.get("parameters"),
        "tags": meta.get("tags", [])[:12],
        # Hugging Face marks an adapter by tag (lora, base_model:adapter:...).
        "adapter": any(t.lower() == "lora" or t.startswith("base_model:adapter:")
                       for t in meta.get("tags", [])) or meta.get("library_name") == "peft",
        "bytes": disk_bytes(repo),
        "revisions": len(revs),
        "sha": revs[0]["sha"] if revs else None,
        "complete": bool(revs) and all(r["complete"] for r in revs),
        "partial": any(r["patterns"] for r in revs),
        "cloned_at": meta.get("cloned_at"),
        "created_at": meta.get("created_at"),
        "last_modified": meta.get("last_modified"),
        "source": meta.get("source", "huggingface"),
        "job": job(repo),
    }


def list_repos() -> list[dict]:
    out = [_summary(repo) for repo in all_repo_ids()]
    for repo, j in _jobs.items():       # a first clone before its folder exists
        if not any(r["id"] == repo for r in out) and j["state"] == "running":
            out.append({"id": repo, "author": repo.split("/")[0], "bytes": 0,
                        "revisions": 0, "complete": False, "job": job(repo), "tags": []})
    return out


def snapshot_path(repo: str, revision: str | None) -> Path | None:
    """The snapshot folder for a sha, a ref ("main"), or the newest one."""
    snaps = repo_dir(repo) / "snapshots"
    if not snaps.is_dir():
        return None
    if revision and SHA.match(revision):
        p = snaps / revision
        return p if p.is_dir() else None
    if revision:
        ref = repo_dir(repo) / "refs" / revision
        if ref.is_file():
            p = snaps / ref.read_text().strip()
            return p if p.is_dir() else None
        return None
    revs = revisions(repo)
    return snaps / revs[0]["sha"] if revs else None


def files(repo: str, sha: str) -> list[dict]:
    """Every file of one revision: on disk, or listed by Hugging Face but not
    cloned (a partial clone shows what it left out)."""
    snap = repo_dir(repo) / "snapshots" / sha
    rev = read_meta(repo).get("revisions", {}).get(sha, {})
    listed = {s["path"]: s for s in rev.get("siblings", [])}
    dates = rev.get("dates") or {}
    out, seen = [], set()
    if snap.is_dir():
        for path in sorted(snap.rglob("*")):
            if path.is_dir():
                continue
            rel = str(path.relative_to(snap))
            seen.add(rel)
            try:
                size = path.stat().st_size
            except OSError:
                continue          # a dangling link: a download that never finished
            s = listed.get(rel, {})
            out.append({"path": rel, "size": size, "lfs": s.get("lfs", size > 10_000_000),
                        "here": True, "date": dates.get(rel)})
    for rel, s in listed.items():
        if rel not in seen:
            out.append({"path": rel, "size": s["size"], "lfs": s["lfs"], "here": False,
                        "date": dates.get(rel)})
    out.sort(key=lambda f: f["path"])
    return out


def resolve_file(repo: str, revision: str, path: str) -> Path | None:
    snap = snapshot_path(repo, revision)
    if snap is None:
        return None
    target = (snap / path)
    try:
        real = target.resolve(strict=True)
    except OSError:
        return None
    # Only files of this repo, whatever the path says.
    if not str(real).startswith(str(repo_dir(repo).resolve()) + os.sep):
        return None
    return real if real.is_file() else None


# ── clone jobs ──────────────────────────────────────────────────────────────

def job(repo: str) -> dict | None:
    j = _jobs.get(repo)
    if not j:
        return None
    # Blobs still downloading sit in blobs/ as *.incomplete, so the folder's
    # size grows as the download does.
    done = disk_bytes(repo) - j.get("start_bytes", 0)
    return {**{k: v for k, v in j.items() if k != "start_bytes"},
            "done_bytes": max(0, min(done, j.get("total_bytes") or done))}


def free_bytes() -> int:
    REPOS_DIR.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(REPOS_DIR).free


def _token() -> str | None:
    from daemon.services import hf_token
    return hf_token.read_token() or None


def remote_info(repo: str, revision: str | None = None):
    """Hugging Face's ModelInfo with every file's size and hash. Raises."""
    from huggingface_hub import HfApi
    return HfApi().model_info(repo, revision=revision or None, files_metadata=True,
                              token=_token())


def _remote_dates(repo: str, sha: str) -> dict[str, str]:
    from huggingface_hub import HfApi
    tree = HfApi().list_repo_tree(repo, revision=sha, recursive=True, expand=True, token=_token())
    return {e.path: _iso(e.last_commit.date) for e in tree if getattr(e, "last_commit", None)}


async def remember_dates(repo: str, sha: str) -> None:
    """Keep the date of the last commit to each file of a revision, as Hugging
    Face's file table shows it, so the Files tab has it offline."""
    try:
        dates = await asyncio.to_thread(_remote_dates, repo, sha)
    except Exception:  # noqa: BLE001 - offline, gone, gated: the next start tries again
        return
    # Read and written without an await between: a clone's own writes are safe.
    meta = read_meta(repo) or {}
    if rev := meta.get("revisions", {}).get(sha):
        rev["dates"] = dates
        _write_meta(repo, meta)


async def backfill_dates() -> None:
    """At start-up, in the background: dates for revisions cloned before the
    store kept them (or while offline). Quiet when Hugging Face is out of
    reach; the next start tries again."""
    await asyncio.sleep(60)
    for repo in all_repo_ids():
        for sha, rev in list(read_meta(repo).get("revisions", {}).items()):
            if "dates" in rev or rev.get("gone_upstream") or not SHA.match(sha):
                continue
            if (j := _jobs.get(repo)) and j["state"] == "running":
                continue
            await remember_dates(repo, sha)
            await asyncio.sleep(1)


_sizes: dict[tuple[str, str | None], tuple[float, str, int]] = {}


def remote_size(repo: str, revision: str | None = None) -> tuple[str, int]:
    """The commit a revision names on Hugging Face and the repo's whole size
    there, which is what a clone of it downloads. Kept an hour. Raises."""
    hit = _sizes.get((repo, revision))
    if hit and time.time() - hit[0] < 3600:
        return hit[1], hit[2]
    info = remote_info(repo, revision)
    total = sum(s["size"] for s in _siblings(info))
    _sizes[(repo, revision)] = (time.time(), info.sha, total)
    return info.sha, total


AVATARS_DIR = REPOS_DIR / ".avatars"
_AVATAR_RETRY = 24 * 3600     # an org without one (or HF down) is asked again a day later
_AVATAR_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp",
                 ".gif": "image/gif", ".svg": "image/svg+xml"}
_avatar_busy: set[str] = set()


def _avatar_dir(source: str) -> Path:
    return AVATARS_DIR / "github" if source == "github" else AVATARS_DIR


def _kept_avatar(org: str, source: str = "hf") -> Path | None:
    for f in _avatar_dir(source).glob(f"{org}.*"):
        if f.suffix in _AVATAR_TYPES and f.stem == org:
            return f
    return None


def avatar(org: str, source: str = "hf") -> tuple[Path, str] | None:
    """The org's profile picture as the store keeps it, from Hugging Face or
    (for the engines' projects) GitHub. Never
    waits on the internet: one not kept yet is fetched in the background
    (see fetch_avatar) and shows from the next request on."""
    if not re.match(r"^[A-Za-z0-9][\w.-]*$", org):
        return None
    if f := _kept_avatar(org, source):
        return f, _AVATAR_TYPES[f.suffix]
    fetch_avatar(org, source)
    return None


def fetch_avatar(org: str, source: str = "hf") -> None:
    """Keep the org's picture, in a background thread: when a repo of it is
    cloned (online by then) or first shown. A miss (no picture, or offline)
    is asked again a day later."""
    busy, folder = f"{source}:{org}", _avatar_dir(source)
    if busy in _avatar_busy or not re.match(r"^[A-Za-z0-9][\w.-]*$", org) or _kept_avatar(org, source):
        return
    none = folder / f"{org}.none"
    if none.exists() and time.time() - none.stat().st_mtime < _AVATAR_RETRY:
        return
    _avatar_busy.add(busy)

    def run():
        import httpx
        try:
            folder.mkdir(parents=True, exist_ok=True)
            img = None
            try:
                url = f"https://github.com/{org}.png?size=200" if source == "github" else None
                for kind in () if url else ("organizations", "users"):     # an org id may be either
                    r = httpx.get(f"https://huggingface.co/api/{kind}/{org}/avatar", timeout=10)
                    if r.status_code == 200 and (url := r.json().get("avatarUrl")):
                        break
                img = httpx.get(url, timeout=20, follow_redirects=True) if url else None
            except (httpx.HTTPError, ValueError):
                pass
            ctype = (img.headers.get("content-type", "").split(";")[0].strip()
                     if img is not None and img.status_code == 200 else "")
            ext = next((e for e, t in _AVATAR_TYPES.items() if t == ctype), None)
            if not ext:      # no picture, offline, or not an image
                none.touch()
                return
            dest = folder / f"{org}{ext}"
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(img.content)
            tmp.rename(dest)
            none.unlink(missing_ok=True)
        finally:
            _avatar_busy.discard(busy)

    import threading
    threading.Thread(target=run, daemon=True, name=f"avatar-{org}").start()


def _has_every_file(repo: str, sha: str, rev: dict) -> bool:
    """True once a revision's snapshot holds every file its publisher lists:
    however it was asked for (patterns, an image import), it is then whole."""
    snap = repo_dir(repo) / "snapshots" / sha
    listed = rev.get("siblings") or []
    return bool(listed) and all((snap / s["path"]).exists() for s in listed)


async def clone(repo: str, revision: str | None = None, files_: list[str] | None = None,
                ignore: list[str] | None = None, by: str | None = None,
                source: str | None = None) -> dict:
    """Start cloning one revision of a repo (all of it, or the files that
    match `files_`) from the first source, in the admin's order, that has it
    (or from `source`, by id). Returns the job; raises ValueError when no
    source can start it."""
    if not valid_repo(repo):
        raise ValueError("Not a repo id (org/name).")
    if (j := _jobs.get(repo)) and j["state"] == "running":
        return job(repo)
    fetch_avatar(repo.split("/")[0])     # online now: keep the picture for offline
    tried = []
    for src in sources():
        if not src.get("enabled", True) or (source and src["id"] != source):
            continue
        if src["kind"] == "huggingface":
            try:
                info = await asyncio.to_thread(remote_info, repo, revision)
            except Exception as e:  # noqa: BLE001 - huggingface_hub raises many types
                tried.append(f"{src['name']}: {_hf_error(e, repo)}")
                continue
            return await _clone_hf(repo, revision, files_, ignore, by, info)
        error = await _git_probe(src, repo)
        if error:
            tried.append(f"{src['name']}: {error}")
            continue
        return await _clone_git(src, repo, revision, files_, ignore, by)
    raise ValueError(" · ".join(tried) or "No source is turned on: add one under Sources.")


async def _clone_hf(repo, revision, files_, ignore, by, info) -> dict:
    siblings = _siblings(info)
    blobs = repo_dir(repo) / "blobs"
    files_, ignore = whole_if_close(siblings, blobs, files_, ignore)
    need = sum(to_fetch(siblings, blobs, files_, ignore).values())
    if need + DISK_FLOOR > free_bytes():
        raise ValueError(f"Needs {need / 1e9:.0f} GB and only {(free_bytes() - DISK_FLOOR) / 1e9:.0f} GB is free.")

    meta = read_meta(repo) or {}
    meta.update(_info_to_meta(info))
    meta.setdefault("cloned_at", _now())
    meta.setdefault("cloned_by", by)
    meta["source"] = "huggingface"
    revs = meta.setdefault("revisions", {})
    rev = revs.setdefault(info.sha, {})
    rev.update({"siblings": siblings, "ref": revision or "main"})
    if files_ or ignore:
        if not rev.get("complete") or rev.get("files"):
            rev["files"] = sorted(set((rev.get("files") or [])) | set(files_ or ["*"]))
    else:
        rev["files"] = None
    rev["complete"] = False
    _write_meta(repo, meta)

    _jobs[repo] = {"repo": repo, "sha": info.sha, "state": "running", "started": _now(),
                   "total_bytes": need, "start_bytes": disk_bytes(repo),
                   "error": None, "source": "Hugging Face"}
    asyncio.create_task(_run_clone(repo, info.sha, revision or "main", files_, ignore))
    return job(repo)


# ── sources ─────────────────────────────────────────────────────────────────
#
# Where a clone comes from, tried in order. A repo has the same org/name on
# every source, and a Gitea mirror of a Hugging Face repo keeps its commit
# hashes, so the revisions recipes pin resolve the same on either.

SOURCES_FILE = settings.data_dir / "repo-sources.json"
HUGGING_FACE = {"id": "huggingface", "kind": "huggingface", "name": "Hugging Face",
                "url": "https://huggingface.co", "enabled": True}


def sources() -> list[dict]:
    try:
        saved = json.loads(SOURCES_FILE.read_text())
    except (OSError, ValueError):
        saved = []
    if not any(s.get("kind") == "huggingface" for s in saved):
        saved.append(dict(HUGGING_FACE))
    return saved


def public_sources() -> list[dict]:
    return [{k: v for k, v in s.items() if k != "token"} | {"has_token": bool(s.get("token"))}
            for s in sources()]


def save_sources(items: list[dict]) -> list[dict]:
    """Replace the list. A git source keeps its stored token unless a new one
    is given; Hugging Face's token is the Hub's own HF token."""
    old = {s["id"]: s for s in sources()}
    out, seen = [], set()
    for item in items:
        kind = item.get("kind")
        if kind == "huggingface":
            entry = dict(HUGGING_FACE)
        elif kind == "git":
            url = str(item.get("url", "")).strip().rstrip("/")
            if not re.match(r"^https?://[^\s/]+", url):
                raise ValueError(f"Not a web address: {url!r}")
            sid = item.get("id") or re.sub(r"[^a-z0-9]+", "-", url.split("://", 1)[1].lower()).strip("-")
            entry = {"id": sid, "kind": "git", "url": url,
                     "name": str(item.get("name") or url.split("://", 1)[1]).strip()[:60]}
            token = item.get("token")
            if token:
                entry["token"] = str(token).strip()
            elif sid in old and old[sid].get("token") and not item.get("clear_token"):
                entry["token"] = old[sid]["token"]
        else:
            raise ValueError(f"Unknown source kind {kind!r}")
        if entry["id"] in seen:
            continue
        seen.add(entry["id"])
        entry["enabled"] = bool(item.get("enabled", True))
        out.append(entry)
    SOURCES_FILE.write_text(json.dumps(out, indent=1))
    SOURCES_FILE.chmod(0o600)
    return public_sources()


def _git_url(src: dict, repo: str) -> str:
    return f"{src['url']}/{repo}"


def _git_env(src: dict) -> dict:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if src.get("token"):
        env["REPO_GIT_TOKEN"] = src["token"]
    return env


async def _git_probe(src: dict, repo: str) -> str | None:
    """None when the source has the repo, else why not."""
    cmd = ["git"]
    if src.get("token"):
        import base64
        auth = base64.b64encode(f"hub:{src['token']}".encode()).decode()
        cmd += ["-c", f"http.extraHeader=Authorization: Basic {auth}"]
    proc = await asyncio.create_subprocess_exec(
        *cmd, "ls-remote", "--heads", _git_url(src, repo),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_git_env(src))
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=30)
    except asyncio.TimeoutError:
        proc.kill()
        return "did not answer"
    if proc.returncode == 0 and out.strip():
        return None
    # git exits 128 for "no such repo" and for "no such server" alike: tell
    # them apart, or an unreachable NAS reads as a missing repo.
    msg = err.decode(errors="replace")
    if re.search(r"Could not resolve host|Failed to connect|Connection refused|timed out|No route to host", msg):
        return f"can't be reached at {src['url']}"
    if re.search(r"Authentication failed|\b40[13]\b", msg):
        return "refused its token"
    return "does not have it" if proc.returncode in (0, 128) else msg[-200:]


async def _clone_git(src, repo, revision, files_, ignore, by) -> dict:
    meta = read_meta(repo) or {}
    meta.setdefault("cloned_at", _now())
    meta.setdefault("cloned_by", by)
    meta["source"] = src["name"]
    _write_meta(repo, meta)
    _jobs[repo] = {"repo": repo, "sha": revision if revision and SHA.match(revision) else None,
                   "state": "running", "started": _now(), "total_bytes": 0,
                   "start_bytes": disk_bytes(repo), "error": None, "source": src["name"]}
    asyncio.create_task(_run_git_clone(src, repo, revision or "main", files_, ignore))
    return job(repo)


async def _run_git_clone(src, repo, ref, files_, ignore) -> None:
    repo_dir(repo).mkdir(parents=True, exist_ok=True)
    args = json.dumps({"url": _git_url(src, repo), "revision": ref, "cache": str(repo_dir(repo)),
                       "allow": files_, "ignore": ignore})
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(Path(__file__).with_name("repo_git_fetch.py")), args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_git_env(src))
    _procs[repo] = proc
    out, err = await proc.communicate()
    _procs.pop(repo, None)
    j = _jobs.get(repo, {})
    if proc.returncode == 0:
        result = json.loads(out.decode().strip().splitlines()[-1])
        sha, siblings = result["sha"], result["siblings"]
        meta = read_meta(repo)
        snap = repo_dir(repo) / "snapshots" / sha
        card = (snap / "README.md").read_text(errors="replace") if (snap / "README.md").is_file() else ""
        meta.update(_card_meta(repo, card))
        rev = meta.setdefault("revisions", {}).setdefault(sha, {})
        rev.update({"siblings": siblings, "ref": ref, "complete": True, "cloned_at": _now(),
                    "source": src["name"]})
        rev["files"] = sorted(set(files_ or []) | set(rev.get("files") or [])) if (files_ or ignore) else None
        if _has_every_file(repo, sha, rev):
            rev["files"] = None
        _write_meta(repo, meta)
        await asyncio.to_thread(checkout, repo)
        _sizes.pop(repo, None)
        _jobs.pop(repo, None)
        return
    if j.get("state") == "cancelled":
        _jobs.pop(repo, None)
        return
    tail = (err or b"").decode(errors="replace").strip().splitlines()[-3:]
    j.update(state="failed", error=f"{src['name']}: " + (" ".join(tail)[-400:] or f"exit {proc.returncode}"))


def _card_meta(repo: str, card: str) -> dict:
    """What a git source can tell about a repo: its card's YAML header, which
    is where Hugging Face reads licence, tags and pipeline from too."""
    import yaml
    data = {}
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n", card, re.S)
    if m:
        try:
            data = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            data = {}
    tags = data.get("tags") or []
    return {
        "id": repo, "author": repo.split("/")[0],
        "pipeline_tag": data.get("pipeline_tag"), "library_name": data.get("library_name"),
        "tags": tags if isinstance(tags, list) else [tags],
        "license": data.get("license"), "base_model": data.get("base_model"),
        "card_data": data if isinstance(data, dict) else {},
    }


def hf_unreachable(e: Exception) -> bool:
    """True when Hugging Face could not be asked at all (offline), as opposed
    to answering that it has no such repo or version."""
    return not any(k in type(e).__name__ for k in ("RepositoryNotFound", "RevisionNotFound",
                                                    "Gated", "EntryNotFound"))


def _hf_error(e: Exception, repo: str) -> str:
    name = type(e).__name__
    if "Gated" in name:
        return (f"{repo} is gated: accept its terms at https://huggingface.co/{repo} "
                "with the account whose token the Hub has, then clone again.")
    if "RepositoryNotFound" in name:
        return f"Hugging Face has no repo called {repo} (or it is private to another account)."
    if "RevisionNotFound" in name:
        return f"{repo} has no such revision."
    return f"Could not reach Hugging Face for {repo}: {e}"


async def _run_clone(repo: str, sha: str, ref: str, files_, ignore) -> None:
    args = json.dumps({"repo": repo, "revision": sha, "cache_dir": str(cache_root(repo)),
                       "allow": files_, "ignore": ignore})
    env = {**os.environ, "HF_HUB_DISABLE_XET": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    if t := _token():
        env["HF_TOKEN"] = t
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _FETCH, args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env)
    _procs[repo] = proc
    out, _ = await proc.communicate()
    _procs.pop(repo, None)
    j = _jobs.get(repo, {})
    if proc.returncode == 0:
        meta = read_meta(repo)
        rev = meta.get("revisions", {}).get(sha, {})
        rev["complete"] = True
        rev["cloned_at"] = _now()
        if _has_every_file(repo, sha, rev):
            rev["files"] = None
        _write_meta(repo, meta)
        await remember_dates(repo, sha)
        # Downloaded by sha so the files match what was measured; the branch
        # it was asked by ("main") then points at it, as on Hugging Face.
        if not SHA.match(ref):
            refp = repo_dir(repo) / "refs" / ref
            refp.parent.mkdir(parents=True, exist_ok=True)
            refp.write_text(sha)
        await asyncio.to_thread(checkout, repo)
        _sizes.pop(repo, None)
        _jobs.pop(repo, None)
        return
    if j.get("state") == "cancelled":
        _jobs.pop(repo, None)
        return
    tail = (out or b"").decode(errors="replace").strip().splitlines()[-3:]
    j.update(state="failed", error=" ".join(tail)[-400:] or f"exit {proc.returncode}")


# Runs in a child process so a 300 GB download neither blocks the Hub nor
# dies with it unnoticed; snapshot_download resumes a half-done one.
# huggingface_hub refuses plain HTTP for a file over 50 GB and wants Xet, which
# restarts a broken file from zero; Hugging Face serves those files over plain
# HTTP all the same, so lift the limit and keep the download that resumes.
_FETCH = """
import json, sys
from huggingface_hub import constants, snapshot_download
constants.MAX_HTTP_DOWNLOAD_SIZE = 1 << 62
a = json.loads(sys.argv[1])
snapshot_download(a["repo"], revision=a["revision"], cache_dir=a["cache_dir"],
                  allow_patterns=a["allow"], ignore_patterns=a["ignore"], max_workers=8)
"""


async def cancel(repo: str) -> bool:
    proc = _procs.get(repo)
    if not proc:
        _jobs.pop(repo, None)
        return False
    _jobs[repo]["state"] = "cancelled"
    proc.terminate()
    return True


def dismiss(repo: str) -> None:
    if (j := _jobs.get(repo)) and j["state"] != "running":
        _jobs.pop(repo, None)


async def wait(repo: str):
    """Yield the job while it runs, every 2 s; return when it ends."""
    while (j := _jobs.get(repo)) and j["state"] == "running":
        yield job(repo)
        await asyncio.sleep(2)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── delete ──────────────────────────────────────────────────────────────────

def users_of(repo: str) -> list[str]:
    """Slugs of recipes that take their weights from this repo."""
    from daemon.services.registry_service import get_recipes
    return [r.slug for r in get_recipes().values()
            if any(w.repo == repo for w in (r.weights or [])) and uses_store(r.slug)]


def delete(repo: str, sha: str | None = None) -> None:
    """Remove a repo, or one revision of it (and the blobs only it used)."""
    folder = repo_dir(repo)
    if not folder.is_dir():
        return
    if sha is None or len(revisions(repo)) <= 1:
        shutil.rmtree(home(repo))
        try:
            home(repo).parent.rmdir()       # the org's folder, once it is empty
        except OSError:
            pass
        _sizes.pop(repo, None)
        return
    snap = folder / "snapshots" / sha
    keep = set()
    for other in (folder / "snapshots").iterdir():
        if other.name == sha:
            continue
        for p in other.rglob("*"):
            if p.is_symlink():
                keep.add(os.path.realpath(p))
    for p in snap.rglob("*"):
        if p.is_symlink():
            real = os.path.realpath(p)
            if real not in keep and os.path.exists(real):
                os.unlink(real)
    shutil.rmtree(snap)
    refs = folder / "refs"
    if refs.is_dir():
        for ref in refs.rglob("*"):
            if ref.is_file() and ref.read_text().strip() == sha:
                ref.unlink()
    meta = read_meta(repo)
    meta.get("revisions", {}).pop(sha, None)
    _write_meta(repo, meta)
    checkout(repo)
    _sizes.pop(repo, None)


# ── apps' views ─────────────────────────────────────────────────────────────

def uses_store(slug: str) -> bool:
    """A recipe takes its weights from the store when its compose mounts its
    view (`data/app-weights/<slug>`) — the only way it can see them — or it
    is a store LoRA, which has no container at all."""
    from daemon.services.registry_service import get_recipe_dir
    d = get_recipe_dir(slug)
    try:
        return d is not None and f"app-weights/{slug}" in (d / "docker-compose.yml").read_text()
    except OSError:
        return is_store_lora(slug)


def is_store_lora(slug: str) -> bool:
    """A LoRA recipe with no compose file: its adapter is a file of a repo in
    the store, which the Hub copies into a running base (lora_service)."""
    from daemon.services.registry_service import get_recipe, get_recipe_dir
    recipe, d = get_recipe(slug), get_recipe_dir(slug)
    return bool(recipe and recipe.lora and recipe.weights and d
                and not (d / "docker-compose.yml").is_file())


def lora_file(recipe, source: str | None = None) -> Path | None:
    """Where a store LoRA's adapter (or its `source` file, such as the text
    embeddings beside it) is on this host: in its view, rewritten for its
    base family when it declares `convert`. None for any other LoRA."""
    if not is_store_lora(recipe.slug):
        return None
    rel = source or recipe.lora.file
    if recipe.lora.convert is not None and rel == recipe.lora.file:
        return view_dir(recipe.slug) / "lora" / Path(rel).name
    return view_dir(recipe.slug) / rel


def _pinned_sha(repo: str, revision: str) -> str | None:
    if revision and SHA.match(revision):
        return revision if (repo_dir(repo) / "snapshots" / revision).is_dir() else None
    ref = repo_dir(repo) / "refs" / (revision or "main")
    return ref.read_text().strip() if ref.is_file() else None


def missing_files(repo: str, revision: str, files_, ignore) -> list[str] | None:
    """Files a recipe needs that the store lacks; None when the revision
    itself is not there (so the whole thing has to be cloned)."""
    sha = _pinned_sha(repo, revision)
    if sha is None:
        return None
    rev = read_meta(repo).get("revisions", {}).get(sha, {})
    snap = repo_dir(repo) / "snapshots" / sha
    wanted = [s["path"] for s in rev.get("siblings", []) if matches(s["path"], files_, ignore)]
    if not wanted:            # no record (an import from an image): trust what is there
        return [] if any(snap.rglob("*")) else None
    return [p for p in wanted if not (snap / p).exists()]


async def ensure_for_recipe(slug: str):
    """Install's weights phase: clone what the store lacks, then build the
    app's view. Yields log lines; the last one starts with [error] on failure."""
    from daemon.services.registry_service import get_recipe
    recipe = get_recipe(slug)
    for w in (recipe.weights if recipe else []):
        missing = missing_files(w.repo, w.revision, w.files or None, w.ignore or None)
        if missing == []:
            yield f"[spark-ai-hub] {w.repo}: already in your repos"
            continue
        yield f"[spark-ai-hub] Cloning {w.repo}{'@' + w.revision[:8] if w.revision else ''} into your repos..."
        try:
            await clone(w.repo, w.revision or None, w.files or None, w.ignore or None, by=f"install {slug}")
        except ValueError as e:
            yield f"[error] {e}"
            return
        last = 0.0
        async for j in wait(w.repo):
            if time.monotonic() - last > 15:
                last = time.monotonic()
                total = j.get("total_bytes") or 0
                yield (f"[spark-ai-hub] {w.repo}: {j['done_bytes'] / 1e9:.1f} of {total / 1e9:.1f} GB"
                       if total else f"[spark-ai-hub] {w.repo}: downloading...")
        if (j := _jobs.get(w.repo)) and j["state"] == "failed":
            yield f"[error] Cloning {w.repo} failed: {j['error']}"
            return
        yield f"[spark-ai-hub] {w.repo}: cloned"
    try:
        n = await asyncio.to_thread(build_view, slug)
    except ValueError as e:
        yield f"[error] {e}"
        return
    yield f"[spark-ai-hub] Weights ready: {n} files linked into data/app-weights/{slug}"


def build_view(slug: str) -> int:
    """(Re)build an app's read-only view of the store. Hardlinks only."""
    from daemon.services.registry_service import get_recipe
    recipe = get_recipe(slug)
    out = view_dir(slug)
    tmp = out.with_name(out.name + ".new")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    count = 0
    weights = recipe.weights if recipe else []
    shas: dict[str, str] = {}

    def places(repo: str) -> tuple[Path, Path]:
        """A repo's two faces in the view: its HF cache snapshot, its folder."""
        org, name = repo.split("/", 1)
        return tmp / "hub" / f"models--{org}--{name}" / "snapshots" / shas[repo], tmp / org / name

    def put(dst: Path, real: str | None = None, copy: Path | None = None) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst.unlink()            # a link into the store: never write through it
        if real:
            os.link(real, dst)
        else:
            shutil.copyfile(copy, dst)

    # Repos first, then what is laid over them: files of another repo
    # (`into:`), then the recipe's own overlay/ folder.
    for w in sorted(weights, key=lambda w: bool(w.into)):
        sha = _pinned_sha(w.repo, w.revision)
        if sha is None:
            shutil.rmtree(tmp)
            raise ValueError(f"{w.repo} is not in your repos: install the app again to clone it.")
        if w.into and w.into not in shas:
            shutil.rmtree(tmp)
            raise ValueError(f"{w.repo} goes into {w.into}, which this recipe does not load.")
        shas[w.repo] = sha
        org, name = w.repo.split("/", 1)
        snap = repo_dir(w.repo) / "snapshots" / sha
        if not w.into:
            cache = tmp / "hub" / f"models--{org}--{name}"
            (cache / "refs").mkdir(parents=True, exist_ok=True)
            (cache / "refs" / "main").write_text(sha)
            if w.revision and not SHA.match(w.revision) and w.revision != "main":
                (cache / "refs" / w.revision).parent.mkdir(parents=True, exist_ok=True)
                (cache / "refs" / w.revision).write_text(sha)
        targets = places(w.into or w.repo)
        for src in snap.rglob("*"):
            if src.is_dir():
                continue
            rel = str(src.relative_to(snap))
            if not matches(rel, w.files or None, w.ignore or None):
                continue
            real = os.path.realpath(src)
            if not os.path.isfile(real):
                continue
            for base in targets:
                put(base / rel, real=real)
            count += 1
    from daemon.services.registry_service import get_recipe_dir
    overlay = (get_recipe_dir(slug) or Path("/nonexistent")) / "overlay"
    entries = sorted(p for p in overlay.rglob("*") if p.is_symlink() or p.is_file()) if overlay.is_dir() else []
    for src in entries:
        parts = src.relative_to(overlay).parts
        repo = "/".join(parts[:2])
        if repo not in shas or len(parts) < 3:
            shutil.rmtree(tmp)
            raise ValueError(f"overlay/{'/'.join(parts)}: {repo} is not a repo this recipe loads.")
        real = None
        if src.is_symlink():
            # A link names a file the view already holds, read from where the
            # link sits in the repo's folder (tokenizer-compat/tokenizer.json,
            # or ../../Org/Repo/file of another repo this recipe loads): the
            # view links that file here too, nothing is copied.
            named = Path(os.path.normpath(tmp / parts[0] / parts[1] / Path(*parts[2:]).parent / os.readlink(src)))
            if not (named.is_relative_to(tmp) and named.is_file()):
                shutil.rmtree(tmp)
                raise ValueError(f"overlay/{'/'.join(parts)} names {os.readlink(src)}, which is not in this app's view.")
            real = os.path.realpath(named)
        for base in places(repo):
            put(base / Path(*parts[2:]), real=real, copy=None if real else src)
    if recipe and recipe.lora and recipe.lora.convert is not None and is_store_lora(slug):
        # The publisher's file, rewritten into the names and layout the base
        # reads: a file of the view's own, not a link into the store.
        from daemon.services import lora_keys
        src = tmp / recipe.lora.file
        if not src.is_file():
            shutil.rmtree(tmp)
            raise ValueError(f"{recipe.lora.file} is not in your repos: install the LoRA again.")
        (tmp / "lora").mkdir(exist_ok=True)
        lora_keys.convert(src, tmp / "lora" / src.name, recipe.lora.convert)
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    return count


def drop_view(slug: str) -> None:
    shutil.rmtree(view_dir(slug), ignore_errors=True)


# ── import from an image ────────────────────────────────────────────────────

async def import_from_image(image: str, path: str, repo: str, revision: str | None,
                            layout: str, by: str | None = None, prefix: str = "") -> dict:
    """Move weights an app's old image already holds into the store, instead
    of downloading them again. `layout` is "cache" when `path` is an HF cache
    (`.../hub`, holding models--org--name) or "dir" when it is a plain
    checkout of `revision` (snapshot_download local_dir=...), of the repo's
    subfolder `prefix` when the image took only that.

    A plain checkout carries no hashes, so every file is hashed and kept only
    if it is the file Hugging Face lists at that revision: one that changed
    upstream since the image was built is left for install to download."""
    if not valid_repo(repo):
        raise ValueError("Not a Hugging Face repo id (org/name).")
    fetch_avatar(repo.split("/")[0])
    gone = False
    try:
        info = await asyncio.to_thread(remote_info, repo, revision)
    except Exception as e:  # noqa: BLE001
        if "RevisionNotFound" not in type(e).__name__ or not revision or not SHA.match(revision):
            raise ValueError(_hf_error(e, repo)) from e
        # The pinned revision is gone from Hugging Face (history rewritten):
        # the image holds its only copy. Keep it, hashed here, with the
        # repo's current card and tags.
        info = await asyncio.to_thread(remote_info, repo, None)
        gone = True
    org, name = repo.split("/", 1)
    staging = REPOS_DIR / ".import" / f"{org}--{name}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    src = f"{path.rstrip('/')}/models--{org}--{name}" if layout == "cache" else path.rstrip("/")
    create = await asyncio.create_subprocess_exec(
        # Only created to copy files out, never started: the entrypoint just
        # has to be set, for images that declare none.
        "docker", "create", "--entrypoint", "/bin/true", image,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    cid_b, err = await create.communicate()
    if create.returncode != 0:
        raise ValueError(f"docker create {image}: {err.decode(errors='replace').strip()}")
    cid = cid_b.decode().strip()
    try:
        cmd = f"docker cp {cid}:{src} - | tar -x -C {staging}"
        proc = await asyncio.create_subprocess_shell(
            cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        if proc.returncode != 0:
            shutil.rmtree(staging, ignore_errors=True)
            raise ValueError(f"Copying {src} out of {image} failed: {out.decode(errors='replace')[-300:]}")
    finally:
        rm = await asyncio.create_subprocess_exec(
            "docker", "rm", "-f", cid, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await rm.wait()
    try:
        result = await asyncio.to_thread(_import_staged, staging / Path(src).name, repo, revision,
                                         layout, prefix, info, image, by, gone)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return result


def _git_blob_id(path: Path) -> str:
    import hashlib
    h = hashlib.sha1(f"blob {path.stat().st_size}\0".encode())
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _import_gone(copied: Path, repo: str, sha: str, layout: str, prefix: str, info,
                 upstream: list[dict], image: str, by: str | None) -> dict:
    """Import a revision Hugging Face no longer has: every file is hashed
    here and stored under that hash, as a download would have named it."""
    dest = repo_dir(repo)
    (dest / "blobs").mkdir(parents=True, exist_ok=True)
    snap = dest / "snapshots" / sha
    if layout == "cache":
        src_snap = copied / "snapshots" / sha
        if not src_snap.is_dir():
            raise ValueError(f"{image} has no copy of {repo}@{sha[:8]}")
        files = {str(p.relative_to(src_snap)): Path(os.path.realpath(p))
                 for p in src_snap.rglob("*") if not p.is_dir()}
    else:
        pre = prefix.strip("/") + "/" if prefix.strip("/") else ""
        files = {pre + str(p.relative_to(copied)): p for p in copied.rglob("*")
                 if p.is_file() and not p.is_symlink() and "/.cache/" not in f"/{p.relative_to(copied)}"}
    lfs_paths = {s["path"] for s in upstream if s["lfs"]}
    siblings = []
    for rel, p in sorted(files.items()):
        size = p.stat().st_size
        lfs = rel in lfs_paths or size >= 10_000_000
        name = _sha256(p) if lfs else _git_blob_id(p)
        blob = dest / "blobs" / name
        if not blob.exists():
            os.rename(p, blob)
        link = snap / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink():
            os.symlink(os.path.relpath(blob, link.parent), link)
        siblings.append({"path": rel, "size": size, "lfs": lfs, "blob": name})
    meta = read_meta(repo) or {}
    meta.update(_info_to_meta(info))
    meta.setdefault("cloned_at", _now())
    meta.setdefault("cloned_by", by)
    meta.setdefault("source", "huggingface")
    rev = meta.setdefault("revisions", {}).setdefault(sha, {})
    rev.update({"siblings": siblings, "ref": sha, "cloned_at": rev.get("cloned_at") or _now(),
                "imported_from": image, "gone_upstream": True, "files": None, "complete": True})
    _write_meta(repo, meta)
    checkout(repo)
    _sizes.pop(repo, None)
    return {"repo": repo, "sha": sha, "files": len(siblings), "rejected": [],
            "bytes": disk_bytes(repo), "full": True, "gone_upstream": True}


def _import_staged(copied: Path, repo: str, revision: str | None, layout: str, prefix: str,
                   info, image: str, by: str | None, gone: bool = False) -> dict:
    siblings = _siblings(info)
    if gone:
        return _import_gone(copied, repo, revision, layout, prefix, info, siblings, image, by)
    dest = repo_dir(repo)
    (dest / "blobs").mkdir(parents=True, exist_ok=True)
    moved, rejected = 0, []
    sha = info.sha
    if layout == "cache":
        for sub in ("blobs", "snapshots", "refs"):
            for p in sorted((copied / sub).rglob("*")) if (copied / sub).is_dir() else []:
                target = dest / p.relative_to(copied)
                if p.is_dir() and not p.is_symlink():
                    target.mkdir(parents=True, exist_ok=True)
                elif not target.exists() and not target.is_symlink():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(p, target)
                    moved += 1
        if not (dest / "snapshots" / sha).is_dir():
            # The image was built from an older main: keep the revision it has.
            snaps = sorted((dest / "snapshots").iterdir(), key=lambda q: q.stat().st_mtime) \
                if (dest / "snapshots").is_dir() else []
            if snaps:
                sha = snaps[-1].name
                info = remote_info(repo, sha)
                siblings = _siblings(info)
    else:
        by_path = {s["path"]: s for s in siblings}
        snap = dest / "snapshots" / sha
        pre = prefix.strip("/") + "/" if prefix.strip("/") else ""
        for p in sorted(copied.rglob("*")) if copied.is_dir() else []:
            if p.is_dir() or p.is_symlink():
                continue
            rel = pre + str(p.relative_to(copied))
            s = by_path.get(rel)
            if not s or not s["blob"] or p.stat().st_size != s["size"]:
                continue                 # .cache/ bookkeeping, or not this revision's file
            blob = dest / "blobs" / s["blob"]
            if not blob.exists():
                if (_sha256(p) if s["lfs"] else _git_blob_id(p)) != s["blob"]:
                    rejected.append(rel)
                    continue
                os.rename(p, blob)
            link = snap / rel
            link.parent.mkdir(parents=True, exist_ok=True)
            if not link.is_symlink():
                os.symlink(os.path.relpath(blob, link.parent), link)
            moved += 1
        ref = revision if revision and not SHA.match(revision) else ("main" if not revision else None)
        if ref:
            (dest / "refs").mkdir(exist_ok=True)
            (dest / "refs" / ref).write_text(sha)

    meta = read_meta(repo) or {}
    meta.update(_info_to_meta(info))
    meta.setdefault("cloned_at", _now())
    meta.setdefault("cloned_by", by)
    meta.setdefault("source", "huggingface")
    snapdir = dest / "snapshots" / sha
    have = {str(q.relative_to(snapdir)) for q in snapdir.rglob("*") if not q.is_dir()} \
        if snapdir.is_dir() else set()
    rev = meta.setdefault("revisions", {}).setdefault(sha, {})
    rev.update({"siblings": siblings, "ref": revision or "main", "cloned_at": rev.get("cloned_at") or _now(),
                "imported_from": image})
    full = _has_every_file(repo, sha, rev)
    rev["files"] = None if full else sorted(have)
    rev["complete"] = True
    _write_meta(repo, meta)
    checkout(repo)
    _sizes.pop(repo, None)
    return {"repo": repo, "sha": sha, "files": moved, "rejected": rejected,
            "bytes": disk_bytes(repo), "full": full}


# ── the Hugging Face API, served from the store ─────────────────────────────

def hf_model_info(repo: str, revision: str | None) -> dict | None:
    """/api/models/{repo}[/revision/{rev}] as huggingface_hub expects it."""
    snap = snapshot_path(repo, revision)
    if snap is None:
        return None
    meta = read_meta(repo)
    sha = snap.name
    return {
        "_id": repo, "id": repo, "modelId": repo, "sha": sha,
        "author": meta.get("author"), "private": False, "disabled": False, "gated": False,
        "pipeline_tag": meta.get("pipeline_tag"), "library_name": meta.get("library_name"),
        "tags": meta.get("tags", []), "cardData": meta.get("card_data") or {},
        "lastModified": _hf_date(meta.get("last_modified")), "createdAt": _hf_date(meta.get("created_at")),
        "downloads": meta.get("downloads") or 0, "likes": meta.get("likes") or 0,
        "siblings": [{"rfilename": f["path"]} for f in files(repo, sha) if f["here"]],
    }


def _hf_date(iso: str | None) -> str | None:
    """huggingface_hub parses dates only as Hugging Face writes them:
    2026-03-02T11:26:58.000Z."""
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def blob_etag(path: Path) -> str:
    """The cache names a blob after its hash, which is also its ETag."""
    return path.name
