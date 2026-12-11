from tacet_radio.seeds import (
    SeedSource,
    collect_nominations,
    homepage_host,
    merge_nominations,
    parse_m3u,
)


class TestParseM3u:
    def test_single_entry(self):
        entries = parse_m3u("#EXTM3U\n#EXTINF:-1, NTS 1 London\nhttp://stream.example/nts\n")
        assert len(entries) == 1
        assert entries[0].title == "NTS 1 London"
        assert entries[0].urls == ["http://stream.example/nts"]

    def test_multiple_blocks_each_a_station(self):
        text = (
            "#EXTM3U\n"
            "#EXTINF:-1,FIP\nhttp://a/fip\n\n"
            "#EXTINF:-1,FIP Jazz\nhttp://a/fipjazz\nhttp://b/fipjazz\n"
        )
        entries = parse_m3u(text)
        assert [e.title for e in entries] == ["FIP", "FIP Jazz"]
        assert entries[1].urls == ["http://a/fipjazz", "http://b/fipjazz"]

    def test_homepage_comment_attaches_to_next_entry(self):
        text = "# Homepage: https://somafm.com\n#EXTINF:-1,Groove Salad\nhttp://a/gs\n"
        assert parse_m3u(text)[0].homepage == "https://somafm.com"

    def test_group_and_extgenre(self):
        text = "# Group: Jazz & Blues\n#EXTINF:-1,A\nhttp://a\n#EXTGENRE: ambient\n#EXTINF:-1,B\nhttp://b\n"
        entries = parse_m3u(text)
        assert entries[0].genre == "Jazz & Blues"
        assert entries[1].genre == "ambient"

    def test_default_genre(self):
        entries = parse_m3u("#EXTINF:-1,A\nhttp://a\n", default_genre="Electronic")
        assert entries[0].genre == "Electronic"

    def test_bom_crlf_and_junk(self):
        text = "\ufeff#EXTM3U\r\n#EXTINF:-1,Ábaco\r\nhttp://radio.example:8638/,\r\n\r\n"
        entries = parse_m3u(text)
        assert entries[0].title == "Ábaco"
        assert entries[0].urls == ["http://radio.example:8638/"]

    def test_entries_without_urls_dropped(self):
        assert parse_m3u("#EXTINF:-1,Ghost\n# just a comment\n") == []

    def test_non_http_lines_ignored(self):
        entries = parse_m3u("#EXTINF:-1,A\nftp://x/y\nhttp://ok/stream\n")
        assert entries[0].urls == ["http://ok/stream"]


def _source(layout):
    return SeedSource(name="test", repo="https://example.com", layout=layout)


class TestCollect:
    def test_per_station_layout_with_demoted(self, tmp_path):
        (tmp_path / "NTS1.m3u").write_text("#EXTINF:-1,NTS 1\nhttp://a/nts1\n")
        demoted = tmp_path / "DEMOTED"
        demoted.mkdir()
        (demoted / "OldStation.m3u").write_text("#EXTINF:-1,Old Station\nhttp://a/old\n")
        noms = collect_nominations(_source("per-station"), tmp_path)
        assert len(noms) == 2
        active = next(n for n in noms if n["name"] == "NTS 1")
        old = next(n for n in noms if n["name"] == "Old Station")
        assert active["demoted"] is False
        assert old["demoted"] is True
        assert old["sources"][0]["file"] == "DEMOTED/OldStation.m3u"

    def test_per_station_fallback_name_from_filename(self, tmp_path):
        (tmp_path / "Some-Station.m3u").write_text("#EXTINF:-1,\nhttp://a/s\n")
        noms = collect_nominations(_source("per-station"), tmp_path)
        assert noms[0]["name"] == "Some Station"

    def test_by_genre_layout_skips_all_stations(self, tmp_path):
        playlists = tmp_path / "playlists"
        playlists.mkdir()
        (playlists / "jazz-blues.m3u").write_text(
            "# Homepage: https://a.com\n#EXTINF:-1,A\nhttp://a/s\n"
        )
        (playlists / "all-stations.m3u").write_text("#EXTINF:-1,A\nhttp://a/s\n")
        noms = collect_nominations(_source("by-genre"), tmp_path)
        assert len(noms) == 1
        assert noms[0]["genre"] == "Jazz Blues"
        assert noms[0]["homepage"] == "https://a.com"


