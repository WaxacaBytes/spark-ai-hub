"""Lance Studio: one page for everything ByteDance's Lance does.

Runs inside the stock vLLM-Omni image. The two engines are prompted the way
vLLM-Omni's own examples/offline_inference/lance/gradio_demo.py does it; the
queue, the results and the page's frame are the studios' own (registry/studio).

    Lance_3B_Video   text to video, picture to video, edit a video, ask about one
    Lance_3B         text to picture, edit a picture, ask about one
"""
import json
import math
import multiprocessing
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import imageio.v3 as iio
import numpy as np
from fastapi import File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from PIL import Image, ImageOps

import studio
from studio import RESULTS, Stopped

HERE = Path(__file__).parent
MODEL = Path(os.environ["LANCE_MODEL"])
STYLE = json.loads((HERE / "style_examples.json").read_text())

FPS = 12
# What each task reads, what it makes, and which checkpoint does it.
TASKS = {
    "t2v": (None, "video", "video"), "i2v": ("image", "video", "video"),
    "t2i": (None, "image", "image"), "video_edit": ("video", "video", "video"),
    "image_edit": ("image", "image", "image"), "x2t_video": ("video", "text", "video"),
    "x2t_image": ("image", "text", "image"),
}
# Lance's own canvases (data/datasets_custom/validation_dataset.py upstream).
SIZES = {
    "360p": {"21:9": (752, 320), "16:9": (624, 352), "4:3": (560, 416),
             "1:1": (480, 480), "3:4": (416, 560), "9:16": (352, 624)},
    "480p": {"21:9": (976, 416), "16:9": (848, 480), "4:3": (752, 560),
             "1:1": (640, 640), "3:4": (560, 752), "9:16": (480, 848)},
    # No side of a picture can pass 1024.
    "image": {"21:9": (1024, 432), "16:9": (1024, 576), "4:3": (896, 672),
              "1:1": (768, 768), "3:4": (672, 896), "9:16": (576, 1024)},
}
EDIT_SECONDS = 6        # Lance reads no more of a clip it edits
ASK_FRAMES = 96         # frames of a clip it is asked about, spread over all of it

# ------------------------------------------------------------------ inputs


def open_picture(source: Path) -> Image.Image:
    return studio.open_picture(source.read_bytes()).convert("RGB")


def closest_shape(width: int, height: int) -> str:
    def off(shape: str) -> float:
        w, h = map(int, shape.split(":"))
        return abs(math.log(w / h) - math.log(width / height))
    return min(SIZES["image"], key=off)


def clip_seconds(path: Path) -> float:
    meta = iio.immeta(str(path), plugin="pyav")
    return float(meta.get("duration") or 0) or 1.0


def ffmpeg(*args: str) -> None:
    done = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if done.returncode:
        raise ValueError(f"That video could not be read. {done.stderr.strip()[-200:]}")


