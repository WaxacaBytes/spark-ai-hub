#!/usr/bin/env python3
"""Move recipes from baking weights into their image to loading them from the
Hub's Repos (data/repos, daemon/services/repo_store.py).

    tools/recipes_to_repos.py [slug ...]          plan: what would change, and why not
    tools/recipes_to_repos.py --apply [slug ...]  rewrite docker-compose.yml + recipe.yaml

With no slug it covers every recipe. For each one it reads the `AS weights`
build stage: which repos it downloads (snapshot_download / hf_hub_download,
revision, allow/ignore patterns, local_dir or HF cache), and where the final
image's `COPY --from=weights` puts them. It then

  * drops the weights stage and its COPY lines (and the whole build, when
    what is left is a bare `FROM <image>`: the recipe runs the stock image);
  * mounts the app's view of the store read-only where the weights were:
    `../../../data/app-weights/<slug>/hub` for an HF cache,
    `../../../data/app-weights/<slug>/<org>/<name>[/<sub>]` for a local_dir;
  * lists the repos in recipe.yaml `weights:` (repo, revision, files, ignore),
    which install reads to clone what the store lacks.

A recipe it cannot convert safely (a LoRA, a stage that edits the files it
downloaded, two repos into one folder, ...) is listed with the reason and
left alone. `imports` in the plan says where an installed recipe's current
image holds each repo, for POST /api/repos/import, so nothing is downloaded
twice.
"""
from __future__ import annotations

import ast
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RECIPES = ROOT / "registry" / "recipes"
DL_FUNCS = {"snapshot_download", "hf_hub_download"}


class Manual(Exception):
    """This recipe needs a person: the reason says why."""


def _block(lines: list[str], start: int) -> int:
    """End (exclusive) of the indented block under lines[start] (a `key: |`)."""
    indent = len(lines[start]) - len(lines[start].lstrip())
    i = start + 1
    while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
        i += 1
    while i > start + 1 and not lines[i - 1].strip():
        i -= 1
    return i


def _stages(body: list[str]) -> list[tuple[int, int, str]]:
    """(first line, end, name) of each FROM stage in a dockerfile body."""
    starts = [i for i, l in enumerate(body) if re.match(r"\s*FROM\s", l)]
    out = []
    for n, s in enumerate(starts):
        e = starts[n + 1] if n + 1 < len(starts) else len(body)
        # A stage's leading comments belong to it, not to the stage above.
        while e > s + 1 and body[e - 1].strip().startswith("#"):
            e -= 1
        m = re.match(r"\s*FROM\s+(\S+)(?:\s+AS\s+(\S+))?", body[s], re.I)
        out.append((s, e, (m.group(2) or "").lower()))
    # Re-attach comment lines to the next stage.
    fixed = []
    for n, (s, e, name) in enumerate(out):
        nxt = out[n + 1][0] if n + 1 < len(out) else len(body)
        fixed.append((s, nxt if n + 1 == len(out) else e, name))
    return fixed


def _joined(text: str) -> str:
    return re.sub(r"\\\s*\n\s*", " ", text)


def _literal(node):
    try:
        return ast.literal_eval(node)
    except Exception as e:  # noqa: BLE001
        raise Manual(f"non-literal argument in a download call: {ast.unparse(node)}") from e


