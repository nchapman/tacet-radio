import json

from tacet_radio.config import Config
from tacet_radio.pipeline import run_pipeline


class FakeClient:
    current_server = "fake.example"

    def __init__(self, stations):
        self._stations = stations

    def iter_stations(self, page_size=5000, max_stations=None):
        yield from self._stations


def test_pipeline_end_to_end(station_factory, now, tmp_path):
    good = station_factory(stationuuid="good", tags="jazz")
    dup = station_factory(
        stationuuid="dup",
        url_resolved="http://stream.example.com/listen/",
        votes=3,
        clickcount=30,
        tags="blues",
    )
    broken = station_factory(stationuuid="broken", url_resolved="https://h.example/b", lastcheckok=0)
    unpopular = station_factory(stationuuid="unpopular", url_resolved="https://h.example/u", votes=0, clickcount=1)
    raw = [good, dup, broken, unpopular]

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

    # Both artifacts written; raw snapshot keeps everything verbatim.
    written = json.loads((tmp_path / "stations.json").read_text())
    assert written == catalog
    raw_written = json.loads((tmp_path / "raw_stations.json").read_text())
    assert raw_written == raw


def test_pipeline_empty_input(now, tmp_path):
    catalog = run_pipeline(Config(output_dir=tmp_path), FakeClient([]), now=now)
    assert catalog["stats"]["stations"] == 0
    assert catalog["stations"] == []


def test_pipeline_limit_passed_through(station_factory, now, tmp_path):
    class CapturingClient(FakeClient):
        def iter_stations(self, page_size=5000, max_stations=None):
            self.max_stations = max_stations
            yield from self._stations

    client = CapturingClient([station_factory()])
    run_pipeline(Config(output_dir=tmp_path), client, max_stations=7, now=now)
    assert client.max_stations == 7
