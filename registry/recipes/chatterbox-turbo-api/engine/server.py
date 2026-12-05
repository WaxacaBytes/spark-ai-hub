"""Chatterbox Turbo in the stock vLLM-Omni image: words in, speech out.

    POST /v1/audio/speech  JSON -> a 24 kHz WAV
        input              what to say, in English. [laugh], [chuckle], [sigh], [gasp], [cough],
                           [sniff], [groan], [shush] and [clear throat] are sounds it makes
        ref_audio          the voice to copy: a clip of one person speaking for more
                           than 5 s, as a data: URI. None: the model's own voice
        watermark          true (default): Resemble's inaudible mark goes in the speech
        seed, temperature, top_p, top_k, repetition_penalty
    GET  /v1/models, GET /health

No engine serves this model (checked 2026-12-04: vLLM-Omni 0.34, SGLang 0.5.22).
chatterbox/ is Resemble AI's own code for it, and standins.py the few functions
it needs from packages the image does not have. Turbo speaks best up to about
300 characters, so longer text is spoken sentence by sentence and joined. One
request at a time.
"""
import base64
import io
import logging
import os
import random
import re
import tempfile
import threading
import time
import types

import numpy as np
import soundfile as sf
import torch
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

import standins

with standins.installed():
    from chatterbox.tts_turbo import ChatterboxTurboTTS

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s")
log = logging.getLogger("chatterbox")

MODEL_ID = "chatterbox-turbo"
LONGEST = 300               # characters spoken in one go
MOST = 5000

app = FastAPI()
busy = threading.Lock()


class Speech(BaseModel):
    input: str = Field(min_length=1, max_length=MOST)
    ref_audio: str | None = None
    watermark: bool = True
    seed: int | None = None
    temperature: float = Field(0.8, gt=0, le=2)
    top_p: float = Field(0.95, gt=0, le=1)
    top_k: int = Field(1000, ge=0, le=6561)
    repetition_penalty: float = Field(1.2, ge=1, le=2)


def pieces(text: str) -> list[str]:
    """The text in pieces of up to LONGEST characters, cut after sentences,
    else after commas, else between words."""
    out = [" ".join(text.split())]
    for cut in (r"(?<=[.!?…])\s+", r"(?<=[,;:])\s+", r"\s+"):
        small = []
        for piece in out:
            parts = re.split(cut, piece) if len(piece) > LONGEST else [piece]
            for i, part in enumerate(parts):
                if i and len(small[-1]) + 1 + len(part) <= LONGEST:
                    small[-1] += " " + part
                else:
                    small.append(part)
        out = small
    return [piece for piece in out if piece]


@torch.inference_mode()
def make(speech: Speech) -> bytes:
    t = time.time()
    seed = speech.seed if speech.seed is not None else random.randrange(2**31)
    torch.manual_seed(seed)
    model.conds = own_voice
    model.watermarker = watermarker if speech.watermark else no_watermarker
    if speech.ref_audio:
        with tempfile.NamedTemporaryFile() as clip:
            try:
                clip.write(base64.b64decode(speech.ref_audio.partition(",")[2] or speech.ref_audio))
                clip.flush()
                seconds = sf.info(clip.name).duration
            except Exception as e:
                raise HTTPException(400, f"ref_audio is not a sound file: {e}")
            if seconds <= 5.01:
                raise HTTPException(400, f"ref_audio lasts {seconds:.1f} s: the voice needs more than 5 s of speech")
            model.prepare_conditionals(clip.name)
    said = [model.generate(piece, temperature=speech.temperature, top_p=speech.top_p, top_k=speech.top_k,
                           repetition_penalty=speech.repetition_penalty)[0].numpy()
            for piece in pieces(speech.input)]
    sound = np.concatenate(said)
    log.info("%.1f s of speech in %.1f s, peak %.1f GB", len(sound) / model.sr, time.time() - t,
             torch.cuda.max_memory_allocated() / 1e9)
    out = io.BytesIO()
    sf.write(out, sound, model.sr, format="WAV", subtype="PCM_16")
    return out.getvalue()


@app.post("/v1/audio/speech")
def speech(request: Speech) -> Response:
    with busy:
        try:
            return Response(make(request), media_type="audio/wav")
        finally:
            torch.cuda.empty_cache()


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "ResembleAI"}]}


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    t = time.time()
    model = ChatterboxTurboTTS.from_local(os.environ["MODEL"], "cuda")
    own_voice = model.conds
    watermarker = model.watermarker
    no_watermarker = types.SimpleNamespace(apply_watermark=lambda wav, sample_rate: wav)
    log.info("loaded in %.0f s, %.1f GB", time.time() - t, torch.cuda.memory_allocated() / 1e9)
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "30000")), log_level="info")
