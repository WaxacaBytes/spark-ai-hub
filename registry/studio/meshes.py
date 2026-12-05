"""What the 3D studios share: running one of the engine's jobs, and the file
formats a model downloads as."""
import heapq
import importlib.util
import io
import os
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import numpy as np
import trimesh
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import studio

FORMATS = {"glb": ("glb", "model/gltf-binary"), "obj": ("obj.zip", "application/zip"),
           "stl": ("stl", "model/stl"), "ply": ("ply", "application/octet-stream")}


def engine_from(path: str):
    """The agents' server as a module: the same models and the same code, run
    from here. What it makes lands among the results."""
    os.environ["OUTPUT_DIR"] = str(studio.RESULTS)
    spec = importlib.util.spec_from_file_location("engine", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["engine"] = module
    spec.loader.exec_module(module)
    return module


def run(job: dict, build, request: dict) -> dict:
    """One engine job, start to finish; `request` is the job as the engine's
    own route writes it. Returns it, done."""
    request |= {"id": job["id"], "status": "queued", "progress": 0, "doing": "", "stop": False}
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(build, request)
        while not running.done():
            request["stop"] = job["id"] in studio.stopping
            job |= {"progress": request["progress"] / 100, "doing": request["doing"]}
            wait([running], 0.5)
    if running.exception() and request["stop"]:
        raise studio.Stopped
    running.result()
    return request


def _parts(scene: trimesh.Scene) -> list:
    """Each mesh with its place in the scene applied."""
    return list(scene.dump())


def fewer(mesh: trimesh.Trimesh, count: int, simplify) -> trimesh.Trimesh:
    """The shape with `count` triangles, or one less: a closed surface has an
    even number. The engine's `simplify` is fast, but it lands a little
    under, and stops far above on a shape of many parts; so it goes part of the
    way, and from there the edges that change the shape least close one by one."""
    mesh = simplify(mesh, max(50_000, count + count // 50))
    v, faces = np.array(mesh.vertices), dict(enumerate(mesh.faces.tolist()))
    around = [set() for _ in v]                     # each vertex's triangles
    for i, face in faces.items():
        for a in face:
            around[a].add(i)
    # What moving a vertex costs: its squared distance to the planes it is on,
    # times how large their triangles are.
    normal = _normals(v, mesh.faces)
    normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-20) ** 0.5
    flat = np.append(normal, -(normal * v[mesh.faces[:, 0]]).sum(1, keepdims=True), 1)
    planes = np.zeros((len(v), 4, 4))
    for corner in mesh.faces.T:
        np.add.at(planes, corner, flat[:, :, None] * flat[:, None, :])

    def meet(a, b):
        """Where each pair of vertices best becomes one, and what that costs."""
        places = np.stack([v[a], v[b], (v[a] + v[b]) / 2])
        at = np.append(places, np.ones((*places.shape[:2], 1)), 2)
        cost = np.einsum("pni,nij,pnj->pn", at, planes[a] + planes[b], at)
        best = cost.argmin(0), np.arange(len(a))
        return places[best], np.abs(cost[best])

    edges = np.unique(np.sort(mesh.faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)), axis=0)
    moved = [0] * len(v)
    todo = [(cost, a, b, 0) for cost, (a, b) in zip(meet(*edges.T)[1].tolist(), edges.tolist())]
    heapq.heapify(todo)
    later, careful = [], True
    while len(faces) > count and (todo or later):
        if not todo:                                # only edges that fold or pinch it are left
            todo, later, careful = later, [], False
            heapq.heapify(todo)
        cost, a, b, when = heapq.heappop(todo)
        if when != moved[a] + moved[b] or not (gone := around[a] & around[b]):
            continue
        place = meet([a], [b])[0][0]
        if careful:
            kept = np.array([faces[i] for i in around[a] ^ around[b]], int).reshape(-1, 3)
            after = v[kept]
            after[(kept == a) | (kept == b)] = place
            turned = (_normals(v, kept) * np.cross(after[:, 1] - after[:, 0], after[:, 2] - after[:, 0])).sum(1) <= 0
            near = [{c for i in around[end] for c in faces[i]} for end in (a, b)]
            if turned.any() or len(near[0] & near[1]) != len(gone) + 2:
                later.append((cost, a, b, when))
                continue
        same = {}                                   # two triangles on the same corners enclose nothing
        for i in (around[a] | around[b]) - gone:
            if (twin := same.setdefault(frozenset(a if c == b else c for c in faces[i]), i)) != i:
                gone |= {i, twin}
        if len(faces) - len(gone) < count - 1:
            continue
        v[a], planes[a] = place, planes[a] + planes[b]
        for i in around[b]:
            if a not in faces[i]:
                faces[i][faces[i].index(b)] = a
        around[a] |= around[b]
        around[b] = set()
        for i in gone:
            for c in faces.pop(i):
                around[c].discard(i)
        moved[a] += 1
        if near := list({c for i in around[a] for c in faces[i]} - {a}):
            for cost, b in zip(meet([a] * len(near), near)[1].tolist(), near):
                heapq.heappush(todo, (cost, a, b, moved[a] + moved[b]))
    return trimesh.Trimesh(v, list(faces.values()))


def _normals(v: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Each as long as its triangle is large."""
    return np.cross(v[faces[:, 1]] - v[faces[:, 0]], v[faces[:, 2]] - v[faces[:, 0]])


def convert(glb: Path, fmt: str, faces: int | None, simplify) -> bytes:
    """The model in another format, as the Hub's own exports are
    (daemon/services/mesh_service.py). `faces` is for a bare shape only: fewer
    would not fit its texture any more."""
    parts = _parts(trimesh.load(glb, force="scene"))
    if faces:
        whole = trimesh.util.concatenate([trimesh.Trimesh(p.vertices, p.faces) for p in parts])
        parts = [fewer(whole, faces, simplify)]
        if fmt == "glb":
            parts[0].visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                baseColorFactor=[124, 124, 141, 255], metallicFactor=0.0, roughnessFactor=0.75))
    if fmt == "glb":
        return trimesh.Scene(parts).export(file_type="glb", include_normals=True)
    if fmt == "stl":
        mesh = trimesh.util.concatenate([trimesh.Trimesh(p.vertices, p.faces, process=False) for p in parts])
        # glTF is Y-up; slicers and CAD read STL as Z-up.
        mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
        return mesh.export(file_type="stl")
    if fmt == "ply":
        for part in parts:
            if isinstance(part.visual, trimesh.visual.TextureVisuals) and part.visual.uv is not None:
                part.visual = part.visual.to_color()        # the texture, sampled at each vertex
        return trimesh.util.concatenate(parts).export(file_type="ply")
    for part in parts:
        if getattr(part.visual, "uv", None) is not None:
            # Or trimesh writes a grey that darkens the texture to 40 %.
            part.visual.material = part.visual.material.to_simple()
            part.visual.material.diffuse = np.full(4, 255, np.uint8)
    obj, files = trimesh.exchange.obj.export_obj(trimesh.Scene(parts), include_texture=True, return_texture=True,
                                                 mtl_name="model.mtl")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("model.obj", obj)
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def add_formats(app: FastAPI, simplify=None) -> None:
    """What a model on the stage needs: the lights it is seen in, and its downloads."""
    app.mount("/lights", StaticFiles(directory=studio.COMMON / "lights"))

    @app.get("/api/results/{result_id}/model")
    def model(result_id: str, format: str = "glb", faces: int | None = None):
        made = studio.result(result_id)
        if format not in FORMATS:
            raise HTTPException(422, f"format is {', '.join(FORMATS)}.")
        faces = max(100, faces) if faces and simplify and not made.get("textured") else None
        path = studio.RESULTS / made["file"]
        data = path.read_bytes() if format == "glb" and not faces else convert(path, format, faces, simplify)
        ending, kind = FORMATS[format]
        return Response(data, media_type=kind,
                        headers={"Content-Disposition": f'attachment; filename="{made["task"]}-{result_id[:6]}.{ending}"'})


def add_examples(app: FastAPI, folder: Path) -> list[str]:
    """Pictures to try it with."""
    names = sorted(p.name for p in folder.iterdir() if p.suffix in (".png", ".webp", ".jpg"))

    @app.get("/examples/{name}")
    def example(name: str):
        if name not in names:
            raise HTTPException(404)
        return FileResponse(folder / name, headers={"Cache-Control": "private, max-age=86400"})

    return names
