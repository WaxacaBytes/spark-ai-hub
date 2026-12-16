"""Engines: the Docker images apps run on.

Weights live in the Repos store; an engine is the code half of an app, the
`image:` its compose names. The Engines page lists every engine on the Spark,
which apps run on it and where it came from, so a big image is never a mystery.

Uninstall asks, as it does for repos, whether to delete an engine no other
installed app runs on. One that is kept is written to data/kept-engines.json
so the orphan sweep (docker_service._prune_orphaned_images) leaves it; it shows
as "Not used" until an app runs on it again or someone deletes it here.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from daemon.config import settings

KEPT_FILE = settings.data_dir / "kept-engines.json"
DATES_FILE = settings.data_dir / "engine-dates.json"
_cache: tuple[float, list[dict]] | None = None


def kept() -> set[str]:
    try:
        return set(json.loads(KEPT_FILE.read_text()))
    except (OSError, ValueError):
        return set()


def _write_kept(refs: set[str]) -> None:
    tmp = KEPT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(refs), indent=1))
    tmp.replace(KEPT_FILE)


def keep(refs) -> None:
    if refs:
        _write_kept(kept() | set(refs))
        invalidate()


def forget(refs) -> None:
    if refs:
        _write_kept(kept() - set(refs))
        invalidate()


def invalidate() -> None:
    global _cache
    _cache = None


def source(ref: str, built: bool) -> str:
    """Where an engine came from, in a word."""
    if built:
        return "Built on install"
    host = _path(ref)[0]
    return {"docker.io": "Docker Hub", "ghcr.io": "GitHub", "nvcr.io": "NVIDIA",
            "quay.io": "Quay"}.get(host, host)


def dockerfiles(recipe_dir) -> dict[str, str]:
    """The build steps of each image this recipe builds itself: {image: Dockerfile}."""
    import yaml
    try:
        services = yaml.safe_load((recipe_dir / "docker-compose.yml").read_text()).get("services") or {}
    except (OSError, AttributeError, yaml.YAMLError):
        return {}
    out = {}
    for svc in services.values():
        build = svc.get("build")
        if not build or not svc.get("image"):
            continue
        build = build if isinstance(build, dict) else {"context": build}
        text = build.get("dockerfile_inline")
        if not text:
            try:
                text = (recipe_dir / build.get("context", ".") / build.get("dockerfile", "Dockerfile")).read_text()
            except OSError:
                text = ""
        out[svc["image"]] = text
    return out


_GITHUB = re.compile(r"https://(?:github\.com|raw\.githubusercontent\.com)/([\w.-]+)/([\w.-]+)"
                     r"(?:@([0-9a-f]{7,40})|/(?:archive/)?([0-9a-f]{7,40})\b)?")


def made_from(dockerfile: str) -> list[dict]:
    """The public sources a build starts from: its base images, then the
    GitHub code it downloads, at the commit it pins when the URL names one."""
    # Neither comments nor the body of a heredoc (a script's own `from x
    # import y` is not a base image).
    lines, end = [], None
    for line in dockerfile.splitlines():
        if end:
            end = None if line.strip() == end else end
            continue
        if not line.lstrip().startswith("#"):
            lines.append(line)
            m = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", line)
            end = m and m[1]
    text = "\n".join(lines)
    stages = set(re.findall(r"^\s*FROM\s.*\sAS\s+(\S+)", text, re.M | re.I))
    bases = re.findall(r"^\s*FROM\s+(?:--\S+\s+)?(\S+)", text, re.M | re.I) + \
        re.findall(r"--from=(\S+)", text)
    out = [{"kind": "image", "name": b.split("@")[0], "ref": b, "url": image_url(b)}
           for b in dict.fromkeys(bases) if b not in stages and b != "scratch" and not b.isdigit()]
    code: dict[str, str] = {}
    urls = list(_GITHUB.finditer(text))
    for m, after in zip(urls, [u.start() for u in urls[1:]] + [len(text)]):
        org, name, at, path = m.groups()
        repo = f"{org}/{name.removesuffix('.git')}"
        # A clone names its commit in the checkout that follows it.
        checkout = re.search(r"\b[0-9a-f]{40}\b", text[m.end():after])
        code[repo] = code.get(repo) or at or path or (checkout[0] if checkout else "")
    for repo, commit in code.items():
        out.append({"kind": "code", "name": repo, "commit": commit,
                    "url": f"https://github.com/{repo}" + (f"/commit/{commit}" if commit else "")})
    return out


def _path(ref: str) -> tuple[str, str]:
    """"ghcr.io/o/x:1" -> ("ghcr.io", "o/x"); Docker Hub's host is implied."""
    name = ref.split("@")[0]
    first = name.split("/", 1)[0]
    host = "docker.io"
    if "/" in name and ("." in first or ":" in first):
        host, name = first, name[len(first) + 1:]
    return host, name.split(":")[0]


