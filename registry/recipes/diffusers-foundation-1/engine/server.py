"""Foundation-1 in the stock vLLM-Omni image: a description in, a loop or a note out.

    POST /v1/audio/speech  JSON -> a 44.1 kHz stereo WAV
        instructions       the sound, as tags: "Synth Lead, Warm, Wide, Arp, Low Reverb"
        seed
      a loop, cut to the sample so it repeats (Foundation-1):
        key ("A minor"), bpm (100, 110, 120, 128, 130, 140, 150), bars (4, 8)
      or notes of one instrument (Foundation-1.2 Keybeds), 3 s each:
        note               "C4", or up to six a semitone apart, "C4, C#4, D4",
                           a quarter of a second between them; C0 to C7, A4 is 440 Hz
    GET  /v1/models, GET /health

Both are Stable Audio Open 1.0 trained further, published as stable-audio-tools
checkpoints that no engine reads. The image's diffusers has the same model, so
the checkpoints' names are translated while loading. The prompts and settings
are those of the author's app (github.com/RoyalCities/RC-stable-audio-tools).
One sound at a time.
"""
import io
import json
import logging
import math
import os
import random
import re
import threading
import time
from pathlib import Path

import soundfile as sf
import torch
import uvicorn
from diffusers import AutoencoderOobleck, StableAudioDiTModel, StableAudioProjectionModel
from diffusers.models.embeddings import get_1d_rotary_pos_embed
from diffusers.schedulers.scheduling_dpmsolver_sde import BrownianTreeNoiseSampler
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from safetensors.torch import load_file
from transformers import AutoTokenizer, T5EncoderModel

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s")
log = logging.getLogger("foundation-1")

FOUNDATION, T5 = Path(os.environ["FOUNDATION"]), os.environ["T5"]
MODEL_ID = "foundation-1"
RATE, HOP = 44_100, 2048        # samples a second, samples in one latent frame
BPMS, BARS = (100, 110, 120, 128, 130, 140, 150), (4, 8)
NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLATS = {"DB": "C#", "EB": "D#", "GB": "F#", "AB": "G#", "BB": "A#"}
NOTE_SECONDS, NOTE_GAP, MOST_NOTES = 3.0, 0.25, 6
SIGMA_MIN, SIGMA_MAX = 0.03, 500.0
LOOP = {"steps": 75, "cfg": 7.0}
NOTE = {"steps": 80, "cfg": 6.0}
FX = re.compile(r"reverb|delay|distortion|phaser|bitcrush", re.I)

app = FastAPI()
busy = threading.Lock()
m: dict = {}


class Sound(BaseModel):
    instructions: str = Field(min_length=1)
    seed: int | None = None
    key: str | None = None
    bpm: int | None = None
    bars: int | None = None
    note: str | None = None


# ------------------------------------------------------------------ loading
# The names are those of diffusers' scripts/convert_stable_audio.py (Apache-2.0).


def dit_weights(state: dict) -> dict:
    out = {}
    for name, value in state.items():
        if not name.startswith("model.model.") or name.endswith("inv_freq"):
            continue
        name = name.removeprefix("model.model.")
        for old, new in (("transformer.", ""), ("layers", "transformer_blocks"), ("self_attn", "attn1"),
                         ("cross_attn", "attn2"), ("ff.ff", "ff.net"), ("pre_norm", "norm1"),
                         ("cross_attend_norm", "norm2"), ("ff_norm", "norm3"), ("to_out", "to_out.0"),
                         ("gamma", "weight"), ("beta", "bias"), ("project", "proj"),
                         ("to_timestep_embed", "timestep_proj"), ("timestep_features", "time_proj"),
                         ("to_global_embed", "global_proj"), ("to_cond_embed", "cross_attention_proj")):
            name = name.replace(old, new)
        if name == "time_proj.weight":
            value = value.squeeze(1)
        joined = next((j for j in ("to_qkv", "to_kv") if j in name), None)
        if joined:
            for letter, part in zip(joined[3:], value.chunk(len(joined) - 3)):
                out[name.replace(joined, f"to_{letter}")] = part
        else:
            out[name] = value
    return out


def vae_weights(state: dict, blocks: int) -> dict:
    out = {}
    for name, value in state.items():
        if not name.startswith("pretransform.model."):
            continue
        name = name.removeprefix("pretransform.model.").replace("coder.layers.0", "coder.conv1")
        at = re.search(r"coder\.layers\.(\d+)", name)
        if at:
            i = int(at[1])
            side = "encoder" if name.startswith("encoder") else "decoder"
            if i > blocks:
                name = name.replace(f"coder.layers.{i}", "coder.snake1" if i == blocks + 1 else "coder.conv2")
            else:
                name = name.replace(f"coder.layers.{i}", f"coder.block.{i - 1}")
                inner = ({f"layers.{k}": f"res_unit{k + 1}" for k in range(3)} | {"layers.3": "snake1", "layers.4": "conv1"}
                         if side == "encoder" else
                         {"layers.0": "snake1", "layers.1": "conv_t1"} | {f"layers.{k}": f"res_unit{k - 1}" for k in range(2, 5)})
                head = f"coder.block.{i - 1}."
                before, after = name.split(head)
                first = re.match(r"layers\.\d", after)[0]
                after = inner[first] + after[len(first):]
                for old, new in (("layers.0.", "snake1."), ("layers.1.", "conv1."),
                                 ("layers.2.", "snake2."), ("layers.3.", "conv2.")):
                    after = after.replace(old, new)
                name = before + head + after
        if "snake" in name:
            value = value[None, :, None]
        out[name] = value
    return out


