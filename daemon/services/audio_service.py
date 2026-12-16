"""Music and speech behind the Hub's MCP server.

Every audio model here answers POST /v1/audio/speech with a finished WAV in the
response body, so one client serves them all:

- Songs (`openai-music` + `text-to-music`): the lyrics in `input`, a style
  caption in `instructions`.
- Loops and single notes (`openai-music` + `text-to-loop`): the sound in
  `instructions`, with its key, bpm and bars, or the note.
- Speech (`openai-speech` + `text-to-speech`): the words in `input`, and the
  voice to copy in `ref_audio` (`voice-cloning`).

What a music model takes beyond that is in its tags (TAKES): a request that
asks for more goes only to a model that can do it. Sounds are sent to a model
as data: URIs, because it cannot read the Hub's private URLs.

Sounds are stored in the Hub's data dir and served at /audio/<id>.wav, private to
the account that made them like images and videos (media_store). They are never returned inline: a
30-second 32 kHz stereo WAV is ~11 MB, far too big for an agent's context.
"""
from __future__ import annotations

import base64
import io
import re
import secrets
import time
import wave
from dataclasses import dataclass

import aiohttp

from daemon.config import settings
from daemon.models.recipe import media_figures
from daemon.services.docker_service import get_installed_slugs, is_ready, is_recipe_running
from daemon.services import media_store, proxy_service
from daemon.services.image_service import ImageError, load_input, pick_ready, rendering
from daemon.services.registry_service import get_recipes

AUDIO_DIR = settings.data_dir / "audio"
UPLOAD_DIR = AUDIO_DIR / "uploads"       # user uploads (upload_service)
PUBLIC_PREFIX = "/audio"
AUDIO_NAME_RE = re.compile(r"^([0-9a-f]{32})\.wav$")

OPENAI_MUSIC_TAG, OPENAI_SPEECH_TAG = "openai-music", "openai-speech"
# Tag -> the arguments of generate_music it stands for.
TAKES = {
    "music-controls": ("bpm", "key", "time_signature", "language"),
    "music-editing": ("source", "cover_strength", "repaint_start", "repaint_end"),
    "sound-reference": ("reference",),
    "text-to-loop": ("bpm", "key", "bars", "note"),
}
SOUNDS = ("source", "reference")        # arguments that are sounds, given by URL
FRAMES_PER_SECOND = 25        # MiniMax-Music3 audio frames; max_new_tokens counts these
MAX_SECONDS = 600
DEFAULT_MAX_SECONDS = 360
DEFAULT_SECONDS = 30
MAX_TEXT = 5000
MAX_INPUT_BYTES = 50 * 1024 * 1024
JOB_TIMEOUT = 60 * 60
MAX_SEED = 2**31 - 1


@dataclass(frozen=True)
class Backend:
    slug: str
    summary: str
    makes: str = "song"                 # "song", "loop" or "speech"
    takes: frozenset[str] = frozenset()
    needs_lyrics: bool = False
    clones: bool = False
    defaults: object | None = None


def backends() -> dict[str, Backend]:
    found: dict[str, Backend] = {}
    for slug, recipe in sorted(get_recipes().items()):
        tags = set(recipe.tags)
        if OPENAI_MUSIC_TAG in tags and "text-to-music" in tags:
            makes = "song"
        elif OPENAI_MUSIC_TAG in tags and "text-to-loop" in tags:
            makes = "loop"
        elif OPENAI_SPEECH_TAG in tags and "text-to-speech" in tags:
            makes = "speech"
        else:
            continue
        found[slug] = Backend(
            slug=slug, summary=recipe.name, makes=makes,
            takes=frozenset(arg for tag, args in TAKES.items() if tag in tags for arg in args),
            needs_lyrics=makes == "song" and "instrumental" not in tags,
            clones="voice-cloning" in tags, defaults=getattr(recipe, "audio_defaults", None))
    return found


async def installed_backends() -> dict[str, Backend]:
    installed = await get_installed_slugs()
    return {slug: b for slug, b in backends().items() if slug in installed}


async def list_models() -> list[dict]:
    recipes = get_recipes()
    out = []
    for slug, b in (await installed_backends()).items():
        running = await is_recipe_running(slug)
        what = {"tool": "generate_speech" if b.makes == "speech" else "generate_music",
                "makes": "loops and single notes" if b.makes == "loop" else b.makes}
        if b.makes == "song":
            what.update(lyrics="required" if b.needs_lyrics else "optional", max_seconds=_longest(b))
        if b.makes == "speech":
            what["voice"] = "copied from a clip, or the model's own" if b.clones else "the model's own"
        elif b.takes:
            what["takes"] = sorted(b.takes)
        out.append({
            "model": slug,
            "name": recipes[slug].name,
            **what,
            "notes": getattr(b.defaults, "notes", ""),
            "state": ("ready" if running and is_ready(slug)
                      else "starting" if running else "stopped"),
            "min_memory_gb": recipes[slug].requirements.min_memory_gb,
            **media_figures(recipes[slug]),
        })
    return out


def _longest(backend: Backend) -> int:
    return getattr(backend.defaults, "max_seconds", None) or DEFAULT_MAX_SECONDS


