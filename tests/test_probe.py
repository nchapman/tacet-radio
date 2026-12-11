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
    def __init__(self, body=b"", content_type="audio/mpeg", final_url="http://x/s", status=200, headers=None):
        self._body = body
        self.headers = {"Content-Type": content_type}
        if headers:
            self.headers.update(headers)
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
        assert stats == {
            "probed": 3,
            "dropped_urls": 2,
            "formats": {"audio": 1},
            "targets_probed": 0,
            "targets_added": 0,
        }

    def test_unknown_url_is_kept(self):
        stations = [station("Weird", ["http://x/w"])]
        sess = FakeSession([FakeResp(b"<html>", "text/html", "http://x/w")])
        stats = probe_stations(stations, workers=1, session=sess)
        assert len(stations) == 1
        assert stations[0]["streams"][0]["format"] == "unknown"
        assert stats["formats"] == {"unknown": 1}


# --------------------------------------------------------------------------
# Synthetic stream builders (byte-exact, so parser bugs surface as test
# failures rather than silent misreads)
# --------------------------------------------------------------------------


def mp3_frame(bitrate_idx=9, srate_idx=0, channels=2, version=3, layer=1):
    """MPEG audio frame header. Defaults: MPEG1 Layer III, 128 kbps, 44.1 kHz."""
    b1 = 0xE0 | (version << 3) | (layer << 1) | 1
    b2 = (bitrate_idx << 4) | (srate_idx << 2)
    b3 = 0xC0 if channels == 1 else 0x00
    return bytes([0xFF, b1, b2, b3])


def adts_frame(profile=1, srate_idx=3, channels=2, frame_len=543, mpeg4=True):
    """ADTS AAC header per spec. Defaults: AAC-LC, 48 kHz, stereo.

    b1 top nibble is sync continuation (always 1), then ID, layer(00),
    protection. channel_configuration straddles b2[0] and b3[7:6]; the
    trailing bits are frame_length and the 0x7FF VBR buffer marker.
    """
    b1 = 0xF0 | (0 if mpeg4 else 0x08) | 1
    b2 = (profile << 6) | (srate_idx << 2) | ((channels >> 2) & 1)
    b3 = ((channels & 3) << 6) | ((frame_len >> 11) & 0x03)
    b4 = (frame_len >> 3) & 0xFF
    b5 = ((frame_len & 7) << 5) | 0x1F
    b6 = 0xFF
    return bytes([0xFF, b1, b2, b3, b4, b5, b6])


def ogg_page(payload, bos=False):
    """Single-packet Ogg page (payload <= 255 bytes)."""
    assert len(payload) <= 255
    header = (
        b"OggS" + b"\x00" + bytes([0x02 if bos else 0x00])
        + b"\x00" * 16  # granule, serial, pageno, crc
        + bytes([1, len(payload)])  # segment count + segment table
    )
    return header + payload


def flac_body(srate=44100, channels=2, bps=16):
    """Native FLAC with a STREAMINFO block."""
    b12 = ((srate & 0xF) << 4) | (((channels - 1) & 7) << 1)
    info = (
        b"\x00" * 10
        + bytes([(srate >> 12) & 0xFF, (srate >> 4) & 0xFF, b12, ((bps - 1) & 0xF) << 4])
        + b"\x00" * 4
        + b"\x00" * 16  # total samples + md5
    )
    return b"fLaC" + bytes([0]) + len(info).to_bytes(3, "big") + info


