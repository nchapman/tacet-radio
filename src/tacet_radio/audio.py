"""Scan local audio samples. Only FFprobe packet sizes and durations determine rate."""

from __future__ import annotations

import json
import logging
import math
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Self-contained demuxers only: never let a sample open a playlist or manifest.
_FORMATS = "mpegts,aac,mp3,ogg,flac"
_MAX_KBPS = 2000


@dataclass
class AudioSample:
    facts: dict[str, Any]
    packet_bytes: int = 0
    seconds: float = 0.0


def _positive_int(value: Any) -> int | None:
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
        return int(value) or None
    return None


def _packet_totals(packets: list, index: int, body_size: int) -> tuple[int, float]:
    count = 0
    duration = 0.0
    for packet in packets:
        if packet["stream_index"] != index or "C" in packet["flags"]:
            return 0, 0.0
        size = _positive_int(packet["size"])
        seconds = float(packet["duration_time"])
        if not size or not math.isfinite(seconds) or seconds <= 0:
            return 0, 0.0
        count += size
        duration += seconds
    if count > body_size or not math.isfinite(duration):
        return 0, 0.0
    return count, duration


def scan_audio(ffprobe: str, body: bytes, *, prefix: bool = False,
               fragmented: bool = False) -> AudioSample | None:
    """Read one unambiguous audio track, retaining facts even without usable timing."""
    if not body:
        return None
    try:
        with tempfile.TemporaryDirectory() as directory:
            # No server-supplied filenames or URLs reach FFprobe.
            path = Path(directory) / "sample"
            path.write_bytes(body)
            # Only opt into the MOV demuxer for a locally assembled HLS fragment.
            options = (["-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
                       if fragmented else ["-format_whitelist", _FORMATS])
            result = subprocess.run(
                [
                    ffprobe, "-v", "error", "-protocol_whitelist", "file",
                    *options, "-select_streams", "a",
                    "-show_entries", "stream=index,codec_name,profile,sample_rate,channels:"
                    "packet=stream_index,size,duration_time,flags",
                    "-of", "json", "-i", str(path),
                ],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
            )
        if result.returncode or result.stderr:
            return None  # Demux errors can accompany a successful exit.
        data = json.loads(result.stdout)
        (stream,) = data["streams"]
        index = stream["index"]
        codec = stream["codec_name"]
        if type(index) is not int or index < 0:
            return None
        if not isinstance(codec, str) or codec in ("", "unknown"):
            return None
        facts: dict[str, Any] = {"codec": codec}
        profile = stream.get("profile")
        if isinstance(profile, str) and profile not in ("", "unknown"):
            if codec == "aac" and profile in {"Main", "LC", "SSR", "LTP"}:
                profile = "AAC-" + profile
            facts["profile"] = profile
        for key in ("sample_rate", "channels"):
            if value := _positive_int(stream.get(key)):
                facts[key] = value
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError) as exc:
        log.debug("ffprobe could not scan sample: %s", exc)
        return None

    sample = AudioSample(facts)
    packets = data.get("packets")
    if isinstance(packets, list):
        # FFprobe can assign a full duration to a short final packet in a prefix.
        if prefix and packets:
            packets.pop()
        try:
            sample.packet_bytes, sample.seconds = _packet_totals(packets, index, len(body))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    if fragmented and not sample.packet_bytes:
        return None  # An initialization segment alone can advertise an audio track.
    return sample


def summarize(samples: list[AudioSample]) -> dict[str, Any]:
    """Combine compatible samples, weighting the estimate by actual audio time."""
    facts: dict[str, Any] = {}
    count = 0
    duration = 0.0
    for sample in samples:
        for key, value in sample.facts.items():
            if key in facts and facts[key] != value:
                return {}
            facts[key] = value
        count += sample.packet_bytes
        duration += sample.seconds
    if duration > 0:
        kbps = count * 8 / duration / 1000
        if math.isfinite(kbps) and 1 <= round(kbps) <= _MAX_KBPS:
            facts.update(bitrate=round(kbps), bitrate_source="measured")
    return facts


def analyze_audio(body: bytes, icy_br: str = "") -> dict[str, Any]:
    """Direct radio samples are prefixes; prefer a valid advertised mount rate."""
    ffprobe = shutil.which("ffprobe")
    sample = scan_audio(ffprobe, body, prefix=True) if ffprobe else None
    facts = summarize([sample]) if sample else {}
    bitrate = _positive_int(icy_br.strip())
    if bitrate and bitrate <= _MAX_KBPS:
        facts.update(bitrate=bitrate, bitrate_source="icy-br")
    return facts