class TestMerge:
    def test_name_variants_merge(self):
        a = {"name": "SomaFM - Groove Salad", "homepage": None, "genre": None,
             "urls": ["http://a/gs"], "demoted": False, "sources": [{"source": "x", "file": "a"}]}
        b = {"name": "SomaFM Groove Salad", "homepage": "https://somafm.com", "genre": "Ambient",
             "urls": ["http://b/gs"], "demoted": False, "sources": [{"source": "y", "file": "b"}]}
        merged = merge_nominations([a, b])
        assert len(merged) == 1
        assert merged[0]["urls"] == ["http://a/gs", "http://b/gs"]
        assert merged[0]["homepage"] == "https://somafm.com"
        assert merged[0]["genre"] == "Ambient"
        assert len(merged[0]["sources"]) == 2

    def test_shared_url_merges_different_names(self):
        a = {"name": "Nightwave Plaza", "homepage": None, "genre": None,
             "urls": ["https://plaza.one/stream"], "demoted": False, "sources": []}
        b = {"name": "Nightwave Plaza OPUS", "homepage": None, "genre": None,
             "urls": ["http://plaza.one/stream/"], "demoted": False, "sources": []}
        assert len(merge_nominations([a, b])) == 1

    def test_different_stations_stay_separate(self):
        a = {"name": "FIP", "homepage": None, "genre": None,
             "urls": ["http://a/fip"], "demoted": False, "sources": []}
        b = {"name": "FIP Jazz", "homepage": None, "genre": None,
             "urls": ["http://a/fipjazz"], "demoted": False, "sources": []}
        assert len(merge_nominations([a, b])) == 2

    def test_demoted_only_when_all_sources_demote(self):
        a = {"name": "X", "homepage": None, "genre": None,
             "urls": ["http://a/x"], "demoted": True, "sources": []}
        b = {"name": "X", "homepage": None, "genre": None,
             "urls": ["http://a/x"], "demoted": False, "sources": []}
        assert merge_nominations([a, b])[0]["demoted"] is False
        assert merge_nominations([a, dict(a)])[0]["demoted"] is True


def test_homepage_host():
    assert homepage_host("https://www.somafm.com/x") == "somafm.com"
    assert homepage_host(None) is None
    assert homepage_host("not a url") is None


def test_build_seeds_end_to_end(tmp_path, monkeypatch):
    from dataclasses import replace

    from tacet_radio import seeds as seeds_mod
    from tacet_radio.config import Config

    repo_a = tmp_path / "repo_a"
    repo_a.mkdir()
    (repo_a / "NTS1.m3u").write_text("#EXTINF:-1,NTS 1 London\nhttp://stream-relay.ntslive.net/stream\n")
    repo_b = tmp_path / "repo_b"
    (repo_b / "playlists").mkdir(parents=True)
    (repo_b / "playlists" / "electronic.m3u").write_text(
        "# Homepage: https://nts.live\n#EXTINF:-1,NTS Radio 1\nhttp://stream-relay.ntslive.net/stream\n"
    )
    sources = (
        SeedSource(name="a", repo="https://example.com/a", layout="per-station"),
        SeedSource(name="b", repo="https://example.com/b", layout="by-genre"),
    )
    dirs = {"a": repo_a, "b": repo_b}
    monkeypatch.setattr(
        seeds_mod, "download_source", lambda source, cache: (dirs[source.name], "deadbeef")
    )

    class FakeClient:
        def get_json(self, path, params=None):
            return [{
                "name": "NTS Radio 1",
                "url_resolved": "http://stream-relay.ntslive.net/stream",
                "favicon": "https://nts.live/icon.png",
            }]

    cfg = replace(Config(output_dir=tmp_path / "out"), seed_sources=sources)
    catalog = seeds_mod.build_seeds(cfg, FakeClient(), fetch_artwork=False)

    assert catalog["stats"]["nominations"] == 2
    assert catalog["stats"]["merged_away"] == 1  # shared stream URL
    assert catalog["stats"]["stations"] == 1
    assert catalog["stats"]["resolved"]["exact"] == 1
    station = catalog["stations"][0]
    assert station["homepage"] == "https://nts.live"
    assert station["upstream"]["station"]["name"] == "NTS Radio 1"
    assert station["artwork"] == {"url": "https://nts.live/icon.png", "source": "upstream-favicon"}
    assert catalog["stats"]["with_artwork"] == 1
    assert len(station["sources"]) == 2
    assert (tmp_path / "out" / "seeds.json").exists()
    assert catalog["sources"][0]["commit"] == "deadbeef"


