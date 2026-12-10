from datetime import timedelta

from tacet_radio.filters import FilterConfig, parse_timestamp, rejection_reason


def test_good_station_passes(station_factory, now):
    assert rejection_reason(station_factory(), FilterConfig(), now=now) is None


def test_broken_station_rejected(station_factory, now):
    station = station_factory(lastcheckok=0)
    assert rejection_reason(station, FilterConfig(), now=now) == "broken"


def test_bad_url_rejected(station_factory, now):
    for url in ("", "   ", "ftp://example.com/stream", "not a url"):
        station = station_factory(url_resolved=url)
        assert rejection_reason(station, FilterConfig(), now=now) == "bad_url"


def test_blank_name_rejected(station_factory, now):
    assert rejection_reason(station_factory(name="   "), FilterConfig(), now=now) == "no_name"


def test_stale_check_rejected(station_factory, now):
    old = (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S")
    station = station_factory(lastcheckoktime=old, lastchecktime=old)
    assert rejection_reason(station, FilterConfig(), now=now) == "stale_check"


def test_week_old_check_passes_default_window(station_factory, now):
    # Upstream's check cycle runs ~7-10 days; an 8-day-old check is healthy.
    recent = (now - timedelta(days=8)).strftime("%Y-%m-%d %H:%M:%S")
    station = station_factory(lastcheckoktime=recent, lastchecktime=recent)
    assert rejection_reason(station, FilterConfig(), now=now) is None


def test_missing_timestamps_rejected(station_factory, now):
    station = station_factory(lastcheckoktime="", lastchecktime="")
    assert rejection_reason(station, FilterConfig(), now=now) == "stale_check"


def test_falls_back_to_lastchecktime(station_factory, now):
    station = station_factory(lastcheckoktime="")
    assert rejection_reason(station, FilterConfig(), now=now) is None


def test_age_check_can_be_disabled(station_factory, now):
    old = (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    station = station_factory(lastcheckoktime=old, lastchecktime=old)
    cfg = FilterConfig(max_check_age_days=0)
    assert rejection_reason(station, cfg, now=now) is None


def test_popularity_any_mode(station_factory, now):
    cfg = FilterConfig(min_votes=3, min_clickcount=50, popularity_match="any")
    assert rejection_reason(station_factory(votes=0, clickcount=100), cfg, now=now) is None
    assert rejection_reason(station_factory(votes=3, clickcount=0), cfg, now=now) is None
    assert rejection_reason(station_factory(votes=2, clickcount=49), cfg, now=now) == "unpopular"


def test_popularity_all_mode(station_factory, now):
    cfg = FilterConfig(min_votes=3, min_clickcount=50, popularity_match="all")
    assert rejection_reason(station_factory(votes=3, clickcount=50), cfg, now=now) is None
    assert rejection_reason(station_factory(votes=10, clickcount=0), cfg, now=now) == "unpopular"


def test_votes_alone_do_not_pass_by_default(station_factory, now):
    # Upstream votes are farmed; the default gate is reported plays only.
    station = station_factory(votes=100000, clickcount=0)
    assert rejection_reason(station, FilterConfig(), now=now) == "unpopular"


def test_both_gates_disabled_skips_popularity(station_factory, now):
    cfg = FilterConfig(min_votes=0, min_clickcount=0)
    station = station_factory(votes=0, clickcount=0)
    assert rejection_reason(station, cfg, now=now) is None


def test_unknown_bitrate_is_not_rejected(station_factory, now):
    station = station_factory(bitrate=0, codec="")
    assert rejection_reason(station, FilterConfig(), now=now) is None


def test_malformed_numbers_treated_as_zero(station_factory, now):
    station = station_factory(votes="abc", clickcount=None)
    assert rejection_reason(station, FilterConfig(), now=now) == "unpopular"


def test_parse_timestamp():
    assert parse_timestamp("2026-02-10 06:00:00").year == 2026
    assert parse_timestamp("") is None
    assert parse_timestamp(None) is None
    assert parse_timestamp("garbage") is None
