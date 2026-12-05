"""What every studio page's server shares: the queue, each person's results
(gone when the app stops; My files keeps what they add), the model's own server
beside it, and better words from the LLM running in the Hub.

A studio is a recipe whose page and server are mounted into the stock engine
image: its own server.py brings the form's route and `make`, the function that
runs one job. studio.css, studio.js and viewer.js beside this file are the
page's half. Mounted at /studio-common in every studio.
"""
import base64
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from contextvars import ContextVar
from pathlib import Path

import httpx
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageOps

COMMON = Path(__file__).parent
RESULTS = Path(tempfile.gettempdir()) / "studio-results"
HUB = os.environ.get("HUB_URL", "http://spark-ai-hub-proxy:9000").rstrip("/")
HUB_KEY = os.environ.get("HUB_KEY", "")
TYPES = {"css": "text/css", "js": "text/javascript"}


class Stopped(Exception):
    """The person pressed Stop. Raised by a job that kept nothing."""


# ------------------------------------------------------------------ whose it is

# The account asking, as the Hub's front door says (it takes out what a browser
# sends). Empty when the Hub has no sign-in: then everyone is one person.
me: ContextVar[str] = ContextVar("me", default="")
jobs: dict[str, dict] = {}              # waiting, running, failed
made: dict[str, dict] = {}              # results, oldest first; their files are in RESULTS


async def who(x_sah_user: str = Header("")) -> None:
    me.set(x_sah_user)


def own(records: dict[str, dict], record_id: str) -> dict:
    """This person's job or result. Someone else's is as gone as one that never was."""
    record = records.get(record_id)
    if record is None or record["owner"] != me.get():
        raise HTTPException(404, "That is gone.")
    return record


def result(result_id: str) -> dict:
    return own(made, result_id)


def thumbnail(picture: Image.Image, result_id: str) -> None:
    """The gallery's picture, on grey where it is see-through."""
    picture = picture.convert("RGBA")
    picture.thumbnail((640, 640))
    flat = Image.new("RGB", picture.size, (110, 110, 122))
    flat.paste(picture, mask=picture.getchannel("A"))
    flat.save(RESULTS / f"{result_id}.jpg", quality=86)


# ------------------------------------------------------------------ what people send


def open_picture(raw: bytes, what: str = "That file") -> Image.Image:
    try:
        picture = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
        picture.load()
        return picture
    except Exception:
        raise HTTPException(422, f"{what} is not a picture this can open.") from None


async def picture_from(upload: UploadFile | None, from_result: str, what: str = "That file",
                       role: str = "") -> Image.Image | None:
    """An uploaded picture, or one from here: a picture made before, or the
    one a result was made from (`role` names it in the result's `inputs`)."""
    if upload is not None and upload.filename:
        return open_picture(await upload.read(), what)
    if from_result:
        old = result(from_result)
        return open_picture((RESULTS / (old.get("inputs", {}).get(role) or old["file"])).read_bytes(), what)
    return None


def keep_inputs(job: dict, pictures: dict[str, Image.Image]) -> None:
    """The pictures a result is made from stay with it, to try again with."""
    job["inputs"] = {}
    for role, picture in pictures.items():
        small = picture.copy()
        small.thumbnail((2048, 2048))
        name = f"{job['id']}-{role}.png"
        small.save(RESULTS / name)
        job["inputs"][role] = name


def seed_or_random(seed: int | None) -> int:
    return secrets.randbelow(2**31) if seed is None else seed % 2**31


# ------------------------------------------------------------------ the queue: one job at a time


_folders: dict[str, Path] = {}
_waiting: deque[str] = deque()
_wake = threading.Condition()
stopping: set[str] = set()              # running jobs someone asked to stop
PRIVATE = ("state", "started", "progress", "doing")


def new_id() -> str:
    return secrets.token_hex(8)


def forget(result_id: str) -> None:
    made.pop(result_id, None)
    for path in RESULTS.glob(f"{result_id}*"):
        path.unlink(missing_ok=True)


def new_folder() -> Path:
    return Path(tempfile.mkdtemp(prefix="studio-"))


def submit(job: dict, folder: Path) -> dict:
    """Queue a job. `folder` holds its inputs and is removed once it is over."""
    job |= {"id": job.get("id") or new_id(), "owner": me.get(), "state": "waiting", "created": time.time()}
    with _wake:
        jobs[job["id"]], _folders[job["id"]] = job, folder
        _waiting.append(job["id"])
        _wake.notify()
    return job


