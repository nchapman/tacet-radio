"""Generate-time stream probing.

Every stream URL in the catalog is probed once per run with a bounded GET
(follow redirects, connect/read timeouts, byte cap). The observed
Content-Type and the detected delivery format are recorded per URL; URLs
that fail to probe are dropped — the catalog ships only streams we have
seen respond.

Beyond format, the probe extracts audio quality metadata from what the
server says and what the sample shows:

- server-advertised bitrate (``icy-br`` header, provenance ``icy-br``)
- codec, profile, sample rate, channels and packet bitrate via local FFprobe
- HLS master playlists: per-rendition advertised bandwidth and codecs;
  per-rendition *audio* bitrate measured from sampled media segments
  (see hls.py) — delivery bandwidth is never passed off as audio bitrate
- playlist wrappers (.pls): target URLs, probed like any other stream

Uncertain values are left unset rather than guessed.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable
from urllib.parse import urljoin

from . import download
from .audio import analyze_audio
from .hls import measure_hls_audio_bitrate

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

# Playlist wrappers list at most this many targets, each probed once.
MAX_TARGETS = 8

_MPEGURL_TYPES = {
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
}


def _safe_url(url: str) -> bool:
    """Only public-scheme URLs; wrapper/rendition targets are untrusted."""
    return url.startswith(("http://", "https://"))


def detect_format(content_type: str | None, body: bytes, final_url: str) -> str:
    """Classify a stream from sniffed body first, then the header."""
    probe = body[:4096].lstrip()
    head = probe[:16]
    low = probe
    if head.startswith(b"#EXTM3U"):
        if b"#EXT-X-" in low or final_url.split("?")[0].endswith(".m3u8"):
            return FORMAT_HLS
        return FORMAT_PLAYLIST
    # Plain M3U can start directly with a stream URL. Its MIME type overlaps HLS.
    if head.lower().startswith((b"[playlist]", b"http://", b"https://")):
        return FORMAT_PLAYLIST
    # audio magic bytes (servers commonly send application/octet-stream)
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return FORMAT_AUDIO
    if head[:4] in (b"fLaC", b"OggS"):
        return FORMAT_AUDIO
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _MPEGURL_TYPES:
        return FORMAT_HLS
    if ct.startswith(("audio/", "video/")):
        return FORMAT_AUDIO
    return FORMAT_UNKNOWN


# --------------------------------------------------------------------------
# Playlist / HLS structure
# --------------------------------------------------------------------------

_ATTR_RE = re.compile(r'([A-Z0-9-]+)="([^"]*)"|([A-Z0-9-]+)=([^,\s]+)')


def _parse_hls_master(body: bytes, base_url: str) -> list[dict[str, Any]]:
    """Renditions advertised by an #EXT-X-STREAM-INF master playlist."""
    lines = body.decode("utf-8", "replace").splitlines()
    renditions: list[dict[str, Any]] = []
    for j, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue
        attrs = {
            (m.group(1) or m.group(3)): (m.group(2) or m.group(4))
            for m in _ATTR_RE.finditer(line.split(":", 1)[-1])
        }
        for k in range(j + 1, len(lines)):
            nxt = lines[k].strip()
            if nxt and not nxt.startswith("#"):
                try:
                    url = urljoin(base_url, nxt)
                except ValueError:
                    break
                if _safe_url(url):
                    rendition = {
                        "bandwidth_kbps": _bandwidth_kbps(attrs.get("BANDWIDTH", "")),
                        "codecs": attrs.get("CODECS") or None,
                        "url": url,
                    }
                    # The variant URI need not carry the selected audio.
                    if "AUDIO" in attrs:
                        rendition["_audio_group"] = True
                    renditions.append(rendition)
                break
    return renditions


def _bandwidth_kbps(raw: str) -> int | None:
    """HLS BANDWIDTH attribute -> kbps; malformed or absurd values -> None."""
    try:
        value = int(float(raw))
    except (ValueError, OverflowError):
        return None
    return value // 1000 if 0 < value < 10_000_000_000 else None


def _parse_pls(body: bytes) -> list[str]:
    """Target URLs from a .pls wrapper (bounded, http(s) only)."""
    targets: list[str] = []
    for line in body.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line.lower().startswith("file") and "=" in line:
            url = line.split("=", 1)[1].strip()
            if _safe_url(url):
                targets.append(url)
    return targets[:MAX_TARGETS]


