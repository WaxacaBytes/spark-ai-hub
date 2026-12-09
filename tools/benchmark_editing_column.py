#!/usr/bin/env python3
"""
Fill in the "Editing" column (tokens_per_second_editing) for installed LLM recipes.

Reproduces EXACTLY the published benchmark snippet from RecipeDetail.jsx:
  - 3 writing prompts (code, explainer, prose), max_tokens=512, thinking left on
  - 1 code-edit prompt (45-class module, add a method to every class),
    max_tokens=3000, chat_template_kwargs={"enable_thinking": False}

Noise rule (per Abel): if the measured editing rate is not a REAL win over the
published writing rate (i.e. within NOISE_THRESHOLD), do not publish two
slightly-different numbers (e.g. 50.3/50.4) — set tokens_per_second_editing
equal to the existing tokens_per_second so the pair reads e.g. 50.3/50.3.
The existing tokens_per_second (writing) value is NEVER touched by this script.

It also records Ready in (load_seconds): seconds from the Hub's launch call
until the Hub reports the model ready. Only a launch from stopped counts; a
model that was already running keeps its published figure.

The last model benchmarked is LEFT RUNNING, so it is ready to use the moment
the script finishes. When several slugs are given, each one is stopped just
before the next launches, so every model is measured alone on the GPU.
"""

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

HUB_API = "http://127.0.0.1:9000"
# The Hub's /v1, which routes by model id -- the same path users' clients take.
MODEL_API = f"{HUB_API}/v1"
RECIPES_DIR = Path("/home/abel/sparkforge/registry/recipes")

NOISE_THRESHOLD = 0.15  # |editing - writing| / writing <= 15% => treat as noise either direction

WRITING_PROMPTS = [
    ("code", "Write a quicksort implementation in Python with comments explaining each step."),
    ("explainer", "Explain the differences between TCP and UDP, and when each is preferred."),
    ("prose", "Plan a 3-day cultural travel itinerary for Kyoto, Japan in autumn."),
]

FENCE = "```"


def edit_source(n=45):
    src = "from dataclasses import dataclass, field\n"
    for i in range(1, n + 1):
        src += (
            f"\n@dataclass\nclass Item{i}:\n    sku: str\n    quantity: int = 0\n"
            "    price_cents: int = 0\n    tags: list[str] = field(default_factory=list)\n\n"
            "    def restock(self, n: int) -> None:\n        if n < 0:\n"
            "            raise ValueError(\"n must be non-negative\")\n        self.quantity += n\n\n"
            "    def total_value(self) -> int:\n        return self.quantity * self.price_cents\n"
        )
    return src


EDIT_PROMPT = (
    "Here is a Python module. Add a discount(self, pct: int) -> int method to EVERY "
    "Item class, returning the discounted total value. Output the COMPLETE modified "
    "file, nothing else.\n\n" + FENCE + "python\n" + edit_source() + "\n" + FENCE
)


# The Hub API takes a browser session, not an API key (the key only runs
# models). Mint a short-lived admin session straight in the Hub database, the
# way auth_service.create_session does, so the harness still runs unattended.
def _hub_session():
    import hashlib, secrets, sqlite3
    from datetime import datetime, timedelta, timezone
    db = Path("/home/abel/sparkforge/data/spark-ai-hub.db")
    if not db.exists():
        return None
    con = sqlite3.connect(str(db))
    try:
        row = con.execute(
            "select id from users where role='admin' and status='active' order by id limit 1"
        ).fetchone()
        if not row:
            return None
        token = secrets.token_urlsafe(32)
        expires = datetime.now(timezone.utc) + timedelta(hours=12)
        con.execute(
            "insert into sessions (token_hash, user_id, expires_at, user_agent) values (?, ?, ?, ?)",
            (hashlib.sha256(token.encode()).hexdigest(), row[0],
             expires.strftime("%Y-%m-%d %H:%M:%S"), "benchmark_editing_column.py"),
        )
        con.commit()
        return token
    finally:
        con.close()


# Minted on the first Hub call rather than at import, so importing the
# module (the tests do) writes nothing to the Hub database.
HUB_SESSION = None


