"""MiniMax Music 3's page: a song from an idea, from your own words, or with no
singing at all.

The model is the agents' MiniMax Music 3 (vllmomni-minimax-music3): the same
weights on stock vLLM-Omni, as a child of this server. Words and sound notes
are written by the language model running in the Hub; this app brings none.
"""
import io
import json
import socket
import subprocess
import wave
from contextlib import suppress
from pathlib import Path

import httpx
from fastapi import Form, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageDraw, ImageFont

import studio

HERE = Path(__file__).parent
SETTINGS = Path("/tmp/song.json")
RATE, FRAME = 32_000, 4                 # samples a second; bytes in one (16-bit stereo)
CODES = 25                              # audio tokens for one second of song
TASKS = {"idea", "words", "instrumental"}

engine = studio.Engine(
    ["python3", str(HERE / "engine.py"), "serve", "/models/MiniMax-Music3", "--omni", "--trust-remote-code",
     "--deploy-config", str(HERE / "music3.yaml"), "--served-model-name", "MiniMaxAI/MiniMax-Music3",
     "--host", "127.0.0.1", "--port", "30000"],
    port=30000, env={"SONG_SETTINGS": str(SETTINGS)})


def wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as song:
        song.setnchannels(2)
        song.setsampwidth(2)
        song.setframerate(RATE)
        song.writeframes(pcm)
    return out.getvalue()


def load() -> None:
    SETTINGS.write_text(json.dumps({"steps": 30, "guidance": 1.7}))
    engine.start()


# ------------------------------------------------------------------ the words and the sound, from the LLM running in the Hub

# What MiniMax's own page tells its writer, so the model gets what it was trained on.
SOUND = """The sound is described in three paragraphs, in the exact labelled style the music model was trained on. Be concrete and musical: an energy arc, and when instruments enter, change and leave, never a list of equipment. Never go against what was asked: instrumental stays instrumental; keep the asked voice, tempo, instruments and exclusions. Do not quote the lyrics. 250 to 400 words in all.

global_metadata: "Basic Attributes: bpm is <number>. key is <letter>, and scale is <major|minor>. <Genre / Subgenre>." then "Global Emotional Progression: <how the emotion evolves from the opening to the end>." then "Application Scenarios & Imagery: <two or three vivid listening scenarios>." then "Sonics & Production Profile: <soundstage, frequency balance, dynamics, production character>."

vocal_details: "Vocal Gender & Timbre: Singer A (<Male|Female>), <timbre and register>." then "Vocal Style: <delivery, and how it shifts per section>." then "Harmony/Backing Vocals: <where harmonies or doubles appear>." then "Vocal FX: <restrained treatment>." For a piece without singing write "Instrumental, no vocals." and name the instrument that carries the lead.

arrangement: "Instrument Lifecycle Description (Primary/Secondary Layering): Primary: <core instruments from start to finish>. Secondary: <instruments that enter, leave or grow, and in which sections>." then "Groove & Foundation Progression: <how drums, bass and groove develop>." then "Embellishments, Textures & Spatial FX: <fills, textures, transitions>." Say what changes in every section of the song, in step with the lyrics' section tags."""
LYRICS = """lyrics: singable words under ONLY these section tags, each ALONE on its own line: [intro] [verse] [pre-chorus] [chorus] [post-chorus] [bridge] [instrumental] [solo] [outro]. Size the structure to the length: up to 30 s, one verse and one chorus; about 60 s, verse, pre-chorus, chorus, verse, chorus; from 120 s, a full structure with bridge and outro. About 12 to 16 sung words for every 10 seconds. Notes about tempo, instruments or loudness never belong in the lyrics."""
WRITER = "You write for MiniMax Music 3, a model that sings lyrics in a described sound.\n"
ASKS = {
    "song": (("title", "lyrics", "global_metadata", "vocal_details", "arrangement"),
             "Write a whole song from the idea: a short title, the lyrics and the sound.\n" + LYRICS + "\n\n" + SOUND),
    "lyrics": (("lyrics",), "Write the lyrics. If some are given, finish or improve them and keep what is good in "
                            "them; if a sound is given, fit it.\n" + LYRICS),
    "sound": (("global_metadata", "vocal_details", "arrangement"),
              "Describe the sound. If some of it is given, build on it; if lyrics are given, follow their sections.\n"
              + SOUND),
}


