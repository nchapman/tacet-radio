from tacet_radio.catalog import build_catalog


def seeds(stations, generated_at="2026-01-01T00:00:00+00:00"):
    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "sources": [
            {"name": "a/repo", "repo": "https://github.com/a/repo", "license": "CC0",
             "commit": "abc123", "branch": "main", "retrieved_at": "x", "nominations": 2}
        ],
        "stats": {},
        "stations": stations,
    }


def station(name="KCRW", urls=("http://kcrw/stream",), **extra):
    base = {
        "name": name,
        "homepage": "https://kcrw.com",
        "genre": "Eclectic",
        "urls": list(urls),
        "demoted": False,
        "sources": [],
        "upstream": None,
        "artwork": None,
    }
    base.update(extra)
    return base


UPSTREAM = {
    "confidence": "exact",
    "score": 1.0,
    "station": {
        "stationuuid": "uuid-1",
        "name": "KCRW Live",
        "codec": "AAC",
        "bitrate": 256,
        "country": "United States",
        "language": "english",
        "lastcheckok": True,
        "lastchecktime_iso8601": "2026-01-01T00:00:00Z",
        "url_resolved": "http://kcrw/stream",
        "favicon": "",
    },
}


class TestBuildCatalog:
    def test_shape_and_upstream_projection(self):
        cat = build_catalog(seeds([station(upstream=UPSTREAM, artwork={"url": "https://art/x.png", "source": "homepage-og"})]))
        assert cat["schema_version"] == 3
        assert cat["station_count"] == 1
        s = cat["stations"][0]
        assert s["id"] == "kcrw"
        assert s["artwork"] == "https://art/x.png"
        assert s["streams"] == []  # unprobed working file carries no stream metadata
        assert s["radiobrowser"] == {
            "stationuuid": "uuid-1",
            "codec": "AAC",
            "bitrate": 256,
            "country": "United States",
            "language": "english",
            "lastcheckok": True,
            "lastchecktime": "2026-01-01T00:00:00Z",
        }
        assert s["urls"] == ["http://kcrw/stream"]

    def test_demoted_excluded(self):
        cat = build_catalog(seeds([station(name="Junk", demoted=True), station(name="Good")]))
        assert [s["name"] for s in cat["stations"]] == ["Good"]
        assert cat["station_count"] == 1

    def test_seed_only_station_kept_without_upstream(self):
        cat = build_catalog(seeds([station(name="Some Station")]))
        s = cat["stations"][0]
        assert s["radiobrowser"] is None
        assert s["urls"] == ["http://kcrw/stream"]

    def test_weak_candidate_not_projected(self):
        s = station(name="NTS 1 London", upstream_candidate={"confidence": "weak", "station": {"stationuuid": "wrong"}})
        cat = build_catalog(seeds([s]))
        assert cat["stations"][0]["radiobrowser"] is None

    def test_ids_unique_and_stable(self):
        cat = build_catalog(seeds([station(name="FIP"), station(name="FIP")]))
        ids = [s["id"] for s in cat["stations"]]
        assert ids == ["fip", "fip-2"]
        again = build_catalog(seeds([station(name="FIP"), station(name="FIP")]))
        assert [s["id"] for s in again["stations"]] == ids

    def test_suffix_collision_with_literal_number_name(self):
        cat = build_catalog(seeds([station(name="FIP"), station(name="FIP"), station(name="FIP 2")]))
        ids = [s["id"] for s in cat["stations"]]
        assert ids == ["fip", "fip-2", "fip-2-2"]
        assert len(set(ids)) == 3

    def test_accented_name_slugs(self):
        cat = build_catalog(seeds([station(name="Ábaco Libros y Café")]))
        assert cat["stations"][0]["id"] == "abaco-libros-y-cafe"

    def test_attribution_trimmed(self):
        cat = build_catalog(seeds([]))
        assert cat["sources"] == [
            {"name": "a/repo", "repo": "https://github.com/a/repo", "license": "CC0", "commit": "abc123"}
        ]


class TestStreamProjection:
    def test_streams_projected_per_url(self):
        s = station(
            streams=[
                {"url": "http://kcrw/stream", "format": "audio", "content_type": "audio/mpeg"},
                {"url": "http://kcrw/hls", "format": "hls", "content_type": None},
            ],
            urls=["http://kcrw/stream", "http://kcrw/hls"],
        )
        cat = build_catalog(seeds([s]))
        assert cat["stations"][0]["streams"] == [
            {"url": "http://kcrw/stream", "format": "audio", "content_type": "audio/mpeg"},
            {"url": "http://kcrw/hls", "format": "hls", "content_type": None},
        ]

    def test_optional_audio_metadata_projected_when_known(self):
        s = station(
            streams=[
                {
                    "url": "http://fip/mp3",
                    "format": "audio",
                    "content_type": "audio/mpeg",
                    "codec": "mp3",
                    "bitrate": 128,
                    "bitrate_source": "icy-br",
                    "sample_rate": 44100,
                    "channels": 2,
                    "targets": ["http://leftover/internal"],  # internal-only key
                },
                {
                    "url": "http://bbc/hls",
                    "format": "hls",
                    "content_type": None,
                    "renditions": [{"bandwidth_kbps": 320, "codecs": "mp4a.40.2", "url": "http://bbc/hi.m3u8"}],
                },
            ],
            urls=["http://fip/mp3", "http://bbc/hls"],
        )
        cat = build_catalog(seeds([s]))
        assert cat["stations"][0]["streams"] == [
            {
                "url": "http://fip/mp3",
                "format": "audio",
                "content_type": "audio/mpeg",
                "codec": "mp3",
                "bitrate": 128,
                "bitrate_source": "icy-br",
                "sample_rate": 44100,
                "channels": 2,
            },
            {
                "url": "http://bbc/hls",
                "format": "hls",
                "content_type": None,
                "renditions": [{"bandwidth_kbps": 320, "codecs": "mp4a.40.2", "url": "http://bbc/hi.m3u8"}],
            },
        ]

    def test_unknown_metadata_fields_left_unset(self):
        s = station(
            streams=[{"url": "http://x/s", "format": "audio", "content_type": None, "codec": None}],
            urls=["http://x/s"],
        )
        cat = build_catalog(seeds([s]))
        assert cat["stations"][0]["streams"] == [
            {"url": "http://x/s", "format": "audio", "content_type": None}
        ]


class TestExclusions:
    def test_explicit_exclude(self):
        cat = build_catalog(
            seeds([station(name="Spam Radio"), station(name="Good Radio")]),
            exclude=("Spam Radio",),
        )
        assert [s["name"] for s in cat["stations"]] == ["Good Radio"]

    def test_exclude_case_insensitive(self):
        cat = build_catalog(seeds([station(name="Spam Radio")]), exclude=("spam radio",))
        assert cat["station_count"] == 0
