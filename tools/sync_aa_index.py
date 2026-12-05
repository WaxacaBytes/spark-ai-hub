#!/usr/bin/env python3
"""
Write the Artificial Analysis Intelligence Index score into every recipe.yaml
in a model group. Values below were read on 2026-12-02 from each model's own
page on artificialanalysis.ai, against **Intelligence Index v5.0.2**. They are
what AA publishes, rounded as AA shows them: not estimated, not inferred.

v5 is a different index, not a refresh of v4.2: it is made of nine harder
evaluations (agent work, FrontierCode, Terminal-Bench, HLE-Diamond, CritPt...),
so scores are far lower (a v4.2 41 is a v5 20) and the two never compare. The
whole catalog moves together or the ranking lies. AA has not run v5 on many
older models; those are None, and never keep their v4.2 number.

Where a model publishes several reasoning-effort variants, take the
highest-effort one (xhigh/max): that is the mode these recipes actually serve.
An uncensored build carries its base model's score, as it did before.
`None` means no published v5 score exists for that model.
"""

import glob
import os
import re

RECIPES_DIR = "registry/recipes"

# model_key -> AA Intelligence Index score, or None if not published
AA_INDEX = {
    "anythingllm": None,
    "comet-60b-a12b": None,
    "deepseek-v4-flash": None,
    "deepseek-v41-flash-1017": 32,
    "diffusiongemma-26b-a4b-it": None,
    "gemma4-12b": None,
    "gemma4-26b-a4b": 4,
    "gemma4-31b": 4,
    "gemma4-e2b": None,
    "gemma4-e4b": 5,
    "glm47-flash": None,
    "glm53-flash": 28,
    "gpt-oss-120b": 4,
    "gpt-oss-20b": None,
    "hy3": None,
    "inkling-small": 13,
    "inkling2-mini": 20,
    "laguna-s-21": None,
    "laguna-xs-21": None,
    "ling3-flash": None,
    "ling3-tiny": None,
    "mimo-v25": None,
    "minicpm-v47-35b-a3b": None,
    "muse-glimmer-30b": 6,
    "nemotron-cascade2-30b-a3b": None,
    "nemotron3-elastic-30b-a3b": None,
    "nemotron3-nano": None,
    "nemotron3-nano-omni-30b-a3b": None,
    "nemotron3-puzzle-75b-a9b": None,
    "nemotron3-super-120b": None,
    "nemotron35-bolt-74b-a9b-24gb": None,
    "nemotron35-lightning-30b-a3b": 6,
    "nemotron35-super-vl-120b-a12b": 14,
    "ollama-openwebui": None,
    "onyx": None,
    "ornith15-35b-a3b": None,
    "ornith15-35b-a3b-uncensored": None,
    "ornith15-9b-uncensored": None,
    "phi4-multimodal": None,
    "phi4-reasoning": None,
    "qwen35-08b": None,
    "qwen35-122b-a10b": None,
    "qwen35-27b": None,
    "qwen35-2b": None,
    "qwen35-35b-a3b": None,
    "qwen35-4b": None,
    "qwen35-9b": None,
    "qwen36-27b": None,
    "qwen36-27b-aeon-ultimate": None,
    "qwen36-35b-a3b": None,
    "qwen36-35b-a3b-heretic": None,
    "qwen36-35b-a3b-uncensored": None,
    "qwen38-27b": 20,
    "qwen38-27b-aeon-ultimate": None,
    "qwen38-27b-uncensored": 20,
    "qwen38-flash-next": 28,
    "qwen38-flash-next-uncensored": 28,
    "qwen4-35b-a3b": 25,  # read 2026-12-04, Xhigh
    "seed-oss-36b": None,
}

ENGINE_PREFIX = re.compile(r"^(vllm|sglang|llamacpp|atlas|tensorfold|exllamav3)-")
# Kept in lockstep with BUILD_TOKENS in frontend/src/models.js — the two have
# to strip the same trailing tokens or a build lands in one model group in the
# UI and another one here, and gets the wrong score.
BUILD_TOKENS = {
    "bf16", "fp8", "nvfp4", "int4", "mxfp4", "awq", "gptq",
    "q8", "q4", "iq2m", "iq1m", "q3ks", "q2kxl", "q4km", "exl3",
    "k2", "bf16head",
    "dflash", "dflash2", "dspark", "mtp", "eagle",
    "abliterated", "ple", "mmap", "gb10", "sage", "derisked", "video", "keys",
}


def model_key(slug):
    parts = ENGINE_PREFIX.sub("", slug).split("-")
    while len(parts) > 1 and parts[-1] in BUILD_TOKENS:
        parts.pop()
    return "-".join(parts)


def update_recipe_yaml(slug, score):
    p = os.path.join(RECIPES_DIR, slug, "recipe.yaml")
    with open(p) as f:
        content = f.read()

    content = re.sub(r"^artificial_analysis_index:.*\n", "", content, flags=re.M)

    value = "null" if score is None else str(score)
    insertion = f"artificial_analysis_index: {value}\n"

    new_content, n = re.subn(
        r"^speculative_method:\s*\"[^\"]*\"\n",
        lambda m: m.group(0) + insertion,
        content, count=1, flags=re.M,
    )
    if n == 0:
        return False

    if new_content != content:
        with open(p, "w") as f:
            f.write(new_content)
        return True
    return False


def main():
    changed = 0
    unmatched = set()
    for recipe_dir in sorted(glob.glob(f"{RECIPES_DIR}/*/recipe.yaml")):
        slug = os.path.basename(os.path.dirname(recipe_dir))
        key = model_key(slug)
        if key not in AA_INDEX:
            unmatched.add(key)
            continue
        if update_recipe_yaml(slug, AA_INDEX[key]):
            changed += 1
            print(f"{slug:45} key={key:35} -> {AA_INDEX[key]}")

    print(f"\n{changed} recipe.yaml files updated")
    if unmatched:
        print(f"UNMATCHED KEYS (no entry in AA_INDEX map): {sorted(unmatched)}")


if __name__ == "__main__":
    main()