def image_url(ref: str) -> str | None:
    """The image's page at its registry, for the ones that have one."""
    host, path = _path(ref)
    if host == "docker.io":
        return f"https://hub.docker.com/r/{path}" if "/" in path else f"https://hub.docker.com/_/{path}"
    return f"https://ghcr.io/{path}" if host == "ghcr.io" else None


def project(ref: str, labels: dict, sources: list[dict]) -> str | None:
    """The GitHub project an engine is: the one whose commit its tag names
    (a build of LTX-2 on top of SGLang is LTX-2), else the one its image says
    it was made from, else the first code its build downloads."""
    tag = ref.split("@")[0].rsplit("/", 1)[-1].partition(":")[2]
    code = [s for s in sources if s["kind"] == "code"]
    for s in code:
        if len(s["commit"]) >= 7 and s["commit"][:7] in tag:
            return s["name"]
    m = re.match(r"https://github\.com/([\w.-]+/[\w.-]+)", labels.get("org.opencontainers.image.source") or "")
    if m:
        return m[1].removesuffix(".git")
    return code[0]["name"] if code else None


def _own_steps(dockerfile: str) -> int:
    """How many steps the last stage adds on top of its base image: each is
    one entry at the top of the image's history."""
    stages: list[tuple[str, str, int]] = []      # (from, name, steps)
    more, heredocs = False, []
    for line in dockerfile.splitlines():
        if heredocs:
            if line.strip() == heredocs[0]:
                heredocs.pop(0)
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not more:
            if m := re.match(r"\s*FROM\s+(?:--\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line, re.I):
                stages.append((m[1], m[2] or "", 0))
            elif stages:
                stages[-1] = (*stages[-1][:2], stages[-1][2] + 1)
        heredocs = re.findall(r"<<-?[\"']?(\w+)", line)
        more = line.rstrip().endswith("\\")
    by_name = {name: (base, n) for base, name, n in stages if name}
    base, _, steps = stages[-1] if stages else ("", "", 0)
    while base in by_name:
        base, n = by_name.pop(base)
        steps += n
    return steps


_base_dates: dict[str, str | None] = {}     # image id -> when its base was published


async def _base_date(image_id: str, dockerfile: str) -> str | None:
    """When the image this one was built on was published."""
    if image_id not in _base_dates:
        proc = await asyncio.create_subprocess_exec(
            "docker", "history", "--format", "{{.CreatedAt}}", image_id,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        dates = out.decode().split()[_own_steps(dockerfile):]
        _base_dates[image_id] = dates[0] if dates else None
    return _base_dates[image_id]


_asked: dict[str, float] = {}               # project@commit -> when GitHub was asked


def _commit_dates(wanted: set[str]) -> dict[str, str]:
    """Dates of "project@commit", as kept. Never waits on the internet: one not
    kept yet is asked of GitHub in the background and shows from the next load."""
    try:
        have = json.loads(DATES_FILE.read_text())
    except (OSError, ValueError):
        have = {}
    ask = [w for w in wanted if w not in have and time.time() - _asked.get(w, 0) > 24 * 3600]
    if ask:
        _asked.update(dict.fromkeys(ask, time.time()))

        def run():
            import httpx
            for key in ask:
                project_, commit = key.split("@")
                try:
                    r = httpx.get(f"https://api.github.com/repos/{project_}/commits/{commit}",
                                  timeout=15, follow_redirects=True)
                    have[key] = r.json()["commit"]["committer"]["date"]
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    continue
            tmp = DATES_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(have, indent=1))
            tmp.replace(DATES_FILE)
            invalidate()

        import threading
        threading.Thread(target=run, daemon=True, name="engine-dates").start()
    return have


async def _add_released(engines: list[dict], built: dict[str, str]) -> None:
    """When each engine's software came out. A downloaded image says so itself.
    One built here carries the day it was installed instead, so it takes the
    date of the code its project is, or of the published image it is built on."""
    commits = {}
    for e in engines:
        code = {s["name"]: s["commit"] for s in e["made_from"] if s["kind"] == "code"}
        if e["project"] in code:
            commits[e["id"]] = f"{e['project']}@{code[e['project']]}" if code[e["project"]] else None
    kept_dates = _commit_dates({c for c in commits.values() if c})
    on_base = [e for e in engines if e["ref"] in built and e["id"] not in commits]
    based = dict(zip([e["id"] for e in on_base],
                     await asyncio.gather(*(_base_date(e["id"], built[e["ref"]]) for e in on_base))))
    for e in engines:
        if e["id"] in commits:
            e["released"] = kept_dates.get(commits[e["id"]] or "")
        else:
            e["released"] = based[e["id"]] if e["id"] in based else e["created"]
        # Some builds stamp year 1 or 1970: no date at all.
        if e["released"] and e["released"] < "2000":
            e["released"] = None


def _matches(ref: str, img: dict) -> bool:
    if "@" in ref:
        name, digest = ref.split("@", 1)
        return any(d.endswith("@" + digest) and _same_name(d.split("@")[0], name)
                   for d in img.get("RepoDigests") or [])
    full = ref if ":" in ref.rsplit("/", 1)[-1] else f"{ref}:latest"
    return full in (img.get("RepoTags") or [])


def _same_name(a: str, b: str) -> bool:
    strip = lambda n: n.removeprefix("docker.io/").removeprefix("library/")  # noqa: E731
    return strip(a) == strip(b)


async def _inspect(refs: list[str]) -> list[dict]:
    if not refs:
        return []
    proc = await asyncio.create_subprocess_exec(
        "docker", "image", "inspect", *refs,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    try:
        return json.loads(out or b"[]")
    except ValueError:
        return []


_UNITS = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


def _bytes(text: str) -> int:
    m = re.match(r"([\d.]+)\s*([kKMGT]?B)$", (text or "").strip())
    return int(float(m[1]) * _UNITS[m[2]]) if m else 0


async def _unique_sizes() -> dict[str, int]:
    """What deleting each image would free: its layers no other image has.
    Engines share base layers (two DeepSeek builds share 350 GB), so an
    image's own size says little about the disk it holds."""
    proc = await asyncio.create_subprocess_exec(
        "docker", "system", "df", "-v", "--format", "{{json .Images}}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    try:
        return {i["ID"]: _bytes(i.get("UniqueSize")) for i in json.loads(out or b"[]")}
    except (ValueError, TypeError, KeyError):
        return {}


async def list_engines() -> list[dict]:
    """Every engine on the Spark that an app names or that was kept, with its
    size, its source and the apps that run on it. Kept 10 s."""
    global _cache
    if _cache and time.time() - _cache[0] < 10:
        return _cache[1]
    from daemon.services.docker_service import _parse_compose_images, get_installed_slugs
    from daemon.services.registry_service import get_recipe_dir, get_recipes
    installed = await get_installed_slugs()
    users: dict[str, list] = {}
    built: dict[str, str] = {}
    for r in get_recipes().values():
        if r.lora:
            continue
        for ref in set(_parse_compose_images(r.slug)):     # an app may start one image twice
            users.setdefault(ref, []).append(r)
        built.update(dockerfiles(get_recipe_dir(r.slug)))
    keep_refs = kept()
    refs = sorted(set(users) | keep_refs)
    images, unique = await asyncio.gather(_inspect(refs), _unique_sizes())
    out, seen = [], set()
    for ref in refs:
        img = next((i for i in images if _matches(ref, i)), None)
        if not img:
            continue
        apps = [{"slug": r.slug, "name": r.name, "installed": r.slug in installed}
                for r in users.get(ref, [])]
        if img["Id"] in seen:       # one image, two names: one engine
            e = next(e for e in out if e["id"] == img["Id"])
            e["apps"] += [a for a in apps if a not in e["apps"]]
            e["in_use"] = sum(a["installed"] for a in e["apps"])
            continue
        seen.add(img["Id"])
        sources = made_from(built[ref]) if ref in built else []
        out.append({
            "ref": ref, "id": img["Id"], "bytes": img.get("Size") or 0,
            "unique_bytes": unique.get(img["Id"], img.get("Size") or 0),
            "created": img.get("Created"), "source": source(ref, ref in built),
            "apps": apps, "in_use": sum(a["installed"] for a in apps), "kept": ref in keep_refs,
            "url": None if ref in built else image_url(ref), "made_from": sources,
            "project": project(ref, (img.get("Config") or {}).get("Labels") or {}, sources),
        })
    # An image that does not say what it is: another version of it, or of
    # what it is built from, may.
    known = {_path(e["ref"]): e["project"] for e in out if e["project"]}
    for e in out:
        e["apps"].sort(key=lambda a: (not a["installed"], a["name"]))
        if not e["project"]:
            names = [e["ref"], *(s["ref"] for s in e["made_from"] if s["kind"] == "image")]
            e["project"] = next((known[_path(n)] for n in names if _path(n) in known), None)
    await _add_released(out, built)
    out.sort(key=lambda e: (-e["in_use"], -e["bytes"]))
    _cache = (time.time(), out)
    return out


async def delete(ref: str) -> None:
    """Delete an engine no installed app runs on. Raises ValueError otherwise."""
    engine = next((e for e in await list_engines() if e["ref"] == ref), None)
    if engine is None:
        raise ValueError("No such engine on this Spark.")
    if engine["in_use"]:
        raise ValueError("An installed app runs on it: uninstall that app first.")
    proc = await asyncio.create_subprocess_exec(
        "docker", "ps", "-a", "-q", "--filter", f"ancestor={engine['id']}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    if out.strip():
        raise ValueError("A container still uses it.")
    proc = await asyncio.create_subprocess_exec(
        "docker", "rmi", ref, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise ValueError(err.decode(errors="replace").strip()[-200:] or "docker rmi failed")
    forget([ref])