def _work(make, load) -> None:
    try:
        load()
    except Exception as exc:            # end the app, so the Hub says so
        print(f"[studio] could not start: {exc!r}", flush=True)
        os._exit(1)
    while True:
        with _wake:
            while not _waiting:
                _wake.wait()
            job_id = _waiting.popleft()
            job, folder = jobs.get(job_id), _folders.pop(job_id)
        if job:
            job |= {"state": "running", "started": time.time()}
            try:
                done = make(job, folder)        # writes its files; returns what to remember of them
                made[job_id] = {k: v for k, v in job.items() if k not in PRIVATE} | done | {
                    "took": round(time.time() - job["started"], 1)}
                jobs.pop(job_id, None)
            except Stopped:
                jobs.pop(job_id, None)
            except Exception as exc:
                print(f"[studio] {job.get('task')} failed: {exc!r}", flush=True)
                if job_id in stopping:
                    jobs.pop(job_id, None)
                else:
                    job |= {"state": "failed", "error": str(exc)[:400] or type(exc).__name__}
            if job_id not in made:
                forget(job_id)
            stopping.discard(job_id)
        shutil.rmtree(folder, ignore_errors=True)


# ------------------------------------------------------------------ the model's own server


class Engine:
    """The image's own model server, as a child of this one and reachable only
    from here. `on_line` sees every line it prints (its progress bars too).
    A command run through stoppable.py can be stopped mid-job."""

    def __init__(self, command: list[str], port: int, env: dict | None = None, cwd: str | None = None,
                 health: str = "/health", on_line=None):
        self.url, self.health, self.on_line = f"http://127.0.0.1:{port}", health, on_line
        self.flag = Path(tempfile.gettempdir()) / f"studio-stop-{port}"
        self.command, self.cwd = command, cwd
        self.env = {**os.environ, **(env or {}), "STUDIO_STOP": str(self.flag)}
        self.process: subprocess.Popen | None = None
        self.ready = False
        self.lock = threading.Lock()

    def start(self) -> None:
        self.ready = False
        self.process = subprocess.Popen(self.command, env=self.env, cwd=self.cwd, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, start_new_session=True)
        threading.Thread(target=self._read, args=(self.process,), daemon=True).start()
        while not self.ready:
            if self.process.poll() is not None:
                raise RuntimeError("The model's server stopped while it was starting.")
            try:
                self.ready = httpx.get(self.url + self.health, timeout=5).status_code == 200
            except httpx.HTTPError:
                pass
            if not self.ready:
                time.sleep(3)

    def begin(self, job: dict) -> None:
        """Call before the job's request, so an old Stop cannot end it."""
        self.flag.unlink(missing_ok=True)
        if job["id"] in stopping:
            raise Stopped

    def interrupt(self) -> None:
        """End the step it is on; its request then fails."""
        self.flag.touch()

    def stop(self) -> None:
        self.ready = False
        if self.process and self.process.poll() is None:
            os.killpg(self.process.pid, 15)
            try:
                self.process.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, 9)
                self.process.wait()

    def _read(self, process: subprocess.Popen) -> None:
        # Progress bars end their lines with \r, so split on both.
        line = b""
        while chunk := process.stdout.read1(4096):
            *whole, line = re.split(rb"[\r\n]", line + chunk)
            for text in (w.decode(errors="replace") for w in whole if w.strip()):
                if not re.search(r"\d+%\|", text):
                    print(text, flush=True)
                if self.on_line:
                    self.on_line(text)


# ------------------------------------------------------------------ better words, from the LLM running in the Hub


def hub(path: str, body: dict | None = None, timeout: float = 5):
    headers = {"Authorization": f"Bearer {HUB_KEY}"}
    r = (httpx.post(f"{HUB}/v1/{path}", json=body, headers=headers, timeout=timeout) if body
         else httpx.get(f"{HUB}/v1/{path}", headers=headers, timeout=timeout))
    r.raise_for_status()
    return r.json()


_llm: dict = {"at": 0.0, "model": None}


def running_llm() -> dict | None:
    """The Hub's default language model, or None when none is running."""
    if time.time() - _llm["at"] > 8:
        try:
            first = (hub("models").get("data") or [None])[0]
        except (httpx.HTTPError, ValueError):
            first = None
        _llm["model"] = first and {"id": first["id"], "name": first["id"].split("/")[-1],
                                   "sees": "vision" in (first.get("capabilities") or [])}
        _llm["at"] = time.time()
    return _llm["model"]