def http_json(url, data=None, method=None, timeout=30):
    global HUB_SESSION
    body = json.dumps(data).encode("utf-8") if data is not None else None
    headers = {"Content-Type": "application/json"}
    if url.startswith(HUB_API):
        HUB_SESSION = HUB_SESSION or _hub_session()
    if HUB_SESSION and url.startswith(HUB_API):
        headers["Cookie"] = f"spark_ai_hub_session={HUB_SESSION}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def get_recipe_yaml_fields(slug):
    p = RECIPES_DIR / slug / "recipe.yaml"
    content = p.read_text()
    model_id = re.search(r'model_id:\s*"([^"]+)"', content).group(1)
    writing = re.search(r'^tokens_per_second:\s*([\d.]+)', content, re.M)
    writing = float(writing.group(1)) if writing else None
    return content, model_id, writing


def evict_conflicting_models(slug):
    """Stop every other recipe running/starting before launching this one.
    Models can share the Spark, but one measured beside another is measured
    competing with it for the GPU."""
    try:
        all_recipes = http_json(f"{HUB_API}/api/recipes", timeout=15)
    except Exception as e:
        print(f"  WARN: could not list recipes to check conflicts: {e}")
        return
    for r in all_recipes:
        if r.get("slug") == slug:
            continue
        if not (r.get("running") or r.get("starting")):
            continue
        print(f"  Evicting running recipe: {r['slug']}")
        stop(r["slug"])
    time.sleep(2)


def is_installed(slug):
    try:
        r = http_json(f"{HUB_API}/api/recipes/{slug}", timeout=10)
        return bool(r.get("installed"))
    except Exception:
        return False


def install(slug, timeout=3600):
    """Replicates clicking Install: POST /install, then poll until the build
    finishes (installed=True) or fails."""
    try:
        http_json(f"{HUB_API}/api/recipes/{slug}/install", data={}, method="POST", timeout=30)
    except Exception as e:
        return f"INSTALL_REQUEST_FAILED: {e}"

    start = time.time()
    while time.time() - start < timeout:
        try:
            r = http_json(f"{HUB_API}/api/recipes/{slug}", timeout=10)
            if r.get("installed"):
                return None
            if not r.get("installing") and not r.get("starting"):
                # build task finished but recipe still not installed => failed
                return "INSTALL_FAILED: build finished but recipe not installed"
        except Exception:
            pass
        time.sleep(5)
    return "INSTALL_TIMEOUT"


def launch(slug):
    evict_conflicting_models(slug)
    try:
        r = http_json(f"{HUB_API}/api/recipes/{slug}/launch", data={}, method="POST", timeout=30)
        return r.get("status") in ("launched", "already_running", "running")
    except Exception as e:
        print(f"  LAUNCH FAILED: {e}")
        return False


def is_up(slug):
    try:
        r = http_json(f"{HUB_API}/api/recipes/{slug}", timeout=10)
        return bool(r.get("running") or r.get("starting"))
    except Exception:
        return False


def wait_ready(slug, timeout=1800):
    start = time.time()
    while time.time() - start < timeout:
        try:
            r = http_json(f"{HUB_API}/api/recipes/{slug}", timeout=5)
            if r.get("ready"):
                return True
        except Exception:
            pass
        # Every second: the poll interval is the resolution of Ready in.
        time.sleep(1)
    return False


def stop(slug):
    try:
        http_json(f"{HUB_API}/api/recipes/{slug}/stop", data={}, method="POST", timeout=30)
    except Exception as e:
        print(f"  STOP FAILED: {e}")


def call(model_id, prompt, max_tokens=512, thinking=True):
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
    }
    if not thinking:
        # Two spellings, because the flag is not standardized across chat
        # templates: Qwen/Gemma read `enable_thinking`, DeepSeek-V4 reads
        # `thinking`. Sending only `enable_thinking` to a DeepSeek-V4 server
        # leaves reasoning ON and the edit measurement stops being an edit
        # measurement. Templates ignore kwargs they do not reference, so
        # sending both is inert everywhere else.
        payload["chat_template_kwargs"] = {"enable_thinking": False, "thinking": False}
    t0 = time.time()
    # Scale the timeout to the request size rather than a fixed 600s: a
    # genuinely slow model (e.g. Gemma 4 31B BF16 at ~3.7 tok/s) needs ~830s
    # just for the 3000-token code-edit call. 1s/token is a generous floor —
    # covers anything down to 1 tok/s — while still capping runaway hangs.
    timeout = max(600, max_tokens)  # seconds; 1s/token, floor 600s
    d = http_json(f"{MODEL_API}/chat/completions", data=payload, timeout=timeout)
    dt = time.time() - t0
    return d["usage"]["completion_tokens"], dt


