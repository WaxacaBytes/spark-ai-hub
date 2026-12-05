"""Qwen Image's page: pictures from words, see-through pictures, changes to
pictures, and the same scene from another camera position.

The model is the agents' Qwen-Image-2.1 (sglang-qwen-image-21): the same image,
command and weights, as a child of this server. The camera is a LoRA on it,
switched on for that task and off again for the others.
"""
import base64
import importlib.util
import io
import math
import os
import re
from pathlib import Path

import httpx
from fastapi import Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from PIL import Image

import studio

HERE = Path(__file__).parent
TASKS = {"make", "clear", "edit", "cutout", "camera"}
FROM_PICTURES = {"edit": 10, "cutout": 1, "camera": 1}
AREAS = {"512": 512 * 512, "1k": 1024 * 1024, "2k": 2048 * 2048}
SHAPES = {"1:1", "4:3", "3:4", "3:2", "2:3", "16:9", "9:16"}

# The camera LoRA's own words for its 96 positions.
AROUND = ("front view", "front-right quarter view", "right side view", "back-right quarter view", "back view",
          "back-left quarter view", "left side view", "front-left quarter view")
HEIGHT = ("low-angle shot", "eye-level shot", "elevated shot", "high-angle shot")
DISTANCE = ("close-up", "medium shot", "wide shot")
CAMERA_SOURCE = Path(os.environ["CAMERA_LORA"])
CAMERA_FILE = Path("/tmp/camera-angles.safetensors")

CLEAR = "This is an RGBA image with transparency. {} The image has alpha channel and the background is transparent."
CUTOUT = "Extract {} from the image and place it on a transparent background."

now: dict = {"job": None, "camera": False}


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


# ------------------------------------------------------------------ one job


def size_of(job: dict, pictures: list[Image.Image]) -> tuple[int, int]:
    """The model draws in steps of 32 pixels."""
    if job["width"] and job["height"]:
        width, height = job["width"], job["height"]
    else:
        if job["shape"] == "same":
            ratio = pictures[0].width / pictures[0].height
        else:
            w, h = job["shape"].split(":")
            ratio = int(w) / int(h)
        area = AREAS[job["size"]]
        width, height = math.sqrt(area * ratio), math.sqrt(area / ratio)
    return tuple(min(2752, max(256, round(side / 32) * 32)) for side in (width, height))


def words_for(job: dict) -> str:
    if job["task"] == "clear":
        return CLEAR.format(job["prompt"].rstrip(".") + ".")
    if job["task"] == "cutout":
        return CUTOUT.format(job["prompt"].rstrip(".") or "the main subject")
    if job["task"] == "camera":
        around, height, distance = job["camera"]
        return f"<qma> {AROUND[around]} {HEIGHT[height]} {DISTANCE[distance]} {job['prompt']}".strip()
    return job["prompt"]


def set_camera(on: bool) -> None:
    if now["camera"] == on:
        return
    if on:
        reply = httpx.post(engine.url + "/v1/set_lora", timeout=600, json={
            "lora_nickname": "camera", "lora_path": str(CAMERA_FILE), "strength": 1.0, "merge_mode": "dynamic"})
    else:
        reply = httpx.post(engine.url + "/v1/unmerge_lora_weights", timeout=600, json={"target": "all"})
    if reply.status_code != 200:
        raise RuntimeError(f"The camera could not be switched {'on' if on else 'off'}: {reply.text[:200]}")
    now["camera"] = on


def make(job: dict, folder: Path) -> dict:
    pictures = [studio.open_picture((studio.RESULTS / name).read_bytes()) for name in job.get("inputs", {}).values()]
    width, height = size_of(job, pictures)
    engine.begin(job)
    if job["task"] == "camera" and not now["camera"]:
        job["doing"] = "Getting the camera ready"       # a minute and a half the first time, then at once
    set_camera(job["task"] == "camera")
    job["doing"] = ""
    form = {"model": "Qwen/Qwen-Image-2.1", "prompt": words_for(job), "size": f"{width}x{height}", "n": 1,
            "seed": job["seed"], "num_inference_steps": job["steps"], "true_cfg_scale": job["guidance"],
            "response_format": "b64_json", "output_format": "png"}
    if job["guidance"] > 1:         # what to keep out only counts then, and must not be empty
        form["negative_prompt"] = job["avoid"] or " "
    now["job"] = job
    try:
        if pictures:
            files = [("image", (f"{i}.png", _png(p), "image/png")) for i, p in enumerate(pictures)]
            reply = httpx.post(engine.url + "/v1/images/edits", data={k: str(v) for k, v in form.items()},
                               files=files, timeout=None)
        else:
            reply = httpx.post(engine.url + "/v1/images/generations", json=form, timeout=None)
    finally:
        now["job"] = None
    if reply.status_code != 200:
        raise RuntimeError(f"The model could not make it: {reply.text[:300]}")
    picture = Image.open(io.BytesIO(base64.b64decode(reply.json()["data"][0]["b64_json"])))
    # It always answers with an alpha channel, faintly uneven even in a solid
    # picture: only one that is see-through somewhere keeps it.
    clear = picture.mode == "RGBA" and sum(picture.getchannel("A").histogram()[:128]) > .005 * width * height
    if not clear:
        picture = picture.convert("RGB")
    picture.save(studio.RESULTS / f"{job['id']}.png")
    studio.thumbnail(picture, job["id"])
    return {"file": f"{job['id']}.png", "width": width, "height": height, "clear": clear, "sent": form["prompt"]}