def fill(module: torch.nn.Module, weights: dict, dtype: torch.dtype) -> torch.nn.Module:
    module.load_state_dict(weights)         # strict: every weight, and no other
    return module.to("cuda", dtype).eval().requires_grad_(False)


def load_checkpoint(name: str, config: dict) -> tuple:
    """-> its transformer and what turns lengths into conditioning."""
    state = load_file(FOUNDATION / name)
    spec = config["model"]["diffusion"]["config"]
    head = spec["embed_dim"] // spec["num_heads"]
    dit = StableAudioDiTModel(
        sample_size=config["sample_size"] // HOP, in_channels=spec["io_channels"], out_channels=spec["io_channels"],
        num_layers=spec["depth"], attention_head_dim=head, num_attention_heads=spec["num_heads"],
        num_key_value_attention_heads=spec["cond_token_dim"] // head, cross_attention_dim=spec["cond_token_dim"],
        cross_attention_input_dim=spec["cond_token_dim"], global_states_input_dim=spec["global_cond_dim"],
        time_proj_dim=256)
    lengths = StableAudioProjectionModel(
        text_encoder_dim=768, conditioning_dim=config["model"]["conditioning"]["cond_dim"], min_value=0, max_value=512)
    cond = {k.removeprefix("conditioner.conditioners.").replace("embedder.embedding", "time_positional_embedding")
             .replace("seconds_start", "start_number_conditioner").replace("seconds_total", "end_number_conditioner"): v
            for k, v in state.items() if k.startswith("conditioner.conditioners.")}
    return (fill(dit, dit_weights(state), torch.float16), fill(lengths, cond, torch.float32), state)


def load() -> None:
    t = time.time()
    config = json.loads((FOUNDATION / "model_config.json").read_text())
    m["tokenizer"] = AutoTokenizer.from_pretrained(T5)
    m["t5"] = T5EncoderModel.from_pretrained(T5, dtype=torch.float32).to("cuda").eval()
    *m["loop"], state = load_checkpoint("Foundation_1.safetensors", config)
    shape = config["model"]["pretransform"]["config"]
    vae = AutoencoderOobleck(
        encoder_hidden_size=shape["encoder"]["config"]["channels"], downsampling_ratios=shape["encoder"]["config"]["strides"],
        decoder_channels=shape["decoder"]["config"]["channels"], decoder_input_channels=shape["decoder"]["config"]["latent_dim"],
        audio_channels=shape["io_channels"], channel_multiples=shape["encoder"]["config"]["c_mults"], sampling_rate=RATE)
    m["vae"] = fill(vae, vae_weights(state, len(shape["encoder"]["config"]["strides"])), torch.float32)
    *m["note"], _ = load_checkpoint("Foundation-1.2-Keybeds.safetensors", config)
    log.info("loaded in %.0f s, %.1f GB", time.time() - t, torch.cuda.memory_allocated() / 1e9)


# ------------------------------------------------------------------ sampling


