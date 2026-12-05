"""Files users upload so the image and video tools can work on them.

An MCP tool call carries JSON, not files, so a picture on someone's laptop has
no way into edit_image except as a URL. An upload gives it one: the file lands
next to the Hub's own results and gets the same kind of URL, /images/<id>.png,
/videos/<id>.mp4 or /audio/<id>.wav, which every tool already accepts. The daemon reads those
straight off its disk, so they work over plain http on the LAN — the
public-https rule only applies to URLs it has to fetch from elsewhere. Like
results, an upload is private to the account that sent it.

Uploads stay until their owner deletes them, like results.
"""
from __future__ import annotations

import io
import secrets
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from daemon.services import audio_service, image_service, mesh_service, video_service

MAX_IMAGE_BYTES = image_service.MAX_INPUT_BYTES
MAX_VIDEO_BYTES = video_service.MAX_VIDEO_INPUT_BYTES
MAX_AUDIO_BYTES = video_service.MAX_AUDIO_INPUT_BYTES
MAX_BYTES = max(MAX_IMAGE_BYTES, MAX_VIDEO_BYTES, MAX_AUDIO_BYTES)


# iPhone photos are HEIC; Pillow reads them once this is registered.
register_heif_opener()

# HEIF/HEIC and AVIF stills share MP4's container, so `ftyp` alone does not
# make a video: these brands mark an image.
IMAGE_BRANDS = {b"mif1", b"msf1", b"heic", b"heix", b"heim", b"heis",
                b"hevc", b"hevx", b"avif", b"avis"}


class UploadError(ValueError):
    pass


def _is_mp4(raw: bytes) -> bool:
    # ISO base media (MP4, MOV, M4V): the first box is `ftyp`, whose major
    # brand and compatible brands say what the file holds.
    if raw[4:8] != b"ftyp":
        return False
    size = int.from_bytes(raw[:4], "big")
    brands = raw[8:12], *(raw[i:i + 4] for i in range(16, min(size, 256), 4))
    return not IMAGE_BRANDS.intersection(brands)


def _is_audio(raw: bytes) -> bool:
    # WAV, FLAC, Ogg, and MP3 with or without its ID3 tag.
    return ((raw[:4] == b"RIFF" and raw[8:12] == b"WAVE") or raw[:4] in (b"fLaC", b"OggS")
            or raw[:3] == b"ID3" or (len(raw) > 1 and raw[0] == 0xFF and raw[1] & 0xE0 == 0xE0))


def _to_wav(raw: bytes) -> bytes:
    """Any sound ffmpeg reads, as the WAV the models are sent."""
    if raw[:4] == b"RIFF":
        return raw
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / "in", Path(tmp) / "out.wav"
        src.write_bytes(raw)
        try:
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-vn", str(out)],
                           check=True, timeout=120)
        except (subprocess.SubprocessError, OSError):
            raise UploadError("Not a sound file the Hub can read.") from None
        return out.read_bytes()


def save(raw: bytes) -> dict:
    """Store an uploaded image, video or sound; returns its kind and public path."""
    if not raw:
        raise UploadError("The upload is empty.")
    if _is_audio(raw):
        if len(raw) > MAX_AUDIO_BYTES:
            raise UploadError(f"Sounds can be at most {MAX_AUDIO_BYTES // 2**20} MB.")
        audio_id = secrets.token_hex(16)
        audio_service.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        (audio_service.UPLOAD_DIR / f"{audio_id}.wav").write_bytes(_to_wav(raw))
        return {"kind": "audio", "id": audio_id,
                "path": f"{audio_service.PUBLIC_PREFIX}/{audio_id}.wav"}
    if _is_mp4(raw):
        if len(raw) > MAX_VIDEO_BYTES:
            raise UploadError(f"Videos can be at most {MAX_VIDEO_BYTES // 2**20} MB.")
        video_id = secrets.token_hex(16)
        video_service.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        (video_service.UPLOAD_DIR / f"{video_id}.mp4").write_bytes(raw)
        return {"kind": "video", "id": video_id,
                "path": f"{video_service.PUBLIC_PREFIX}/{video_id}.mp4"}

    if len(raw) > MAX_IMAGE_BYTES:
        raise UploadError(f"Images can be at most {MAX_IMAGE_BYTES // 2**20} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            # Stored as the PNG the models are sent anyway, upright per EXIF.
            # Re-encoding also drops the EXIF itself: phone photos carry GPS.
            img = ImageOps.exif_transpose(img).convert("RGB")
            image_id = secrets.token_hex(16)
            image_service.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            img.save(image_service.UPLOAD_DIR / f"{image_id}.png", format="PNG")
            width, height = img.size
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise UploadError("Not an image, MP4/MOV video or sound file the Hub can read.") from None
    return {"kind": "image", "id": image_id,
            "width": width, "height": height,
            "path": f"{image_service.PUBLIC_PREFIX}/{image_id}.png"}


def save_result(raw: bytes, model: str, seed: int | None) -> str:
    """Store what one of the Hub's app pages made where the MCP tools put their
    own results, as it is: a see-through picture stays see-through. Returns its name."""
    if raw.startswith(b"\x89PNG"):
        try:
            return f"{image_service.store(raw, model, seed).image_id}.png"
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise UploadError("That picture cannot be read.") from None
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        folder, suffix = audio_service.AUDIO_DIR, ".wav"
    elif raw[:4] == b"glTF":
        folder, suffix = mesh_service.MESH_DIR, ".glb"
    elif _is_mp4(raw):
        folder, suffix = video_service.VIDEO_DIR, ".mp4"
    else:
        raise UploadError("Not a PNG, MP4, WAV or GLB.")
    folder.mkdir(parents=True, exist_ok=True)
    name = secrets.token_hex(16) + suffix
    (folder / name).write_bytes(raw)
    return name


def is_upload(path: Path) -> bool:
    return path.parent in (image_service.UPLOAD_DIR, video_service.UPLOAD_DIR,
                           audio_service.UPLOAD_DIR)

