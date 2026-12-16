"""YuE2's page: a song from an idea or from your own words.

The model is the agents' YuE2-3B (vllmomni-yue2-3b): the same weights on stock
vLLM-Omni, as a child of this server. It plans the song as a score (melody and
chords) and then sings it. Words and style are written by the language model
running in the Hub; this app brings none.
"""
import json
import socket
import subprocess
import wave
from contextlib import suppress
from pathlib import Path

import httpx
from fastapi import Form, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

import studio

HERE = Path(__file__).parent
TASKS = {"idea", "words"}
PLANS = {"full", "melody", "off"}
FRAMES = 25                             # audio frames the model makes for one second of song

engine = studio.Engine(
    ["vllm", "serve", "/models/YuE2-3B", "--omni", "--deploy-config", str(HERE / "yue2.yaml"),
     "--served-model-name", "m-a-p/YuE2-3B", "--host", "127.0.0.1", "--port", "30000"],
    port=30000)


def load() -> None:
    engine.start()


# ------------------------------------------------------------------ the words and the style, from the LLM running in the Hub

# m-a-p's own example (examples/tonight-awake.json): a short list of tags for
# the style, the lyrics under section tags each alone on its line.
STYLE = """style: one line of 6 to 12 comma-separated tags, the way YuE2 was trained: genre, mood, tempo word or BPM, key if asked, the lead voice (e.g. "female vocal, warm"), the main instruments, a scene. Example: "City Pop, upbeat, danceable, groovy bass, electric guitar, synth, energetic, joyful, neon city night". Never go against what was asked."""
LYRICS = """lyrics: singable words under ONLY these section tags, each ALONE on its own line with an empty line before it: [Intro] [Verse] [Pre-Chorus] [Chorus] [Interlude] [Bridge] [Outro]. [Intro], [Interlude] and [Outro] may stay empty for music without singing. Size the structure to the length: up to 60 s, one verse and one chorus; about 2 minutes, verse, pre-chorus, chorus, verse, chorus; from 3 minutes, a full song with bridge and outro. About 12 to 16 sung words for every 10 seconds. Notes about tempo, instruments or loudness never belong in the lyrics."""
WRITER = "You write for YuE2, a model that sings lyrics in a style given as tags.\n"
ASKS = {
    "song": (("title", "lyrics", "style"),
             "Write a whole song from the idea: a short title, the lyrics and the style.\n" + LYRICS + "\n\n" + STYLE),
    "lyrics": (("lyrics",), "Write the lyrics. If some are given, finish or improve them and keep what is good in "
                            "them; if a style is given, fit it.\n" + LYRICS),
    "style": (("style",), "Describe the style. If some of it is given, build on it; if lyrics are given, fit them.\n"
              + STYLE),
}


def write(what: str, notes: str) -> dict:
    keys, task = ASKS[what]
    return studio.ask_llm_json(f"{WRITER}{task}\n\nAnswer with ONLY a JSON object with the keys: {', '.join(keys)}.",
                               notes, keys)


# ------------------------------------------------------------------ one song


def make(job: dict, folder: Path) -> dict:
    engine.begin(job)
    made = {}
    if job["task"] == "idea":
        job["doing"] = "Writing the words"
        made = write("song", f"The idea: {job['prompt']}\nLength: {job['seconds']} seconds.")
        job |= made
        engine.begin(job)
    # YuE2 sends the whole song at the end: first the score, then the singing.
    job["doing"] = "Writing the music, then singing it" if job["plan"] != "off" else "Singing it"
    body = {"model": "m-a-p/YuE2-3B", "input": job["lyrics"], "instructions": job["style"], "seed": job["seed"],
            "max_new_tokens": job["seconds"] * FRAMES, "response_format": "wav",
            "extra_params": {"cot": job["plan"], "cfg_scale": job["guidance"]}}

    def connected(event: str, info: dict) -> None:
        if event == "connection.connect_tcp.complete":
            line.append(info["return_value"].get_extra_info("socket"))
            if job["id"] in studio.stopping:
                hang_up(job)

    try:
        with httpx.Client(timeout=None) as client:
            reply = client.post(engine.url + "/v1/audio/speech", json=body, extensions={"trace": connected})
    except httpx.TransportError:
        if job["id"] in studio.stopping:
            raise studio.Stopped from None
        raise
    finally:
        line.clear()
    if reply.status_code != 200:
        raise RuntimeError(f"The model could not make it: {reply.text[:300]}")
    song = studio.RESULTS / f"{job['id']}.wav"
    song.write_bytes(reply.content)
    with wave.open(str(song)) as w:
        length = w.getnframes() / w.getframerate()
    return made | {"file": song.name, "seconds": round(length), "asked": job["seconds"]}