async def pick_backend(model: str | None, *, makes: str = "song", lyrics: bool = True,
                       extras: frozenset[str] | set[str] = frozenset()) -> Backend:
    """The model to run: `model`, or the first ready one that can do what is
    asked. `makes` is "song" (a loop when the request has bars or a note) or
    "speech"."""
    if makes == "song" and extras & {"bars", "note"}:
        makes = "loop"
    what = {"song": "music model", "loop": "loop model", "speech": "speech model"}[makes]
    installed = await installed_backends()
    named = installed.get(model) if model else None
    if model and (named is None or (named.makes == "speech") != (makes == "speech")):
        kinds = ("speech",) if makes == "speech" else ("song", "loop")
        names = ", ".join(b.slug for b in installed.values() if b.makes in kinds) or "none installed"
        what = "speech" if makes == "speech" else "music"
        raise ImageError(f"'{model}' is not an installed {what} model. Installed {what} models: {names}.")
    if named and named.makes == "loop":
        makes = "loop"                  # it fills in the bars itself

    def why_not(b: Backend) -> str | None:
        if b.makes != makes:
            return f"makes {'loops and notes, not songs' if b.makes == 'loop' else 'songs, not loops or notes'}"
        if b.makes == "speech":
            return None if b.clones or "voice" not in extras else "cannot copy a voice"
        if missing := extras - b.takes:
            return f"does not take {', '.join(sorted(missing))}"
        if b.needs_lyrics and not lyrics:
            return "needs lyrics"
        return "does not sing: leave the lyrics out" if b.makes == "loop" and lyrics else None

    if named:
        if reason := why_not(named):
            raise ImageError(f"{named.slug} {reason}. list_audio_models shows what each model takes.")
        return await pick_ready([named], what)
    able = [b for b in installed.values() if why_not(b) is None]
    kind = [b for b in installed.values() if b.makes == makes]
    if kind and not able:
        raise ImageError("No installed model can do that: "
                         + "; ".join(f"{b.slug} {why_not(b)}" for b in kind) + ".")
    return await pick_ready(able, what)


def music_body(*, lyrics: str, style: str, seconds: int, seed: int, backend: Backend | None = None,
               extras: dict | None = None) -> dict:
    seconds = max(5, min(int(seconds), _longest(backend) if backend else DEFAULT_MAX_SECONDS))
    body = {"input": lyrics, "instructions": style, "seed": seed, "response_format": "wav"}
    if extra := getattr(backend and backend.defaults, "extra_params", None):
        body["extra_params"] = dict(extra)
    if backend and backend.takes:
        return {**body, "seconds": seconds, **(extras or {})}
    # A cap, not a target: the model ends the song when it is done.
    return {**body, "max_new_tokens": seconds * FRAMES_PER_SECOND}


def wav_seconds(raw: bytes) -> float | None:
    try:
        with wave.open(io.BytesIO(raw)) as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, EOFError):
        return None


async def _sound(url: str, session: aiohttp.ClientSession, user: dict | None) -> str:
    raw = await load_input(url, session, user, suffix=".wav", max_bytes=MAX_INPUT_BYTES)
    return "data:audio/wav;base64," + base64.b64encode(raw).decode()


async def _render(backend: Backend, body: dict, sounds: dict[str, str], user: dict | None,
                  prompt: str) -> dict:
    """One sound from `backend`: made, stored, and owned by `user`. `sounds` are
    the URLs to send in `body` under those names."""
    started = time.monotonic()
    timeout = aiohttp.ClientTimeout(total=JOB_TIMEOUT, sock_connect=10)
    with rendering(backend.slug):
        async with aiohttp.ClientSession(timeout=timeout) as session:
            body = {**body, **{field: await _sound(url, session, user) for field, url in sounds.items()}}
            async with session.post(f"{proxy_service.internal_url(backend.slug)}/v1/audio/speech",
                                    headers=proxy_service.probe_headers(), json=body) as r:
                if r.status != 200:
                    raise ImageError(f"{backend.slug} failed (HTTP {r.status}): {(await r.text())[:500]}")
                raw = await r.read()
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    audio_id = secrets.token_hex(16)
    (AUDIO_DIR / f"{audio_id}.wav").write_bytes(raw)
    took = time.monotonic() - started
    await media_store.record(f"{audio_id}.wav", user and user["id"], backend.slug, took,
                             prompt=prompt, seed=body["seed"])
    length = wav_seconds(raw)
    return {"audio_id": audio_id, "model": backend.slug, "seconds": round(length, 1) if length else None,
            "seed": body["seed"], "took_s": round(took, 1)}


async def generate(*, lyrics: str, style: str, seconds: int | None, seed: int | None,
                   model: str | None, user: dict | None = None, extras: dict | None = None) -> dict:
    """A song, loop or note. `extras` are the arguments in TAKES that were given."""
    extras = extras or {}
    backend = await pick_backend(model, lyrics=bool(lyrics), extras=set(extras))
    seed = seed if seed is not None else secrets.randbelow(MAX_SEED)
    seconds = seconds or getattr(backend.defaults, "seconds", None) or DEFAULT_SECONDS
    body = music_body(lyrics=lyrics, style=style, seconds=seconds, seed=seed, backend=backend,
                      extras={k: v for k, v in extras.items() if k not in SOUNDS})
    # A song's prompt is its style, then its lyrics; a loop's is the sound, then its key and time.
    told = ", ".join(str(extras[k]) + {"bpm": " BPM", "bars": " bars"}.get(k, "")
                     for k in ("note", "key", "bars", "bpm") if k in extras)
    return await _render(backend, body, {k: extras[k] for k in SOUNDS if k in extras}, user,
                         "\n\n".join(part for part in (", ".join(p for p in (style, told) if p), lyrics) if part))


async def speak(*, text: str, voice: str | None, seed: int | None, model: str | None,
                user: dict | None = None, watermark: bool = True) -> dict:
    """`text` read aloud, in the voice of the clip at `voice` (None: the model's own)."""
    backend = await pick_backend(model, makes="speech", extras={"voice"} if voice else set())
    seed = seed if seed is not None else secrets.randbelow(MAX_SEED)
    body = {"input": text, "seed": seed, "response_format": "wav"}
    return await _render(backend, body if watermark else {**body, "watermark": False},
                         {"ref_audio": voice} if voice else {}, user, text)
