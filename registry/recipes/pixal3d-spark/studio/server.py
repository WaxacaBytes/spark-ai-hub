"""Pixal3D's page: one picture of an object, or up to four sides of it, in; a
3D model with PBR textures out.

It runs the server of the agents' Pixal3D (pixal3d-api and pixal3d-mv-api)
from here: the same image, weights and code. The multi-view weights load the
first time they are used.
"""
import functools
import math
import os
import traceback
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import torch
from fastapi import File, Form, HTTPException, UploadFile
from tqdm.std import tqdm

import meshes
import studio

HERE = Path(__file__).parent
engine = meshes.engine_from("/app/server.py")
SIDES = ("front", "left", "back", "right")
FROM = {"single": ("front",), "multi-view": SIDES}
loaded: dict[str, dict] = {}
loader = ThreadPoolExecutor(1)          # loading one after the other, also when a job comes early


def load(mode: str = "single") -> None:
    """Make the engine hold this pipeline; a second one stays beside the first."""
    engine.PIPELINE = mode
    if mode not in loaded:
        os.chdir(engine.PIXAL3D_DIR)
        if not loaded:
            prepare()
        engine.models.clear()
        engine.load_models()
        loaded[mode] = dict(engine.models)
    engine.models.clear()
    engine.models.update(loaded[mode])


def prepare() -> None:
    """Pixal3D loads DINOv3 four times for each pipeline, and both pipelines
    use the same decoders and cut-out model: here each is loaded once. Then
    the hooks for the progress and Stop."""
    import inference        # noqa: F401 - first: it sets what the rest reads as it is imported
    import cumesh
    import o_voxel
    from pixal3d import models as parts
    from pixal3d.pipelines import Pixal3DImageTo3DPipeline, rembg
    from transformers import DINOv3ViTModel

    once = functools.cache
    DINOv3ViTModel.from_pretrained = once(DINOv3ViTModel.from_pretrained)
    parts.from_pretrained = once(parts.from_pretrained)
    rembg.BiRefNet = once(rembg.BiRefNet)
    # Without a branch, torch.hub asks GitHub for it, and waits when offline.
    hub = torch.hub.load
    torch.hub.load = once(lambda repo, *a, **k: hub(f"{repo}:main", *a, **k))

    tqdm.__iter__ = steps
    torch.nn.modules.module.register_module_forward_pre_hook(lambda *_: check())
    xatlas = cumesh.xatlas.Atlas
    for owner, name, doing, progress in (
            (Pixal3DImageTo3DPipeline, "decode_latent", "Building the surface", 64),
            (cumesh, "cuBVH", "Building the surface", 67),
            (cumesh.CuMesh, "simplify", "Building the surface", 70),
            (cumesh.CuMesh, "compute_charts", "Unfolding it", 73), (xatlas, "add_mesh", "Unfolding it", 79),
            (xatlas, "compute_charts", "Unfolding it", 80), (xatlas, "pack_charts", "Unfolding it", 89),
            (o_voxel.postprocess, "grid_sample_3d", "Finishing the texture", 91),
            (o_voxel.postprocess.cv2, "inpaint", "Finishing the texture", 93),
            (engine, "with_transparency", "Saving it", 97)):
        marked(owner, name, doing, progress)


# ------------------------------------------------------------------ progress and Stop

# What the sampler is on, and where its steps start and end: all of it
# measured on a 1024 model with its million triangles.
STAGES = (("Finding the shape", 2, 10), ("Shaping it", 10, 15), ("Adding detail", 16, 46), ("Painting it", 47, 64))
now: dict = {"request": None, "stage": 0}


class Request(dict):
    """The engine's own progress is five fixed numbers; ours comes by step()."""

    def __setitem__(self, key, value):
        if key != "progress":
            super().__setitem__(key, value)


def check() -> None:
    """Called before every layer of every network, so Stop acts at once."""
    if now["request"] is not None and now["request"]["stop"]:
        raise studio.Stopped


def step(doing: str, progress: float) -> None:
    check()
    if now["request"] is not None:
        now["request"].update(doing=doing, progress=progress)


aside = ThreadPoolExecutor()


def marked(owner, name: str, doing: str, progress: float) -> None:
    real = getattr(owner, name)

    @functools.wraps(real)
    def call(*args, **kwargs):
        step(doing, progress)
        if owner.__name__ != "Atlas" or name == "add_mesh":
            made = real(*args, **kwargs)
        else:       # up to half a minute on the CPU: if it is stopped, it ends by itself, unused
            working = aside.submit(real, *args, **kwargs)
            while not working.done():
                check()
                wait([working], 0.5)
            made = working.result()
        check()
        return made

    setattr(owner, name, call)


_steps = tqdm.__iter__


