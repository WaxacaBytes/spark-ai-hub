"""Run `vllm serve ... --omni` with MiniMax Music 3's two song settings taken
from a file instead of fixed for the life of the server: how many steps the
sound is drawn in, and how closely it follows the song that was written.

vLLM-Omni reads both once, at start. It starts its stages with "spawn", which
runs this file in them as well, so the acoustic stage gets this forward.
"""
import json
import os
import sys
from importlib.metadata import entry_points
from pathlib import Path

from vllm_omni.model_executor.models.minimax_music3.dit import MiniMaxMusic3FlowMatchingDiT as Dit

_forward = Dit.forward


def forward(self, align, *, num_steps, cfg_scale, **rest):
    song = json.loads(Path(os.environ["SONG_SETTINGS"]).read_text())
    return _forward(self, align, num_steps=song["steps"], cfg_scale=song["guidance"], **rest)


Dit.forward = forward

if __name__ == "__main__":
    sys.argv[0] = "vllm"
    sys.exit(next(iter(entry_points(group="console_scripts", name="vllm"))).load()())
