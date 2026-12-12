import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest

from tacet_radio import probe as P
from tacet_radio.probe import detect_format, probe_stations, probe_url


class TestDetectFormat:
    def test_hls_playlist_via_extx(self):
        body = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg.ts\n"
        assert detect_format("text/plain", body, "http://x/stream") == "hls"

    def test_hls_via_m3u8_extension(self):
        body = b"#EXTM3U\n#EXTINF:0,\n"
        assert detect_format(None, body, "http://x/live.m3u8?token=1") == "hls"

    def test_plain_m3u_wrapper_is_playlist(self):
        body = b"#EXTM3U\n#EXTINF:-1,Station\nhttp://real/stream.mp3\n"
        assert detect_format("audio/mpegurl", body, "http://x/wrapper.m3u") == "playlist"

    def test_bassdrive_headerless_m3u_is_not_hls(self):
        body = b"http://ice.bassdrive.net:80/stream\nhttp://stream.bassdrive.uk:8200\n"
        url = "https://www.bassdrive.com/bassdrive.m3u"
        assert detect_format("audio/x-mpegurl", body, url) == "playlist"

    def test_pls_wrapper(self):
        assert detect_format(None, b"[playlist]\nFile1=http://x/a\n", "http://x/p.pls") == "playlist"

    def test_audio_content_type(self):
        assert detect_format("audio/mpeg", b"", "http://x/s") == "audio"

    def test_mpegurl_content_type_without_body_sniff(self):
        assert detect_format("application/vnd.apple.mpegurl", b"", "http://x/s") == "hls"

    def test_mp3_magic_bytes_over_octet_stream(self):
        body = b"\xff\xfb\x90\x00" + b"\x00" * 64
        assert detect_format("application/octet-stream", body, "http://x/s") == "audio"

    def test_id3_magic(self):
        assert detect_format("application/octet-stream", b"ID3\x04\x00\x00", "http://x/s") == "audio"

    def test_ogg_and_flac_magic(self):
        assert detect_format(None, b"OggS\x00\x02", "http://x/s") == "audio"
        assert detect_format(None, b"fLaC\x80\x00", "http://x/s") == "audio"

    def test_body_wins_over_wrong_header(self):
        # server says image/png but serves an m3u8 playlist
        body = b"#EXTM3U\n#EXT-X-VERSION:3\n"
        assert detect_format("image/png", body, "http://x/s") == "hls"

    def test_unknown(self):
        assert detect_format("text/html", b"<html>gateway</html>", "http://x/s") == "unknown"

    def test_empty_body_no_header(self):
        assert detect_format(None, b"", "http://x/s") == "unknown"


def response(body, content_type="audio/mpeg", final_url="http://x/s", headers=None):
    return body, final_url, {"Content-Type": content_type, **(headers or {})}


class TestProbeUrl:
    def test_success_returns_metadata(self):
        body = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n"
        fetch = Mock(side_effect=[response(body, "application/x-mpegurl", "http://x/live.m3u8")])
        meta = probe_url("http://x/stream", fetch=fetch)
        fetch.assert_called_once_with("http://x/stream", (5.0, 8.0), 65536, complete=False)
        assert meta == {
            "url": "http://x/stream",
            "format": "hls",
            "content_type": "application/x-mpegurl",
        }

    def test_failure_after_retry_returns_none(self):
        fetch = Mock(side_effect=[None, None])
        assert probe_url("http://x/s", fetch=fetch) is None
        assert fetch.call_count == 2  # retried once

    def test_failure_retries_then_succeeds(self):
        fetch = Mock(side_effect=[None, response(b"ID3\x04")])
        assert probe_url("http://x/s", fetch=fetch)["format"] == "audio"

    def test_unclassifiable_response_survives_as_unknown(self):
        # responded fine but html: kept, marked unknown (not a probe failure)
        fetch = Mock(side_effect=[response(b"<html>oops</html>", "text/html")])
        meta = probe_url("http://x/s", fetch=fetch)
        assert meta["format"] == "unknown"


def station(name, urls):
    return {"name": name, "urls": list(urls), "streams": None}