def ask_llm(system: str, user: str, pictures: list[Image.Image] = (), temperature: float = 0.3) -> str:
    """One answer from it, without its thinking. Pictures go only to a model that sees."""
    llm = running_llm()
    if not llm:
        raise HTTPException(503, "No language model is running in the Hub.")
    content: str | list = user
    if pictures and llm["sees"]:
        content = [{"type": "text", "text": user}]
        for picture in pictures:
            small = picture.convert("RGB")
            small.thumbnail((1024, 1024))
            buf = io.BytesIO()
            small.save(buf, "JPEG", quality=90)
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}})
    try:
        reply = hub("chat/completions", {
            "model": llm["id"], "temperature": temperature, "max_tokens": 6000,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": system}] * bool(system)
                        + [{"role": "user", "content": content}]}, timeout=600)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"{llm['name']} did not answer ({type(exc).__name__}).") from None
    words = (reply["choices"][0]["message"].get("content") or "").rsplit("</think>", 1)[-1].strip()
    if not words:
        raise HTTPException(502, f"{llm['name']} sent back nothing. Try again.")
    return words


def ask_llm_json(system: str, user: str, required: tuple[str, ...]) -> dict:
    """An answer that is a JSON object with these keys; asked twice if need be."""
    for temperature in (0.3, 0.8):
        words = ask_llm(system, user, temperature=temperature)
        try:
            data = json.loads(words[words.index("{"):words.rindex("}") + 1], strict=False)
            if all(isinstance(data.get(key), str) and data[key].strip() for key in required):
                return {key: data[key].strip() for key in required}
        except ValueError:
            pass
        print(f"[studio] the language model's answer was not usable: {words[:200]!r}", flush=True)
    raise HTTPException(502, "The language model's answer could not be used. Try again.")


# ------------------------------------------------------------------ the web side


def make_app(page: Path, ready, on_stop=lambda job: None, extra_state=lambda: {}) -> FastAPI:
    """The routes every studio has; the page adds its own. `ready()` says
    whether the model is loaded, `on_stop(job)` ends the running job."""
    app = FastAPI(dependencies=[Depends(who)])

    @app.get("/")
    def index():
        return FileResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/common/{name}")
    def common(name: str):
        kind = name.rsplit(".", 1)[-1]
        if not re.fullmatch(r"[a-z0-9]+\.(css|js)", name) or not (COMMON / name).is_file():
            raise HTTPException(404)
        return FileResponse(COMMON / name, media_type=TYPES[kind], headers={"Cache-Control": "no-cache"})

    @app.get("/health")
    def health():
        if not ready():
            raise HTTPException(503, "Loading the model.")
        return {"ready": True}

    @app.get("/api/state")
    def state():
        queue = [j for j in list(jobs.values()) if j["state"] != "failed"]
        mine = [j | {"ahead": sum(o["created"] < j["created"] for o in queue)}      # all there is to see of the others'
                for j in list(jobs.values()) if j["owner"] == me.get()]
        return {"now": time.time(), "llm": running_llm(), "jobs": mine,
                "results": [r for r in list(made.values())[::-1] if r["owner"] == me.get()], **extra_state()}

    @app.delete("/api/jobs/{job_id}")
    def drop_job(job_id: str):
        """Stop a job, take it out of the queue, or clear a failed one."""
        job = own(jobs, job_id)
        if job["state"] == "running":
            stopping.add(job_id)
            on_stop(job)
        else:
            jobs.pop(job_id, None)
            forget(job_id)
        return {}

    @app.delete("/api/results/{result_id}")
    def drop_result(result_id: str):
        result(result_id)
        forget(result_id)
        return {}

    @app.get("/files/{name}")
    def file(name: str):
        own(jobs if name[:16] in jobs else made, name[:16])     # every file starts with its job's id
        if not re.fullmatch(r"[\w.-]+", name) or not (RESULTS / name).is_file():
            raise HTTPException(404)
        return FileResponse(RESULTS / name, headers={"Cache-Control": "private, max-age=86400"})

    return app


def serve(app: FastAPI, make, load) -> None:
    """Load the model in the background, then take the jobs (the page says so
    until it is ready), and answer on the port the Hub's front door knows."""
    shutil.rmtree(RESULTS, ignore_errors=True)
    RESULTS.mkdir()
    threading.Thread(target=_work, args=(make, load), daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=7860, log_level="warning")
