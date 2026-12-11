"""Find a share image (og:image) for each story, for the card layout on port502.com/feed.

Results are cached on the story itself: "image" is the URL, or "" when the page has none,
so each article page is fetched at most once.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import requests

from .util import log

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")

# <meta property="og:image" content="..."> in either attribute order, plus twitter:image.
_META = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR = re.compile(r'([a-zA-Z:_-]+)\s*=\s*("([^"]*)"|\'([^\']*)\')')
_KEYS = ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src")
_SKIP = re.compile(r"(logo|favicon|default|placeholder|avatar|icon)[^/]*$|\.svg(\?|$)", re.I)


def _attrs(tag: str) -> dict:
    return {m.group(1).lower(): (m.group(3) if m.group(3) is not None else m.group(4)) for m in _ATTR.finditer(tag)}


def extract_image(html: str, base: str) -> str:
    found = {}
    for tag in _META.findall(html):
        a = _attrs(tag)
        key = (a.get("property") or a.get("name") or "").lower()
        if key in _KEYS and a.get("content") and key not in found:
            found[key] = a["content"].strip()
    for key in _KEYS:
        if key in found:
            url = urljoin(base, found[key].replace("&amp;", "&"))
            if url.startswith("http://"):
                url = "https://" + url[7:]
            if url.startswith("https://") and not _SKIP.search(url):
                return url
    return ""


def fetch_image(url: str) -> str:
    try:
        r = requests.get(url, timeout=12, stream=True,
                         headers={"User-Agent": UA, "Accept-Language": "en-US,en"})
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return ""
        head = b""
        for chunk in r.iter_content(16384):
            head += chunk
            if b"</head>" in head.lower() or len(head) > 400_000:
                break
        r.close()
        return extract_image(head.decode(r.encoding or "utf-8", "replace"), r.url)
    except Exception as ex:  # noqa: BLE001
        log(f"  ! image lookup failed for {url[:70]}: {type(ex).__name__}")
        return ""


def add_images(stories: list[dict], limit: int = 60, workers: int = 8) -> int:
    """Look up images for stories that have never been checked. Returns how many were checked."""
    todo = [s for s in stories if "image" not in s][:limit]
    if not todo:
        return 0
    with ThreadPoolExecutor(workers) as pool:
        for s, img in zip(todo, pool.map(lambda s: fetch_image(s["url"]), todo)):
            s["image"] = img
    log(f"  🖼  images: checked {len(todo)}, found {sum(1 for s in todo if s['image'])}")
    return len(todo)