class TestProbeStations:
    def test_drops_failing_urls_and_empty_stations(self):
        stations = [
            station("Good", ["http://a/1", "http://b/2"]),
            station("Dead", ["http://c/3"]),
        ]
        fetch = Mock(side_effect=[
            response(b"ID3\x04", "audio/mpeg", "http://a/1"),
            None, None,  # http://b/2 fails twice
            None, None,  # http://c/3 fails twice
        ])
        stats = probe_stations(stations, workers=1, fetch=fetch)
        assert [s["name"] for s in stations] == ["Good"]  # Dead dropped
        assert stations[0]["urls"] == ["http://a/1"]
        assert stations[0]["streams"][0]["format"] == "audio"
        assert stations[0]["dropped_urls"] == ["http://b/2"]  # provenance kept
        assert stats == {
            "probed": 3,
            "dropped_urls": 2,
            "formats": {"audio": 1},
            "targets_probed": 0,
            "targets_added": 0,
            "hls_measured": 0,
        }

    def test_unknown_url_is_kept(self):
        stations = [station("Weird", ["http://x/w"])]
        fetch = Mock(side_effect=[response(b"<html>", "text/html", "http://x/w")])
        stats = probe_stations(stations, workers=1, fetch=fetch)
        assert len(stations) == 1
        assert stations[0]["streams"][0]["format"] == "unknown"
        assert stats["formats"] == {"unknown": 1}


MP3 = (Path(__file__).parent / "fixtures" / "mp3-44100.mp3").read_bytes()


class TestHlsAndPlsParsing:
    def test_hls_master_renditions(self):
        body = (
            b"#EXTM3U\n"
            b'#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS="mp4a.40.2"\n'
            b"lo.m3u8\n"
            b'#EXT-X-STREAM-INF:BANDWIDTH=320000,CODECS="mp4a.40.2",RESOLUTION=0x0\n'
            b"https://other.host/hi.m3u8\n"
        )
        rends = P._parse_hls_master(body, "https://x/live/master.m3u8")
        assert rends == [
            {"bandwidth_kbps": 128, "codecs": "mp4a.40.2", "url": "https://x/live/lo.m3u8"},
            {"bandwidth_kbps": 320, "codecs": "mp4a.40.2", "url": "https://other.host/hi.m3u8"},
        ]

    def test_malformed_variant_does_not_abort_probe(self):
        body = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=128000\nhttp://[bad\n"
        meta = probe_url("http://x/master.m3u8", fetch=Mock(return_value=response(body)))
        assert meta["format"] == "hls" and "renditions" not in meta

    def test_media_playlist_has_no_renditions(self):
        body = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg1.ts\n"
        assert P._parse_hls_master(body, "https://x/live.m3u8") == []

    def test_pls_targets_filtered_and_capped(self):
        body = (
            b"[playlist]\nNumberOfEntries=4\n"
            b"File1=http://a/one\nFile2=https://b/two\n"
            b"File3=rtmp://x/three\nFile4=http://c/four\n"
        )
        assert P._parse_pls(body) == ["http://a/one", "https://b/two", "http://c/four"]

    def test_pls_target_cap(self):
        body = b"[playlist]\n" + b"".join(
            f"File{i}=http://h/{i}\n".encode() for i in range(1, 12)
        )
        assert len(P._parse_pls(body)) == P.MAX_TARGETS


