#!/usr/bin/env python3
"""Move LoRA recipes onto the Repos store.

    tools/loras_to_repos.py [--apply] [slug ...]

A LoRA recipe used to build an image holding only its adapter: download the
publisher's file, sometimes rewrite it for its base (fold alphas, split fused
layers, rename keys, expand a LoHa), copy it into a scratch image. Now the
publisher's file is a repo in the store, and the Hub rewrites it at install
(daemon/services/lora_keys.py, which reproduces those builds: verified against
every image on 2026-12-02). So each recipe gets:

  * `weights:` the repo, the pinned revision, the one file (two for the HDR
    IC-LoRA, which ships a text embedding beside it);
  * `lora.file` (and `text_embeddings`) as "org/name/path" in that repo;
  * `lora.convert: <family>` when its build rewrote the file;
  * `docker.build: false`, and no docker-compose.yml or converter script.

Without --apply it prints the plan.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
RECIPES = ROOT / "registry" / "recipes"


def downloads(slug: str) -> list[dict]:
    text = re.sub(r"\\\s*\n\s*", " ", (RECIPES / slug / "docker-compose.yml").read_text())
    out = []
    for m in re.finditer(r"python3?\s+-c\s+\"((?:[^\"\\]|\\.)*)\"", text):
        for node in ast.walk(ast.parse(m.group(1).replace('\\"', '"'))):
            if isinstance(node, ast.ListComp) and isinstance(node.elt, ast.Call):
                call, files = node.elt, ast.literal_eval(node.generators[0].iter)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call, files = node.value, None
            else:
                continue
            if getattr(call.func, "id", getattr(call.func, "attr", None)) != "hf_hub_download":
                continue
            kw = {k.arg: ast.literal_eval(k.value) for k in call.keywords}
            repo = ast.literal_eval(call.args[0]) if call.args else kw["repo_id"]
            if files is None:
                files = [kw.get("filename") or ast.literal_eval(call.args[1])]
            sub = kw.get("subfolder")
            out.append({"repo": repo, "revision": kw.get("revision", ""),
                        "files": [f"{sub}/{f}" if sub else f for f in files]})
    if len(out) != 1:
        raise SystemExit(f"{slug}: expected one download, found {len(out)}")
    return out


def plan(slug: str) -> dict:
    from daemon.services import link_lora_service
    from daemon.services.registry_service import get_recipe
    import yaml
    y = yaml.safe_load((RECIPES / slug / "recipe.yaml").read_text())
    compose = (RECIPES / slug / "docker-compose.yml").read_text()
    d = downloads(slug)[0]
    converts = bool(re.search(r"safe_open|save_file|convert_lo", compose))
    family = link_lora_service.family(get_recipe(y["lora"]["bases"][0])) or "" if converts else None
    adapter = d["files"][0]
    te = y["lora"].get("text_embeddings")
    if te:
        te_file = next(f for f in d["files"] if f.endswith(Path(te).name))
    return {"slug": slug, "repo": d["repo"], "revision": d["revision"], "files": d["files"],
            "file": f"{d['repo']}/{adapter}", "old_file": y["lora"]["file"],
            "text_embeddings": f"{d['repo']}/{te_file}" if te else None, "old_te": te,
            "convert": family}


def apply(p: dict) -> None:
    d = RECIPES / p["slug"]
    y = (d / "recipe.yaml").read_text()
    y = y.replace(f'  file: "{p["old_file"]}"', f'  file: "{p["file"]}"'
                  + (f'\n  # Rewritten for the base at install (daemon/services/lora_keys.py).\n'
                     f'  convert: "{p["convert"]}"' if p["convert"] is not None else ""), 1)
    if p["text_embeddings"]:
        y = y.replace(f'"{p["old_te"]}"', f'"{p["text_embeddings"]}"', 1)
    y = re.sub(r"(\ndocker:\n(?:  .*\n)*?)  build: true\n", r"\1  build: false\n", y, count=1)
    y = re.sub(r"\n  build_time_minutes: [\d.]+", "", y, count=1)
    files = "".join(f'\n      - "{f}"' for f in p["files"])
    y = y.rstrip("\n") + (
        "\n# The publisher's file, kept in your repos; the Hub copies it into a running\n"
        "# base when a render asks for this LoRA (lora_service).\n"
        f"weights:\n  - repo: {p['repo']}\n    revision: \"{p['revision']}\"\n    files:{files}\n")
    assert p["file"] in y and "build: false" in y, p["slug"]
    (d / "recipe.yaml").write_text(y)
    (d / "docker-compose.yml").unlink()
    for f in d.glob("convert_lo*.py"):
        f.unlink()


def main(argv: list[str]) -> int:
    from daemon.services.registry_service import load_recipes
    load_recipes()
    do = "--apply" in argv
    slugs = [a for a in argv if not a.startswith("--")] or sorted(
        p.parent.name for p in RECIPES.glob("*/recipe.yaml")
        if re.search(r"^lora:", p.read_text(), re.M) and (p.parent / "docker-compose.yml").is_file())
    for slug in slugs:
        p = plan(slug)
        print(f"{slug:40} {p['repo']}@{p['revision'][:8] or 'main'}  convert={p['convert']}")
        if do:
            apply(p)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
