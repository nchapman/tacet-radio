"""HLS playlist sampling, the FFprobe boundary, and probe integration."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from tacet_radio import hls, probe
from test_probe import response, station

FIXTURES = Path(__file__).parent / "fixtures"
PLAYLIST = "https://h/r.m3u8"


def _media_playlist(durations=(6.0,)) -> bytes:
    lines = [b"#EXTM3U", b"#EXT-X-TARGETDURATION:6"]
    for i, duration in enumerate(durations):
        lines.extend((f"#EXTINF:{duration},".encode(), f"seg{i}.ts".encode()))
    return b"\n".join(lines)


def _packet(size="500", duration="0.1", **fields):
    return {"stream_index": 1, "size": size, "duration_time": duration, "flags": "K__", **fields}


def _output(packets=None, **fields):
    return {
        "streams": [{"index": 1, "codec_name": "aac"}],
        "packets": [_packet()] if packets is None else packets,
        "format": {"bit_rate": "999000", "duration": "22.0"},
        **fields,
    }


def _completed(data):
    return subprocess.CompletedProcess([], 0, json.dumps(data).encode(), b"")


@pytest.fixture
def ffprobe_stub(monkeypatch):
    monkeypatch.setattr(hls.shutil, "which", lambda name: "/bin/ffprobe" if name == "ffprobe" else None)
    run = Mock(return_value=_completed(_output()))
    monkeypatch.setattr(subprocess, "run", run)

    def configure(*results):
        if results:
            run.side_effect = results
        return run

    return configure


def test_playlist_validates_durations_and_resolves_urls():
    body = (
        b"#EXTM3U\n#EXT-X-TARGETDURATION:6\norphan.ts\n"
        b"#EXTINF:4.0,\nseg1.ts\n#EXTINF:6.5,\nhttps://x/s2.ts\n"
        b"#EXTINF:nan,\na.ts\n#EXTINF:inf,\nb.ts\n#EXTINF:-1,\nc.ts\n"
        b"#EXTINF:0,\nd.ts\n#EXTINF:bad,\ne.ts\n"
    )
    assert hls.parse_media_playlist(body, "https://h/base/p.m3u8") == [
        (4.0, "https://h/base/seg1.ts"), (6.5, "https://x/s2.ts"),
    ]


def test_playlist_skips_discontinuity_and_gap_segments():
    body = (
        b"#EXTM3U\n#EXT-X-KEY:METHOD=NONE\n"
        b"#EXT-X-DISCONTINUITY\n#EXTINF:1,\na.ts\n"
        b"#EXTINF:1,\n#EXT-X-GAP\nb.ts\n#EXTINF:1,\nc.ts\n"
    )
    assert hls.parse_media_playlist(body, "https://h/p.m3u8") == [(1, "https://h/c.ts")]


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="requires ffprobe")
@pytest.mark.parametrize(("filename", "codec", "bitrate"), [
    # Fixtures encode a 0.08 s, 1 kHz, 44.1 kHz sine from FFmpeg's lavfi at
    # 64 kbps (aac in mpegts; libmp3lame in mp3). AAC in TS has 805 bytes
    # across five 0.023211 s packets; with ADTS framing this is 55, not 53 kbps.
    ("aac-lc-44100.ts", "aac", 55),
    ("mp3-44100.mp3", "mp3", 64),
])
def test_encoded_segment_uses_ffprobe_packets_as_returned(filename, codec, bitrate):
    fetch = Mock(side_effect=[response(_media_playlist(), final_url=PLAYLIST), response((FIXTURES / filename).read_bytes())])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) == {
        "bitrate": bitrate, "bitrate_source": "measured", "codec": codec,
        "sample_rate": 44100, "channels": 1,
        **({"profile": "AAC-LC"} if codec == "aac" else {}),
    }


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="requires ffprobe")
def test_ffprobe_cannot_open_playlist_disguised_as_segment():
    # Refer to valid, local media: the file protocol alone would not block it.
    body = f"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\n{FIXTURES / 'aac-lc-44100.ts'}\n#EXT-X-ENDLIST\n"
    fetch = Mock(side_effect=[response(_media_playlist()), response(body.encode())])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) is None


def test_ffprobe_gets_only_a_private_local_input_and_has_a_timeout(ffprobe_stub):
    body = b"downloaded segment" * 100
    run = ffprobe_stub()

    def inspect(args, *, stdin, capture_output, timeout):
        assert args[0] == "/bin/ffprobe"
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        assert args[args.index("-format_whitelist") + 1] == "mpegts,aac,mp3,ogg,flac"
        assert args[args.index("-select_streams") + 1] == "a"
        assert stdin == subprocess.DEVNULL and capture_output
        assert 0 < timeout <= 5
        path = Path(args[args.index("-i") + 1])
        assert path.is_absolute() and path.read_bytes() == body
        assert not any("://" in arg for arg in args)
        return _completed(_output())

    run.side_effect = inspect
    fetch = Mock(side_effect=[
        response(_media_playlist(), final_url="https://cdn.example/base/r.m3u8"),
        response(body, final_url="https://media.example/a/-misleading-name.m3u8"),
    ])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch)["bitrate"] == 40
    assert fetch.call_args_list == [
        call(PLAYLIST, (5.0, 8.0), hls.HLS_MAX_PLAYLIST_BYTES, complete=True),
        call("https://cdn.example/base/seg0.ts", (5.0, 8.0), hls.HLS_MAX_SEGMENT_BYTES, complete=True),
    ]
    assert not Path(run.call_args.args[0][-1]).exists()


def test_weights_by_total_packet_duration_and_limits_segment_count(ffprobe_stub):
    ffprobe_stub(_completed(_output([_packet("500", "0.1")])), _completed(_output([_packet("900", "0.3")])))
    fetch = Mock(side_effect=[
        response(_media_playlist((6.0, 2.0, 2.0)), final_url=PLAYLIST),
        response(b"x" * 1000), response(b"x" * 1000),
    ])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch)["bitrate"] == 28
    assert [c.args[0] for c in fetch.call_args_list] == [PLAYLIST, "https://h/seg0.ts", "https://h/seg1.ts"]


@pytest.mark.parametrize("data", [
    _output(streams=[]),
    _output(streams=[{"index": 1, "codec_name": "aac"}, {"index": 2, "codec_name": "mp3"}]),
])
def test_no_unique_audio_track(data, ffprobe_stub):
    ffprobe_stub(_completed(data))
    fetch = Mock(side_effect=[response(_media_playlist()), response(b"x" * 1000)])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) is None


@pytest.mark.parametrize("data", [
    _output([]),
    _output([_packet(stream_index=2)]),
    _output([_packet(flags="KC_")]),
    _output([_packet(), {"stream_index": 1, "size": "500", "flags": "K__"}]),
    _output([_packet(duration="N/A")]),
    _output([_packet(duration="0")]),
    _output([_packet(duration="-1")]),
    _output([_packet(duration="nan")]),
    _output([_packet(duration="inf")]),
    _output([_packet(size="0")]),
    _output([_packet(size="-42")]),
    _output([_packet(size="1200")]),  # packet bytes cannot exceed the download
    _output([_packet(duration="0.00001")]),  # implausible audio bitrate
])
def test_inconclusive_packet_data_never_falls_back_to_other_bitrate_fields(data, ffprobe_stub):
    ffprobe_stub(_completed(data))
    fetch = Mock(side_effect=[response(_media_playlist()), response(b"x" * 1000)])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) == {"codec": "aac"}


@pytest.mark.parametrize("result", [
    FileNotFoundError("ffprobe disappeared after lookup"),
    subprocess.TimeoutExpired("ffprobe", 5),
    subprocess.CompletedProcess([], 1, _completed(_output()).stdout, b""),
    subprocess.CompletedProcess([], 0, _completed(_output()).stdout, b"corrupt packet"),
    subprocess.CompletedProcess([], 0, b"not json", b""),
])
def test_ffprobe_failure_yields_no_measurement_and_cleans_up(result, ffprobe_stub):
    run = ffprobe_stub(result)
    fetch = Mock(side_effect=[response(_media_playlist()), response(b"x" * 1000)])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) is None
    assert not Path(run.call_args.args[0][-1]).exists()


def test_missing_ffprobe_skips_sampling(monkeypatch):
    monkeypatch.setattr(hls.shutil, "which", lambda name: None)
    fetch = Mock()
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) is None
    fetch.assert_not_called()


@pytest.mark.parametrize("tag", [
    b'#EXT-X-KEY:METHOD=AES-128,URI="https://h/key"',
    b'#EXT-X-KEY:METHOD=SAMPLE-AES,URI="https://h/key"',
    b"#EXT-X-BYTERANGE:1880@0",
    b'#EXT-X-MAP:URI="init.mp4"',
])
def test_unsupported_playlist_not_sampled(tag, ffprobe_stub):
    body = _media_playlist() + b"\n" + tag + b"\n#EXTINF:2,\nseg1.ts\n"
    fetch = Mock(side_effect=[response(body)])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) is None
    assert fetch.call_count == 1
    ffprobe_stub().assert_not_called()


def test_failed_segment_skipped_but_can_measure_next(ffprobe_stub):
    fetch = Mock(side_effect=[response(_media_playlist((2, 2))), None, response(b"x" * 500)])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch)["bitrate"] == 40
    ffprobe_stub().assert_called_once()


def test_failed_playlist_is_not_sampled(ffprobe_stub):
    fetch = Mock(return_value=None)
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) is None
    fetch.assert_called_once_with(PLAYLIST, (5.0, 8.0), hls.HLS_MAX_PLAYLIST_BYTES, complete=True)
    ffprobe_stub().assert_not_called()


class TestProbeHlsIntegration:
    def test_master_renditions_measured(self, ffprobe_stub):
        master = (
            b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=185000,CODECS="mp4a.40.2"\n'
            b"lo.m3u8\n"
        )
        fetch = Mock(side_effect=[
            response(master, "application/x-mpegurl", "https://h/m.m3u8"),  # pass 1
            response(_media_playlist(), "application/x-mpegurl", "https://h/lo.m3u8"),  # pass 3
            response(b"x" * 500, "video/mp2t", "https://h/seg0.ts"),
        ])
        stations = [station("T", ["https://h/m.m3u8"])]
        stats = probe.probe_stations(stations, workers=1, fetch=fetch)
        st = stations[0]["streams"][0]
        assert st["format"] == "hls"
        assert "bitrate" not in st  # the master itself carries no audio bitrate
        r = st["renditions"][0]
        assert r["bandwidth_kbps"] == 185  # delivery bandwidth untouched
        assert r["bitrate"] == 40  # measured audio bitrate
        assert r["bitrate_source"] == "measured"
        assert r["codec"] == "aac"
        assert stats["hls_measured"] == 1

    def test_missing_packet_timing_keeps_stream_facts_without_counting_bitrate(self, ffprobe_stub):
        stream = {"index": 1, "codec_name": "aac", "profile": "LC", "sample_rate": "44100", "channels": 1}
        ffprobe_stub(_completed(_output([], streams=[stream])))
        fetch = Mock(side_effect=[response(_media_playlist()), response(_media_playlist()), response(b"x" * 500)])
        stations = [station("T", [PLAYLIST])]
        stats = probe.probe_stations(stations, workers=1, fetch=fetch)
        st = stations[0]["streams"][0]
        assert st["codec"] == "aac" and st["profile"] == "AAC-LC"
        assert st["sample_rate"] == 44100 and st["channels"] == 1
        assert "bitrate" not in st and "bitrate_source" not in st
        assert stats["hls_measured"] == 0

    def test_playlist_icy_br_does_not_override_packet_measurement(self, ffprobe_stub):
        fetch = Mock(side_effect=[
            response(_media_playlist(), headers={"icy-br": "128"}),
            response(_media_playlist()), response(b"x" * 500),
        ])
        stations = [station("T", [PLAYLIST])]
        stats = probe.probe_stations(stations, workers=1, fetch=fetch)
        st = stations[0]["streams"][0]
        assert st["bitrate"] == 40
        assert st["bitrate_source"] == "measured"
        assert stats["hls_measured"] == 1


def test_variant_with_audio_group_keeps_advertised_data_without_sampling(ffprobe_stub):
    master = (
        b'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="alt",NAME="English",URI="en.m3u8"\n'
        b'#EXT-X-STREAM-INF:BANDWIDTH=185000,CODECS="mp4a.40.2",AUDIO="alt"\n'
        b'variant.m3u8\n'
    )
    fetch = Mock(side_effect=[
        response(master, final_url=PLAYLIST), response(_media_playlist()), response(b"x" * 500),
    ])
    stations = [station("T", [PLAYLIST])]
    stats = probe.probe_stations(stations, workers=1, fetch=fetch)
    assert fetch.call_count == 1
    ffprobe_stub().assert_not_called()
    assert stations[0]["streams"][0]["renditions"] == [
        {"bandwidth_kbps": 185, "codecs": "mp4a.40.2", "url": "https://h/variant.m3u8"},
    ]
    assert stats["hls_measured"] == 0


def test_segments_with_inconsistent_audio_are_not_combined(ffprobe_stub):
    ffprobe_stub(
        _completed(_output()),
        _completed(_output(streams=[{"index": 1, "codec_name": "mp3"}])),
    )
    fetch = Mock(side_effect=[response(_media_playlist((2, 2))), response(b"x" * 500), response(b"x" * 500)])
    assert hls.measure_hls_audio_bitrate(PLAYLIST, fetch=fetch) is None
