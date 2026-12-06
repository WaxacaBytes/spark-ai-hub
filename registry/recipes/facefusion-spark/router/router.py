"""One FaceFusion per Hub account.

FaceFusion's page keeps one set of uploads, settings and results for the whole
server, so everyone who opened it saw everyone else's work. This starts a copy
of FaceFusion's own, unchanged page for each account the Hub's front door names
(X-Sah-User) and passes that person's requests to their copy alone.

The command a copy runs is the one docker-compose.yml gives after router.py;
this adds only where that person's files go.

Each copy runs as its own system user in its own folder, readable by no other
copy: uploads, work frames and results live there. A copy whose tab has been
closed for IDLE_MINUTES stops and its folder is deleted; stopping the app
deletes the container and with it everything.
"""
import asyncio
import os
import secrets
import shutil
import sys
import time
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

PEOPLE = Path("/tmp/people")
FIRST_PORT = 7900
FIRST_UID = 20000
IDLE_MINUTES = 30
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
       "trailers", "transfer-encoding", "upgrade", "host", "content-length"}

COMMAND = sys.argv[1:]
copies: dict[str, asyncio.Task] = {}    # account -> its copy, starting or running
client = httpx.AsyncClient(timeout=None)


async def start(slot: int) -> dict:
    folder = PEOPLE / secrets.token_hex(16)
    folder.mkdir(parents=True)
    uid = FIRST_UID + slot
    os.chown(folder, uid, uid)
    folder.chmod(0o700)
    port = FIRST_PORT + slot
    env = dict(os.environ, HOME=str(folder), GRADIO_SERVER_NAME="127.0.0.1", GRADIO_SERVER_PORT=str(port))
    proc = await asyncio.create_subprocess_exec(
        *COMMAND, "--temp-path", str(folder), "--jobs-path", str(folder / "jobs"), "--output-path", str(folder),
        cwd="/facefusion", env=env, user=uid, group=uid)
    copy = {"slot": slot, "port": port, "folder": folder, "proc": proc, "open": 0, "last": time.time()}
    while proc.returncode is None:
        try:
            await client.get(f"http://127.0.0.1:{port}/", timeout=2)
            return copy
        except httpx.TransportError:
            await asyncio.sleep(0.5)
    shutil.rmtree(folder, ignore_errors=True)
    raise RuntimeError(f"FaceFusion exited with {proc.returncode} while starting")


async def copy_for(account: str) -> dict:
    task = copies.get(account)
    if task and task.done() and (task.exception() or task.result()["proc"].returncode is not None):
        await stop(account)
        task = None
    if task is None:
        used = {t.result()["slot"] for t in copies.values() if t.done() and not t.exception()}
        used |= {getattr(t, "slot", -1) for t in copies.values() if not t.done()}
        slot = next(n for n in range(10_000) if n not in used)
        task = asyncio.ensure_future(start(slot))
        task.slot = slot
        copies[account] = task
    return await asyncio.shield(task)


async def stop(account: str) -> None:
    task = copies.pop(account, None)
    if not task or not task.done() or task.exception():
        return
    copy = task.result()
    if copy["proc"].returncode is None:
        copy["proc"].terminate()
        try:
            await asyncio.wait_for(copy["proc"].wait(), 20)
        except asyncio.TimeoutError:
            copy["proc"].kill()
    shutil.rmtree(copy["folder"], ignore_errors=True)


async def reap() -> None:
    """Stop the copies nobody has had open for IDLE_MINUTES (an open tab keeps a heartbeat)."""
    while True:
        await asyncio.sleep(60)
        for account, task in list(copies.items()):
            if task.done() and not task.exception():
                copy = task.result()
                if copy["open"] == 0 and time.time() - copy["last"] > IDLE_MINUTES * 60:
                    await stop(account)


async def forward(request: Request) -> Response:
    account = request.headers.get("x-sah-user", "")
    # The Hub's own health check names no one: answer it here, start nothing.
    if not account and request.headers.get("x-sah-probe"):
        return PlainTextResponse("ok")
    try:
        copy = await copy_for(account)
    except RuntimeError as error:
        return PlainTextResponse(str(error), status_code=502)
    copy["open"] += 1
    copy["last"] = time.time()
    url = f"http://127.0.0.1:{copy['port']}{request.url.path}"
    if request.url.query:
        url += "?" + request.url.query
    headers = [(k, v) for k, v in request.headers.items() if k.lower() not in HOP]
    try:
        upstream = await client.send(
            client.build_request(request.method, url, headers=headers, content=request.stream()),
            stream=True)
    except httpx.TransportError:
        copy["open"] -= 1
        return PlainTextResponse("Your FaceFusion stopped; reload the page.", status_code=502)

    async def done() -> None:
        await upstream.aclose()
        copy["open"] -= 1
        copy["last"] = time.time()

    return StreamingResponse(
        upstream.aiter_raw(), status_code=upstream.status_code,
        headers={k: v for k, v in upstream.headers.items() if k.lower() not in HOP},
        background=BackgroundTask(done))


app = Starlette(routes=[Route("/{path:path}", forward, methods=[
    "GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])],
    on_startup=[lambda: asyncio.get_event_loop().create_task(reap())])

if __name__ == "__main__":
    shutil.rmtree(PEOPLE, ignore_errors=True)
    PEOPLE.mkdir(parents=True)
    uvicorn.run(app, host="0.0.0.0", port=7860, log_level="warning")
