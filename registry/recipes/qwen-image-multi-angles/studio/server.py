"""The camera page: a picture in, the same scene from another position out.

The model is Qwen-Image-2.1 on stock SGLang, as a child of this server, with
the camera-angles LoRA on it from the start.
"""
import base64
import importlib.util
import io
import math
import os
import re
from pathlib import Path

import httpx
from fastapi import File, Form, HTTPException, UploadFile
from PIL import Image

import studio

HERE = Path(__file__).parent
AREAS = {"512": 512 * 512, "1k": 1024 * 1024, "2k": 2048 * 2048}
SHAPES = {"1:1", "4:3", "3:4", "3:2", "2:3", "16:9", "9:16"}

# The camera LoRA's own words for its 96 positions.
AROUND = ("front view", "front-right quarter view", "right side view", "back-right quarter view", "back view",
          "back-left quarter view", "left side view", "front-left quarter view")
HEIGHT = ("low-angle shot", "eye-level shot", "elevated shot", "high-angle shot")
DISTANCE = ("close-up", "medium shot", "wide shot")
CAMERA_SOURCE = Path(os.environ["CAMERA_LORA"])
CAMERA_FILE = Path("/tmp/camera-angles.safetensors")

now: dict = {"job": None, "ready": False}


def on_line(text: str) -> None:
    step, job = re.search(r"\|\s*(\d+)/(\d+) \[", text), now["job"]
    if step and job and int(step[2]) == job["steps"]:
        job["progress"] = .02 + .95 * int(step[1]) / job["steps"]


engine = studio.Engine(
    ["python3", "/studio-common/stoppable.py", "sglang", "serve",
     "--model-path", "/models/Qwen-Image-2.1", "--model-id", "Qwen-Image-2.1",
     "--served-model-name", "Qwen/Qwen-Image-2.1", "--num-gpus", "1", "--host", "127.0.0.1", "--port", "30000",
     "--performance-mode", "speed", "--pin-cpu-memory", "false", "--output-path", "/tmp/sglang-outputs"],
    port=30000, on_line=on_line)


def load() -> None:
    # The LoRA comes with its trainer's layer names; the Hub's own converter
    # (daemon/services/lora_keys.py) turns them into this engine's.
    spec = importlib.util.spec_from_file_location("lora_keys", "/lora_keys.py")
    keys = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(keys)
    keys.convert(CAMERA_SOURCE, CAMERA_FILE, "qwen-image")
    engine.start()
    reply = httpx.post(engine.url + "/v1/set_lora", timeout=900, json={
        "lora_nickname": "camera", "lora_path": str(CAMERA_FILE), "strength": 1.0, "merge_mode": "dynamic"})
    if reply.status_code != 200:
        raise RuntimeError(f"The camera could not be switched on: {reply.text[:200]}")
    now["ready"] = True


# ------------------------------------------------------------------ one job


def size_of(job: dict, picture: Image.Image) -> tuple[int, int]:
    """The model draws in steps of 32 pixels."""
    if job["width"] and job["height"]:
        width, height = job["width"], job["height"]
    else:
        if job["shape"] == "same":
            ratio = picture.width / picture.height
        else:
            w, h = job["shape"].split(":")
            ratio = int(w) / int(h)
        area = AREAS[job["size"]]
        width, height = math.sqrt(area * ratio), math.sqrt(area / ratio)
    return tuple(min(2752, max(256, round(side / 32) * 32)) for side in (width, height))


def words_for(job: dict) -> str:
    around, height, distance = job["camera"]
    return f"<qma> {AROUND[around]} {HEIGHT[height]} {DISTANCE[distance]} {job['prompt']}".strip()


def make(job: dict, folder: Path) -> dict:
    picture = studio.open_picture((studio.RESULTS / job["inputs"]["picture"]).read_bytes())
    width, height = size_of(job, picture)
    engine.begin(job)
    form = {"model": "Qwen/Qwen-Image-2.1", "prompt": words_for(job), "size": f"{width}x{height}", "n": 1,
            "seed": job["seed"], "num_inference_steps": job["steps"], "true_cfg_scale": job["guidance"],
            "response_format": "b64_json", "output_format": "png"}
    if job["guidance"] > 1:         # what to keep out only counts then, and must not be empty
        form["negative_prompt"] = job["avoid"] or " "
    now["job"] = job
    try:
        reply = httpx.post(engine.url + "/v1/images/edits", data={k: str(v) for k, v in form.items()},
                           files=[("image", ("picture.png", _png(picture), "image/png"))], timeout=None)
    finally:
        now["job"] = None
    if reply.status_code != 200:
        raise RuntimeError(f"The model could not make it: {reply.text[:300]}")
    # The model always answers with an alpha channel, faintly uneven even in a solid picture.
    made = Image.open(io.BytesIO(base64.b64decode(reply.json()["data"][0]["b64_json"]))).convert("RGB")
    made.save(studio.RESULTS / f"{job['id']}.png")
    studio.thumbnail(made, job["id"])
    return {"file": f"{job['id']}.png", "width": width, "height": height, "sent": form["prompt"]}


def _png(picture: Image.Image) -> bytes:
    out = io.BytesIO()
    picture.save(out, "PNG")
    return out.getvalue()


# ------------------------------------------------------------------ the web side


app = studio.make_app(HERE / "index.html", ready=lambda: now["ready"], on_stop=lambda job: engine.interrupt(),
                      extra_state=lambda: {"ready": now["ready"]})


@app.post("/api/run")
async def run(picture: UploadFile | None = File(None), picture_result: str = Form(""), picture_role: str = Form(""),
              prompt: str = Form(""), avoid: str = Form(""), shape: str = Form("same"), size: str = Form("1k"),
              width: int = Form(0, ge=0, le=2752), height: int = Form(0, ge=0, le=2752),
              steps: int = Form(30, ge=4, le=100), guidance: float = Form(3.0, ge=1, le=10),
              around: int = Form(0, ge=0, lt=len(AROUND)), tilt: int = Form(1, ge=0, lt=len(HEIGHT)),
              distance: int = Form(1, ge=0, lt=len(DISTANCE)), seed: int | None = Form(None)):
    if size not in AREAS or shape not in SHAPES | {"same"}:
        raise HTTPException(422, "That choice is not one of the options.")
    given = await studio.picture_from(picture, picture_result, "The picture", role=picture_role)
    if given is None:
        raise HTTPException(422, "Add a picture first.")
    job = {"id": studio.new_id(), "task": "camera", "prompt": prompt.strip(), "avoid": avoid.strip(), "shape": shape,
           "size": size, "width": width, "height": height, "steps": steps, "guidance": guidance,
           "camera": [around, tilt, distance], "seed": studio.seed_or_random(seed)}
    studio.keep_inputs(job, {"picture": given})
    return studio.submit(job, studio.new_folder())


studio.serve(app, make, load)
