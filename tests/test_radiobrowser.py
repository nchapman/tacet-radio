import requests
import pytest

from tacet_radio import radiobrowser
from tacet_radio.radiobrowser import MAX_LIMIT, USER_AGENT, RadioBrowserClient, discover_servers


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeSession:
    """Routes GETs through a handler(url, params) -> FakeResponse or exception."""

    def __init__(self, handler):
        self.handler = handler
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        result = self.handler(url, dict(params or {}))
        if isinstance(result, Exception):
            raise result
        return result


def make_client(handler, servers=("a.example", "b.example"), **kwargs):
    session = FakeSession(handler)
    client = RadioBrowserClient(servers=list(servers), session=session, **kwargs)
    return client, session


def station(uuid):
    return {"stationuuid": uuid, "name": f"Station {uuid}"}


def search_and_stats(stations, healthy=None):
    """Handler serving a station list plus matching /json/stats."""
    if healthy is None:
        healthy = len(stations)

    def handler(url, p):
        if url.endswith("/json/stats"):
            return FakeResponse({"stations": healthy, "stations_broken": 0})
        return FakeResponse(stations)

    return handler


class TestFetch:
    def test_single_request_full_pull(self):
        stations = [station("u1"), station("u2")]
        client, session = make_client(search_and_stats(stations))
        assert client.fetch_stations() == stations
        assert len(session.calls) == 2  # one search + one stats cross-check
        url, params = session.calls[0]
        assert url.endswith("/json/stations/search")
        assert params == {"limit": MAX_LIMIT, "hidebroken": "true"}

    def test_max_stations_skips_stats_check(self):
        client, session = make_client(lambda url, p: FakeResponse([station("u1")]))
        result = client.fetch_stations(max_stations=500)
        assert result == [station("u1")]
        assert len(session.calls) == 1
        assert session.calls[0][1]["limit"] == 500

    def test_incomplete_snapshot_fails_loudly(self):
        # Upstream reports 1000 healthy stations but the pull returned 10.
        client, _ = make_client(search_and_stats([station("u1")] * 10, healthy=1000))
        with pytest.raises(RuntimeError, match="incomplete snapshot"):
            client.fetch_stations()

    def test_small_shortfall_tolerated(self):
        # Live data shifts between the search and stats calls.
        client, _ = make_client(search_and_stats([station("u1")] * 995, healthy=1000))
        assert len(client.fetch_stations()) == 995

    def test_non_list_response_rejected(self):
        client, _ = make_client(lambda url, p: FakeResponse({"error": "bad"}))
        with pytest.raises(ValueError, match="unexpected stations response"):
            client.fetch_stations(max_stations=10)

    def test_hidebroken_can_be_disabled(self):
        client, session = make_client(lambda url, p: FakeResponse([]))
        client.fetch_stations(hidebroken=False, max_stations=10)
        assert "hidebroken" not in session.calls[0][1]

    def test_zero_max_stations_rejected(self):
        client, _ = make_client(lambda url, p: FakeResponse([]))
        with pytest.raises(ValueError, match="must be positive"):
            client.fetch_stations(max_stations=0)
        with pytest.raises(ValueError, match="must be positive"):
            client.fetch_stations(max_stations=-5)

    def test_oversized_max_stations_clamped_to_server_cap(self):
        client, session = make_client(lambda url, p: FakeResponse([]))
        client.fetch_stations(max_stations=MAX_LIMIT + 10_000)
        assert session.calls[0][1]["limit"] == MAX_LIMIT

    def test_order_and_reverse_passed(self):
        client, session = make_client(lambda url, p: FakeResponse([station("u1")]))
        client.fetch_stations(max_stations=10, order="clickcount", reverse=True)
        assert session.calls[0][1] == {
            "limit": 10,
            "hidebroken": "true",
            "order": "clickcount",
            "reverse": "true",
        }


class TestFailover:
    def test_rotates_to_next_mirror_on_error(self):
        def handler(url, p):
            if url.startswith("https://a.example"):
                return requests.ConnectionError("down")
            return FakeResponse([station("u1")])

        client, _ = make_client(handler)
        assert client.get_json("/json/stations/search") == [station("u1")]
        assert client.current_server == "b.example"

    def test_fetch_resumes_on_next_mirror(self):
        def handler(url, p):
            if url.startswith("https://a.example"):
                return requests.ConnectionError("down")
            return search_and_stats([station("u1")])(url, p)

        client, session = make_client(handler)
        assert client.fetch_stations() == [station("u1")]
        assert client.current_server == "b.example"

    def test_raises_when_all_mirrors_fail(self):
        client, _ = make_client(lambda url, p: requests.ConnectionError("down"))
        with pytest.raises(ConnectionError, match="all radio-browser mirrors failed"):
            client.get_json("/json/stations/search")

    def test_user_agent_set(self):
        _, session = make_client(lambda url, p: FakeResponse([]))
        assert session.headers["User-Agent"] == USER_AGENT


    def test_unexpected_stats_shape_raises_clearly(self):
        client, _ = make_client(
            lambda url, p: FakeResponse([{"name": "stations", "value": 1}])
        )
        with pytest.raises(RuntimeError, match="unexpected /json/stats response shape"):
            client.fetch_stations()


class TestDiscovery:
    def test_discovery_uses_reverse_dns(self, monkeypatch):
        monkeypatch.setattr(
            radiobrowser.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, ("1.2.3.4", 443))]
        )
        monkeypatch.setattr(
            radiobrowser.socket, "gethostbyaddr", lambda ip: ("de1.api.radio-browser.info", [], [ip])
        )
        assert discover_servers() == ["de1.api.radio-browser.info"]

    def test_dns_failure_falls_back(self, monkeypatch):
        def boom(*a, **k):
            raise radiobrowser.socket.gaierror("no dns")

        monkeypatch.setattr(radiobrowser.socket, "getaddrinfo", boom)
        servers = discover_servers()
        assert servers
        assert set(servers) <= set(radiobrowser.FALLBACK_SERVERS)