def sample(which: str, prompt: str, seconds: float, seed: int, steps: int, cfg: float) -> torch.Tensor:
    """DPM-Solver++(3M) SDE, the sampler of the author's app -> stereo samples."""
    dit, lengths = m[which]
    whole = math.ceil(seconds)              # trained on whole seconds
    frames = math.ceil(whole * RATE / HOP)
    words = m["tokenizer"](prompt, return_tensors="pt", truncation=True, max_length=128, padding="max_length").to("cuda")
    text = m["t5"](**words).last_hidden_state
    told = lengths(text_hidden_states=text, start_seconds=torch.zeros(1, device="cuda"),
                   end_seconds=torch.full((1,), float(whole), device="cuda"))
    mask = words.attention_mask[..., None].to(text.dtype)
    cross = torch.cat([told.text_hidden_states * mask, told.seconds_start_hidden_states, told.seconds_end_hidden_states], 1)
    overall = torch.cat([told.seconds_start_hidden_states, told.seconds_end_hidden_states], 2)
    cross = torch.cat([torch.zeros_like(cross), cross]).half()
    overall = overall.repeat(2, 1, 1).half()
    rotary = get_1d_rotary_pos_embed(dit.config.attention_head_dim // 2, frames + 1, use_real=True,
                                     repeat_interleave_real=False)

    def clean(x: torch.Tensor, sigma: torch.Tensor) -> torch.Tensor:
        scale = (sigma**2 + 1) ** 0.5
        at = (sigma.atan() / math.pi * 2)[None]
        v = dit((x / scale).half().repeat(2, 1, 1), at.half(), encoder_hidden_states=cross,
                global_hidden_states=overall, rotary_embedding=rotary, return_dict=False)[0].float()
        without, wanted = v.chunk(2)
        return x / scale**2 - (without + cfg * (wanted - without)) * sigma / scale

    sigmas = torch.cat([torch.linspace(math.log(SIGMA_MAX), math.log(SIGMA_MIN), steps).exp(), torch.zeros(1)]).cuda()
    x = torch.randn((1, 64, frames), generator=torch.Generator("cuda").manual_seed(seed), device="cuda") * sigmas[0]
    noise = BrownianTreeNoiseSampler(x, SIGMA_MIN, SIGMA_MAX, seed)
    d1 = d2 = h1 = h2 = None
    for i in range(steps):
        d = clean(x, sigmas[i])
        if i == steps - 1:
            x = d
            break
        h = (sigmas[i] / sigmas[i + 1]).log()
        x = (-2 * h).exp() * x - (-2 * h).expm1() * d
        phi2 = (-2 * h).expm1() / (2 * h) + 1
        if h2 is not None:
            r0, r1 = h1 / h, h2 / h
            a, b = (d - d1) / r0, (d1 - d2) / r1
            x = x + phi2 * (a + (a - b) * r0 / (r0 + r1)) - (phi2 / (2 * h) - 0.5) * (a - b) / (r0 + r1)
        elif h1 is not None:
            x = x + phi2 * (d - d1) / (h1 / h)
        x = x + noise(sigmas[i], sigmas[i + 1]) * sigmas[i + 1] * (-(-2 * h).expm1()).sqrt()
        d1, d2, h1, h2 = d, d1, h, h1
    sound = m["vae"].decode(x).sample[0].float().cpu()[:, :round(seconds * RATE)]
    return sound / sound.abs().max().clamp(min=1e-5)        # as loud as it goes, like the app


def read_note(text: str) -> int:
    """"Eb3" -> its number, C0 = 0, with A4 at 440 Hz."""
    parts = re.fullmatch(r"\s*([A-Ga-g][#b]?)\s*(\d)\s*", text)
    name = parts and FLATS.get(parts[1].upper(), parts[1].upper())
    if name not in NOTES:
        raise HTTPException(400, f"'{text.strip()}' is not a note: write it like C4 or F#2")
    number = NOTES.index(name) + 12 * int(parts[2])
    if number > 84:
        raise HTTPException(400, f"'{text.strip()}' is too high: notes go from C0 to C7")
    return number


@torch.inference_mode()
def make(sound: Sound) -> bytes:
    seed = sound.seed if sound.seed is not None else random.randrange(2**31)
    tags = [tag.strip() for tag in sound.instructions.split(",") if tag.strip()]
    t = time.time()
    if sound.note:
        notes = sorted({read_note(n) for n in sound.note.split(",") if n.strip()})
        if not notes or len(notes) > MOST_NOTES or notes[-1] - notes[0] != len(notes) - 1:
            raise HTTPException(400, f"note is one note, or up to {MOST_NOTES} a semitone apart")
        fx = [tag for tag in tags if FX.search(tag)]
        dry = not fx and "wet" not in [tag.lower() for tag in tags]
        body = [tag for tag in tags if tag not in fx and tag.lower() not in ("wet", "dry")]
        names = [f"{NOTES[n % 12]}{n // 12 + 1}" for n in notes]        # its C5 is everyone's C4
        one = len(names) == 1
        prompt = ", ".join(["Keybed", *([] if one else ["Sequence"]), "Timbre Profile", *body, "Dry" if dry else "Wet", *fx,
                            *(["Target Note"] if one else ["Chromatic Chunk", "Note Sequence"]), *names])
        seconds = len(names) * NOTE_SECONDS + (len(names) - 1) * NOTE_GAP
        out = sample("note", prompt, seconds, seed, **NOTE)
        fade = RATE * 8 // 1000
        out[:, :fade] *= torch.linspace(0, 1, fade)
    else:
        bpm, bars = sound.bpm or 120, sound.bars or 4
        if bpm not in BPMS or bars not in BARS:
            raise HTTPException(400, f"loops are {' or '.join(map(str, BARS))} bars at {', '.join(map(str, BPMS))} BPM")
        seconds = bars * 4 * 60 / bpm
        prompt = f"{', '.join(tags)}, {sound.key or 'C minor'}, {bars} bars, {bpm}BPM,"
        out = sample("loop", prompt, seconds, seed, **LOOP)
        fade = RATE * 15 // 1000
    out[:, -fade:] *= torch.linspace(1, 0, fade)
    log.info("%r: %.1f s of sound in %.1f s, peak %.1f GB", prompt, seconds, time.time() - t,
             torch.cuda.max_memory_allocated() / 1e9)
    wav = io.BytesIO()
    sf.write(wav, out.T.numpy(), RATE, format="WAV", subtype="PCM_16")
    return wav.getvalue()


@app.post("/v1/audio/speech")
def speech(sound: Sound) -> Response:
    with busy:
        try:
            return Response(make(sound), media_type="audio/wav")
        finally:
            torch.cuda.empty_cache()


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "RoyalCities"}]}


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    load()
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "30000")), log_level="info")
