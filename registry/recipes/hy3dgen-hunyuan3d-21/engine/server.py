"""Hunyuan3D 2.1 in the stock SGLang image: a picture in, a 3D model with PBR
materials out.

Speaks the meshes API of SGLang Diffusion's 3D models, so the Hub's 3D tools
(generate_3d / get_3d) treat it like any other; the Hunyuan3D 2.1 app's page
runs this same server.

    POST   /v1/meshes              multipart: `image`, and optionally the
                                   settings of create_mesh below -> a job, at once
    GET    /v1/meshes/{id}         the job: queued, in_progress, completed,
                                   failed, cancelled; `progress`, and `doing` in words
    GET    /v1/meshes/{id}/content the GLB
    GET    /v1/meshes/{id}/cutout  the picture as the model saw it
    DELETE /v1/meshes/{id}         stop the job
    GET    /v1/models, GET /health

SGLang itself serves Hunyuan3D-2, not 2.1, whose shape and paint models are
new. The folders beside this file are the parts of Tencent's code that run them
(github.com/Tencent-Hunyuan/Hunyuan3D-2.1 at 82920d64, its LICENSE and NOTICE
beside them); the image brings everything under them: PyTorch, diffusers, and
SGLang's own builds of Tencent's rasterizer and texture inpainter, its mesh
decimator and xatlas. What is missing in the image is replaced here: the
upscaler's network (basicsr) and the glue that read and wrote mesh files.

The stages: cut the object out (BiRefNet) unless the picture is already
see-through, shape (DiT, then a surface from its volume), fewer faces, UVs,
albedo and metallic-roughness painted from several sides (paint UNet), each
view enlarged four times (Real-ESRGAN), baked into one texture. Jobs run one at
a time.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import itertools
import logging
import math
import os
import sys
import threading
import time
import types
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
import trimesh
import uvicorn
import xatlas
from diffusers import AutoencoderKL, DDIMScheduler, UniPCMultistepScheduler
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image, ImageOps
from safetensors.torch import load_file
from sglang.kernels.ops.diffusion.ext import hunyuan3d_rasterizer, mesh_processor
from sglang.multimodal_gen.runtime.utils.mesh3d_utils import mesh_simplify
from torch import nn

from DifferentiableRenderer.MeshRender import MeshRender
from DifferentiableRenderer.view_processor import ViewProcessor
from hunyuanpaintpbr import Dino_v2, HunyuanPaintPipeline, UNet2p5DConditionModel
from hy3dshape.pipelines import Hunyuan3DDiTFlowMatchingPipeline, export_to_trimesh

log = logging.getLogger("hunyuan3d-2.1")
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s")

MODEL_ID = "hunyuan3d-2.1"
MODELS = Path(os.environ.get("MODELS", "/models"))
HUNYUAN = MODELS / "tencent/Hunyuan3D-2.1"
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "/tmp/meshes"))
MAX_JOBS = 200
CHUNKS = 20_000             # points of the volume read at a time

# Tencent's app: 8 views painted at 768 px, baked at 2048 px into a 4096 px
# texture, saved at half that.
VIEWS, VIEW_SIZE, RENDER_SIZE, BAKE_SIZE = 8, 768, 2048, 4096
PAINT_STEPS = 15
PAINTED_FACES = 40_000      # what Tencent reduces a shape to before painting it

models: dict = {}
jobs: dict[str, dict] = {}
queue: asyncio.Queue[str] | None = None


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ loading


class ResidualDense(nn.Module):
    def __init__(self, width: int = 64, grow: int = 32):
        super().__init__()
        for i in range(1, 6):
            setattr(self, f"conv{i}", nn.Conv2d(width + (i - 1) * grow, width if i == 5 else grow, 3, 1, 1))

    def forward(self, x):
        seen = [x]
        for i in range(1, 5):
            seen.append(F.leaky_relu(getattr(self, f"conv{i}")(torch.cat(seen, 1)), 0.2))
        return self.conv5(torch.cat(seen, 1)) * 0.2 + x


class Block(nn.Module):
    def __init__(self):
        super().__init__()
        self.rdb1, self.rdb2, self.rdb3 = ResidualDense(), ResidualDense(), ResidualDense()

    def forward(self, x):
        return self.rdb3(self.rdb2(self.rdb1(x))) * 0.2 + x


class Upscaler(nn.Module):
    """RealESRGAN_x4plus: a picture four times larger."""

    def __init__(self):
        super().__init__()
        self.conv_first = nn.Conv2d(3, 64, 3, 1, 1)
        self.body = nn.Sequential(*(Block() for _ in range(23)))
        for name in ("conv_body", "conv_up1", "conv_up2", "conv_hr"):
            setattr(self, name, nn.Conv2d(64, 64, 3, 1, 1))
        self.conv_last = nn.Conv2d(64, 3, 3, 1, 1)

    @torch.inference_mode()
    def forward(self, picture: Image.Image) -> Image.Image:
        x = torch.from_numpy(np.array(picture.convert("RGB"))).permute(2, 0, 1)[None].cuda().half() / 255
        x = self.conv_first(x)
        x = x + self.conv_body(self.body(x))
        for conv in (self.conv_up1, self.conv_up2):
            x = F.leaky_relu(conv(F.interpolate(x, scale_factor=2, mode="nearest")), 0.2)
        x = self.conv_last(F.leaky_relu(self.conv_hr(x), 0.2))[0].float().clamp(0, 1)
        return Image.fromarray((x.permute(1, 2, 0) * 255).round().byte().cpu().numpy())


def load_birefnet(folder: Path) -> nn.Module:
    """BiRefNet from its own repo's code. It imports kornia for a filter only
    training uses, and the image has no kornia."""
    stub = types.ModuleType("kornia.filters")
    stub.laplacian = None
    sys.modules.setdefault("kornia", types.ModuleType("kornia"))
    sys.modules.setdefault("kornia.filters", stub)
    package = types.ModuleType("birefnet_repo")
    package.__path__ = [str(folder)]
    sys.modules["birefnet_repo"] = package
    spec = importlib.util.spec_from_file_location("birefnet_repo.birefnet", folder / "birefnet.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    net = module.BiRefNet(bb_pretrained=False)
    net.load_state_dict(load_file(folder / "model.safetensors"))
    return net.eval().cuda().float()


def load_models() -> None:
    """Load everything; if that fails, exit, so the container stops and the Hub
    shows why instead of waiting on a server that will never be ready."""
    t = time.time()
    try:
        # SGLang compiles these two for this GPU the first time they are used.
        hunyuan3d_rasterizer._load_custom_rasterizer()
        mesh_processor.load_mesh_processor()

        shape = HUNYUAN / "hunyuan3d-dit-v2-1"
        models["shape"] = Hunyuan3DDiTFlowMatchingPipeline.from_single_file(
            str(shape / "model.fp16.ckpt"), str(shape / "config.yaml"), device="cuda", dtype=torch.float16)

        paint = HUNYUAN / "hunyuan3d-paintpbr-v2-1"
        # Its text and CLIP encoders are never run: the paint model learned its
        # own words for albedo and metallic-roughness.
        pipe = HunyuanPaintPipeline(
            vae=AutoencoderKL.from_pretrained(paint / "vae", torch_dtype=torch.float16),
            unet=UNet2p5DConditionModel.from_pretrained(str(paint / "unet"), torch_dtype=torch.float16),
            scheduler=UniPCMultistepScheduler.from_config(
                DDIMScheduler.load_config(paint / "scheduler"), timestep_spacing="trailing"),
            text_encoder=None, tokenizer=None, feature_extractor=None)
        pipe.eval()
        pipe.set_progress_bar_config(disable=True)
        models["paint"] = pipe.to("cuda")
        models["dino"] = Dino_v2(str(MODELS / "facebook/dinov2-giant")).to("cuda", torch.float16)

        upscaler = Upscaler()
        upscaler.load_state_dict(torch.load(MODELS / "lllyasviel/Annotators/RealESRGAN_x4plus.pth",
                                            map_location="cpu", weights_only=True)["params_ema"])
        models["upscale"] = upscaler.eval().cuda().half()
        models["cut"] = load_birefnet(MODELS / "ZhengPeng7/BiRefNet")
        models["render"] = MeshRender(default_resolution=RENDER_SIZE, texture_size=BAKE_SIZE)
        models["ready"] = True
    except Exception:  # noqa: BLE001 - logged, then the process ends
        log.exception("loading the models failed")
        os._exit(1)
    log.info("models loaded in %.0f s", time.time() - t)


# ------------------------------------------------------------------ one job


@torch.inference_mode()
def cut_out(picture: Image.Image) -> Image.Image:
    """The object alone, on nothing."""
    rgb = picture.convert("RGB")
    x = torch.from_numpy(np.array(rgb.resize((1024, 1024), Image.BILINEAR))).permute(2, 0, 1)[None].cuda().float() / 255
    mean, std = (torch.tensor(v, device="cuda").view(1, 3, 1, 1) for v in ((0.485, 0.456, 0.406), (0.229, 0.224, 0.225)))
    mask = models["cut"]((x - mean) / std)[-1].sigmoid()[0, 0]
    alpha = Image.fromarray((mask * 255).byte().cpu().numpy()).resize(rgb.size, Image.BILINEAR)
    rgb.putalpha(alpha)
    return rgb


def square(picture: Image.Image) -> Image.Image:
    """The object in the middle of a square: the paint model squeezes any other
    shape into one."""
    picture = picture.crop(picture.getchannel("A").getbbox())
    side = round(max(picture.size) / 0.85)
    canvas = Image.new("RGBA", (side, side))
    canvas.paste(picture, ((side - picture.width) // 2, (side - picture.height) // 2))
    flat = Image.new("RGB", canvas.size, "white")
    flat.paste(canvas, mask=canvas.getchannel("A"))
    return flat


def unwrap(mesh: trimesh.Trimesh):
    """A UV layout: vertices, faces, uv, and the smooth normals of the shape
    before its seams were cut."""
    source, faces, uv = xatlas.parametrize(mesh.vertices, mesh.faces)
    return (np.asarray(mesh.vertices[source], np.float32), np.asarray(faces, np.int32), np.asarray(uv, np.float32),
            np.asarray(mesh.vertex_normals[source], np.float32))


@torch.no_grad()
def paint(mesh: trimesh.Trimesh, picture: Image.Image, seed: int, size: int, step) -> trimesh.Trimesh:
    vertices, faces, uv, normals = unwrap(mesh)
    render = models["render"]
    render.set_mesh(vertices.copy(), faces.copy(), vtx_uv=uv.copy(), uv_idx=faces.copy())
    views = ViewProcessor(types.SimpleNamespace(bake_exp=4), render)

    # Six sides, then up to two more from 30-degree turns a little above and
    # below, whichever see the most that is still unseen.
    azims, elevs, weights = [0, 90, 180, 270, 0, 180], [0, 0, 0, 0, 90, -90], [1, 0.1, 0.5, 0.1, 0.05, 0.05]
    for azim in range(0, 360, 30):
        azims += [azim, azim]
        elevs += [20, -20]
        weights += [0.01, 0.01]
    elevs, azims, weights = views.bake_view_selection(elevs, azims, weights, VIEWS)
    small = (VIEW_SIZE, VIEW_SIZE)
    maps = {"images_normal": views.render_normal_multiview(elevs, azims),
            "images_position": views.render_position_multiview(elevs, azims)}
    # Each stage of the sampler is one step; the pipeline hands it on.
    reference = square(picture).resize((512, 512)).resize(small)
    made = models["paint"](
        [reference], num_inference_steps=PAINT_STEPS, guidance_scale=3.0, width=VIEW_SIZE, height=VIEW_SIZE,
        num_in_batch=len(elevs), dino_hidden_states=models["dino"](reference),
        generator=torch.Generator("cuda").manual_seed(seed),
        callback_on_step_end=lambda pipe, i, t, kw: step("Painting it", 0.45 + 0.35 * (i + 1) / PAINT_STEPS) or {},
        **{name: [[m.resize(small) for m in pictures]] for name, pictures in maps.items()}).images

    def bake(pictures: list[Image.Image], progress: float) -> np.ndarray:
        big = []
        for i, side in enumerate(pictures):
            step("Finishing the texture", progress + 0.06 * i / len(pictures))
            big.append(models["upscale"](side).resize((RENDER_SIZE, RENDER_SIZE)))
        texture, seen = views.bake_from_multiview(big, elevs, azims, weights)
        # Fills what no view saw; comes back as 0-255.
        texture = render.uv_inpaint(texture, (seen.squeeze(-1).cpu().numpy() * 255).astype(np.uint8))
        return np.array(Image.fromarray(texture).resize((size, size), Image.LANCZOS))

    albedo = bake(made[:len(elevs)], 0.82)
    metal_rough = bake(made[len(elevs):], 0.91)
    # glTF reads roughness from green and metal from blue.
    packed = np.stack([np.full((size, size), 255, np.uint8), metal_rough[..., 1], metal_rough[..., 0]], axis=-1)
    textures = [Image.fromarray(albedo), Image.fromarray(packed)]
    for texture in textures:
        texture.format = "JPEG"             # how trimesh stores it in the GLB
    material = trimesh.visual.material.PBRMaterial(
        baseColorTexture=textures[0], metallicRoughnessTexture=textures[1], metallicFactor=1.0, roughnessFactor=1.0)
    return trimesh.Trimesh(vertices, faces, vertex_normals=normals, process=False,
                           visual=trimesh.visual.TextureVisuals(uv=uv, material=material))


def build(job: dict) -> None:
    """One job, on the worker thread. What it took goes back to the machine."""
    try:
        make(job)
    finally:
        torch.cuda.empty_cache()


def make(job: dict) -> None:
    started = time.time()
    job["status"] = "in_progress"
    marks: list[tuple[str, float]] = []

    def step(doing: str, progress: float) -> None:
        if job["stop"]:
            raise Cancelled
        if job["doing"] != doing:
            marks.append((doing, time.time()))
            torch.cuda.empty_cache()        # no stage keeps what the one before it took
        job.update(doing=doing, progress=round(progress * 100, 1))

    picture = job.pop("image")
    share = 0.4 if job["texture"] else 0.8
    step("Cutting the object out", 0.01)
    if job.pop("cut") or picture.getchannel("A").getextrema()[0] == 255:
        picture = cut_out(picture)
    if not picture.getchannel("A").getbbox():
        raise ValueError("No object was found in this picture.")
    picture.save(OUTPUT_DIR / f"{job['id']}.png")

    step("Making the shape", 0.03)
    steps = job["steps"]

    def sampled(i, t, out):
        done = (i + 1) / steps
        step("Making the shape" if done < 1 else "Finding its surface", 0.03 + (share * 0.4 - 0.03) * done)

    # The surface is read a piece at a time, for up to two minutes.
    pieces, read = math.ceil((job["octree"] + 1) ** 3 / CHUNKS), itertools.count()

    def reading(*_):
        step("Finding its surface", share * (0.4 + 0.55 * next(read) / pieces))

    hook = models["shape"].vae.geo_decoder.register_forward_pre_hook(reading)
    try:
        found = models["shape"](
            image=picture, num_inference_steps=steps, guidance_scale=job["guidance"],
            octree_resolution=job["octree"], num_chunks=CHUNKS, generator=torch.manual_seed(job["seed"]),
            output_type="mesh", enable_pbar=False, callback=sampled, callback_steps=1)
    finally:
        hook.remove()
    if found[0] is None:
        raise ValueError("The model made no shape out of this picture.")
    mesh = export_to_trimesh(found)[0]
    log.info("%s: %d faces", job["id"], len(mesh.faces))
    if job["faces"] and len(mesh.faces) > job["faces"]:
        step("Simplifying it", share)
        mesh = mesh_simplify(mesh, job["faces"])
    if job["texture"]:
        step("Laying out the texture", share + 0.03)
        mesh = paint(mesh, picture, job["seed"], job["texture_size"], step)
    else:
        # The viewers' own clay, #b9b9c4; glTF wants it linear.
        mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
            baseColorFactor=[124, 124, 141, 255], metallicFactor=0.0, roughnessFactor=0.75))
    path = OUTPUT_DIR / f"{job['id']}.glb"
    mesh.export(path, include_normals=True)
    job.update(status="completed", progress=100, completed_at=int(time.time()), face_count=len(mesh.faces),
               inference_time_s=round(time.time() - started, 2), file_path=str(path),
               file_size_bytes=path.stat().st_size)
    marks.append(("", time.time()))
    log.info("%s: done in %.0f s (%s)", job["id"], time.time() - started,
             ", ".join(f"{name} {after - at:.1f}" for (name, at), (_, after) in zip(marks, marks[1:])))


async def worker() -> None:
    while True:
        job = jobs.get(await queue.get())
        if job is None or job["stop"]:
            continue
        try:
            await asyncio.to_thread(build, job)
        except Cancelled:
            job.update(status="cancelled")
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            log.exception("job %s failed", job["id"])
            job.update(status="failed", error={"message": str(exc) or type(exc).__name__})


# ------------------------------------------------------------------ the API


@asynccontextmanager
async def lifespan(app: FastAPI):
    global queue
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    queue = asyncio.Queue()
    # Loading takes a while; /health says 503 until it is done.
    threading.Thread(target=load_models, daemon=True).start()
    task = asyncio.create_task(worker())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)
PRIVATE = ("image", "cut", "stop", "file_path")


def public(job: dict) -> dict:
    return {k: v for k, v in job.items() if k not in PRIVATE} | {"object": "mesh"}


def find(job_id: str) -> dict:
    if job_id not in jobs:
        raise HTTPException(404, "Mesh not found")
    return jobs[job_id]


@app.post("/v1/meshes")
async def create_mesh(
    image: UploadFile = File(...),
    seed: int | None = Form(None),
    num_inference_steps: int = Form(30, ge=2, le=100),
    guidance_scale: float = Form(5.0, ge=1, le=20),
    octree_resolution: int = Form(384, ge=16, le=512),      # how finely the surface is read
    texture: bool = Form(True),
    faces: int | None = Form(None, ge=100, le=1_000_000),   # None: 40,000 painted, all of them bare
    texture_size: int = Form(2048, ge=512, le=4096),
    remove_background: bool = Form(False),                  # even if the picture is see-through already
    output_format: str = Form("glb"),
):
    if not models.get("ready"):
        raise HTTPException(503, "Still loading the models.")
    if output_format.lower() != "glb":
        raise HTTPException(422, "Only GLB output is offered.")
    try:
        picture = ImageOps.exif_transpose(Image.open(io.BytesIO(await image.read()))).convert("RGBA")
    except Exception:  # noqa: BLE001 - PIL raises many types
        raise HTTPException(400, "The image is not a readable picture.") from None
    while len(jobs) >= MAX_JOBS:
        old = jobs.pop(next(iter(jobs)))
        for path in OUTPUT_DIR.glob(f"{old['id']}.*"):
            path.unlink(missing_ok=True)
    job_id = uuid.uuid4().hex
    jobs[job_id] = {
        "id": job_id, "model": MODEL_ID, "status": "queued", "progress": 0, "doing": "", "stop": False,
        "created_at": int(time.time()), "format": "glb", "image": picture, "cut": remove_background,
        "seed": seed if seed is not None else int(time.time()) % 2**31, "steps": num_inference_steps,
        "guidance": guidance_scale, "octree": octree_resolution, "texture": texture,
        "faces": faces or (PAINTED_FACES if texture else None), "texture_size": texture_size,
    }
    await queue.put(job_id)
    return public(jobs[job_id])


@app.get("/v1/meshes/{job_id}")
async def get_mesh(job_id: str):
    return public(find(job_id))


@app.delete("/v1/meshes/{job_id}")
async def stop_mesh(job_id: str):
    job = find(job_id)
    job["stop"] = True
    if job["status"] == "queued":
        job["status"] = "cancelled"
    return public(job)


@app.get("/v1/meshes/{job_id}/content")
async def mesh_content(job_id: str):
    job = find(job_id)
    if job["status"] != "completed":
        raise HTTPException(404, "Generation is still in progress")
    return FileResponse(job["file_path"], media_type="model/gltf-binary", filename=f"{job_id}.glb")


@app.get("/v1/meshes/{job_id}/cutout")
async def mesh_cutout(job_id: str):
    path = OUTPUT_DIR / f"{find(job_id)['id']}.png"
    if not path.is_file():
        raise HTTPException(404, "Not cut out yet")
    return FileResponse(path, media_type="image/png")


@app.get("/v1/models")
async def list_models():
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "tencent"}]}


@app.get("/health")
async def health():
    if not models.get("ready"):
        return JSONResponse({"status": "loading"}, status_code=503)
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "30000")))