def write(what: str, notes: str) -> dict:
    keys, task = ASKS[what]
    made = studio.ask_llm_json(f"{WRITER}{task}\n\nAnswer with ONLY a JSON object with the keys: {', '.join(keys)}.",
                               notes, keys)
    if "arrangement" in made:
        made["sound"] = "\n".join(made.pop(key) for key in ("global_metadata", "vocal_details", "arrangement"))
    return made


def without_singing(seconds: int) -> str:
    """The song ends when its sections are over, so a longer one gets more of them."""
    return "\n\n".join(["[intro]", *["[instrumental]"] * max(1, round(seconds / 15)), "[outro]"])


# ------------------------------------------------------------------ one song

line: list[socket.socket] = []          # to the engine, while it makes a song


def hang_up(job: dict) -> None:
    """Stop: the engine drops a song nobody listens to. It sends sound only
    every 25 seconds or so, which is too long to wait for the next piece."""
    for call in line:
        with suppress(OSError):
            call.shutdown(socket.SHUT_RDWR)


def make(job: dict, folder: Path) -> dict:
    engine.begin(job)
    made = {}
    if job["task"] == "idea":
        job["doing"] = "Writing the words"
        made = write("song", f"The idea: {job['prompt']}\nLength: {job['seconds']} seconds.")
        job |= made
        engine.begin(job)
    SETTINGS.write_text(json.dumps({"steps": job["steps"], "guidance": job["guidance"]}))
    job["doing"] = "Singing it" if job["task"] != "instrumental" else "Playing it"
    part, whole = studio.RESULTS / f"{job['id']}.pcm", job["seconds"] * RATE * FRAME
    body = {"model": "MiniMaxAI/MiniMax-Music3", "input": job["lyrics"], "instructions": job["sound"],
            "seed": job["seed"], "max_new_tokens": min(9000, job["seconds"] * CODES),
            "stream_format": "audio", "response_format": "pcm"}
    size = 0

    def connected(event: str, info: dict) -> None:
        if event == "connection.connect_tcp.complete":
            line.append(info["return_value"].get_extra_info("socket"))
            if job["id"] in studio.stopping:
                hang_up(job)

    try:
        with httpx.Client(timeout=None) as client, part.open("wb") as out, client.stream(
                "POST", engine.url + "/v1/audio/speech", json=body, extensions={"trace": connected}) as reply:
            if reply.status_code != 200:
                raise RuntimeError(f"The model could not make it: {reply.read().decode(errors='replace')[:300]}")
            for piece in reply.iter_bytes():
                out.write(piece)
                out.flush()
                size += len(piece)
                job |= {"progress": min(.99, size / whole), "heard": size // (RATE * FRAME)}
    except httpx.TransportError:
        if job["id"] not in studio.stopping:
            raise
    finally:
        line.clear()
    if size < RATE * FRAME:
        raise studio.Stopped if job["id"] in studio.stopping else RuntimeError("The model made no sound. Try again.")
    song = studio.RESULTS / f"{job['id']}.wav"
    song.write_bytes(wav(part.read_bytes()[:size // FRAME * FRAME]))
    part.unlink()
    return made | {"file": song.name, "seconds": round(size / FRAME / RATE), "asked": job["seconds"]}


# ------------------------------------------------------------------ sharing


def ffmpeg(*args) -> None:
    done = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *map(str, args)], capture_output=True, text=True)
    if done.returncode:
        raise HTTPException(500, f"That file could not be made: {done.stderr.strip()[-200:]}")


def video(song: Path, title: str, out: Path) -> None:
    """A square clip to post: the title, and bars that move with the music."""
    card = Image.new("RGB", (720, 720), "#0D0D1A")
    draw, words, lines, font = ImageDraw.Draw(card), title.split(), [""], ImageFont.load_default(44)
    for word in words:
        if lines[-1] and draw.textlength(f"{lines[-1]} {word}", font=font) > 620:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    draw.multiline_text((360, 170), "\n".join(lines[:4]), font=font, fill="#F0ECF6", anchor="mm", align="center", spacing=14)
    draw.text((360, 680), "MiniMax Music 3", font=ImageFont.load_default(22), fill="#A8A6B2", anchor="mm")
    back = out.with_suffix(".png")
    card.save(back)
    part = out.with_name(out.stem + "-part.mp4")
    try:
        ffmpeg("-loop", 1, "-framerate", 25, "-i", back, "-i", song, "-filter_complex",
               "[1:a]showfreqs=s=640x260:mode=bar:ascale=sqrt:fscale=log:win_size=1024:colors=0x76E22A|0x5BBD10:rate=25,"
               "format=rgba,colorkey=0x000000:0.1:0[bars];[0:v][bars]overlay=40:340:shortest=1,format=yuv420p[v]",
               "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-b:a", "192k",
               "-shortest", "-movflags", "+faststart", part)
        part.replace(out)
    finally:
        back.unlink(missing_ok=True)
        part.unlink(missing_ok=True)


# ------------------------------------------------------------------ the web side


app = studio.make_app(HERE / "index.html", ready=lambda: engine.ready, on_stop=hang_up, extra_state=lambda: {"ready": engine.ready})


@app.get("/example")
def example():
    return json.loads((HERE / "example.json").read_text())


@app.post("/api/run")
def run(task: str = Form(...), prompt: str = Form(""), title: str = Form(""), lyrics: str = Form(""),
        sound: str = Form(""), seconds: int = Form(60, ge=5, le=360), steps: int = Form(30, ge=4, le=60),
        guidance: float = Form(1.7, ge=1, le=4), seed: int | None = Form(None)):
    # A browser's form sends every new line as \r\n; the model was taught plain ones.
    prompt, title, lyrics, sound = (text.strip().replace("\r\n", "\n") for text in (prompt, title, lyrics, sound))
    if task not in TASKS:
        raise HTTPException(422, "That choice is not one of the options.")
    if task == "idea" and not prompt:
        raise HTTPException(422, "Say what the song is about first.")
    if task == "idea" and not studio.running_llm():
        raise HTTPException(503, "A song from an idea needs a language model running in the Hub to write the words.")
    if task == "words" and not lyrics:
        raise HTTPException(422, "Add the words first.")
    if task != "idea" and not sound:
        raise HTTPException(422, "Say how it should sound first.")
    if task == "instrumental":
        lyrics = without_singing(seconds)
        if "no vocals" not in sound.lower():
            sound += "\nInstrumental, no vocals."
    return studio.submit({"task": task, "prompt": prompt, "title": title or (prompt or sound.split("\n")[0])[:60],
                          "lyrics": lyrics, "sound": sound, "seconds": seconds, "steps": steps, "guidance": guidance,
                          "seed": studio.seed_or_random(seed)}, studio.new_folder())


@app.post("/api/write")
async def write_words(what: str = Form(...), prompt: str = Form(""), title: str = Form(""), lyrics: str = Form(""),
                      sound: str = Form(""), instrumental: bool = Form(False), seconds: int = Form(60)):
    if what not in ASKS:
        raise HTTPException(422, "That choice is not one of the options.")
    notes = [f"{name}: {text.strip()}" for name, text in
             (("The idea", prompt), ("Title", title), ("The lyrics", lyrics), ("The sound", sound)) if text.strip()]
    if not notes:
        raise HTTPException(422, "Say something about the song first.")
    notes += ["It is instrumental: no singing at all."] * instrumental + [f"Length: {seconds} seconds."]
    return await run_in_threadpool(write, what, "\n".join(notes))


@app.get("/api/jobs/{job_id}/so-far")
def so_far(job_id: str):
    """The song up to now, to listen to while the rest is made."""
    part = studio.RESULTS / f"{studio.own(studio.jobs, job_id)['id']}.pcm"
    if not part.is_file():
        raise HTTPException(404, "Nothing to hear yet.")
    pcm = part.read_bytes()
    return Response(wav(pcm[:len(pcm) // FRAME * FRAME]), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.get("/api/results/{result_id}/{kind}")
def share(result_id: str, kind: str):
    song = studio.result(result_id)
    if kind not in ("mp3", "mp4"):
        raise HTTPException(404)
    source, out = studio.RESULTS / song["file"], studio.RESULTS / f"{result_id}.{kind}"
    if not out.is_file():
        if kind == "mp3":
            ffmpeg("-i", source, "-b:a", "320k", "-metadata", f"title={song['title']}", out)
        else:
            video(source, song["title"], out)
    name = "".join(c for c in song["title"] if c.isalnum() or c in " -_").strip()[:60] or "song"
    return FileResponse(out, filename=f"{name}.{kind}")


if __name__ == "__main__":
    studio.serve(app, make, load)
