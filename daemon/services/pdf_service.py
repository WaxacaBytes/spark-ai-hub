"""PDF attachments, in the form the model serving them can read.

A model whose engine reads PDFs itself (recipe tag `pdf`) gets the file as the
client sent it, so a scan or a chart reaches it whole. Every other model gets
the PDF turned into what it can read: the text layer when the PDF has one,
else (a scan, a photo saved as PDF) its pages as pictures when the model has
vision. A model with neither is told the PDF has no text, instead of getting
an empty attachment it would answer around.

One path for every API the Hub speaks: OpenAI chat `file` parts and
`image_url` parts carrying a PDF data URL, Responses `input_file` parts, and
Anthropic `document` blocks (translated to `file` parts before this runs).
"""
from __future__ import annotations

import base64
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

PDF_DATA_URL = "data:application/pdf;base64,"
# Pages rendered for a vision model when the PDF has no text layer. A page at
# 100 dpi is a letter-size picture of about 850x1100, legible to every vision
# tower in the catalog; twenty of them stay inside every engine's image limit.
MAX_PAGES = 20
DPI = 100


def pdf_data_url(value: Any) -> str | None:
    """The PDF in `value` as a data URL, or None if it is not one.

    Clients send either a data URL or the bare base64 (OpenAI's own SDK
    examples do both); bare base64 of a PDF always starts with "JVBER" (%PDF).
    """
    if not isinstance(value, str):
        return None
    if value.startswith(PDF_DATA_URL):
        return value
    if value.startswith("JVBER"):
        return PDF_DATA_URL + value
    return None


def reads_pdf(recipe) -> bool:
    return recipe is not None and "pdf" in (recipe.tags or [])


def _decode(url: str) -> bytes | None:
    try:
        return base64.b64decode(url[len(PDF_DATA_URL):], validate=True)
    except ValueError:
        return None


def _text(path: str) -> str:
    if not shutil.which("pdftotext"):
        return ""
    proc = subprocess.run(
        ["pdftotext", "-layout", path, "-"],
        check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, timeout=30,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _page_count(path: str) -> int:
    if not shutil.which("pdfinfo"):
        return 0
    proc = subprocess.run(
        ["pdfinfo", path], check=False, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, timeout=30,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("Pages:"):
            return int(line.split()[1])
    return 0


def _pages(path: str, workdir: str) -> list[str]:
    """The first MAX_PAGES pages as PNG data URLs, in order."""
    if not shutil.which("pdftoppm"):
        return []
    subprocess.run(
        ["pdftoppm", "-png", "-r", str(DPI), "-l", str(MAX_PAGES), path, f"{workdir}/page"],
        check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
    )
    return [
        "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()
        for p in sorted(Path(workdir).glob("page-*.png"))
    ]


def readable_parts(url: str, filename: str, recipe) -> list[dict]:
    """The PDF as OpenAI chat parts (text, image_url) this model can read."""
    name = filename or "attachment.pdf"
    raw = _decode(url)
    if raw is None:
        return [{"type": "text", "text": f"[PDF attachment: {name} -- it could not be decoded]"}]
    with tempfile.TemporaryDirectory() as workdir:
        path = f"{workdir}/in.pdf"
        Path(path).write_bytes(raw)
        if text := _text(path):
            return [{"type": "text", "text": f"[PDF attachment: {name}]\n{text}"}]
        if "vision" not in (recipe.capabilities if recipe is not None else []):
            return [{"type": "text", "text": (
                f"[PDF attachment: {name} -- it has no text layer (a scan or a "
                "picture), and this model cannot read images]"
            )}]
        pages = _pages(path, workdir)
        if not pages:
            return [{"type": "text", "text": f"[PDF attachment: {name} -- its pages could not be rendered]"}]
        total = _page_count(path) or len(pages)
        if len(pages) < total:
            shown = f"here are the first {len(pages)} of its {total} pages"
        elif total == 1:
            shown = "here is its page"
        else:
            shown = f"here are its {total} pages"
        return [
            {"type": "text", "text": f"[PDF attachment: {name} -- no text layer, so {shown} as pictures]"},
            *({"type": "image_url", "image_url": {"url": page}} for page in pages),
        ]


def _chat_part_pdf(part: dict) -> tuple[str, str] | None:
    """(data URL, filename) if this chat part carries a PDF."""
    if part.get("type") == "file" and isinstance(part.get("file"), dict):
        f = part["file"]
        if url := pdf_data_url(f.get("file_data")):
            return url, f.get("filename") or ""
    if part.get("type") == "image_url":
        image = part.get("image_url")
        if url := pdf_data_url(image.get("url") if isinstance(image, dict) else image):
            return url, ""
    return None


def _responses_part_pdf(part: dict) -> tuple[str, str] | None:
    if part.get("type") == "input_file":
        if url := pdf_data_url(part.get("file_data")):
            return url, part.get("filename") or ""
    return None


def _as_responses(part: dict) -> dict:
    if part["type"] == "image_url":
        return {"type": "input_image", "image_url": part["image_url"]["url"]}
    return {"type": "input_text", "text": part["text"]}


def normalize(body: dict, recipe) -> bool:
    """Rewrite every PDF in a chat or Responses body for this model; True if
    anything changed. A model that reads PDFs itself is left alone."""
    if reads_pdf(recipe):
        return False
    mutated = False
    for key, find, convert in (
        ("messages", _chat_part_pdf, lambda p: p),
        ("input", _responses_part_pdf, _as_responses),
    ):
        items = body.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            content = item.get("content") if isinstance(item, dict) else None
            if not isinstance(content, list):
                continue
            out: list[Any] = []
            for part in content:
                found = find(part) if isinstance(part, dict) else None
                if found is None:
                    out.append(part)
                    continue
                out.extend(convert(p) for p in readable_parts(*found, recipe))
                mutated = True
            item["content"] = out
    return mutated
