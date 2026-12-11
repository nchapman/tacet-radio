import requests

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


class FakeResp:
    def __init__(self, body=b"", content_type="audio/mpeg", final_url="http://x/s", status=200):
        self._body = body
        self.headers = {"Content-Type": content_type}
        self.url = final_url
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status}")

    def iter_content(self, chunk_size=None):
        for i in range(0, len(self._body), 4096):
            yield self._body[i : i + 4096]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSession:
    headers: dict = {}

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TestProbeUrl:
    def test_success_returns_metadata(self):
        body = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n"
        sess = FakeSession([FakeResp(body, "application/x-mpegurl", "http://x/live.m3u8")])
        meta = probe_url("http://x/stream", session=sess)
        assert meta == {
            "url": "http://x/stream",
            "format": "hls",
            "content_type": "application/x-mpegurl",
        }

    def test_http_error_after_retry_returns_none(self):
        sess = FakeSession([FakeResp(status=503), FakeResp(status=503)])
        assert probe_url("http://x/s", session=sess) is None
        assert len(sess.calls) == 2  # retried once

    def test_connection_error_retries_then_succeeds(self):
        sess = FakeSession([requests.ConnectionError("down"), FakeResp(b"ID3\x04")])
        assert probe_url("http://x/s", session=sess)["format"] == "audio"

    def test_unclassifiable_response_survives_as_unknown(self):
        # responded fine but html: kept, marked unknown (not a probe failure)
        sess = FakeSession([FakeResp(b"<html>oops</html>", "text/html")])
        meta = probe_url("http://x/s", session=sess)
        assert meta["format"] == "unknown"


def station(name, urls):
    return {"name": name, "urls": list(urls), "streams": None}


class TestProbeStations:
    def test_drops_failing_urls_and_empty_stations(self):
        stations = [
            station("Good", ["http://a/1", "http://b/2"]),
            station("Dead", ["http://c/3"]),
        ]
        sess = FakeSession([
            FakeResp(b"ID3\x04", "audio/mpeg", "http://a/1"),
            FakeResp(status=404), FakeResp(status=404),  # http://b/2 fails twice
            FakeResp(status=503), FakeResp(status=503),  # http://c/3 fails twice
        ])
        stats = probe_stations(stations, workers=1, session=sess)
        assert [s["name"] for s in stations] == ["Good"]  # Dead dropped
        assert stations[0]["urls"] == ["http://a/1"]
        assert stations[0]["streams"][0]["format"] == "audio"
        assert stations[0]["dropped_urls"] == ["http://b/2"]  # provenance kept
        assert stats == {"probed": 3, "dropped_urls": 2, "formats": {"audio": 1}}

    def test_unknown_url_is_kept(self):
        stations = [station("Weird", ["http://x/w"])]
        sess = FakeSession([FakeResp(b"<html>", "text/html", "http://x/w")])
        stats = probe_stations(stations, workers=1, session=sess)
        assert len(stations) == 1
        assert stations[0]["streams"][0]["format"] == "unknown"
        assert stats["formats"] == {"unknown": 1}