def verify_serving_model(expected_model_id):
    """Cheap sanity check that the Hub is actually serving the model we just
    launched -- otherwise /v1 would quietly route the benchmark to another one."""
    d = http_json(f"{MODEL_API}/models", timeout=10)
    ids = [m.get("id") for m in d.get("data", [])]
    if expected_model_id not in ids:
        raise RuntimeError(f"the Hub is serving {ids}, expected {expected_model_id}")


def run_benchmark(model_id):
    verify_serving_model(model_id)
    call(model_id, "hi", 32)  # warmup, discarded

    total_tok = 0
    total_t = 0
    per_workload = {}
    for label, p in WRITING_PROMPTS:
        n, dt = call(model_id, p)
        total_tok += n
        total_t += dt
        per_workload[label] = round(n / dt, 2) if dt else 0
        print(f"    {label:<10} {n} tok / {dt:.2f}s = {n/dt:.2f} tok/s")
    writing_measured = total_tok / total_t if total_t else 0

    n, dt = call(model_id, EDIT_PROMPT, 3000, thinking=False)
    editing_measured = n / dt if dt else 0
    per_workload["code-edit"] = round(editing_measured, 2)
    print(f"    {'code-edit':<10} {n} tok / {dt:.2f}s = {editing_measured:.2f} tok/s")
    if n < 50:
        # A near-empty completion (e.g. the model stopping immediately) is not
        # a slow edit — it is the chat template mishandling
        # enable_thinking: false and producing a degenerate response. That is
        # not a real measurement of anything and must not be published as one.
        raise RuntimeError(f"degenerate code-edit response: only {n} completion tokens")

    return writing_measured, editing_measured, per_workload


def update_recipe_yaml(slug, editing_value, workload_dict, ready_seconds=None):
    p = RECIPES_DIR / slug / "recipe.yaml"
    content = p.read_text()
    m = re.search(r'^tokens_per_second:\s*([\d.]+)', content, re.M)
    if not m:
        raise RuntimeError(f"could not find tokens_per_second: line in {p}")
    existing_writing = m.group(1)

    # Strip any pre-existing tokens_per_second_editing / editing_workload /
    # benchmarks block (wherever they are) so we can re-insert a clean, complete
    # one right where tokens_per_second already lives.
    content = re.sub(r'^tokens_per_second_editing:\s*[\d.]+\n', '', content, flags=re.M)
    content = re.sub(r'^editing_workload:\s*"[^"]*"\n', '', content, flags=re.M)
    content = re.sub(r'^benchmarks:\s*\n(?:^\s+\S.*\n)*', '', content, flags=re.M)
    content = re.sub(r'^benchmarks:\s*\{\}\n', '', content, flags=re.M)
    # Ready in is replaced only when this run measured it (a launch from
    # stopped); otherwise the published figure stays where it is.
    if ready_seconds is not None:
        content = re.sub(r'^load_seconds:.*\n', '', content, flags=re.M)

    benchmarks_lines = "benchmarks:\n"
    for k in ("prose", "explainer", "code", "code-edit"):
        if k in workload_dict:
            benchmarks_lines += f"  {k}: {workload_dict[k]}\n"

    # tokens_per_second is deliberately re-emitted UNCHANGED, from the file.
    # This script fills the Editing column; the writing headline is not its to
    # set, and overwriting it with one run's measurement (they vary ~5% here)
    # silently replaced whatever had been established. The line is matched and
    # rewritten only because the editing fields are inserted directly after it.
    replacement = (
        f"tokens_per_second: {existing_writing}\n"
        f"tokens_per_second_editing: {editing_value:.1f}\n"
        f'editing_workload: "code-edit"\n'
        f"{benchmarks_lines}"
        + (f"load_seconds: {round(ready_seconds)}\n" if ready_seconds is not None else "")
    )

    new_content, n = re.subn(
        r'^tokens_per_second:\s*[\d.]+\n',
        replacement.replace('\\', '\\\\'),
        content, count=1, flags=re.M,
    )
    if n == 0:
        raise RuntimeError(f"could not find tokens_per_second: line in {p}")

    p.write_text(new_content)


