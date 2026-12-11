"""Generate-time stream probing.

Every stream URL in the catalog is probed once per run with a bounded GET
(follow redirects, connect/read timeouts, byte cap). The observed
Content-Type and the detected delivery format are recorded per URL; URLs
that fail to probe are dropped — the catalog ships only streams we have
seen respond.

Beyond format, the probe extracts audio quality metadata from what the
server says and what the sample shows:

- server-advertised bitrate (``icy-br`` header, provenance ``icy-br``)
- codec/profile/sample-rate/channels parsed from the audio stream itself
  (MPEG audio, ADTS AAC, Ogg Opus/Vorbis/FLAC, native FLAC), provenance
  ``stream-header``; VBR Xing/Info average is ``measured``
- HLS master playlists: per-rendition advertised bandwidth and codecs
- playlist wrappers (.pls): target URLs, probed like any other stream

Uncertain values are left unset rather than guessed.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urljoin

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

# Bitrate provenance labels published in the catalog:
#   icy-br          - server-advertised mount bitrate (icecast header)
#   stream-header   - codec header (ADTS bitrate, Vorbis nominal, MPEG frame)
#   measured        - VBR Xing/Info average over the stream
SOURCE_ICY = "icy-br"
SOURCE_HEADER = "stream-header"
SOURCE_MEASURED = "measured"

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
    if head.lower().startswith(b"[playlist]"):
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
# Audio stream analysis (pure functions over the bounded body sample)
# --------------------------------------------------------------------------

# bitrate tables: {(version, layer): [kbps per index]}; version 3=MPEG1,
# 2=MPEG2, 0=MPEG2.5; layer 1=L3, 2=L2, 3=L1.
_BITRATES = {
    (3, 1): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (3, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (3, 3): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (2, 1): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (2, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (2, 3): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (0, 1): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (0, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (0, 3): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
}
_SRATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}
_ADTS_SRATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 7350]
_AAC_PROFILES = {0: "AAC-Main", 1: "AAC-LC", 2: "AAC-SSR", 3: "AAC-LTP"}
_CODECS = {1: "mp3", 2: "mp2", 3: "mp1"}
_SAMPLES_PER_FRAME = {(3, 1): 1152, (3, 2): 1152, (3, 3): 384,
                      (2, 1): 576, (2, 2): 1152, (2, 3): 384,
                      (0, 1): 576, (0, 2): 1152, (0, 3): 384}


def _valid_mpeg_header(b1: int, b2: int) -> bool:
    version = (b1 >> 3) & 0x03
    layer = (b1 >> 1) & 0x03
    if version == 1 or layer == 0:  # reserved version / ADTS
        return False
    return 0 < (b2 >> 4) < 15 and ((b2 >> 2) & 0x03) != 3


def _mpeg_frame_info(body: bytes, off: int) -> dict[str, Any] | None:
    if off + 4 > len(body) or body[off] != 0xFF:
        return None
    b1, b2, b3 = body[off + 1], body[off + 2], body[off + 3]
    if not _valid_mpeg_header(b1, b2):
        return None
    version, layer = (b1 >> 3) & 0x03, (b1 >> 1) & 0x03
    br_idx, sr_idx = b2 >> 4, (b2 >> 2) & 0x03
    channels = 1 if (b3 >> 6) == 3 else 2
    return {
        "codec": _CODECS[layer],
        "bitrate": _BITRATES[(version, layer)][br_idx],
        "bitrate_source": SOURCE_HEADER,
        "sample_rate": _SRATES[version][sr_idx],
        "channels": channels,
        "_version": version,
        "_layer": layer,
    }


def _adts_info(body: bytes, off: int) -> dict[str, Any] | None:
    """Parse an ADTS AAC header. ADTS carries no bitrate field — the 23-bit
    span after channel config is frame_length + buffer_fullness — so bitrate
    is left to icy-br or nothing rather than guessed from frame geometry.
    """
    if off + 7 > len(body) or body[off] != 0xFF or (body[off + 1] & 0xE0) != 0xE0:
        return None
    b1, b2, b3, b4, b5 = body[off + 1 : off + 6]
    if (b1 >> 1) & 0x03 != 0:  # ADTS layer bits are always zero
        return None
    profile = (b2 >> 6) & 0x03
    sr_idx = (b2 >> 2) & 0x0F
    if sr_idx >= len(_ADTS_SRATES):
        return None
    # channel_configuration straddles byte 2 (top bit) and byte 3 (two bits)
    channels = ((b2 & 0x01) << 2) | (b3 >> 6)
    frame_len = ((b3 & 0x03) << 11) | (b4 << 3) | (b5 >> 5)
    if frame_len < 7 or frame_len > 8191:
        return None
    # Structural check: the next frame must follow — or an interleaved ID3
    # metadata tag (icecast icy-metaint). Rejects false syncs buried in
    # audio/tag data that merely look like an ADTS header.
    nxt = off + frame_len
    if nxt + 3 <= len(body) and body[nxt] != 0xFF and body[nxt : nxt + 3] != b"ID3":
        return None
    return {
        "codec": "aac",
        "profile": _AAC_PROFILES[profile],
        "sample_rate": _ADTS_SRATES[sr_idx],
        "channels": channels,
    }


def _xing_avg(info: dict[str, Any], frame_off: int, body: bytes) -> dict[str, Any] | None:
    """VBR Xing/Info header right after the first frame: average bitrate."""
    window = body[frame_off : frame_off + 144]
    for tag in (b"Xing", b"Info"):
        at = window.find(tag)
        if at < 0:
            continue
        hdr = window[at + 4 :]
        if len(hdr) < 12:
            continue
        flags = int.from_bytes(hdr[0:4], "big")
        if (flags & 0x03) != 0x03:  # need both frames and bytes fields
            continue
        frames = int.from_bytes(hdr[4:8], "big")
        total_bytes = int.from_bytes(hdr[8:12], "big")
        if frames <= 0 or total_bytes <= 0:
            continue
        spf = _SAMPLES_PER_FRAME[(info["_version"], info["_layer"])]
        seconds = frames * spf / info["sample_rate"]
        return {
            "bitrate": round(total_bytes * 8 / seconds / 1000),
            "bitrate_source": SOURCE_MEASURED,
        }
    return None


def _flac_streaminfo(data: bytes) -> dict[str, Any] | None:
    """STREAMINFO block starting at data[0] (after 'fLaC' magic)."""
    if len(data) < 4 or data[0] & 0x7F != 0:
        return None
    info = data[4:38]
    if len(info) < 18:
        return None
    # fixed fields start at byte 10: samplerate (20 bits), channels (3), bps (5)
    samplerate = (info[10] << 12) | (info[11] << 4) | (info[12] >> 4)
    channels = ((info[12] >> 1) & 0x07) + 1
    return {"codec": "flac", "sample_rate": samplerate, "channels": channels}


def _ogg_identify(body: bytes) -> dict[str, Any]:
    """Identify the codec from the first Ogg packet (ID header)."""
    off = 0
    packet = bytearray()
    while off + 23 <= len(body):
        i = body.find(b"OggS", off)
        if i < 0:
            break
        # page header is 23 bytes: capture(4) ver(1) type(1) granule(4)
        # serial(4) pageno(4) crc(4) segcount(1), then segment table
        segcount = body[i + 22]
        segs = body[i + 23 : i + 23 + segcount]
        if len(segs) != segcount:
            break
        payload = body[i + 23 + segcount :]
        packet += payload[: sum(segs)]
        if segs and segs[-1] < 255:  # last segment unterminated: packet complete
            break
        off = i + 23 + segcount + sum(segs)
    if packet.startswith(b"OpusHead") and len(packet) >= 10:
        return {"codec": "opus", "channels": packet[9]}
    if packet.startswith(b"\x01vorbis") and len(packet) >= 24:
        # capture(7) version(4) channels(1) samplerate(4) br_max(4) br_nominal(4)
        channels = packet[11]
        samplerate = int.from_bytes(packet[12:16], "little")
        nominal = int.from_bytes(packet[20:24], "little")
        out: dict[str, Any] = {"codec": "vorbis", "channels": channels, "sample_rate": samplerate}
        if nominal > 0:
            out["bitrate"] = nominal // 1000
            out["bitrate_source"] = SOURCE_HEADER
        return out
    if packet.startswith(b"fLaC"):
        info = _flac_streaminfo(packet[4:])
        return info or {}
    return {}


def analyze_audio(body: bytes) -> dict[str, Any]:
    """Extract codec/quality facts from a bounded body sample (pure)."""
    if not body:
        return {}
    if body[:4] == b"OggS":
        return _ogg_identify(body)
    if body[:4] == b"fLaC":
        return _flac_streaminfo(body[4:]) or {}

    # skip the whole ID3v2 tag (synchsafe size covers padding and cover art;
    # scanning tag bytes produces false ADTS/MPEG syncs)
    off = 0
    if body[:3] == b"ID3" and len(body) >= 10:
        off = 10 + (
            (body[6] & 0x7F) << 21
            | (body[7] & 0x7F) << 14
            | (body[8] & 0x7F) << 7
            | (body[9] & 0x7F)
        )
    sync = body.find(b"\xff", off, off + 4096)
    while sync != -1:
        b1 = body[sync + 1] if sync + 1 < len(body) else 0
        if sync + 4 > len(body):
            break
        b2 = body[sync + 2]
        if (b1 >> 1) & 0x03 == 0 and (b1 & 0xE0) == 0xE0:
            info = _adts_info(body, sync)  # ADTS: layer bits zero
            if info:
                return info
        elif _valid_mpeg_header(b1, b2):
            info = _mpeg_frame_info(body, sync)
            if info:
                xing = _xing_avg(info, sync, body)
                info.pop("_version"), info.pop("_layer")
                if xing:
                    info.update(xing)
                return info
        sync = body.find(b"\xff", sync + 1, off + 4096)
    return {}


# --------------------------------------------------------------------------
# Playlist / HLS structure
# --------------------------------------------------------------------------

_ATTR_RE = re.compile(r'([A-Z0-9-]+)="([^"]*)"|([A-Z0-9-]+)=([\d.-]+)')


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
                url = urljoin(base_url, nxt)
                if _safe_url(url):
                    renditions.append(
                        {
                            "bandwidth_kbps": _bandwidth_kbps(attrs.get("BANDWIDTH", "")),
                            "codecs": attrs.get("CODECS") or None,
                            "url": url,
                        }
                    )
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
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 8.0),
    max_bytes: int = 65536,
    retries: int = 1,
) -> dict[str, Any] | None:
    """Probe one URL; return metadata, or None when it fails.

    A successful probe means: HTTP 2xx/3xx-final response within the
    budget. The body sample is used only for detection, never stored.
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
                meta: dict[str, Any] = {
                    "url": url,
                    "format": detect_format(
                        resp.headers.get("Content-Type"), body, str(resp.url)
                    ),
                    "content_type": resp.headers.get("Content-Type"),
                }
                icy_br = resp.headers.get("icy-br", "")
                if icy_br.strip().isdigit():
                    meta["bitrate"] = int(icy_br.strip())
                    meta["bitrate_source"] = SOURCE_ICY

                # codec/quality facts from the sample itself (authoritative
                # over the server's self-reported icy-br when both exist)
                for key, value in analyze_audio(body).items():
                    meta[key] = value

                if meta["format"] == FORMAT_PLAYLIST and body[:4096].lstrip().lower().startswith(b"[playlist]"):
                    targets = _parse_pls(body)
                    if targets:
                        meta["targets"] = targets
                elif meta["format"] == FORMAT_HLS and b"#EXT-X-STREAM-INF" in body:
                    renditions = _parse_hls_master(body, str(resp.url))
                    if renditions:
                        meta["renditions"] = renditions
                return meta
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

    Playlist-wrapper targets are resolved one level deep and appended as
    additional stream entries. Stations left with no playable URL are
    dropped from the list. Returns stats.
    """
    sess = session or requests.Session()
    tasks: list[tuple[dict[str, Any], str]] = [
        (station, url) for station in stations for url in station["urls"]
    ]
    results: dict[str, dict[str, Any] | None] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(probe_url, url, sess): (station, url) for station, url in tasks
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
                futures[pool.submit(probe_url, target, sess)] = (station, st, target)
        for fut, (station, st, target) in futures.items():
            meta = fut.result()
            if meta is None or target in station["urls"]:
                continue
            station["streams"].append(meta)
            station["urls"].append(target)
            formats[meta["format"]] = formats.get(meta["format"], 0) + 1
            added += 1

    log.info(
        "probe: %d urls probed, %d survived, %d dropped; %d stations kept; "
        "%d wrapper targets probed, %d added",
        len(tasks),
        len(tasks) - dropped_urls,
        dropped_urls,
        len(kept),
        targets_probed,
        added,
    )
    stations[:] = kept
    return {
        "probed": len(tasks),
        "dropped_urls": dropped_urls,
        "formats": formats,
        "targets_probed": targets_probed,
        "targets_added": added,
    }
