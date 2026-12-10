"""Memory guard: stop an app before the Spark runs out of memory.

On a DGX Spark the CPU and the GPU share one pool of memory, and what a model
allocates on the GPU is charged neither to its process nor to its container.
So a container memory limit cannot hold a model back, and when the pool runs
out the kernel's OOM killer cannot see which process holds the memory: it
kills small processes instead of the model that took it. On 2026-12-09 it
killed the Hub and the user session it ran in, while the models that had
filled the memory kept running.

So the Hub watches the memory free for new work (MemAvailable) several times a
second. When it falls below the floor, the Hub stops one running app itself:
the newest first, starred ones last, and of those the first whose measured
memory is enough to get back above the floor, so a tiny app is not stopped
when stopping it would not help. The app's page and a banner say what was
stopped and why.

An app's memory is measured, never assumed: what the GPU driver reports for
the app's processes, plus what its containers hold on the CPU side.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from daemon.config import settings

# A guard action, for the banner and the app's page. Newest last.
_events: deque[dict] = deque(maxlen=20)
_LOG = settings.data_dir / "memory-guard.log"

# What the GPU driver reports per process, and the container a process is in.
_DOCKER_SCOPE_RE = re.compile(r"docker-([0-9a-f]{64})\.scope")
PROJECT_PREFIX = "spark-ai-hub-"

# How far above the floor a stop should bring the memory back, so one stop
# is enough instead of one now and another a second later.
MARGIN_GIB = 1.0
# After a stop, how long to wait for the memory to come back before judging
# again. Killing a model frees its memory within about a second.
SETTLE_S = 5.0


def events() -> list[dict]:
    return list(_events)


def load_events() -> None:
    """The last guard actions, from the log, so a restarted Hub still shows
    them."""
    try:
        lines = _LOG.read_text().splitlines()[-_events.maxlen:]
    except OSError:
        return
    _events.clear()
    for line in lines:
        try:
            _events.append(json.loads(line))
        except ValueError:
            continue


def _record(event: dict) -> None:
    _events.append(event)
    try:
        with _LOG.open("a") as f:
            f.write(json.dumps(event) + "\n")
    except OSError:
        pass


def container_of_pid(pid: int, proc: Path = Path("/proc")) -> str | None:
    """The full id of the Docker container `pid` runs in, or None."""
    try:
        text = (proc / str(pid) / "cgroup").read_text()
    except OSError:
        return None
    m = _DOCKER_SCOPE_RE.search(text)
    return m.group(1) if m else None


def parse_gpu_apps(text: str) -> dict[int, float]:
    """nvidia-smi --query-compute-apps=pid,used_memory (csv, noheader,
    nounits) as {pid: GiB}."""
    out: dict[int, float] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            out[int(parts[0])] = out.get(int(parts[0]), 0.0) + float(parts[1]) / 1024
        except ValueError:
            continue
    return out


def parse_projects(text: str) -> dict[str, str]:
    """`docker ps --no-trunc --format '{{.ID}}\\t{{.Label "com.docker.compose.project"}}'`
    as {container id: app slug}, for the Hub's own apps only."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        cid, _, project = line.partition("\t")
        if project.startswith(PROJECT_PREFIX):
            out[cid.strip()] = project[len(PROJECT_PREFIX):]
    return out


def _cgroup_gib(cid: str) -> float:
    try:
        raw = Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/memory.current").read_text()
        return int(raw) / 2**30
    except (OSError, ValueError):
        return 0.0


async def _output(*args: str, timeout: float = 5.0) -> str:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return ""
    return out.decode(errors="replace")


async def measure_apps() -> dict[str, float]:
    """GiB each running app holds right now: GPU memory of its processes plus
    its containers' CPU-side memory. {slug: GiB}"""
    projects = parse_projects(await _output(
        "docker", "ps", "--no-trunc", "--format", '{{.ID}}\t{{.Label "com.docker.compose.project"}}'))
    usage: dict[str, float] = {}
    for cid, slug in projects.items():
        usage[slug] = usage.get(slug, 0.0) + _cgroup_gib(cid)
    gpu = parse_gpu_apps(await _output(
        "nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"))
    for pid, gib in gpu.items():
        slug = projects.get(container_of_pid(pid) or "")
        if slug:
            usage[slug] = usage.get(slug, 0.0) + gib
    return usage


