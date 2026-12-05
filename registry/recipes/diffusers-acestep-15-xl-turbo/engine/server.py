"""ACE-Step 1.5 XL Turbo in the stock vLLM-Omni image: words in, a song out.

    POST /v1/audio/speech  JSON -> the song, a 48 kHz stereo WAV
        instructions       what it should sound like: genre, instruments, mood, voice
        input              the lyrics; none = no singing
        seconds            10 to 600 (default 60). With `source`, its own length
        seed, bpm, key ("A minor"), time_signature ("4", "3", "6"), language ("en")
        source             a song to work from, as a data: URI
          cover_strength   1 keeps its melody, 0 forgets it (default 1): a cover
          repaint_start,   seconds. Only that part is made again; the rest stays
          repaint_end      the very same samples
        reference          a song whose sound to borrow, as a data: URI
    GET  /v1/models, GET /health

vLLM-Omni cannot pass lyrics or a length on to this model, so this runs the
pipeline the image's diffusers has for it. One song at a time.
"""
import base64
import io
import logging
import math
import os
import random
import threading
import time

import soundfile as sf
import torch
import torchaudio
import uvicorn
from diffusers import AceStepAudioTokenDetokenizer, AceStepAudioTokenizer, AceStepPipeline, AutoencoderOobleck
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s")
log = logging.getLogger("acestep")

MODEL = os.environ["MODEL"]
MODEL_ID = "acestep-1.5-xl-turbo"
RATE = 48_000
SHORTEST, LONGEST = 10, 600
STEPS = 8                   # what Turbo was distilled to
SEAM = RATE // 10           # a repainted part fades into its song over 0.1 s

app = FastAPI()
busy = threading.Lock()


class Song(BaseModel):
    instructions: str = Field(min_length=1)
    input: str = ""
    seconds: float | None = None
    seed: int | None = None
    bpm: int | None = Field(None, ge=30, le=300)
    key: str | None = None
    time_signature: str | None = None
    language: str | None = None
    source: str | None = None
    cover_strength: float = Field(1.0, ge=0, le=1)
    repaint_start: float | None = Field(None, ge=0)
    repaint_end: float | None = Field(None, gt=0)
    reference: str | None = None


def load() -> AceStepPipeline:
    t = time.time()
    parts = {"torch_dtype": torch.bfloat16}
    pipe = AceStepPipeline.from_pretrained(
        MODEL, **parts,
        # Covers need these two, and the Turbo repo leaves them out. They are the
        # same in XL Turbo and XL SFT: recipe.yaml takes them from SFT's.
        audio_tokenizer=AceStepAudioTokenizer.from_pretrained(MODEL, subfolder="audio_tokenizer", **parts),
        audio_token_detokenizer=AceStepAudioTokenDetokenizer.from_pretrained(
            MODEL, subfolder="audio_token_detokenizer", **parts),
        vae=AutoencoderOobleck.from_pretrained(MODEL, subfolder="vae", torch_dtype=torch.float32))
    pipe.to("cuda")
    pipe.vae.enable_tiling()
    log.info("loaded in %.0f s, %.1f GB", time.time() - t, torch.cuda.memory_allocated() / 1e9)
    return pipe


def read(uri: str, what: str) -> torch.Tensor:
    """A data: URI -> stereo samples at the model's rate."""
    try:
        samples, rate = sf.read(io.BytesIO(base64.b64decode(uri.partition(",")[2] or uri)),
                                dtype="float32", always_2d=True)
    except Exception as e:
        raise HTTPException(400, f"{what} is not a sound file: {e}")
    sound = torch.from_numpy(samples.T)
    sound = sound[:2] if len(sound) > 1 else sound.repeat(2, 1)
    return torchaudio.functional.resample(sound, rate, RATE)


def splice(made: torch.Tensor, song: torch.Tensor, start: float, end: float) -> torch.Tensor:
    """The song, with only start..end taken from what was made."""
    n = min(made.shape[1], song.shape[1])
    at = torch.arange(n, dtype=torch.float32)
    a, b = int(start * RATE), int(end * RATE)
    into = ((at - a) / SEAM + 1).clamp(0, 1) if a > 0 else torch.ones(n)
    out = ((b - at) / SEAM + 1).clamp(0, 1) if b < n else torch.ones(n)
    keep = into * out
    return made[:, :n] * keep + song[:, :n] * (1 - keep)


@torch.inference_mode()
def make(song: Song) -> bytes:
    source = read(song.source, "source") if song.source else None
    reference = read(song.reference, "reference") if song.reference else None
    repaint = song.repaint_start is not None or song.repaint_end is not None
    if repaint and source is None:
        raise HTTPException(400, "repaint_start and repaint_end need a source")
    if source is not None:
        source = source[:, :LONGEST * RATE]
        seconds = source.shape[1] / RATE
        if seconds < 1:
            raise HTTPException(400, "source is shorter than a second")
    else:
        seconds = min(max(song.seconds or 60, SHORTEST), LONGEST)
    start = song.repaint_start or 0.0
    end = min(song.repaint_end or seconds, seconds)
    if repaint and end - start < 0.5:
        raise HTTPException(400, f"repaint from {start:g} to {end:g} s of a {seconds:.1f} s song is less than half a second")
    seed = song.seed if song.seed is not None else random.randrange(2**31)
    t = time.time()
    latents = pipe(
        prompt=song.instructions,
        lyrics=song.input.strip() or "[Instrumental]",
        vocal_language=song.language or "unknown",
        audio_duration=seconds, num_inference_steps=STEPS, guidance_scale=1.0, shift=3.0,
        generator=torch.Generator("cuda").manual_seed(seed),
        bpm=song.bpm, keyscale=song.key, timesignature=song.time_signature,
        task_type="repaint" if repaint else "cover" if source is not None else "text2music",
        src_audio=source, reference_audio=reference, audio_cover_strength=song.cover_strength,
        repainting_start=start if repaint else None, repainting_end=end if repaint else None,
        output_type="latent").audios
    sound = pipe.vae.decode(latents.transpose(1, 2).float()).sample[0].float().cpu()
    sound = sound[:, :math.ceil(seconds * RATE)]
    if repaint:
        sound = splice(sound / sound.abs().max().clamp(min=1), source, start, end)
    else:
        # As loud as ACE-Step's own app makes it: the peak at -1 dB.
        sound = sound * (10 ** (-1 / 20) / sound.abs().max().clamp(min=1e-6))
    log.info("%.0f s song in %.1f s, peak %.1f GB", seconds, time.time() - t, torch.cuda.max_memory_allocated() / 1e9)
    out = io.BytesIO()
    sf.write(out, sound.T.numpy(), RATE, format="WAV", subtype="PCM_16")
    return out.getvalue()


@app.post("/v1/audio/speech")
def speech(song: Song) -> Response:
    with busy:
        try:
            return Response(make(song), media_type="audio/wav")
        finally:
            torch.cuda.empty_cache()


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "ACE-Step"}]}


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    pipe = load()
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "30000")), log_level="info")