line: list[socket.socket] = []          # to the engine, while it makes a song


def hang_up(job: dict) -> None:
    """Stop: the engine drops a song whose caller has gone."""
    for call in line:
        with suppress(OSError):
            call.shutdown(socket.SHUT_RDWR)


# ------------------------------------------------------------------ sharing


def ffmpeg(*args) -> None:
    done = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *map(str, args)], capture_output=True, text=True)
    if done.returncode:
        raise HTTPException(500, f"That file could not be made: {done.stderr.strip()[-200:]}")


# ------------------------------------------------------------------ the web side


app = studio.make_app(HERE / "index.html", ready=lambda: engine.ready, on_stop=hang_up,
                      extra_state=lambda: {"ready": engine.ready})


@app.get("/example")
def example():
    return json.loads((HERE / "example.json").read_text())


@app.post("/api/run")
def run(task: str = Form(...), prompt: str = Form(""), title: str = Form(""), lyrics: str = Form(""),
        style: str = Form(""), seconds: int = Form(120, ge=10, le=360), plan: str = Form("full"),
        guidance: float = Form(1.0, ge=1, le=3), seed: int | None = Form(None)):
    # A browser's form sends every new line as \r\n; the model was taught plain ones.
    prompt, title, lyrics, style = (text.strip().replace("\r\n", "\n") for text in (prompt, title, lyrics, style))
    if task not in TASKS or plan not in PLANS:
        raise HTTPException(422, "That choice is not one of the options.")
    if task == "idea" and not prompt:
        raise HTTPException(422, "Say what the song is about first.")
    if task == "idea" and not studio.running_llm():
        raise HTTPException(503, "A song from an idea needs a language model running in the Hub to write the words.")
    if task == "words" and not lyrics:
        raise HTTPException(422, "Add the words first.")
    if task == "words" and not style:
        raise HTTPException(422, "Say how it should sound first.")
    return studio.submit({"task": task, "prompt": prompt, "title": title or (prompt or style)[:60],
                          "lyrics": lyrics, "style": style, "seconds": seconds, "plan": plan, "guidance": guidance,
                          "seed": studio.seed_or_random(seed)}, studio.new_folder())


@app.post("/api/write")
async def write_words(what: str = Form(...), prompt: str = Form(""), title: str = Form(""), lyrics: str = Form(""),
                      style: str = Form(""), seconds: int = Form(120)):
    if what not in ASKS:
        raise HTTPException(422, "That choice is not one of the options.")
    notes = [f"{name}: {text.strip()}" for name, text in
             (("The idea", prompt), ("Title", title), ("The lyrics", lyrics), ("The style", style)) if text.strip()]
    if not notes:
        raise HTTPException(422, "Say something about the song first.")
    return await run_in_threadpool(write, what, "\n".join(notes + [f"Length: {seconds} seconds."]))


@app.get("/api/results/{result_id}/mp3")
def mp3(result_id: str):
    song = studio.result(result_id)
    source, out = studio.RESULTS / song["file"], studio.RESULTS / f"{result_id}.mp3"
    if not out.is_file():
        ffmpeg("-i", source, "-b:a", "320k", "-metadata", f"title={song['title']}", out)
    name = "".join(c for c in song["title"] if c.isalnum() or c in " -_").strip()[:60] or "song"
    return FileResponse(out, filename=f"{name}.mp3")


if __name__ == "__main__":
    studio.serve(app, make, load)
