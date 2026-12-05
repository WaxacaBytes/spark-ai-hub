"""Hunyuan3D 2.1's page: a picture in, a 3D model out, painted or bare.

It runs the server of the agents' Hunyuan3D 2.1 (hy3dgen-hunyuan3d-21/engine,
mounted at /engine) from here: the same image, weights and code.
"""
from pathlib import Path

from fastapi import File, Form, HTTPException, UploadFile

import meshes
import studio

HERE = Path(__file__).parent
engine = meshes.engine_from("/engine/server.py")
DETAIL = (256, 384, 512)


def make(job: dict, folder: Path) -> dict:
    picture = studio.open_picture((studio.RESULTS / job["inputs"]["image"]).read_bytes()).convert("RGBA")
    done = meshes.run(job, engine.build, {
        "image": picture, "cut": job["cut"], "seed": job["seed"], "steps": job["steps"], "guidance": job["guidance"],
        "octree": job["detail"], "texture": job["textured"], "texture_size": job["texture_size"],
        "faces": engine.PAINTED_FACES if job["textured"] else None})
    cutout = studio.RESULTS / f"{job['id']}.png"
    studio.thumbnail(studio.open_picture(cutout.read_bytes()), job["id"])
    cutout.unlink()
    return {"file": f"{job['id']}.glb", "faces": done["face_count"], "fewer": not job["textured"]}


app = studio.make_app(HERE / "index.html", ready=lambda: bool(engine.models.get("ready")),
                      extra_state=lambda: {"ready": bool(engine.models.get("ready")), "examples": EXAMPLES})
meshes.add_formats(app, simplify=engine.mesh_simplify)
EXAMPLES = meshes.add_examples(app, HERE / "examples")


@app.post("/api/run")
async def run(task: str = Form(...), image: UploadFile | None = File(None), image_result: str = Form(""),
              detail: int = Form(384), texture_size: int = Form(2048), steps: int = Form(30, ge=2, le=100),
              guidance: float = Form(5.0, ge=1, le=20), cut: bool = Form(False), seed: int | None = Form(None)):
    picture = await studio.picture_from(image, image_result, role="image")
    if picture is None:
        raise HTTPException(422, "Choose a picture first.")
    if detail not in DETAIL or texture_size not in (2048, 4096) or task not in ("painted", "shape"):
        raise HTTPException(422, "That choice is not one of the options.")
    job = {"id": studio.new_id(), "task": task, "prompt": "", "textured": task == "painted", "detail": detail,
           "texture_size": texture_size, "steps": steps, "guidance": guidance, "cut": cut,
           "seed": studio.seed_or_random(seed)}
    studio.keep_inputs(job, {"image": picture})
    return studio.submit(job, studio.new_folder())


studio.serve(app, make, engine.load_models)
