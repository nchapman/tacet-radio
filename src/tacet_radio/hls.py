"""Estimate HLS audio bitrate from FFprobe's audio packets in complete segments."""

from __future__ import annotations

import math
import shutil
from typing import Any, Callable
from urllib.parse import urljoin

from . import download
from .audio import scan_audio, summarize

# Bounded sampling; anything at the byte cap is discarded, not measured
# as a prefix. The caps apply separately to each rendition/playlist.
HLS_MEASURE_SEGMENTS = 2
HLS_MAX_SEGMENT_BYTES = 2_000_000
HLS_MAX_PLAYLIST_BYTES = 1_000_000


def parse_media_playlist(body: bytes, base_url: str) -> list[tuple[float, str]]:
    """(EXTINF, resolved URL) for usable full segments in a media playlist."""
    lines = body.decode("utf-8", "replace").splitlines()
    if not lines or lines[0].strip() != "#EXTM3U":
        return []
    entries: list[tuple[float, str]] = []
    duration: float | None = None
    skip = False
    for line in lines[1:]:
        line = line.strip()
        tag, _, value = line.partition(":")
        if tag == "#EXT-X-KEY" and value.strip() != "METHOD=NONE":
            return []  # no decryption or key state tracking
        if tag in {"#EXT-X-BYTERANGE", "#EXT-X-MAP", "#EXT-X-I-FRAMES-ONLY"}:
            return []
        if tag in {"#EXT-X-DISCONTINUITY", "#EXT-X-GAP"}:
            skip = True
        elif tag == "#EXTINF":
            try:
                duration = float(value.split(",", 1)[0])
            except ValueError:
                duration = None
        elif line and not line.startswith("#"):
            if not skip and duration is not None and math.isfinite(duration) and duration > 0:
                try:
                    url = urljoin(base_url, line)
                except ValueError:
                    pass
                else:
                    if url.startswith(("http://", "https://")):
                        entries.append((duration, url))
            duration = None
            skip = False
    return entries


def measure_hls_audio_bitrate(
    playlist_url: str,
    fetch: Callable = download.fetch,
    timeout: tuple[float, float] = (5.0, 8.0),
) -> dict[str, Any] | None:
    """Measure up to HLS_MEASURE_SEGMENTS complete samples, or leave bitrate unset."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    playlist = fetch(playlist_url, timeout, HLS_MAX_PLAYLIST_BYTES, complete=True)
    if playlist is None:
        return None
    body, final_url, _ = playlist
    samples = []
    for _, seg_url in parse_media_playlist(body, final_url)[:HLS_MEASURE_SEGMENTS]:
        seg = fetch(seg_url, timeout, HLS_MAX_SEGMENT_BYTES, complete=True)
        if seg is not None and (sample := scan_audio(ffprobe, seg[0])):
            samples.append(sample)
    return summarize(samples) or None
