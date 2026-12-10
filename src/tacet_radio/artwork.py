"""Artwork enrichment: extract proper station images from homepages.

Upstream favicons are often 16x16 icons or proxy thumbnails. Station
homepages almost always carry a real logo/hero image in Open Graph tags,
and the seed lists give us a homepage for nearly every station. Preference:
og:image > twitter:image > apple-touch-icon > upstream favicon.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

import requests

from .radiobrowser import USER_AGENT

log = logging.getLogger(__name__)

_META_TAG = re.compile(r"<meta\s+[^>]*>", re.IGNORECASE)
_LINK_TAG = re.compile(r"<link\s+[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([\w:-]+)\s*=\s*["']([^"']*)["']""")
# og:image lives in <head>; 256 KB is plenty and bounds huge pages.
_MAX_BYTES = 256 * 1024


def _attrs(tag: str) -> dict[str, str]:
    return {m.group(1).lower(): m.group(2) for m in _ATTR.finditer(tag)}


def extract_image(html: str, base_url: str) -> tuple[str, str] | None:
    """Best image from a homepage's head metadata: (url, source) or None."""
    candidates: list[str] = []
    twitter: str | None = None
    touch: str | None = None
    for match in _META_TAG.finditer(html):
        attrs = _attrs(match.group(0))
        content = (attrs.get("content") or "").strip()
        if not content:
            continue
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key == "og:image":
            candidates.append(content)
        elif key == "twitter:image" and twitter is None:
            twitter = content
    for match in _LINK_TAG.finditer(html):
        attrs = _attrs(match.group(0))
        rel = (attrs.get("rel") or "").lower()
        href = (attrs.get("href") or "").strip()
        if "apple-touch-icon" in rel and href and touch is None:
            touch = href

    for raw, source in (
        [(c, "homepage-og") for c in candidates]
        + [(twitter, "homepage-twitter"), (touch, "homepage-touch")]
    ):
        if not raw or raw.startswith("data:"):
            continue
        url = urljoin(base_url, raw)
        if url.startswith(("http://", "https://")):
            return url, source
    return None


def fetch_homepage_image(homepage: str, timeout: float = 15.0) -> tuple[str, str] | None:
    """Fetch a homepage and extract its best image; None on any failure."""
    try:
        with requests.get(
            homepage,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            stream=True,
        ) as resp:
            resp.raise_for_status()
            ctype = resp.headers.get("Content-Type", "")
            if "html" not in ctype and ctype:
                return None
            chunks: list[bytes] = []
            size = 0
            for chunk in resp.iter_content(chunk_size=16384):
                chunks.append(chunk)
                size += len(chunk)
                if size >= _MAX_BYTES:
                    break
            html = b"".join(chunks).decode("utf-8", errors="replace")
        return extract_image(html, homepage)
    except (requests.RequestException, ValueError) as exc:
        log.debug("artwork fetch failed for %s: %s", homepage, exc)
        return None
