#!/usr/bin/env python3
"""Can a stranger install every app? (AGENTS.md, principle 9)

Asks the registries, GitHub and Hugging Face, signed in to none of them,
whether what each recipe names is still there: its image or the base images it
is built from, the code its build downloads, and the model revisions it pins.

    .venv/bin/python tools/check_sources.py [slug ...]      # default: all

Exits 1 when something is gone. Reads only; installs and downloads nothing.
"""
from __future__ import annotations

import collections
import concurrent.futures as cf
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from daemon.services.engine_store import dockerfiles, made_from  # noqa: E402

RECIPES = ROOT / "registry" / "recipes"
MANIFESTS = ",".join((
    "application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json"))


def ask(url: str, headers: dict | None = None, method: str = "GET"):
    """(status or error text, headers, body), with no credentials."""
    req = urllib.request.Request(url, headers={"User-Agent": "check-sources", **(headers or {})}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, r.headers, r.read() if method == "GET" else b""
    except urllib.error.HTTPError as e:
        return e.code, e.headers, b""
    except OSError as e:
        return str(e)[:80], {}, b""


def image(ref: str):
    ref = re.sub(r"\$\{[^:}]+:-([^}]+)\}", r"\1", ref)     # ${TAG:-v1} -> v1
    name, _, digest = ref.partition("@")
    first = name.split("/", 1)[0]
    host, path = (first, name[len(first) + 1:]) if "/" in name and re.search(r"[.:]", first) else ("docker.io", name)
    path, _, tag = path.partition(":")
    if host == "docker.io":
        host, path = "registry-1.docker.io", path if "/" in path else f"library/{path}"
    url = f"https://{host}/v2/{path}/manifests/{digest or tag or 'latest'}"
    status, headers, _ = ask(url, {"Accept": MANIFESTS}, "HEAD")
    if status == 401:       # a registry hands anyone a token for a public image
        auth = dict(re.findall(r'(\w+)="([^"]*)"', headers.get("www-authenticate") or ""))
        query = urllib.parse.urlencode({"service": auth.get("service", ""), "scope": f"repository:{path}:pull"})
        status, _, body = ask(f"{auth.get('realm')}?{query}")
        if status != 200:
            return f"{status}: private, or gone"
        token = json.loads(body)
        status, _, _ = ask(url, {"Accept": MANIFESTS, "Authorization":
                                 f"Bearer {token.get('token') or token.get('access_token')}"}, "HEAD")
    return status


def model(key: tuple[str, str]):
    repo, revision = key
    return ask(f"https://huggingface.co/api/models/{repo}/revision/{urllib.parse.quote(revision, safe='')}")[0]


def code(url: str):
    return ask(url, method="HEAD")[0]


def main(slugs: list[str]) -> int:
    need: dict[str, dict] = {k: collections.defaultdict(set) for k in ("image", "code", "model")}
    unpinned = set()
    dirs = [RECIPES / s for s in slugs] if slugs else sorted(p.parent for p in RECIPES.glob("*/recipe.yaml"))
    for d in dirs:
        for w in yaml.safe_load((d / "recipe.yaml").read_text()).get("weights") or []:
            need["model"][(w["repo"], w.get("revision") or "main")].add(d.name)
            if not w.get("revision"):
                unpinned.add(d.name)
        built = dockerfiles(d)
        for text in built.values():
            for s in made_from(text):
                need[s["kind"]][s["ref"] if s["kind"] == "image" else s["url"]].add(d.name)
        compose = d / "docker-compose.yml"
        services = (yaml.safe_load(compose.read_text()).get("services") or {}) if compose.exists() else {}
        for svc in services.values():
            if svc.get("image") and svc["image"] not in built:
                need["image"][svc["image"]].add(d.name)

    gone = 0
    with cf.ThreadPoolExecutor(8) as pool:
        for kind, check in (("image", image), ("code", code), ("model", model)):
            keys = list(need[kind])
            for key, status in zip(keys, pool.map(check, keys)):
                if status != 200:
                    gone += 1
                    what = "@".join(key) if isinstance(key, tuple) else key
                    print(f"GONE  {kind}  {what}  ({status})\n      needed by {', '.join(sorted(need[kind][key]))}")
    print(f"{len(dirs)} recipes: {len(need['image'])} images, {len(need['code'])} code sources, "
          f"{len(need['model'])} model revisions checked, {gone} gone.")
    if unpinned:
        print(f"{len(unpinned)} recipes pin no model revision: they take whatever the publisher has that day.")
    dirty = subprocess.run(["git", "status", "--porcelain", "--", *map(str, dirs)], cwd=ROOT,
                           capture_output=True, text=True).stdout.splitlines()
    if dirty:
        print(f"{len(dirty)} recipe files are not committed: nobody else has them.")
    return 1 if gone else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
