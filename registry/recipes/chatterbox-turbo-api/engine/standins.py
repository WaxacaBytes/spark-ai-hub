"""What Chatterbox imports and the stock vLLM-Omni image does not have.

Small modules go by those names while Chatterbox is imported, and only then: the
image's own libraries look for librosa too, and must not find half of it. Each
does only what Turbo calls, with the same numbers as the package it stands in for.
"""
import math
import sys
import types
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr
import torch
import torchaudio
from diffusers.models import activations, attention, attention_processor, lora  # noqa: F401 - see installed()
from safetensors.torch import load_file
from torch import nn
from transformers import AutoTokenizer, GPT2Model, LlamaModel  # noqa: F401 - see installed()

# -------------------------------------------------------------------- librosa


def mel(*, sr, n_fft, n_mels=128, fmin=0.0, fmax=None):
    return torchaudio.functional.melscale_fbanks(
        n_fft // 2 + 1, float(fmin), float(fmax or sr / 2), n_mels, sr, norm="slaney", mel_scale="slaney").T.numpy()


def stft(y, *, n_fft, hop_length, win_length, center, pad_mode):
    y = torch.from_numpy(np.ascontiguousarray(y))
    return torch.stft(y, n_fft, hop_length, win_length, window=torch.hann_window(win_length, dtype=y.dtype),
                      center=center, pad_mode=pad_mode, return_complex=True).numpy()


def resample(y, *, orig_sr, target_sr, res_type="soxr_hq"):
    if orig_sr == target_sr:
        return y
    size = math.ceil(len(y) * target_sr / orig_sr)
    out = soxr.resample(y, orig_sr, target_sr, quality="HQ")[:size]
    return np.pad(out, (0, size - len(out)))


def load(path, *, sr):
    y, rate = sf.read(path, dtype="float32", always_2d=True)
    return resample(y.mean(1), orig_sr=rate, target_sr=sr), sr


def trim(y, *, top_db, frame=2048, hop=512):
    """Without the quiet before the first and after the last frame within `top_db` of the loudest."""
    blocks = np.lib.stride_tricks.sliding_window_view(np.pad(y, frame // 2), frame)[::hop]
    power = np.maximum((blocks**2).mean(1), 1e-10)
    loud = np.flatnonzero(10 * np.log10(power / power.max()) > -top_db)
    start, end = loud[0] * hop, min(len(y), (loud[-1] + 1) * hop)
    return y[start:end], (start, end)


# ----------------------------------------------------------------- pyloudnorm


class Meter:
    def __init__(self, rate):
        self.rate = rate

    def integrated_loudness(self, wav):
        return torchaudio.functional.loudness(torch.from_numpy(wav)[None], self.rate).item()


# ---------------------------------------------------------------------- perth
# Resemble AI's PerTh watermark (resemble-perth 1.0.1, MIT): an inaudible mark in
# everything Chatterbox says, for telling made speech from real. Resemble publishes its
# weights only inside that package; perth_encoder.safetensors is their writing half.


class PerthImplicitWatermarker(nn.Module):
    RATE, N_FFT, HOP, BAND, HIDDEN = 32_000, 2048, 320, 128, 256
    FLOOR, HEADROOM = -180.0, 15.0          # dB

    def __init__(self):
        super().__init__()
        widths = [self.BAND] + [self.HIDDEN] * 6 + [self.BAND]
        self.convs = nn.ModuleList(nn.Conv1d(a, b, k, padding=k // 2)
                                   for a, b, k in zip(widths, widths[1:], [1] + [7] * 5 + [1]))
        state = load_file(Path(__file__).with_name("perth_encoder.safetensors"))
        self.load_state_dict({f"convs.{i}.{part}": state[f"encoder.layers.{i}.conv.{part}"]
                              for i in range(7) for part in ("weight", "bias")})
        self.eval().requires_grad_(False)

    @torch.inference_mode()
    def apply_watermark(self, wav, sample_rate):
        y = torch.from_numpy(resample(wav, orig_sr=sample_rate, target_sr=self.RATE)).float()
        window = torch.hann_window(self.N_FFT)
        spec = torch.stft(y, self.N_FFT, self.HOP, window=window, return_complex=True)
        level = 20 * spec.abs().clip(1e-9).log10()
        level = ((level - self.FLOOR) / (self.HEADROOM - self.FLOOR))[None]
        loud = level.sum(1)
        x = level[:, :self.BAND]
        for i, conv in enumerate(self.convs):
            x = conv(x) if i == 6 else nn.functional.leaky_relu(conv(x))
        level[:, :self.BAND] += x * (loud > loud.max(1, keepdim=True).values * 0.05)[:, None]
        size = 10 ** ((level[0] * (self.HEADROOM - self.FLOOR) + self.FLOOR) / 20).clip(max=10)
        out = torch.istft(torch.polar(size, spec.angle()), self.N_FFT, self.HOP, window=window).numpy()
        return resample(out, orig_sr=self.RATE, target_sr=sample_rate)


@contextmanager
def installed():
    """For the time of one import. What that import needs of diffusers and
    transformers is loaded above, before they could see any of this."""
    def module(name, **what):
        made = types.ModuleType(name)
        vars(made).update(what)
        return made

    filters, effects = module("librosa.filters", mel=mel), module("librosa.effects", trim=trim)
    made = [filters, effects,
            module("librosa", stft=stft, resample=resample, load=load, filters=filters, effects=effects),
            module("pyloudnorm", Meter=Meter),
            module("perth", PerthImplicitWatermarker=PerthImplicitWatermarker),
            module("conformer", ConformerBlock=nn.Module)]       # for a kind of block Turbo has none of
    sys.modules.update({m.__name__: m for m in made})
    try:
        yield
    finally:
        for m in made:
            del sys.modules[m.__name__]