class TestProbeUrlMetadata:
    def test_icy_br_captured_when_no_audio_parsed(self):
        fetch = Mock(side_effect=[response(b"\x00" * 64, "audio/mpeg", headers={"icy-br": "192"})])
        meta = P.probe_url("http://x/s", fetch=fetch)
        assert meta["bitrate"] == 192
        assert meta["bitrate_source"] == "icy-br"

    @pytest.mark.skipif(shutil.which("ffprobe") is None, reason="requires ffprobe")
    @pytest.mark.parametrize(("header", "bitrate", "source"), [
        (" 192 ", 192, "icy-br"),
        ("", 64, "measured"),
        ("0", 64, "measured"),
        ("192 kbps", 64, "measured"),
        ("999999", 64, "measured"),
    ])
    def test_direct_rate_prefers_valid_icy_br(self, header, bitrate, source):
        # Last frame cut to 22 bytes: accounting for its full duration would give 52 kbps.
        fetch = Mock(side_effect=[response(MP3[:1110], headers={"icy-br": header})])
        meta = probe_url("http://x/s", fetch=fetch)
        assert meta["codec"] == "mp3"
        assert meta["sample_rate"] == 44100
        assert meta["channels"] == 1
        assert meta["bitrate"] == bitrate
        assert meta["bitrate_source"] == source

    @pytest.mark.parametrize("body", [b"[playlist]", b"#EXTM3U", b"#EXTM3U\n#EXT-X-VERSION:3"])
    def test_playlist_has_no_icy_rate(self, body):
        fetch = Mock(side_effect=[response(body, headers={"icy-br": "192"})])
        meta = probe_url("http://x/s", fetch=fetch)
        assert "bitrate" not in meta and "bitrate_source" not in meta

    def test_bandwidth_kbps_guards(self):
        assert P._bandwidth_kbps("320000") == 320
        assert P._bandwidth_kbps("128000.5") == 128
        assert P._bandwidth_kbps("not-a-number") is None
        assert P._bandwidth_kbps("") is None
        assert P._bandwidth_kbps("-5") is None
        assert P._bandwidth_kbps("1e999") is None  # no OverflowError blowup

    def test_hls_master_renditions_attached(self):
        body = (
            b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=320000\n"
            b"hi.m3u8\n"
        )
        fetch = Mock(side_effect=[response(body, "application/x-mpegurl", "http://x/live.m3u8")])
        meta = P.probe_url("http://x/live.m3u8", fetch=fetch)
        assert meta["format"] == "hls"
        assert meta["renditions"] == [
            {"bandwidth_kbps": 320, "codecs": None, "url": "http://x/hi.m3u8"}
        ]

    def test_pls_wrapper_targets_attached(self):
        body = b"[playlist]\nFile1=http://a/one\nFile2=ftp://nope\n"
        fetch = Mock(side_effect=[response(body, "audio/x-scpls", "http://x/p.pls")])
        meta = P.probe_url("http://x/p.pls", fetch=fetch)
        assert meta["format"] == "playlist"
        assert meta["targets"] == ["http://a/one"]

    def test_no_targets_key_for_plain_wrapper(self):
        body = b"#EXTM3U\n#EXTINF:-1,Station\n"
        fetch = Mock(side_effect=[response(body, "audio/mpegurl", "http://x/w.m3u")])
        assert "targets" not in P.probe_url("http://x/w.m3u", fetch=fetch)


class TestWrapperTargetResolution:
    def test_targets_probed_and_appended(self):
        stations = [station("Wrapper", ["http://x/p.pls"])]
        pls = b"[playlist]\nFile1=http://a/one\nFile2=http://b/two\n"
        fetch = Mock(side_effect=[
            response(pls, "audio/x-scpls", "http://x/p.pls"),
            response(MP3, "audio/mpeg", "http://a/one"),
            response(MP3, "audio/mpeg", "http://b/two"),
        ])
        stats = P.probe_stations(stations, workers=1, fetch=fetch)
        s = stations[0]
        assert s["urls"] == ["http://x/p.pls", "http://a/one", "http://b/two"]
        assert [st["format"] for st in s["streams"]] == ["playlist", "audio", "audio"]
        assert stats["targets_probed"] == 2
        assert stats["targets_added"] == 2
        assert stats["formats"] == {"playlist": 1, "audio": 2}
        assert all("targets" not in st for st in s["streams"])  # internal key stripped

    def test_duplicate_target_not_added_twice(self):
        stations = [station("Dup", ["http://x/p.pls", "http://a/one"])]
        pls = b"[playlist]\nFile1=http://a/one\n"
        fetch = Mock(side_effect=[
            response(pls, "audio/x-scpls", "http://x/p.pls"),
            response(MP3, "audio/mpeg", "http://a/one"),
            response(MP3, "audio/mpeg", "http://a/one"),
        ])
        stats = P.probe_stations(stations, workers=1, fetch=fetch)
        assert stations[0]["urls"] == ["http://x/p.pls", "http://a/one"]
        assert stats["targets_added"] == 0
        assert stats["targets_probed"] == 1

    def test_failing_target_just_not_added(self):
        stations = [station("HalfDead", ["http://x/p.pls"])]
        pls = b"[playlist]\nFile1=http://a/dead\nFile2=http://b/alive\n"
        fetch = Mock(side_effect=[
            response(pls, "audio/x-scpls", "http://x/p.pls"),
            None, None,
            response(MP3, "audio/mpeg", "http://b/alive"),
        ])
        stats = P.probe_stations(stations, workers=1, fetch=fetch)
        assert stations[0]["urls"] == ["http://x/p.pls", "http://b/alive"]
        assert stats["targets_probed"] == 2
        assert stats["targets_added"] == 1

    def test_pls_with_leading_whitespace_still_yields_targets(self):
        body = b"\n  [playlist]\nFile1=http://a/one\n"
        fetch = Mock(side_effect=[response(body, "audio/x-scpls", "http://x/p.pls")])
        meta = P.probe_url("http://x/p.pls", fetch=fetch)
        assert meta["format"] == "playlist"
        assert meta["targets"] == ["http://a/one"]