def prepare_clip(source: Path, task: str, folder: Path) -> str:
    """The part of a clip Lance reads, upright and no larger than it needs."""
    out = folder / "input.mp4"
    if task == "video_edit":
        span, rate = ["-t", str(EDIT_SECONDS)], 24
    else:
        span, rate = [], min(FPS, ASK_FRAMES / clip_seconds(source))
    ffmpeg("-i", str(source), *span, "-an", "-vf",
           f"fps={rate},scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:"
           "force_divisible_by=2", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", str(out))
    return str(out)


# ------------------------------------------------------------------ one job


def generate(omni, job: dict, source: Path | None, folder: Path):
    """Run one job; returns the frames, the picture or the answer."""
    from vllm_omni.diffusion.models.lance.prompts import (
        IMAGE_PAD, VIDEO_PAD, VISION_END, VISION_START, render_lance_prompt)

    task, text = job["task"], job["prompt"]
    reads, makes, _ = TASKS[task]
    extra: dict = {"cfg_text_scale": job["guidance"], "timestep_shift": job["shift"]}
    media: dict = {}
    size = None
    if makes == "video":
        size = SIZES[job["quality"]][job["shape"]]
        extra |= {"num_frames": job["asked"] * FPS + 1, "video_width": size[0], "video_height": size[1]}
    elif task == "t2i":
        size = SIZES["image"][job["shape"]]
    elif makes == "text":
        extra = {"max_think_tokens": 500}

    if reads == "image":
        picture = open_picture(source)
        if task == "i2v":       # the engine stretches a first frame to the canvas, so crop it to the shape
            picture = ImageOps.fit(picture, size, Image.LANCZOS)
        media = {{"i2v": "first_frame", "image_edit": "img2img", "x2t_image": "image"}[task]: picture}
    elif reads == "video":
        media = {"video": prepare_clip(source, task, folder)}

    rendered = {}
    if reads:
        pad = IMAGE_PAD if task in ("image_edit", "x2t_image") else VIDEO_PAD
        rendered["vision_token"] = f"{VISION_START}{pad}{VISION_END}"
    if makes == "text":
        noun, verb = ("video", "Watch") if reads == "video" else ("image", "Look at")
        text = text or f"Describe this {noun} in detail."
        rendered["system_prompt"] = f"{verb} the {noun} carefully and answer the question."

    params = omni.default_sampling_params_list
    p = params[0]
    p.seed, p.num_inference_steps = job["seed"], job["steps"]
    p.width, p.height = size or (None, None)
    p.extra_args = dict(extra)
    prompt = {"prompt": render_lance_prompt(task, text, **rendered), "modalities": [makes], "extra_args": extra}
    if media:
        prompt["multi_modal_data"] = media
    out = list(omni.generate(prompts=[prompt], sampling_params_list=params))[0]

    if makes == "text":
        payload = getattr(out, "multimodal_output", None) or {}
        answer = payload.get("text") or ((payload.get("metadata") or {}).get("text") or {}).get("text_output")
        answer = answer or getattr(out, "output", None)
        if not isinstance(answer, str) or not answer.strip():
            raise RuntimeError("Lance gave no answer.")
        return answer.strip()
    images = getattr(out, "images", None)
    if not images:
        raise RuntimeError("Lance returned nothing.")
    if makes == "video":
        return np.stack([np.asarray(f) for f in images]).astype(np.uint8)
    return images[0] if isinstance(images[0], Image.Image) else Image.fromarray(np.asarray(images[0]))


# ------------------------------------------------------------------ the two engines


def engine_process(folder: str, pipe, stop) -> None:
    """One checkpoint and the jobs it is sent. vLLM-Omni keeps one engine per process."""
    import vllm_omni
    from vllm_omni.diffusion.models.lance.lance_transformer import LanceBagel
    from vllm_omni.entrypoints.omni import Omni

    # The engine reports nothing while it works, so count the steps as it takes
    # them, and stop between two of them when asked to.
    step, forward = 0, LanceBagel.forward

    def counted(self, *args, **kwargs):
        nonlocal step
        if "timestep" in kwargs:
            if stop.is_set():
                raise Stopped("Stopped.")
            pipe.send(("step", step))
            step += 1
        return forward(self, *args, **kwargs)

    LanceBagel.forward = counted
    # Lance's config.json names no model type; vLLM-Omni's own file for it does.
    omni = Omni(model=str(MODEL / folder), deploy_config=str(Path(vllm_omni.__file__).parent / "deploy" / "lance.yaml"))
    pipe.send(("ready", None))
    while True:
        job, source, workdir = pipe.recv()
        step = 0
        stop.clear()
        try:
            pipe.send(("made", generate(omni, job, source, workdir)))
        except Exception as exc:
            print(f"[lance] {job['task']} failed: {exc!r}", flush=True)
            pipe.send(("stopped" if stop.is_set() else "failed", str(exc)[-400:] or type(exc).__name__))


ENGINES: dict = {}              # "video" / "image" -> (process, pipe, stop)
gpu = threading.Lock()          # a job, or Lance describing a picture for "Improve"


def load_engines() -> None:
    ctx = multiprocessing.get_context("spawn")
    for kind, folder in (("video", "Lance_3B_Video"), ("image", "Lance_3B")):
        ours, theirs = ctx.Pipe()
        stop = ctx.Event()
        process = ctx.Process(target=engine_process, args=(folder, theirs, stop))
        process.start()
        theirs.close()
        while ours.recv()[0] != "ready":    # its warm-up counts steps too; EOFError if it died
            pass
        ENGINES[kind] = (process, ours, stop)


def ask_engine(job: dict, source: Path | None, folder: Path, on_step=lambda n: None):
    _, pipe, _ = ENGINES[TASKS[job["task"]][2]]
    try:
        pipe.send((job, source, folder))
        while True:
            kind, value = pipe.recv()
            if kind == "step":
                on_step(value)
            elif kind == "made":
                return value
            else:
                raise (Stopped if kind == "stopped" else RuntimeError)(value)
    except (EOFError, OSError):
        print("[lance] an engine died; starting over", flush=True)
        os._exit(1)             # Docker starts the app again


def make(job: dict, folder: Path) -> dict:
    reads, makes, _ = TASKS[job["task"]]
    source = folder / "source" if reads else None
    job["doing"] = "Looking…" if makes == "text" else ""
    with gpu:
        made = ask_engine(job, source, folder, lambda n: job.update(progress=min(.99, n / job["steps"])))
    if job["id"] in studio.stopping:        # an answer cannot be cut short
        raise Stopped
    kept = {}
    if makes == "text":
        kept["answer"] = made
        ext = "png" if reads == "image" else "mp4"
        out = RESULTS / f"{job['id']}.{ext}"        # what was asked about, kept beside the answer
        if ext == "png":
            picture = open_picture(source)
            picture.save(out)
        else:
            ffmpeg("-i", str(source), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                   "-vf", "scale='min(1280,iw)':-2", str(out))
            picture = Image.fromarray(next(iter(iio.imiter(str(out), plugin="pyav"))))
    elif makes == "video":
        silent, out = folder / "out.mp4", RESULTS / f"{job['id']}.mp4"
        iio.imwrite(str(silent), made, fps=FPS, codec="libx264", quality=8)
        # Lance makes no sound; an edited clip keeps the one it came with.
        sound = ["-i", str(source), "-map", "0:v", "-map", "1:a?", "-shortest"] if job["task"] == "video_edit" else []
        ffmpeg("-i", str(silent), *sound, "-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart", str(out))
        picture = Image.fromarray(made[0])
        kept["seconds"] = round(len(made) / FPS, 1)
    else:
        picture, out = made, RESULTS / f"{job['id']}.png"
        picture.save(out)
    studio.thumbnail(picture, job["id"])
    return kept | {"file": out.name, "width": picture.width, "height": picture.height}


async def store_input(upload: UploadFile | None, from_result: str, folder: Path) -> Path | None:
    path = folder / "source"
    if upload is not None and upload.filename:
        with open(path, "wb") as f:
            while chunk := await upload.read(1 << 20):
                f.write(chunk)
        return path
    if from_result:         # a copy: the result may be deleted while this waits
        return shutil.copy(RESULTS / studio.result(from_result)["file"], path)
    return None


# ------------------------------------------------------------------ better words, from the LLM running in the Hub

# ByteDance's own instructions (common/utils/caption_rewrite.py in the Lance repo).
REWRITE = """You are a professional prompt rewriter for {kind} generation.

{given}

Requirements:
{rules}
- In general, describe the video scene details first, then describe the camera movement.
- Prefer one cohesive paragraph. Do not use bullets, markdown, labels, or quotation marks.
- If the input is not English, translate it naturally into English while rewriting.
- Generate a detailed text prompt with rich visual specifics, clear motion, and enough concrete information for video generation.

Reference examples:
{examples}

Input prompt:
{prompt}
{seen}
Rewritten caption:"""
T2V_RULES = """- Preserve the user's original subject, action, setting, and important visual details.
- Match the reference style: cinematic, concrete, visually rich, with clear subject framing, environment, lighting, camera motion, and readable action.
- Do not invent unrelated subjects, props, locations, or story events."""
I2V_RULES = """- Preserve the user's intended action and motion from the input text prompt.
- Fully describe the visible content of the input image, including the main subject, appearance, pose, environment, lighting, materials, colors, spatial layout, and important background details.
- The rewritten prompt must be grounded in the input image. Do not invent unrelated subjects, locations, or props that are not supported by either the image or the text prompt."""


def improve(task: str, prompt: str, source: Path | None, folder: Path) -> str:
    llm = studio.running_llm()
    seen, pictures = "", []
    if task == "i2v":
        pictures = [open_picture(source)]
        if llm and not llm["sees"]:         # Lance looks at the picture for a model that cannot
            if not ready():
                raise HTTPException(503, "Lance is still loading.")
            with gpu:
                seen = ask_engine({"task": "x2t_image", "prompt": "", "seed": 42, "steps": 30,
                                   "guidance": 4.0, "shift": 3.5}, source, folder)
            seen = f"\nWhat the input image shows:\n{seen}\n"
    text = REWRITE.format(
        kind="text-image-to-video" if pictures else "text-to-video",
        given=("You are given an input text prompt and a reference image. Rewrite them into one polished English "
               "video prompt that matches the style of the reference examples." if pictures else
               "Rewrite the input prompt into a polished English video caption that matches the style of the "
               "reference examples."),
        rules=I2V_RULES if pictures else T2V_RULES,
        examples="\n\n".join(f"Style example {i}:\n{e}" for i, e in enumerate(STYLE[task], 1)),
        prompt=prompt, seen=seen)
    return studio.ask_llm("", text, pictures).strip('"')


# ------------------------------------------------------------------ the web side


def ready() -> bool:
    return len(ENGINES) == 2


app = studio.make_app(HERE / "index.html", ready, extra_state=lambda: {"ready": ready()},
                      on_stop=lambda job: ENGINES[TASKS[job["task"]][2]][2].set())


@app.post("/api/run")
async def run(task: str = Form(), prompt: str = Form(""), shape: str = Form(""), quality: str = Form("480p"),
              seconds: int = Form(5), steps: int = Form(30), guidance: float = Form(4.0),
              shift: float = Form(3.5), seed: int | None = Form(None), file_result: str = Form(""),
              file: UploadFile | None = File(None)):
    if task not in TASKS or quality not in ("360p", "480p"):
        raise HTTPException(422, "Unknown task.")
    reads, makes, _ = TASKS[task]
    prompt = prompt.strip()
    if not prompt and makes != "text":
        raise HTTPException(422, "Say what you want first.")
    folder = studio.new_folder()
    try:
        source = await store_input(file, file_result, folder)
        if reads and source is None:
            raise HTTPException(422, f"Add a {'picture' if reads == 'image' else 'video'} first.")
        if reads == "image":
            shape = shape or closest_shape(*open_picture(source).size)
        job = {"task": task, "prompt": prompt, "shape": shape if shape in SIZES["image"] else "16:9",
               "quality": quality, "asked": min(10, max(1, seconds)), "steps": min(100, max(1, steps)),
               "guidance": min(20.0, max(1.0, guidance)), "shift": min(20.0, max(0.1, shift)),
               "seed": studio.seed_or_random(seed)}
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return studio.submit(job, folder)


@app.post("/api/improve")
async def improve_prompt(task: str = Form(), prompt: str = Form(), file_result: str = Form(""),
                         file: UploadFile | None = File(None)):
    if task not in STYLE or task not in TASKS or not prompt.strip():
        raise HTTPException(422, "Say what you want first.")
    with tempfile.TemporaryDirectory(prefix="lance-") as tmp:
        source = await store_input(file, file_result, Path(tmp))
        if task == "i2v" and source is None:
            raise HTTPException(422, "Add a picture first.")
        return {"prompt": await run_in_threadpool(improve, task, prompt.strip(), source, Path(tmp))}


if __name__ == "__main__":          # vLLM-Omni starts its workers by importing this file again
    studio.serve(app, make, load_engines)