# --------------------------------------------------------------------------
# Probing
# --------------------------------------------------------------------------


def probe_url(
    url: str,
    fetch: Callable = download.fetch,
    timeout: tuple[float, float] = (5.0, 8.0),
    max_bytes: int = 65536,
    retries: int = 1,
) -> dict[str, Any] | None:
    """Probe a bounded prefix; return metadata, or None after failed attempts."""
    for _ in range(retries + 1):
        result = fetch(url, timeout, max_bytes, complete=False)
        if result is not None:
            break
    else:
        log.debug("probe failed for %s", url)
        return None

    body, final_url, headers = result
    content_type = headers.get("Content-Type")
    meta: dict[str, Any] = {
        "url": url,
        "format": detect_format(content_type, body, final_url),
        "content_type": content_type,
    }
    if meta["format"] == FORMAT_AUDIO:
        meta.update(analyze_audio(body, headers.get("icy-br", "")))
    elif meta["format"] == FORMAT_PLAYLIST and body[:4096].lstrip().lower().startswith(b"[playlist]"):
        targets = _parse_pls(body)
        if targets:
            meta["targets"] = targets
    elif meta["format"] == FORMAT_HLS and b"#EXT-X-STREAM-INF" in body:
        renditions = _parse_hls_master(body, final_url)
        if renditions:
            meta["renditions"] = renditions
    return meta


def probe_stations(
    stations: list[dict[str, Any]],
    workers: int = 8,
    fetch: Callable = download.fetch,
) -> dict[str, Any]:
    """Probe every station's URLs in place; drop failures.

    Playlist-wrapper targets are resolved one level deep and appended as
    additional stream entries. Stations left with no playable URL are
    dropped from the list. Returns stats.
    """
    tasks: list[tuple[dict[str, Any], str]] = [
        (station, url) for station in stations for url in station["urls"]
    ]
    results: dict[str, dict[str, Any] | None] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(probe_url, url, fetch): (station, url) for station, url in tasks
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

    # Second pass: resolve playlist-wrapper targets one level deep.
    # (Rendition/playlist measurement runs after wrapper resolution so
    # HLS targets discovered inside wrappers are measured too.)
    targets_probed = 0
    wrapper_stations = [
        (station, st)
        for station in kept
        for st in station["streams"]
        if st.get("targets")
    ]
    added = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for station, st in wrapper_stations:
            for target in st.pop("targets"):
                targets_probed += 1
                futures[pool.submit(probe_url, target, fetch)] = (station, st, target)
        for fut, (station, st, target) in futures.items():
            meta = fut.result()
            if meta is None or target in station["urls"]:
                continue
            station["streams"].append(meta)
            station["urls"].append(target)
            formats[meta["format"]] = formats.get(meta["format"], 0) + 1
            added += 1

    # Third pass: measure HLS audio bitrate from sampled media segments.
    # Applies to renditions of master playlists and to standalone media
    # playlists. Never substitute delivery bandwidth for audio bitrate.
    hls_targets: dict[int, dict[str, Any]] = {}
    for station in kept:
        for st in station["streams"]:
            if st["format"] != FORMAT_HLS:
                continue
            for target in st.get("renditions") or [st]:
                # Stations sharing a URL can share the same metadata object.
                hls_targets[id(target)] = target
    hls_measured = 0
    if hls_targets:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(measure_hls_audio_bitrate, target["url"], fetch): target
                for target in hls_targets.values()
                if not target.pop("_audio_group", False)
            }
            for fut, target in futures.items():
                try:
                    result = fut.result()
                except Exception:
                    # measurement is opportunistic metadata: one malformed
                    # segment must never abort the run
                    log.exception("HLS audio measurement failed")
                    continue
                if result is None:
                    continue
                target.update(result)
                if "bitrate" in result:
                    hls_measured += 1

    log.info(
        "probe: %d urls probed, %d survived, %d dropped; %d stations kept; "
        "%d wrapper targets probed, %d added; %d HLS audio measured",
        len(tasks),
        len(tasks) - dropped_urls,
        dropped_urls,
        len(kept),
        targets_probed,
        added,
        hls_measured,
    )
    stations[:] = kept
    return {
        "probed": len(tasks),
        "dropped_urls": dropped_urls,
        "formats": formats,
        "targets_probed": targets_probed,
        "targets_added": added,
        "hls_measured": hls_measured,
    }