def _downloads(stage_text: str) -> tuple[list[dict], str | None]:
    """Every download call of the weights stage, and the HF cache root."""
    text = _joined(stage_text)
    env = dict(re.findall(r"\b(HF_HOME|HF_HUB_CACHE)=(\S+)", text))
    cache = env.get("HF_HUB_CACHE") or (env["HF_HOME"].rstrip("/") + "/hub" if "HF_HOME" in env else
                                        "/root/.cache/huggingface/hub")
    out = []
    for m in re.finditer(r"python3?\s+-c\s+\"((?:[^\"\\]|\\.)*)\"", text):
        code = m.group(1).replace('\\"', '"')
        try:
            tree = ast.parse(code)
        except SyntaxError as e:
            raise Manual(f"could not parse its python: {e}") from e
        aliases = set(DL_FUNCS)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for a in node.names:
                    if a.name in DL_FUNCS and a.asname:
                        aliases.add(a.asname)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if fn not in aliases:
                continue
            kind = "file" if fn == "hf_hub_download" or (fn not in DL_FUNCS and "hf_hub" in code) else "snapshot"
            kw = {k.arg: _literal(k.value) for k in node.keywords if k.arg}
            args = [_literal(a) for a in node.args]
            repo = kw.get("repo_id") or (args[0] if args else None)
            d = {"repo": repo, "revision": kw.get("revision") or "",
                 "local_dir": kw.get("local_dir"), "cache_dir": kw.get("cache_dir")}
            if kind == "file":
                fname = kw.get("filename") or (args[1] if len(args) > 1 else None)
                if kw.get("subfolder"):
                    fname = f"{kw['subfolder']}/{fname}"
                d["files"] = [fname]
                d["ignore"] = []
            else:
                allow = kw.get("allow_patterns") or []
                ignore = kw.get("ignore_patterns") or []
                d["files"] = [allow] if isinstance(allow, str) else list(allow)
                d["ignore"] = [ignore] if isinstance(ignore, str) else list(ignore)
            if kw.get("repo_type") not in (None, "model"):
                raise Manual(f"downloads a {kw['repo_type']} repo ({repo})")
            out.append(d)
    for m in re.finditer(r"\b(?:hf|huggingface-cli)\s+download\s+([^;&|\n]*)", text):
        argv = shlex.split(m.group(1))
        repo, rest, d = argv[0], argv[1:], {"files": [], "ignore": [], "revision": "",
                                             "local_dir": None, "cache_dir": None}
        d["repo"] = repo
        i = 0
        while i < len(rest):
            a = rest[i]
            if a in ("--revision", "--local-dir", "--cache-dir", "--include", "--exclude"):
                v = rest[i + 1]; i += 2
                key = {"--revision": "revision", "--local-dir": "local_dir", "--cache-dir": "cache_dir"}.get(a)
                if key:
                    d[key] = v
                elif a == "--include":
                    d["files"].append(v)
                else:
                    d["ignore"].append(v)
            elif a.startswith("--"):
                i += 2 if a in ("--max-workers", "--repo-type", "--token") else 1
            else:
                d["files"].append(a); i += 1
        out.append(d)
    if not out:
        raise Manual("its weights stage downloads nothing it can read")
    return out, cache


def _under(path: str, root: str) -> str | None:
    path, root = posixpath.normpath(path), posixpath.normpath(root)
    if path == root:
        return ""
    if path.startswith(root.rstrip("/") + "/"):
        return path[len(root.rstrip("/")) + 1:]
    return None