class TestAnalyzeAudio:
    def test_mp3_cbr_frame(self):
        body = mp3_frame() + b"\x00" * 32
        assert P.analyze_audio(body) == {
            "codec": "mp3",
            "bitrate": 128,
            "bitrate_source": "stream-header",
            "sample_rate": 44100,
            "channels": 2,
        }

    def test_mp3_mono(self):
        body = mp3_frame(channels=1) + b"\x00" * 32
        assert P.analyze_audio(body)["channels"] == 1

    def test_mp3_mpeg2_22k(self):
        # MPEG2 (version bits 10), Layer III index 4 -> 32 kbps, 22050 Hz
        body = mp3_frame(bitrate_idx=4, srate_idx=0, version=2) + b"\x00" * 32
        info = P.analyze_audio(body)
        assert info["bitrate"] == 32
        assert info["sample_rate"] == 22050

    def test_id3_prefix_skipped(self):
        body = b"ID3\x04\x00\x00\x00\x00\x00\x00\x10\x00" + mp3_frame() + b"\x00" * 32
        assert P.analyze_audio(body)["codec"] == "mp3"

    def test_xing_header_gives_measured_average(self):
        # 1000 frames x 1152 samples @ 44.1 kHz carrying 418000 bytes = 128 kbps
        body = (
            mp3_frame()
            + b"\x00" * 32
            + b"Xing"
            + (3).to_bytes(4, "big")  # flags: frames + bytes present
            + (1000).to_bytes(4, "big")
            + (418000).to_bytes(4, "big")
            + b"\x00" * 32
        )
        info = P.analyze_audio(body)
        assert info["bitrate"] == 128
        assert info["bitrate_source"] == "measured"
        assert "_version" not in info and "_layer" not in info

    def test_adts_aac_lc(self):
        body = adts_frame() + b"\x00" * 64
        assert P.analyze_audio(body) == {
            "codec": "aac",
            "profile": "AAC-LC",
            "sample_rate": 48000,
            "channels": 2,
        }

    def test_real_france_info_adts_header(self):
        # Captured from icecast.radiofrance.fr/franceinfo-hifi.aac (icy-br: 192).
        # Expectations hardcoded from the station's published format (AAC-LC,
        # 48 kHz, stereo), not derived from the builder under test.
        header = bytes.fromhex("fff14c8043fffc")
        assert P.analyze_audio(header + b"\x00" * 64) == {
            "codec": "aac",
            "profile": "AAC-LC",
            "sample_rate": 48000,
            "channels": 2,
        }

    def test_adts_mpeg2_variant_detected(self):
        body = adts_frame(mpeg4=False) + b"\x00" * 64
        assert P.analyze_audio(body)["codec"] == "aac"

    def test_adts_carries_no_bitrate(self):
        # ADTS has no bitrate field; leaving it unset is the honest result
        body = adts_frame() + b"\x00" * 64
        assert "bitrate" not in P.analyze_audio(body)

    def test_adts_mono(self):
        body = adts_frame(channels=1) + b"\x00" * 64
        assert P.analyze_audio(body)["channels"] == 1

    def test_ogg_opus_head(self):
        body = ogg_page(b"OpusHead" + bytes([1, 2]) + b"\x00" * 10, bos=True)
        assert P.analyze_audio(body) == {"codec": "opus", "channels": 2}

    def test_ogg_vorbis_id_header(self):
        packet = (
            b"\x01vorbis"
            + (0).to_bytes(4, "little")  # vorbis version
            + bytes([2])  # channels
            + (44100).to_bytes(4, "little")
            + (0).to_bytes(4, "little")  # bitrate maximum
            + (160000).to_bytes(4, "little")  # bitrate nominal
            + b"\x00" * 20
        )
        assert P.analyze_audio(ogg_page(packet, bos=True)) == {
            "codec": "vorbis",
            "channels": 2,
            "sample_rate": 44100,
            "bitrate": 160,
            "bitrate_source": "stream-header",
        }

    def test_ogg_flac(self):
        body = ogg_page(flac_body(srate=48000, channels=2), bos=True)
        info = P.analyze_audio(body)
        assert info["codec"] == "flac"
        assert info["sample_rate"] == 48000
        assert info["channels"] == 2
        assert "bitrate" not in info  # lossless: no advertised bitrate

    def test_native_flac(self):
        info = P.analyze_audio(flac_body(srate=96000, channels=1))
        assert info == {"codec": "flac", "sample_rate": 96000, "channels": 1}

    def test_garbage_and_empty(self):
        assert P.analyze_audio(b"") == {}
        assert P.analyze_audio(b"<html>gateway</html>") == {}
        assert P.analyze_audio(b"\xff\x00" * 8) == {}  # sync bytes but invalid header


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
        sess = FakeSession([FakeResp(b"\x00" * 64, "audio/mpeg", headers={"icy-br": "192"})])
        meta = P.probe_url("http://x/s", session=sess)
        assert meta["bitrate"] == 192
        assert meta["bitrate_source"] == "icy-br"

    def test_stream_header_overrides_icy_br(self):
        # MPEG frame says 128 kbps even though the server claims 192
        sess = FakeSession([FakeResp(mp3_frame() + b"\x00" * 32, "audio/mpeg",
                                     headers={"icy-br": "192"})])
        meta = P.probe_url("http://x/s", session=sess)
        assert meta["bitrate"] == 128
        assert meta["bitrate_source"] == "stream-header"

    def test_icy_br_survives_when_nothing_better_parsed(self):
        sess = FakeSession([FakeResp(adts_frame() + b"\x00" * 64, "audio/aac",
                                     headers={"icy-br": "192"})])
        meta = P.probe_url("http://x/s", session=sess)
        assert meta["bitrate"] == 192
        assert meta["bitrate_source"] == "icy-br"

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
        sess = FakeSession([FakeResp(body, "application/x-mpegurl", "http://x/live.m3u8")])
        meta = P.probe_url("http://x/live.m3u8", session=sess)
        assert meta["format"] == "hls"
        assert meta["renditions"] == [
            {"bandwidth_kbps": 320, "codecs": None, "url": "http://x/hi.m3u8"}
        ]

    def test_pls_wrapper_targets_attached(self):
        body = b"[playlist]\nFile1=http://a/one\nFile2=ftp://nope\n"
        sess = FakeSession([FakeResp(body, "audio/x-scpls", "http://x/p.pls")])
        meta = P.probe_url("http://x/p.pls", session=sess)
        assert meta["format"] == "playlist"
        assert meta["targets"] == ["http://a/one"]

    def test_no_targets_key_for_plain_wrapper(self):
        body = b"#EXTM3U\n#EXTINF:-1,Station\n"
        sess = FakeSession([FakeResp(body, "audio/mpegurl", "http://x/w.m3u")])
        assert "targets" not in P.probe_url("http://x/w.m3u", session=sess)


