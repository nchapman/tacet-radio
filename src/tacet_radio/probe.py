"""Generate-time stream probing.

Every stream URL in the catalog is probed once per run with a bounded GET
(follow redirects, connect/read timeouts, byte cap). The observed
Content-Type and the detected delivery format are recorded per URL; URLs
that fail to probe are dropped — the catalog ships only streams we have
seen respond. Format detection sniffs the body first (servers lie about
Content-Type), then falls back to the header.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests

from .radiobrowser import USER_AGENT

log = logging.getLogger(__name__)

# Formats a player can branch on:
#   hls       - MPEG-TS media playlist (.m3u8 / #EXT-X-)
#   playlist  - wrapper listing another stream (.m3u / .pls)
#   audio     - direct audio stream
#   unknown   - responded, but we could not classify it
FORMAT_HLS = "hls"
FORMAT_PLAYLIST = "playlist"
FORMAT_AUDIO = "audio"
FORMAT_UNKNOWN = "unknown"

_MPEGURL_TYPES = {
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
    "audio/mpegurl",
}


def detect_format(content_type: str | None, body: bytes, final_url: str) -> str:
    """Classify a stream from sniffed body first, then the header."""
    head = body[:16]
    low = body[:4096]
    if head.startswith(b"#EXTM3U"):
        if b"#EXT-X-" in low or final_url.split("?")[0].endswith(".m3u8"):
            return FORMAT_HLS
        return FORMAT_PLAYLIST
    if head.lower().startswith(b"[playlist]"):
        return FORMAT_PLAYLIST
    # audio magic bytes (servers commonly send application/octet-stream)
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return FORMAT_AUDIO
    if head[:4] in (b"fLaC", b"OggS"):
        return FORMAT_AUDIO
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _MPEGURL_TYPES or ct == "application/vnd.apple.mpegurl":
        return FORMAT_HLS
    if ct.startswith(("audio/", "video/")):
        return FORMAT_AUDIO
    return FORMAT_UNKNOWN


def probe_url(
    url: str,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 8.0),
    max_bytes: int = 65536,
    retries: int = 1,
) -> dict[str, Any] | None:
    """Probe one URL; return metadata, or None when it fails.

    A successful probe means: HTTP 2xx/3xx-final response within the
    budget. The body sample is used only for format detection, never
    stored.
    """
    sess = session or requests.Session()
    sess.headers.setdefault("User-Agent", USER_AGENT)
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with sess.get(
                url,
                timeout=timeout,
                allow_redirects=True,
                stream=True,
            ) as resp:
                resp.raise_for_status()
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_content(chunk_size=8192):
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= max_bytes:
                        break
                body = b"".join(chunks)
                return {
                    "url": url,
                    "format": detect_format(
                        resp.headers.get("Content-Type"), body, str(resp.url)
                    ),
                    "content_type": resp.headers.get("Content-Type"),
                }
        except (requests.RequestException, ValueError) as exc:
            last_exc = exc
            if attempt < retries:
                continue
    log.debug("probe failed for %s: %s", url, last_exc)
    return None


def probe_stations(
    stations: list[dict[str, Any]],
    workers: int = 8,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Probe every station's URLs in place; drop failures.

    Returns stats. Stations left with no playable URL are dropped from the
    list (a station you cannot play is not catalog material).
    """
    tasks: list[tuple[dict[str, Any], str]] = [
        (station, url)
        for station in stations
        for url in station["urls"]
    ]
    results: dict[str, dict[str, Any] | None] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(probe_url, url, session): (station, url)
            for station, url in tasks
        }
        for fut, (station, url) in futures.items():
            results[url] = fut.result()

    formats: dict[str, int] = {}
    kept: list[dict[str, Any]] = []
    dropped_urls = 0
    for station in stations:
        streams = []
        urls = []
        failed = []
        for url in station["urls"]:
            meta = results.get(url)
            if meta is None:
                dropped_urls += 1
                failed.append(url)
                continue
            streams.append(meta)
            urls.append(url)
            formats[meta["format"]] = formats.get(meta["format"], 0) + 1
        station["streams"] = streams
        station["urls"] = urls
        if failed:
            # Working-file provenance: never silently lose a nominated URL
            station["dropped_urls"] = failed
        if urls:
            kept.append(station)

    log.info(
        "probe: %d urls probed, %d survived, %d dropped; %d stations kept",
        len(tasks),
        len(tasks) - dropped_urls,
        dropped_urls,
        len(kept),
    )
    stations[:] = kept
    return {"probed": len(tasks), "dropped_urls": dropped_urls, "formats": formats}