def steps(self):
    if now["request"] is None or self.disable or not self.total:
        yield from _steps(self)
        return
    doing, start, end = STAGES[min(now["stage"], len(STAGES) - 1)]
    now["stage"] += 1
    for n, one in enumerate(_steps(self)):
        step(doing, start + (end - start) * n / self.total)
        yield one
    step(doing, end)


def build(request: dict) -> None:
    """One job of the engine. What it took goes back to the machine, also when
    it was stopped: a traceback holds on to everything the job had."""
    try:
        step("Cutting the object out", 1)
        engine.build(request)
        return
    except Exception as exc:
        if not isinstance(exc, studio.Stopped):
            traceback.print_exc()
        ended = exc.with_traceback(None)
    torch.cuda.empty_cache()
    raise ended


defaults = engine.sampler_defaults


def settings(job: dict) -> dict:
    d = defaults()
    d["ss"] |= {"guidance_strength": job["structure_guidance"], "steps": job["steps"]}
    d["shape"] |= {"guidance_strength": job["shape_guidance"]}
    return d


def make(job: dict, folder: Path) -> dict:
    pictures = {side: studio.open_picture((studio.RESULTS / name).read_bytes())
                for side, name in job["inputs"].items()}
    front = pictures.pop("front")
    loading = loader.submit(load, job["task"])
    while not loading.done():           # if it is stopped here, the next job finds it loaded
        job["doing"] = "Loading the model"
        if job["id"] in studio.stopping:
            raise studio.Stopped
        wait([loading], 0.5)
    loading.result()
    estimate = engine.px.get_camera_params_wild_moge
    if job["angle"]:
        engine.px.get_camera_params_wild_moge = lambda *_, image_resolution=512, mesh_scale=1.0, **__: {
            "camera_angle_x": (angle := math.radians(job["angle"])), "mesh_scale": mesh_scale,
            "distance": engine.px.distance_from_fov(angle, torch.tensor([-1.0, 0.0, 0.0]),
                                                    torch.tensor([0, image_resolution - 1]), mesh_scale,
                                                    image_resolution)["distance_from_x"]}
    engine.sampler_defaults = lambda: settings(job)
    request = Request(image=front, views=pictures, seed=job["seed"], resolution=job["resolution"],
                      faces=job["triangles"], texture_size=job["texture_size"])
    now.update(request=request, stage=0)
    try:
        meshes.run(job, build, request)
    finally:
        now["request"] = None
        engine.px.get_camera_params_wild_moge, engine.sampler_defaults = estimate, defaults
    studio.thumbnail(front, job["id"])
    return {"file": f"{job['id']}.glb"}


app = studio.make_app(HERE / "index.html", ready=lambda: "single" in loaded,
                      extra_state=lambda: {"ready": "single" in loaded, "examples": EXAMPLES})
meshes.add_formats(app)
EXAMPLES = meshes.add_examples(app, HERE / "examples")


@app.post("/api/run")
async def run(task: str = Form(...), front: UploadFile | None = File(None), front_result: str = Form(""),
              left: UploadFile | None = File(None), left_result: str = Form(""),
              back: UploadFile | None = File(None), back_result: str = Form(""),
              right: UploadFile | None = File(None), right_result: str = Form(""),
              resolution: int = Form(1024), texture_size: int = Form(2048),
              triangles: int = Form(1_000_000, ge=10_000, le=1_000_000), steps: int = Form(12, ge=1, le=50),
              structure_guidance: float = Form(7.5, ge=1, le=10), shape_guidance: float = Form(7.5, ge=1, le=10),
              angle: float = Form(0, ge=0, le=170), seed: int | None = Form(None)):
    if task not in FROM or resolution not in engine.RESOLUTIONS or texture_size not in (1024, 2048, 4096):
        raise HTTPException(422, "That choice is not one of the options.")
    given = {"front": (front, front_result), "left": (left, left_result), "back": (back, back_result),
             "right": (right, right_result)}
    pictures = {}
    for side in FROM[task]:
        picture = await studio.picture_from(*given[side], f"The {side} picture", role=side)
        if picture is not None:
            pictures[side] = picture
    if "front" not in pictures:
        raise HTTPException(422, "Add the front picture first." if task == "multi-view" else "Choose a picture first.")
    job = {"id": studio.new_id(), "task": task, "prompt": "", "textured": True, "resolution": resolution,
           "texture_size": texture_size, "triangles": triangles, "steps": steps,
           "structure_guidance": structure_guidance, "shape_guidance": shape_guidance,
           "angle": angle if task == "single" else 0, "seed": studio.seed_or_random(seed)}
    studio.keep_inputs(job, pictures)
    return studio.submit(job, studio.new_folder())


studio.serve(app, make, lambda: loader.submit(load).result())