def _png(picture: Image.Image) -> bytes:
    out = io.BytesIO()
    picture.save(out, "PNG")
    return out.getvalue()


# ------------------------------------------------------------------ better words, from the LLM running in the Hub


WRITE = """You turn a short idea into the description an image model draws from.
Write one English paragraph of 120 to 220 words that describes the finished picture as if you were looking at it.
- Keep everything the person fixed: every object, count, colour, position and style. Words to be shown in the picture stay exactly as given, in their own script, in double quotes.
- Decide what they left open: open with the medium, the style and the subject, then the surroundings, then where each thing is in the frame, with materials and precise colours, then the light and where it comes from.
- Present tense. No commands, no praise such as "masterpiece" or "8K", no pixel sizes. Never invent signs or lettering nobody asked for.{more}
Answer with the paragraph only."""
WRITE_CLEAR = """
- This is one isolated subject on an empty transparent background, such as a sticker or a logo: describe only the subject, with no surroundings, floor or cast shadow."""
CHANGE = """You turn a rough request to change a picture into one clear instruction for an image editing model.
- Say exactly what changes and how it looks afterwards, strongly enough to be unmistakable, and where it is in the picture.
- Change only what was asked. Close with one short sentence that everything else stays exactly as it is; do not describe what stays.
- Several pictures are called "image 1", "image 2" and so on, in the order given. Say which one each person, object or style comes from, and never describe a face in words.
- Words to be shown in the picture stay exactly as given, in double quotes.
- English, 30 to 120 words, only what the request and the pictures support.
Answer with the instruction only."""


def improve(task: str, prompt: str, pictures: list[Image.Image]) -> str:
    if task in FROM_PICTURES:
        return studio.ask_llm(CHANGE, f"{len(pictures)} picture(s). The request: {prompt}", pictures)
    return studio.ask_llm(WRITE.format(more=WRITE_CLEAR if task == "clear" else ""), prompt)


# ------------------------------------------------------------------ the web side


app = studio.make_app(HERE / "index.html", ready=lambda: engine.ready, on_stop=lambda job: engine.interrupt(),
                      extra_state=lambda: {"ready": engine.ready})


async def pictures_in(request: Request, task: str) -> dict[str, Image.Image]:
    """The form's pictures, in order: picture1, or picture1_result for one made here."""
    form, found = await request.form(), {}
    for n in range(1, FROM_PICTURES.get(task, 0) + 1):
        picture = await studio.picture_from(form.get(f"picture{n}"), form.get(f"picture{n}_result", ""),
                                            f"Picture {n}", role=form.get(f"picture{n}_role", ""))
        if picture is not None:
            found[f"picture{len(found) + 1}"] = picture
    if task in FROM_PICTURES and not found:
        raise HTTPException(422, "Add a picture first.")
    return found


@app.post("/api/run")
async def run(request: Request, task: str = Form(...), prompt: str = Form(""), avoid: str = Form(""),
              shape: str = Form("1:1"), size: str = Form("1k"), width: int = Form(0, ge=0, le=2752),
              height: int = Form(0, ge=0, le=2752), steps: int = Form(40, ge=4, le=100),
              guidance: float = Form(1.0, ge=1, le=10), around: int = Form(0, ge=0, lt=len(AROUND)),
              tilt: int = Form(1, ge=0, lt=len(HEIGHT)), distance: int = Form(1, ge=0, lt=len(DISTANCE)),
              seed: int | None = Form(None)):
    if task not in TASKS or size not in AREAS or shape not in SHAPES | {"same"}:
        raise HTTPException(422, "That choice is not one of the options.")
    if task in ("make", "clear", "edit") and not prompt.strip():
        raise HTTPException(422, "Say what you want first.")
    pictures = await pictures_in(request, task)
    if shape == "same" and not pictures:
        shape = "1:1"
    job = {"id": studio.new_id(), "task": task, "prompt": prompt.strip(), "avoid": avoid.strip(), "shape": shape,
           "size": size, "width": width, "height": height, "steps": steps, "guidance": guidance,
           "seed": studio.seed_or_random(seed)}
    if task == "camera":
        job["camera"] = [around, tilt, distance]
    studio.keep_inputs(job, pictures)
    return studio.submit(job, studio.new_folder())


@app.post("/api/improve")
async def improve_words(request: Request, task: str = Form(...), prompt: str = Form(...)):
    pictures = await pictures_in(request, task)
    return {"prompt": await run_in_threadpool(improve, task, prompt.strip(), list(pictures.values()))}


studio.serve(app, make, load)