class TestWrapperTargetResolution:
    def test_targets_probed_and_appended(self):
        stations = [station("Wrapper", ["http://x/p.pls"])]
        pls = b"[playlist]\nFile1=http://a/one\nFile2=http://b/two\n"
        sess = FakeSession([
            FakeResp(pls, "audio/x-scpls", "http://x/p.pls"),
            FakeResp(mp3_frame() + b"\x00" * 32, "audio/mpeg", "http://a/one"),
            FakeResp(adts_frame() + b"\x00" * 64, "audio/aac", "http://b/two"),
        ])
        stats = P.probe_stations(stations, workers=1, session=sess)
        s = stations[0]
        assert s["urls"] == ["http://x/p.pls", "http://a/one", "http://b/two"]
        assert [st["format"] for st in s["streams"]] == ["playlist", "audio", "audio"]
        assert s["streams"][2]["codec"] == "aac"
        assert stats["targets_probed"] == 2
        assert stats["targets_added"] == 2
        assert stats["formats"] == {"playlist": 1, "audio": 2}
        assert all("targets" not in st for st in s["streams"])  # internal key stripped

    def test_duplicate_target_not_added_twice(self):
        stations = [station("Dup", ["http://x/p.pls", "http://a/one"])]
        pls = b"[playlist]\nFile1=http://a/one\n"
        sess = FakeSession([
            FakeResp(pls, "audio/x-scpls", "http://x/p.pls"),
            FakeResp(mp3_frame() + b"\x00" * 32, "audio/mpeg", "http://a/one"),
            FakeResp(mp3_frame() + b"\x00" * 32, "audio/mpeg", "http://a/one"),
        ])
        stats = P.probe_stations(stations, workers=1, session=sess)
        assert stations[0]["urls"] == ["http://x/p.pls", "http://a/one"]
        assert stats["targets_added"] == 0
        assert stats["targets_probed"] == 1

    def test_failing_target_just_not_added(self):
        stations = [station("HalfDead", ["http://x/p.pls"])]
        pls = b"[playlist]\nFile1=http://a/dead\nFile2=http://b/alive\n"
        sess = FakeSession([
            FakeResp(pls, "audio/x-scpls", "http://x/p.pls"),
            FakeResp(status=404), FakeResp(status=404),
            FakeResp(mp3_frame() + b"\x00" * 32, "audio/mpeg", "http://b/alive"),
        ])
        stats = P.probe_stations(stations, workers=1, session=sess)
        assert stations[0]["urls"] == ["http://x/p.pls", "http://b/alive"]
        assert stats["targets_probed"] == 2
        assert stats["targets_added"] == 1

    def test_pls_with_leading_whitespace_still_yields_targets(self):
        body = b"\n  [playlist]\nFile1=http://a/one\n"
        sess = FakeSession([FakeResp(body, "audio/x-scpls", "http://x/p.pls")])
        meta = P.probe_url("http://x/p.pls", session=sess)
        assert meta["format"] == "playlist"
        assert meta["targets"] == ["http://a/one"]


class TestAdtsFalsePositiveGuards:
    def test_false_adts_inside_id3_tag_skipped(self):
        # Real-world failure (arcaderadio/rpgamers): stray 0xFF bytes in ID3
        # padding looked like ADTS AAC. The synchsafe tag size must be
        # honored so the scan reaches the real MPEG frames.
        fake = bytes.fromhex("ffe14c8043fffc")  # would parse as AAC-LC 48k stereo
        tag_payload = fake + b"\x00" * (20 - len(fake))
        size = len(tag_payload)
        synchsafe = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F,
                           (size >> 7) & 0x7F, size & 0x7F])
        body = b"ID3\x04\x00\x00" + synchsafe + tag_payload + mp3_frame() + b"\x00" * 32
        info = P.analyze_audio(body)
        assert info["codec"] == "mp3"
        assert info["bitrate"] == 128

    def test_adts_without_following_sync_rejected(self):
        # frame_length points at a byte that is neither a frame sync nor an
        # ID3 tag -> buried false positive, reject and find nothing
        body = adts_frame(frame_len=10) + b"\x00" * 3 + b"\x01" * 8
        assert P.analyze_audio(body) == {}

    def test_adts_followed_by_metadata_tag_accepted(self):
        # icecast icy-metaint interleaves ID3 tags between frames; the
        # structural check must tolerate them
        body = adts_frame(frame_len=10) + b"\x00" * 3 + b"ID3\x04\x00\x00" + b"\x00" * 8
        assert P.analyze_audio(body)["codec"] == "aac"
