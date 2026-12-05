"""Run the image's page on the weights the Hub mounts.

/opt/launch.py downloads the model into its folder; here it is handed the files
already there. The page's "Download Models" tab goes too: models come from the
Hub's Repos.
"""
import os
import runpy

import gradio as gr
import hffs
import huggingface_hub

_Tab = gr.Tab


def mounted(repo_id, filename, local_dir=None, **_):
    path = os.path.join(local_dir, filename)
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path}: the Hub did not mount {repo_id}")
    return path


def tab(label=None, *args, **kwargs):
    if label == "Download Models":
        kwargs["visible"] = False
    return _Tab(label, *args, **kwargs)


huggingface_hub.hf_hub_download = mounted
hffs.from_config = lambda *_, **__: None
gr.Tab = tab
runpy.run_path("/opt/launch.py", run_name="__main__")