def plan(slug: str) -> dict:
    d = RECIPES / slug
    compose = (d / "docker-compose.yml").read_text()
    if slug.startswith("lora-"):
        raise Manual("a LoRA: the Hub copies its files out of the LoRA image (lora_service)")
    if "app-weights/" in compose:
        raise Manual("already loads from the Repos")
    if (d / "Dockerfile").is_file() and "AS weights" in (d / "Dockerfile").read_text():
        raise Manual("its weights stage is in a Dockerfile, not the compose file")
    lines = compose.splitlines()
    inl = [i for i, l in enumerate(lines) if re.match(r"\s*dockerfile_inline:\s*\|", l)]
    targets = [i for i in inl if any(re.match(r"\s*FROM\s+\S+\s+AS\s+weights\b", l, re.I)
                                     for l in lines[i + 1:_block(lines, i)])]
    if not targets:
        raise Manual("no `AS weights` stage")
    if len(targets) > 1:
        raise Manual("more than one service bakes weights")
    start = targets[0]
    end = _block(lines, start)
    body = lines[start + 1:end]
    stages = _stages(body)
    wst = [s for s in stages if s[2] == "weights"]
    if len(wst) != 1:
        raise Manual("not exactly one weights stage")
    ws, we, _ = wst[0]
    # The comment block right above the weights stage is about it: it goes too.
    c = ws
    while c > 0 and body[c - 1].strip().startswith("#"):
        c -= 1
    if c < ws and (c == 0 or not body[c - 1].strip()):
        ws = c
    # So does the blank line that ended it.
    while we < len(body) and not body[we].strip():
        we += 1
    wtext = "\n".join(body[ws:we])
    downloads, cache_root = _downloads(wtext)
    # Anything in the weights stage beyond installing huggingface_hub and
    # downloading changes the files: that cannot be a read-only view.
    for cmd in re.findall(r"^\s*RUN\s+(.*?)(?=^\s*(?:RUN|FROM|ENV|COPY|WORKDIR|ARG)\b|\Z)", _joined(wtext), re.M | re.S):
        c = "\n".join(l for l in cmd.splitlines() if not l.strip().startswith("#"))
        c = re.sub(r"--mount=\S+", "", c)
        c = re.sub(r"HF_TOKEN=\"\$\(cat /run/secrets/hf_token 2>/dev/null\)\"", "", c)
        c = re.sub(r"python3?\s+-c\s+\"(?:[^\"\\]|\\.)*\"", "", c)
        c = re.sub(r"(?:hf|huggingface-cli)\s+download\s+[^;&|\n]*", "", c)
        # Deleting local_dir's .cache bookkeeping: a view never has it.
        c = re.sub(r"rm -rf(?:\s+\S*/\.cache)+", "", c)
        # pip installing only huggingface_hub and its download helpers
        c = re.sub(r"pip3? install(?:\s+(?:-{1,2}[\w-]+|\"?(?:huggingface[_-]hub|hf[_-]xet|hf[_-]transfer)(?:\[[^\]]*\])?(?:[=<>!~]=?[\w.*]+)?\"?))+", "", c)
        if re.sub(r"[\s;&|\\]+|\btrue\b|export\s+\w+=\S*", "", c):
            raise Manual(f"its weights stage also runs: {c.strip()[:100]}")
    # COPY --from=weights in the final stage(s).
    copies = []
    for i, l in enumerate(body):
        m = re.match(r"\s*COPY\s+--from=weights\s+(\S+)\s+(\S+)\s*$", l)
        if m:
            copies.append((i, m.group(1), m.group(2)))
        elif re.search(r"--from=weights", l):
            raise Manual(f"an unusual COPY: {l.strip()}")
    if not copies:
        raise Manual("no COPY --from=weights")
    # Commands after a COPY in the final stage that touch the copied paths
    # edit the weights: not convertible.
    for i, src, dst in copies:
        for later in body[i + 1:]:
            if re.match(r"\s*RUN\b", later) and dst in later:
                raise Manual(f"its image edits {dst} after copying it")

    mounts: dict[str, str] = {}     # container target -> view subpath
    repos: dict[str, dict] = {}
    used_copies = set()
    for dl in downloads:
        repo = dl["repo"]
        if not repo or "/" not in repo:
            raise Manual(f"odd repo id {repo!r}")
        if dl["local_dir"]:
            root, view = dl["local_dir"], f"{repo}"
        else:
            root, view = dl["cache_dir"] or cache_root, "hub"
            if dl["cache_dir"] and not dl["cache_dir"].rstrip("/").endswith("hub"):
                view = "hub"
        placed = False
        for i, src, dst in copies:
            rel = _under(root, src)
            if rel is not None:                    # the COPY takes the whole folder (or more)
                target = posixpath.join(dst, rel) if rel else dst
                sub = view
            else:
                rel2 = _under(src, root)
                if rel2 is None:
                    continue                      # unrelated COPY
                target, sub = dst, posixpath.join(view, rel2) if view != "hub" else None
                if sub is None:
                    raise Manual(f"copies part of an HF cache ({src})")
            if target in mounts and mounts[target] != sub:
                raise Manual(f"two downloads land in {target}")
            mounts[target] = sub
            used_copies.add(i)
            placed = True
        if not placed:
            raise Manual(f"{repo} is downloaded but never copied into the image")
        w = repos.setdefault(repo, {"repo": repo, "revision": dl["revision"], "files": [], "ignore": []})
        if w["revision"] != dl["revision"]:
            raise Manual(f"{repo} at two revisions")
        if not dl["files"]:
            w["whole"] = True
        w["files"] = sorted(set(w["files"]) | set(dl["files"]))
        w["ignore"] = sorted(set(w["ignore"]) | set(dl["ignore"])) if dl["ignore"] or w["ignore"] else []
    for w in repos.values():
        if w.pop("whole", False):
            w["files"] = []
    for i, src, dst in copies:
        if i not in used_copies:
            raise Manual(f"COPY {src} {dst} holds something no download made")

    # The dockerfile without the weights stage and its COPY lines.
    drop = set(range(ws, we)) | {i for i, _, _ in copies}
    rest = [l for i, l in enumerate(body) if i not in drop]
    while rest and not rest[0].strip():
        rest.pop(0)
    meaningful = [l.strip() for l in rest if l.strip() and not l.strip().startswith("#")]
    stock = None
    if len(meaningful) == 1 and re.match(r"FROM\s+\S+$", meaningful[0], re.I):
        stock = meaningful[0].split()[1]
    old_image = None
    m = re.search(r"^\s*image:\s*(\S+)", "\n".join(lines[end:end + 6]), re.M)
    if m:
        old_image = m.group(1)
    # Where the current image holds each repo, so migration moves it out
    # instead of downloading it again: once per repo, from its HF cache if it
    # has one, else from the folder it was copied to.
    imports = []
    hub_target = next((t for t, sub in mounts.items() if sub == "hub"), None)
    for repo, w in repos.items():
        if hub_target and any(dl["repo"] == repo and not dl["local_dir"] for dl in downloads):
            imports.append({"repo": repo, "revision": w["revision"], "path": hub_target,
                            "layout": "cache", "prefix": ""})
            continue
        for target, sub in mounts.items():
            if sub != "hub" and sub.split("/")[:2] == repo.split("/"):
                imports.append({"repo": repo, "revision": w["revision"], "path": target,
                                "layout": "dir", "prefix": "/".join(sub.split("/")[2:])})
    return {"slug": slug, "weights": list(repos.values()), "mounts": mounts, "stock": stock,
            "old_image": old_image, "imports": imports,
            "_edit": {"start": start, "end": end, "rest": rest, "lines": lines}}


