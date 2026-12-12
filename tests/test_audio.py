"""Shared local audio scanner, independent of HTTP and playlist handling."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tacet_radio.audio import analyze_audio

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="requires ffprobe")
@pytest.mark.parametrize(("filename", "codec", "sample_rate"), [
    # 1 kHz mono lavfi sine: 0.2 s libopus at 32 kbps and 0.25 s native FLAC.
    ("opus-48000.ogg", "opus", 48000),
    ("flac-44100.flac", "flac", 44100),
])
def test_direct_ogg_and_flac(filename, codec, sample_rate):
    facts = analyze_audio((FIXTURES / filename).read_bytes())
    assert facts["codec"] == codec
    assert facts["sample_rate"] == sample_rate
    assert facts["channels"] == 1
    assert facts["bitrate"] > 0
    assert facts["bitrate_source"] == "measured"


def test_missing_ffprobe_retains_only_valid_icy_br(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert analyze_audio(b"audio", "192") == {"bitrate": 192, "bitrate_source": "icy-br"}
    assert analyze_audio(b"audio", "0") == {}


def test_stream_facts_survive_missing_packet_timing(monkeypatch):
    output = {
        "streams": [{"index": 0, "codec_name": "aac", "profile": "LC", "sample_rate": "48000",
                     "channels": 2, "bit_rate": "256000"}],
        "packets": [{"stream_index": 0, "flags": "K__", "size": "12"}] * 2,
    }
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/ffprobe")
    result = subprocess.CompletedProcess([], 0, json.dumps(output).encode(), b"")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    assert analyze_audio(b"x" * 100) == {
        "codec": "aac", "profile": "AAC-LC", "sample_rate": 48000, "channels": 2,
    }
