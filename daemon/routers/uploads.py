"""Upload an image, video or sound, get a Hub URL the MCP tools accept.

POST /api/uploads takes the file as the raw request body, from a signed-in Hub
session like the rest of /api. An agent never gets that far: it calls the MCP
create_upload tool and posts to the one-time link it returns (links.py).

The Hub's My files screen (/files, and /upload which lands there) is the way in
from a browser, for when the chat is Claude on the web or a phone, where the
model can see a picture but cannot pass it on. The upload belongs to the
signed-in account, like everything in media_store.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from daemon.services import media_store, upload_service
from daemon.services.connect_service import request_origin

router = APIRouter(tags=["uploads"])


@router.post("/api/uploads")
async def upload(request: Request):
    return await receive(request, getattr(request.state, "user", None))


async def body_of(request: Request) -> bytes:
    """The request's body, refused as soon as it is larger than any file the Hub takes."""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > upload_service.MAX_BYTES:
            raise HTTPException(413, f"Files can be at most {upload_service.MAX_BYTES // 2**20} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


async def receive(request: Request, user: dict | None) -> dict | JSONResponse:
    """Read the body as one image, video or sound and store it as `user`'s upload.

    Shared with the one-time upload links (routers/links.py). Returns the
    upload's info with its Hub URL, or the error response to send.
    """
    raw = await body_of(request)
    try:
        info = await asyncio.to_thread(upload_service.save, raw)
    except upload_service.UploadError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    await media_store.record(info["path"].rsplit("/", 1)[1], user and user["id"])
    origin = request_origin(request) or f"{request.url.scheme}://{request.url.netloc}"
    info["url"] = origin + info.pop("path")
    return info
