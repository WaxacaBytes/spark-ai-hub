"""Run the image's page without the internet, with a checkbox for the watermark.

Resemble's page fetches its sample voice from Google Storage while it is being
built. Here the reference clip starts empty, and an empty clip means the voice
that ships with the model. Without the second half, an empty clip would speak
with the voice of whoever used the page last.

The checkbox above Generate is ticked whenever the page opens. Unticked, the next
recording goes without PerTh, the inaudible mark Resemble's code puts in all speech.
"""
import runpy
import threading

import gradio as gr
import perth
from chatterbox.tts_turbo import ChatterboxTurboTTS

_Audio, _Button, _generate = gr.Audio, gr.Button, ChatterboxTurboTTS.generate
_mark = perth.PerthImplicitWatermarker.apply_watermark
_now = threading.local()        # a recording is made from start to end in one thread


def audio(*args, value=None, label=None, **kwargs):
    if str(value or "").startswith("https://"):
        value, label = None, f"{label} (empty: the model's own voice)"
    return _Audio(*args, value=value, label=label, **kwargs)


def generate(self, text, audio_prompt_path=None, **kwargs):
    if not hasattr(self, "own_voice"):
        self.own_voice = self.conds
    if not audio_prompt_path:
        self.conds = self.own_voice
    return _generate(self, text, audio_prompt_path=audio_prompt_path, **kwargs)


def button(value="Run", *args, **kwargs):
    if not str(value).startswith("Generate"):
        return _Button(value, *args, **kwargs)
    box = gr.Checkbox(value=True, label="Inaudible watermark that marks the voice as AI")
    made = _Button(value, *args, **kwargs)
    click = made.click

    def with_box(fn, inputs, **kw):
        def run(*given):
            _now.watermark = given[-1]
            return fn(*given[:-1])
        return click(fn=run, inputs=[*inputs, box], **kw)

    made.click = with_box
    return made


def apply_watermark(self, wav, *args, **kwargs):
    return _mark(self, wav, *args, **kwargs) if getattr(_now, "watermark", True) else wav


gr.Audio = audio
gr.Button = button
perth.PerthImplicitWatermarker.apply_watermark = apply_watermark
ChatterboxTurboTTS.generate = generate
runpy.run_path("/opt/launch.py", run_name="__main__")
