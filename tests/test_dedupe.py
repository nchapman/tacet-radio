from tacet_radio.dedupe import dedupe, merge_tags, normalize_url


class TestNormalizeUrl:
    def test_http_and_https_are_one_station(self):
        assert normalize_url("http://h.example/stream") == normalize_url("https://h.example/stream")

    def test_default_ports_stripped(self):
        assert normalize_url("http://h.example:80/stream") == normalize_url("https://h.example/stream")
        assert normalize_url("https://h.example:443/stream") == normalize_url("https://h.example/stream")

    def test_non_default_port_kept(self):
        assert normalize_url("http://h.example:8000/stream") != normalize_url("http://h.example/stream")

    def test_trailing_slash_and_host_case(self):
        assert normalize_url("https://H.Example/stream/") == normalize_url("https://h.example/stream")

    def test_query_kept_fragment_dropped(self):
        assert normalize_url("https://h.example/s?token=abc#frag") == "h.example/s?token=abc"
        assert normalize_url("https://h.example/s?a=1") != normalize_url("https://h.example/s?a=2")

    def test_unusable_urls(self):
        assert normalize_url("") is None
        assert normalize_url("garbage") is None
        assert normalize_url("http://") is None

    def test_invalid_ports_are_unusable_not_fatal(self):
        assert normalize_url("http://h.example:99999/s") is None
        assert normalize_url("http://h.example:abc/s") is None


class TestDedupe:
    def test_merges_same_stream_prefers_https_and_popularity(self, station_factory):
        https = station_factory(stationuuid="u-https", votes=5, clickcount=10)
        http = station_factory(
            stationuuid="u-http",
            url_resolved="http://stream.example.com/listen/",
            votes=50,
            clickcount=1000,
        )
        kept, merged = dedupe([http, https])
        assert merged == 1
        assert len(kept) == 1
        # https wins even though the http copy is more popular
        assert kept[0]["stationuuid"] == "u-https"
        assert kept[0]["alias_stationuuids"] == ["u-http"]
        # winner keeps its own upstream values, not aggregates
        assert kept[0]["clickcount"] == 10

    def test_clean_http_beats_broken_https(self, station_factory):
        broken_https = station_factory(stationuuid="bad-cert", ssl_error=1)
        clean_http = station_factory(
            stationuuid="clean",
            url_resolved="http://stream.example.com/listen",
            ssl_error=0,
        )
        kept, _ = dedupe([broken_https, clean_http])
        assert kept[0]["stationuuid"] == "clean"

    def test_tags_unioned_across_aliases(self, station_factory):
        a = station_factory(stationuuid="a", tags="jazz,ambient")
        b = station_factory(
            stationuuid="b",
            url_resolved="http://stream.example.com/listen",
            tags="Jazz, chillout",
        )
        kept, _ = dedupe([a, b])
        assert kept[0]["tags"] == ["jazz", "ambient", "chillout"]

    def test_same_brand_different_streams_stay_separate(self, station_factory):
        main = station_factory(stationuuid="main", name="Paradise", url_resolved="https://h.example/main")
        mellow = station_factory(stationuuid="mellow", name="Paradise", url_resolved="https://h.example/mellow")
        kept, merged = dedupe([main, mellow])
        assert merged == 0
        assert len(kept) == 2

    def test_unusable_url_passes_through(self, station_factory):
        station = station_factory(url_resolved="")
        kept, merged = dedupe([station])
        assert merged == 0
        assert kept[0]["stationuuid"] == station["stationuuid"]
        assert kept[0]["alias_stationuuids"] == []

    def test_invalid_port_station_passes_through(self, station_factory):
        station = station_factory(url_resolved="http://h.example:99999/s")
        kept, merged = dedupe([station])
        assert merged == 0
        assert kept[0]["stationuuid"] == station["stationuuid"]

    def test_malformed_clickcount_does_not_crash_sort(self, station_factory):
        bad = station_factory(stationuuid="bad", url_resolved="https://h.example/a", clickcount="abc")
        good = station_factory(stationuuid="good", url_resolved="https://h.example/b", clickcount=5)
        kept, _ = dedupe([bad, good])
        assert [s["stationuuid"] for s in kept] == ["good", "bad"]

    def test_output_sorted_by_popularity(self, station_factory):
        low = station_factory(stationuuid="low", url_resolved="https://h.example/a", clickcount=10)
        high = station_factory(stationuuid="high", url_resolved="https://h.example/b", clickcount=900)
        kept, _ = dedupe([low, high])
        assert [s["stationuuid"] for s in kept] == ["high", "low"]

    def test_no_aliases_when_unique(self, station_factory):
        kept, merged = dedupe([station_factory()])
        assert merged == 0
        assert kept[0]["alias_stationuuids"] == []


def test_merge_tags_empty():
    assert merge_tags([{"tags": ""}, {}]) == []