def test_weak_match_kept_as_candidate_not_attached(tmp_path, monkeypatch):
    from dataclasses import replace

    from tacet_radio import seeds as seeds_mod
    from tacet_radio.config import Config

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "A.m3u").write_text("#EXTINF:-1,NTS 1 London\nhttp://other/nts\n")
    source = SeedSource(name="a", repo="https://example.com/a", layout="per-station")
    monkeypatch.setattr(seeds_mod, "download_source", lambda s, cache: (repo, "c0ffee"))

    class FakeClient:
        def get_json(self, path, params=None):
            # first call is the byurl lookup (no hit), then the name search
            return [] if path.startswith("/json/stations/byurl/") else [
                {"name": "NTS Radio 1", "url_resolved": "http://upstream/nts1", "favicon": ""}
            ]

    cfg = replace(Config(output_dir=tmp_path / "out"), seed_sources=(source,))
    catalog = seeds_mod.build_seeds(cfg, FakeClient())

    station = catalog["stations"][0]
    assert station["upstream"] is None  # wrong identity must not attach
    assert station["upstream_candidate"]["confidence"] == "weak"
    assert catalog["stats"]["weak_candidates"] == 1
    assert catalog["stats"]["resolved"] == {"exact": 0, "strong": 0}
    assert station["artwork"] is None


def test_artwork_prefers_homepage_og_over_favicon(tmp_path, monkeypatch):
    from dataclasses import replace

    from tacet_radio import artwork as artwork_mod
    from tacet_radio import seeds as seeds_mod
    from tacet_radio.config import Config

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "A.m3u").write_text(
        "# Homepage: https://station.example\n#EXTINF:-1,Station A\nhttp://a/stream\n"
    )
    source = SeedSource(name="a", repo="https://example.com/a", layout="per-station")
    monkeypatch.setattr(seeds_mod, "download_source", lambda s, cache: (repo, "c0ffee"))
    monkeypatch.setattr(
        artwork_mod,
        "fetch_homepage_image",
        lambda homepage, timeout=15.0: ("https://cdn.example/hero.png", "homepage-og"),
    )

    class FakeClient:
        def get_json(self, path, params=None):
            return [{"name": "Station A", "url_resolved": "http://a/stream", "favicon": "https://x/icon.png"}]

    cfg = replace(Config(output_dir=tmp_path / "out"), seed_sources=(source,))
    catalog = seeds_mod.build_seeds(cfg, FakeClient())
    station = catalog["stations"][0]
    assert station["artwork"] == {"url": "https://cdn.example/hero.png", "source": "homepage-og"}
    assert catalog["stats"]["artwork_sources"] == {"homepage-og": 1}


def test_artwork_falls_back_to_favicon_when_fetch_fails(tmp_path, monkeypatch):
    from dataclasses import replace

    from tacet_radio import artwork as artwork_mod
    from tacet_radio import seeds as seeds_mod
    from tacet_radio.config import Config

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "A.m3u").write_text(
        "# Homepage: https://station.example\n#EXTINF:-1,Station A\nhttp://a/stream\n"
    )
    source = SeedSource(name="a", repo="https://example.com/a", layout="per-station")
    monkeypatch.setattr(seeds_mod, "download_source", lambda s, cache: (repo, "c0ffee"))
    monkeypatch.setattr(artwork_mod, "fetch_homepage_image", lambda homepage, timeout=15.0: None)

    class FakeClient:
        def get_json(self, path, params=None):
            return [{"name": "Station A", "url_resolved": "http://a/stream", "favicon": "https://x/icon.png"}]

    cfg = replace(Config(output_dir=tmp_path / "out"), seed_sources=(source,))
    catalog = seeds_mod.build_seeds(cfg, FakeClient())
    station = catalog["stations"][0]
    assert station["artwork"] == {"url": "https://x/icon.png", "source": "upstream-favicon"}


def test_build_seeds_tolerates_resolve_errors(tmp_path, monkeypatch):
    from dataclasses import replace

    from tacet_radio import seeds as seeds_mod
    from tacet_radio.config import Config

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "A.m3u").write_text("#EXTINF:-1,Station A\nhttp://a/stream\n")
    (repo / "B.m3u").write_text("#EXTINF:-1,Station B\nhttp://b/stream\n")
    source = SeedSource(name="a", repo="https://example.com/a", layout="per-station")
    monkeypatch.setattr(seeds_mod, "download_source", lambda s, cache: (repo, "c0ffee"))

    class FlakyClient:
        def get_json(self, path, params=None):
            if path.startswith("/json/stations/byurl/"):
                return []  # byurl misses; name search below handles identity
            if params.get("name") == "Station A":
                raise ConnectionError("all radio-browser mirrors failed: 502")
            return [{"name": "Station B", "url_resolved": "http://b/stream"}]

    cfg = replace(Config(output_dir=tmp_path / "out"), seed_sources=(source,))
    catalog = seeds_mod.build_seeds(cfg, FlakyClient())

    assert catalog["stats"]["stations"] == 2
    assert catalog["stats"]["resolve_errors"] == 1
    assert catalog["stats"]["resolved"]["exact"] == 1
    failed = next(s for s in catalog["stations"] if s["name"] == "Station A")
    assert failed["upstream"] is None
    assert "resolve_error" in failed