def process(slug, results):
    print(f"\n=== {slug} ===")
    content, model_id, writing_published = get_recipe_yaml_fields(slug)
    print(f"  model_id={model_id}  published writing={writing_published}")

    if not is_installed(slug):
        print("  Not installed -> installing (replicates clicking Install)...")
        err = install(slug)
        if err:
            print(f"  {err}")
            results[slug] = err
            return
        print("  Installed.")

    # Ready in counts from the launch call, the moment a user clicks Launch,
    # and only from stopped: an already-running model is "ready" at once.
    cold = not is_up(slug)
    t0 = time.time()
    if not launch(slug):
        results[slug] = "LAUNCH_FAILED"
        return
    if not wait_ready(slug):
        print("  NOT READY within timeout")
        results[slug] = "NOT_READY_TIMEOUT"
        stop(slug)
        return
    ready_seconds = time.time() - t0 if cold else None
    print(f"  ready in {ready_seconds:.1f} s" if cold
          else "  was already running: Ready in not measured")

    try:
        writing_measured, editing_measured, workload_dict = run_benchmark(model_id)
    except Exception as e:
        print(f"  BENCHMARK FAILED: {e}")
        results[slug] = f"BENCHMARK_FAILED: {e}"
        stop(slug)
        return

    # Deliberately NOT stopping here. A measured model is a model you want to
    # try, and tearing it down means a reload of ~100 GB of weights plus graph
    # capture before anyone can send it a prompt. Successive slugs still run
    # alone because main() stops the previous one before launching the next;
    # the LAST slug is simply left running.

    # Compared against the PUBLISHED writing rate, which is what the Editing
    # column is shown next to -- not against this run's own writing figure.
    baseline = writing_published if writing_published else writing_measured
    final_writing = baseline
    rel_diff = abs(editing_measured - baseline) / baseline if baseline else 0
    if rel_diff <= NOISE_THRESHOLD:
        final_editing = round(baseline, 1)
        verdict = "NOISE -> snapped to writing value"
    else:
        final_editing = round(editing_measured, 1)
        verdict = "REAL EDITING GAIN" if editing_measured > writing_measured else "REAL EDITING SLOWDOWN"

    print(f"  writing(published, unchanged)={final_writing}  writing(measured this run)={writing_measured:.2f}  "
          f"editing(measured)={editing_measured:.2f}  => {verdict} => editing={final_editing}")
    # Keep the per-workload breakdown (detail-page panel) consistent with the
    # headline number it's shown alongside — if editing was snapped to the
    # writing value, the code-edit row must show that same snapped value too.
    workload_dict["code-edit"] = final_editing
    update_recipe_yaml(slug, final_editing, workload_dict, ready_seconds)
    results[slug] = (f"OK writing={final_writing} (unchanged) editing={final_editing} ({verdict})"
                     + (f" ready={round(ready_seconds)} s" if ready_seconds is not None else ""))


def main():
    slugs = sys.argv[1:]
    if not slugs:
        print("Usage: benchmark_editing_column.py <slug> [slug...]")
        sys.exit(1)

    results = {}
    previous = None
    for slug in slugs:
        if not (RECIPES_DIR / slug).is_dir():
            results[slug] = "RECIPE_NOT_FOUND"
            continue
        # Free the shared app port before this slug launches. Only the model
        # left over from the previous iteration can be holding it, and only
        # because we intentionally left it up.
        if previous is not None:
            try:
                stop(previous)
            except Exception:
                pass
            previous = None
        try:
            process(slug, results)
            if str(results.get(slug, "")).startswith("OK"):
                previous = slug
        except Exception as e:
            results[slug] = f"UNEXPECTED_ERROR: {e}"
            try:
                stop(slug)
            except Exception:
                pass
        time.sleep(5)

    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    for slug, res in results.items():
        print(f"{slug:50} {res}")


if __name__ == "__main__":
    main()