def choose(usage: dict[str, float], order: list[str], need_gib: float) -> str | None:
    """Which app to stop: the first in `order` (newest first, starred last)
    that frees `need_gib` on its own; failing that, the one that frees the
    most, so the fewest apps are stopped."""
    candidates = [s for s in order if usage.get(s, 0.0) > 0]
    for slug in candidates:
        if usage[slug] >= need_gib:
            return slug
    return max(candidates, key=lambda s: usage[s], default=None)


async def _stop_order(running: list[str]) -> list[str]:
    """Newest launch first, starred apps after every unstarred one."""
    from daemon.services import favorites_service
    from daemon.services.docker_service import up_since
    since = await up_since()
    newest_first = sorted(running, key=lambda s: since.get(s, ""), reverse=True)
    return sorted(newest_first, key=favorites_service.is_favorite)


async def _kill(slug: str) -> None:
    """Stop `slug` now. `compose down` waits up to ten seconds for each
    container to exit on its own; memory is running out faster than that, so
    its containers are killed first and taken down after."""
    from daemon.services import docker_service as ds
    ids = (await _output(
        "docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={PROJECT_PREFIX}{slug}"
    )).split()
    if ids:
        await _output("docker", "kill", *ids, timeout=10.0)
    ds.clear_ready(slug)
    ds.set_pending(slug, "stopping")
    try:
        await ds.stop_recipe(slug)
    finally:
        ds.clear_pending(slug)


async def relieve(available_gib: float) -> dict | None:
    """Stop one app to bring the memory back above the floor. Returns what
    was done, or None when there was nothing to stop."""
    from daemon.services import docker_service as ds
    floor = settings.memory_guard_floor_gib
    usage = await measure_apps()
    running = [s for s in usage if ds.get_pending(s) != "stopping"]
    if not running:
        return None
    order = await _stop_order(running)
    slug = choose(usage, order, floor + MARGIN_GIB - available_gib)
    if slug is None:
        return None
    held = usage[slug]
    at = datetime.now().astimezone()
    message = (
        f"Stopped at {at:%H:%M:%S} to keep the Spark responsive: free memory fell to "
        f"{available_gib:.1f} GiB (the memory guard's floor is {floor:g} GiB). "
        f"It was using {held:.1f} GiB."
    )
    print(f"[memory-guard] {slug}: {message}", flush=True)
    await _kill(slug)
    # After the stop: stop_recipe() clears nothing, and the app's page shows
    # this until the app is launched again.
    ds.set_startup_error(slug, message)
    event = {
        "at": at.isoformat(timespec="seconds"),
        "slug": slug,
        "available_gib": round(available_gib, 2),
        "floor_gib": floor,
        "held_gib": round(held, 2),
        "message": message,
    }
    _record(event)
    return event


async def run() -> None:
    """The guard loop, for the life of the daemon."""
    from daemon.services.docker_service import available_memory_gb
    if not settings.memory_guard_enabled:
        print("[memory-guard] disabled", flush=True)
        return
    print(f"[memory-guard] watching: floor {settings.memory_guard_floor_gib:g} GiB, "
          f"every {settings.memory_guard_interval_s:g} s", flush=True)
    while True:
        try:
            available = available_memory_gb()
            if available < settings.memory_guard_floor_gib:
                acted = await relieve(available)
                if acted:
                    # Give the freed memory time to come back before judging
                    # again, or one shortage stops several apps.
                    deadline = time.monotonic() + SETTLE_S
                    while time.monotonic() < deadline:
                        await asyncio.sleep(settings.memory_guard_interval_s)
                        if available_memory_gb() >= settings.memory_guard_floor_gib + MARGIN_GIB:
                            break
        except Exception as exc:  # noqa: BLE001 - the guard must keep running
            print(f"[memory-guard] {exc}", flush=True)
        await asyncio.sleep(settings.memory_guard_interval_s)
