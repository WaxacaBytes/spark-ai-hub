"""A repo's model card (README.md) as safe HTML for the Repos page.

Cards are Markdown with raw HTML mixed in (centred logos, badge rows, tables),
written by whoever owns the repo, so the HTML goes through an allowlist: known
tags and attributes only, links and pictures only to http(s) or the repo's own
files, never a script, a style sheet, an event handler or a frame. A picture
the card names by a relative path is served from the clone, so the card looks
the same with the Spark offline.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark", {"html": True, "linkify": False}).enable(["table", "strikethrough"])

TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "code", "dd", "del", "details", "div",
    "dl", "dt", "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i",
    "img", "kbd", "li", "mark", "ol", "p", "picture", "pre", "s", "small", "source", "span",
    "strong", "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr",
    "u", "ul", "center", "font",
}
ATTRS = {"href", "src", "srcset", "alt", "title", "width", "height", "align", "colspan",
         "rowspan", "open", "media", "type", "id", "start"}
URL_ATTRS = {"href", "src", "srcset"}
DROP_WITH_CONTENT = {"script", "style", "iframe", "object", "embed", "form", "input", "button",
                     "textarea", "select", "svg", "math", "link", "meta", "base", "noscript",
                     "template", "frame", "frameset"}
FRONT_MATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.S)


def _safe_url(url: str, raw_base: str, page_base: str, attr: str) -> str | None:
    url = url.strip()
    low = url.lower()
    if low.startswith(("http://", "https://")) or low.startswith("#"):
        return url
    if low.startswith(("mailto:",)) and attr == "href":
        return url
    if ":" in url.split("/")[0] or url.startswith("//"):
        return None            # javascript:, data:, vbscript:, protocol-relative
    path = url.lstrip("./").lstrip("/")
    # Hugging Face spells a file "blob/main/x.png" or "resolve/main/x.png".
    path = re.sub(r"^(?:blob|resolve|raw)/[^/]+/", "", path)
    base = raw_base if attr in ("src", "srcset") or re.search(r"\.(png|jpe?g|gif|webp|svg|mp4|pdf)$", path, re.I) else page_base
    return base + quote(path, safe="/#?=&")


def render(markdown: str, raw_base: str, page_base: str) -> str:
    """`raw_base` serves a file of the clone ("/api/repos/org/name/resolve/<sha>/");
    `page_base` is where a link to another file of the repo should go."""
    text = FRONT_MATTER.sub("", markdown or "", count=1)
    soup = BeautifulSoup(_md.render(text), "html.parser")
    for tag in soup.find_all(True):
        if tag.name in DROP_WITH_CONTENT:
            tag.decompose()
    for tag in soup.find_all(True):
        if tag.name not in TAGS:
            tag.unwrap()
            continue
        for attr in list(tag.attrs):
            if attr not in ATTRS:
                del tag.attrs[attr]
                continue
            if attr in URL_ATTRS:
                value = tag.attrs[attr]
                if attr == "srcset":
                    parts = []
                    for item in str(value).split(","):
                        bits = item.strip().split()
                        if bits and (u := _safe_url(bits[0], raw_base, page_base, "src")):
                            parts.append(" ".join([u, *bits[1:]]))
                    tag.attrs[attr] = ", ".join(parts)
                elif (u := _safe_url(str(value), raw_base, page_base, attr)) is None:
                    del tag.attrs[attr]
                else:
                    tag.attrs[attr] = u
        if tag.name == "a" and str(tag.get("href", "")).startswith("http"):
            tag.attrs["target"] = "_blank"
            tag.attrs["rel"] = "noopener noreferrer"
        if tag.name == "img":
            tag.attrs["loading"] = "lazy"
    return str(soup)
