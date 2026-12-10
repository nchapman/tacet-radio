import json

import pytest

from tacet_radio.config import Config
from tacet_radio.filters import FilterConfig
from tacet_radio.pipeline import run_pipeline


class FakeClient:
    current_server = "fake.example"

    def __init__(self, stations):
        self._stations = stations
        self.calls = []

    def fetch_stations(self, max_stations=None, order=None, reverse=False):
        self.calls.append({"max_stations": max_stations, "order": order, "reverse": reverse})
        return list(self._stations)


class ScriptedClient(FakeClient):
    """Returns a scripted response per call, to exercise the fetch strategy."""

    def __init__(self, responses):
        super().__init__([])
        self.responses = list(responses)

    def fetch_stations(self, max_stations=None, order=None, reverse=False):
        self.calls.append({"max_stations": max_stations, "order": order, "reverse": reverse})
        return self.responses.pop(0)


def test_pipeline_end_to_end(station_factory, now, tmp_path):
    good = station_factory(stationuuid="good", tags="jazz", clickcount=50)
    dup = station_factory(
        stationuuid="dup",
        url_resolved="http://stream.example.com/listen/",
        votes=3,
        clickcount=29,
        tags="blues",
    )
    broken = station_factory(stationuuid="broken", url_resolved="https://h.example/b", lastcheckok=0)
    unpopular = station_factory(stationuuid="unpopular", url_resolved="https://h.example/u", votes=0, clickcount=1)
    # Interleaved order on purpose: the guard only requires tail <= head.
    raw = [dup, good, broken, unpopular]

    cfg = Config(output_dir=tmp_path)
    catalog = run_pipeline(cfg, FakeClient(raw), now=now)

    assert catalog["stats"] == {
        "fetched": 4,
        "rejected": {"broken": 1, "unpopular": 1},
        "duplicates_merged": 1,
        "stations": 1,
    }
    assert catalog["source"]["server"] == "fake.example"

    station = catalog["stations"][0]
    assert station["stationuuid"] == "good"
    assert station["alias_stationuuids"] == ["dup"]
    assert station["tags"] == ["jazz", "blues"]
    assert station["languagecodes"] == ["eng"]
    assert station["hls"] is False
    assert station["bitrate"] == 128
    # coords ship when present, null when not
    assert station["geo_lat"] is None
    assert station["geo_long"] is None

    # Both artifacts written; raw snapshot keeps everything verbatim.
    written = json.loads((tmp_path / "stations.json").read_text())
    assert written == catalog
    raw_written = json.loads((tmp_path / "raw_stations.json").read_text())
    assert raw_written == raw


def test_geo_coords_ship_when_present(station_factory, now, tmp_path):
    station = station_factory(geo_lat=40.75, geo_long=-73.97)
    catalog = run_pipeline(Config(output_dir=tmp_path), FakeClient([station]), now=now)
    kept = catalog["stations"][0]
    assert kept["geo_lat"] == 40.75
    assert kept["geo_long"] == -73.97


def test_pipeline_empty_input(now, tmp_path):
    catalog = run_pipeline(Config(output_dir=tmp_path), FakeClient([]), now=now)
    assert catalog["stats"]["stations"] == 0
    assert catalog["stations"] == []


def test_pipeline_limit_passed_through(station_factory, now, tmp_path):
    client = FakeClient([station_factory()])
    run_pipeline(Config(output_dir=tmp_path), client, max_stations=7, now=now)
    assert client.calls == [{"max_stations": 7, "order": "clickcount", "reverse": True}]


def _rows(factory, clicks):  # descending clickcounts, like a real ordered pull
    return [
        factory(stationuuid=f"u{i}", url_resolved=f"https://h.example/{i}", clickcount=c)
        for i, c in enumerate(clicks)
    ]


class TestFetchStrategy:
    def test_clicks_gate_pulls_top_ordered_once(self, station_factory, now, tmp_path):
        client = ScriptedClient([_rows(station_factory, [30, 10])])
        run_pipeline(Config(output_dir=tmp_path), client, now=now)
        assert client.calls == [{"max_stations": 5000, "order": "clickcount", "reverse": True}]

    def test_tail_above_gate_widens_limit(self, station_factory, now, tmp_path):
        client = ScriptedClient([
            _rows(station_factory, [30, 30]),  # tail still >= 25
            _rows(station_factory, [30, 10]),
        ])
        run_pipeline(Config(output_dir=tmp_path), client, now=now)
        assert [c["max_stations"] for c in client.calls] == [5000, 10000]

    def test_ignored_order_key_fails_loudly(self, station_factory, now, tmp_path):
        # A mirror that ignores order=clickcount would otherwise pass the
        # boundary guard on an arbitrary tail row and truncate the catalog.
        unordered = [
            station_factory(stationuuid="low", url_resolved="https://h.example/a", clickcount=5),
            station_factory(stationuuid="mid", url_resolved="https://h.example/m", clickcount=40),
            station_factory(stationuuid="high", url_resolved="https://h.example/b", clickcount=5000),
        ]
        client = ScriptedClient([unordered])
        with pytest.raises(RuntimeError, match="ignored order=clickcount"):
            run_pipeline(Config(output_dir=tmp_path), client, now=now)

    def test_gate_boundary_tail_exactly_at_threshold_widens(self, station_factory, now, tmp_path):
        # Tail == min_clickcount (25) passes the filter, so it must widen.
        client = ScriptedClient([
            _rows(station_factory, [30, 25]),
            _rows(station_factory, [30, 10]),
        ])
        run_pipeline(Config(output_dir=tmp_path), client, now=now)
        assert [c["max_stations"] for c in client.calls] == [5000, 10000]

    def test_votes_gate_forces_full_pull(self, station_factory, now, tmp_path):
        cfg = Config(output_dir=tmp_path, filters=FilterConfig(min_votes=5))
        client = ScriptedClient([_rows(station_factory, [30, 10])])
        run_pipeline(cfg, client, now=now)
        assert client.calls == [{"max_stations": None, "order": None, "reverse": False}]

    def test_gate_spanning_whole_table_falls_back_to_full_pull(self, station_factory, now, tmp_path):
        hot = _rows(station_factory, [30, 30])
        client = ScriptedClient([hot] * 6 + [_rows(station_factory, [30, 10])])
        run_pipeline(Config(output_dir=tmp_path), client, now=now)
        assert [c["max_stations"] for c in client.calls] == [5000, 10000, 20000, 40000, 80000, 100000, None]
        assert client.calls[-1]["order"] is None
