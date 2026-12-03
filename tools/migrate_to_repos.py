#!/usr/bin/env python3
"""Move every convertible recipe onto the Repos store, through the Hub.

    HUB_SESSION=<admin session> tools/migrate_to_repos.py [slug ...]

Recipes that are not installed are only rewritten (tools/recipes_to_repos.py).
For an installed one, smallest image first:

  1. its weights move out of its current image into data/repos
     (POST /api/repos/import), unless the store already has them;
  2. its compose and recipe.yaml are rewritten, and the Hub re-reads them;
  3. it is installed again through the Hub (POST /api/recipes/{slug}/install):
     the store fills whatever the image lacked, the stock image is pulled or
     the engine rebuilt without weights, and the old image is pruned, which
     frees its copy of the weights before the next recipe starts.

Stops at the first recipe that fails, leaving it as it was.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import recipes_to_repos as conv  # noqa: E402
from daemon.services import repo_store  # noqa: E402

HUB = os.environ.get("HUB", "http://127.0.0.1:9000")
COOKIE = f"spark_ai_hub_session={os.environ['HUB_SESSION']}"
FLOOR = 25 * 1024**3


def api(method: str, path: str, body=None, timeout=7200):
    req = urllib.request.Request(HUB + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Cookie": COOKIE, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path}: {e.code} {e.read().decode(errors='replace')[:300]}") from e


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def image_bytes(image: str | None) -> int | None:
    if not image:
        return None
    r = subprocess.run(["docker", "image", "inspect", "-f", "{{.Size}}", image], capture_output=True, text=True)
    return int(r.stdout.strip()) if r.returncode == 0 else None


def installed() -> set[str]:
    import sqlite3
    con = sqlite3.connect(f"file:{ROOT}/data/spark-ai-hub.db?mode=ro", uri=True)
    return {r[0] for r in con.execute("select slug from installed_recipes")}


def install(slug: str) -> None:
    api("POST", f"/api/recipes/{slug}/install", {})
    while True:
        time.sleep(5)
        st = api("GET", f"/api/recipes/{slug}/build-status")
        if st["status"] == "done":
            break
    lines = st["lines"]
    for line in lines:
        if line.startswith("[spark-ai-hub] Cloning") or "already in your repos" in line or "Weights ready" in line:
            log(f"   {line[15:]}")
    if not any("installed successfully" in l for l in lines):
        raise RuntimeError("install failed: " + " | ".join(lines[-4:]))


def main(argv: list[str]) -> int:
    inst = installed()
    plans = []
    for slug in argv or sorted(p.name for p in conv.RECIPES.iterdir() if (p / "docker-compose.yml").is_file()):
        try:
            plans.append(conv.plan(slug))
        except conv.Manual:
            continue
    todo_text = [p for p in plans if p["slug"] not in inst]
    todo_inst = sorted((p for p in plans if p["slug"] in inst), key=lambda p: image_bytes(p["old_image"]) or 0)

    for p in todo_text:
        conv.apply(p)
    if todo_text:
        api("POST", "/api/recipes/reload")
        log(f"rewrote {len(todo_text)} recipes that are not installed")

    done = []
    for p in todo_inst:
        slug, old = p["slug"], p["old_image"]
        size = image_bytes(old)
        log(f"== {slug}  ({'image ' + format(size / 1e9, '.0f') + ' GB' if size else 'no image: will clone'})")
        weights = {w["repo"]: w for w in p["weights"]}
        if size:
            for imp in p["imports"]:
                w = weights[imp["repo"]]
                if repo_store.missing_files(imp["repo"], w["revision"], w["files"] or None, w["ignore"] or None) == []:
                    log(f"   {imp['repo']}: already in the store")
                    continue
                free = shutil.disk_usage(ROOT / "data").free
                if free - FLOOR < size:
                    raise SystemExit(f"stop: {free / 1e9:.0f} GB free is too little to copy {imp['repo']} out of {old}")
                t = time.time()
                r = api("POST", "/api/repos/import", {"image": old, "path": imp["path"], "repo": imp["repo"],
                                                      "revision": w["revision"] or None, "layout": imp["layout"],
                                                      "prefix": imp["prefix"]})
                log(f"   {imp['repo']}: imported {r['files']} files, {r['bytes'] / 1e9:.1f} GB in store"
                    f"{', REJECTED ' + str(len(r['rejected'])) if r['rejected'] else ''} ({time.time() - t:.0f}s)")
        conv.apply(p)
        api("POST", "/api/recipes/reload")
        t = time.time()
        install(slug)
        log(f"   installed from the store ({time.time() - t:.0f}s); "
            f"{shutil.disk_usage(ROOT / 'data').free / 1e9:.0f} GB free")
        done.append(slug)
    log(f"done: {len(done)} installed recipes moved, {len(todo_text)} rewritten")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
