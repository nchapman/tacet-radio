from datetime import datetime, timezone

import pytest

NOW = datetime(2026, 2, 10, 12, 0, 0, tzinfo=timezone.utc)


def make_station(**overrides):
    base = dict(
        stationuuid="uuid-1",
        changeuuid="change-1",
        name="Test FM",
        url="http://stream.example.com/listen",
        url_resolved="https://stream.example.com/listen",
        homepage="https://example.com",
        favicon="https://example.com/icon.png",
        tags="jazz,ambient",
        country="Germany",
        countrycode="DE",
        state="",
        language="english",
        languagecodes="eng",
        votes=10,
        codec="MP3",
        bitrate=128,
        hls=0,
        lastcheckok=1,
        lastchecktime="2026-02-10 06:00:00",
        lastcheckoktime="2026-02-10 06:00:00",
        ssl_error=0,
        clickcount=100,
        clicktrend=5,
    )
    base.update(overrides)
    return base


@pytest.fixture
def station_factory():
    return make_station


@pytest.fixture
def now():
    return NOW