def _yaml_list(items: list[str]) -> str:
    return "[" + ", ".join(json.dumps(x) for x in items) + "]"


def apply(p: dict) -> None:
    slug, e = p["slug"], p["_edit"]
    lines, start, end, rest = e["lines"], e["start"], e["end"], e["rest"]
    indent = " " * (len(lines[start]) - len(lines[start].lstrip()))
    out = list(lines)
    if p["stock"]:
        # Drop the whole `build:` mapping this dockerfile_inline sits in.
        b = start
        while b > 0 and not re.match(rf"^{indent[:-2]}build:\s*$", out[b]):
            b -= 1
        bend = _block(out, b)
        out[b:bend] = []
        shift = bend - b
        for i in range(b, len(out)):
            if re.match(r"^\s*image:\s*\S+", out[i]):
                out[i] = re.sub(r"(image:\s*)\S+", rf"\g<1>{p['stock']}", out[i])
                break
    else:
        out[start + 1:end] = rest
        uses_secret = any("secret" in l for l in rest)
        if not uses_secret:
            # build.secrets: [hf_token] is now unused
            for i in range(start, -1, -1):
                if re.match(r"^\s*secrets:\s*$", out[i]) and i > 0 and re.match(rf"^{indent}", out[i]):
                    j = i + 1
                    while j < len(out) and re.match(r"^\s*-\s*hf_token\s*$", out[j]):
                        j += 1
                    if j > i + 1:
                        out[i:j] = []
                    break
                if re.match(r"^\s*build:\s*$", out[i]):
                    break
    text = "\n".join(out) + "\n"
    if "/run/secrets/hf_token" not in text and "id=hf_token" not in text:
        text = re.sub(r"\n(?:\s*\n)*secrets:\n  hf_token:\n    environment: HF_TOKEN\n", "\n", text)
        text = re.sub(r"\n\s*secrets:\n\s*-\s*hf_token\n", "\n", text)

    # The mounts, on the service that held the weights.
    svc = re.search(r"^  ([\w.-]+):\n(?:(?:    .*|\s*)\n)*?    container_name:", text, re.M)
    entries = [f"      - ../../../data/app-weights/{slug}/{sub}:{target}:ro"
               for target, sub in sorted(p["mounts"].items())]
    comment = ("    # Weights come from the Hub's Repos (data/repos), not the image: before\n"
               "    # every launch the Hub links the revisions recipe.yaml pins into this\n"
               "    # app's own read-only view.\n")
    tl = text.splitlines()
    # Find the service block that has the image line we kept/changed.
    svc_start = None
    for i, l in enumerate(tl):
        if re.match(r"^  [\w.-]+:\s*$", l):
            blk = tl[i:_block(tl, i)]
            if any(re.match(r"^    (build|image):", x) for x in blk) and \
               (p["stock"] and any(p["stock"] in x for x in blk) or not p["stock"] and any("dockerfile_inline" in x for x in blk)):
                svc_start = i
                break
    if svc_start is None:
        raise Manual("could not find the service to mount into")
    send = _block(tl, svc_start)
    vol = next((i for i in range(svc_start, send) if re.match(r"^    volumes:\s*$", tl[i])), None)
    if vol is not None:
        tl[vol + 1:vol + 1] = entries
        tl[vol:vol] = comment.rstrip("\n").split("\n")
    else:
        at = next((i for i in range(svc_start, send) if re.match(r"^    (environment|command|ipc|entrypoint|ports|deploy):", tl[i])), send)
        tl[at:at] = comment.rstrip("\n").split("\n") + ["    volumes:"] + entries
    text = "\n".join(tl) + "\n"
    (RECIPES / slug / "docker-compose.yml").write_text(text)

    # recipe.yaml: weights:, and no build when the stock image runs.
    ry = (RECIPES / slug / "recipe.yaml").read_text()
    block = ["weights:"]
    for w in p["weights"]:
        block.append(f"  - repo: {w['repo']}")
        if w["revision"]:
            block.append(f"    revision: {w['revision']}")
        if w["files"]:
            block.append(f"    files: {_yaml_list(w['files'])}")
        if w["ignore"]:
            block.append(f"    ignore: {_yaml_list(w['ignore'])}")
    new = "\n".join(block) + "\n"
    if re.search(r"^weights:", ry, re.M):
        ry = re.sub(r"^weights:\n(?:(?:  .*|\s*)\n)*", new, ry, count=1, flags=re.M)
    elif re.search(r"^weights_gb:.*\n", ry, re.M):
        ry = re.sub(r"^(weights_gb:.*\n)", rf"\g<1>{new}", ry, count=1, flags=re.M)
    else:
        ry = ry.rstrip("\n") + "\n" + new
    if p["stock"]:
        ry = re.sub(r"^(docker:\n(?:  .*\n)*?  build:\s*)true", r"\g<1>false", ry, count=1, flags=re.M)
    (RECIPES / slug / "recipe.yaml").write_text(ry)

    r = subprocess.run(["docker", "compose", "-f", str(RECIPES / slug / "docker-compose.yml"),
                        "config", "-q"], capture_output=True, text=True,
                       env={**os.environ, "HF_TOKEN": "x"})
    if r.returncode != 0:
        raise Manual(f"compose no longer validates: {r.stderr.strip()[:200]}")


def main(argv: list[str]) -> int:
    do_apply = "--apply" in argv
    as_json = "--json" in argv
    slugs = [a for a in argv if not a.startswith("--")] or sorted(
        p.name for p in RECIPES.iterdir() if (p / "docker-compose.yml").is_file())
    ok, manual, results = 0, {}, []
    for slug in slugs:
        try:
            p = plan(slug)
            if do_apply:
                apply(p)
            ok += 1
            results.append({k: v for k, v in p.items() if k != "_edit"})
            if not as_json:
                print(f"OK  {slug}: {', '.join(w['repo'] for w in p['weights'])}"
                      f" -> {', '.join(f'{s}:{t}' for t, s in p['mounts'].items())}"
                      f"{' [stock ' + p['stock'] + ']' if p['stock'] else ' [keeps build]'}")
        except Manual as e:
            manual[slug] = str(e)
            if not as_json:
                print(f"--  {slug}: {e}")
    if as_json:
        print(json.dumps({"ok": results, "manual": manual}, indent=1))
    else:
        print(f"\n{ok} {'converted' if do_apply else 'convertible'}, {len(manual)} left alone")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
