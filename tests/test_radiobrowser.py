import requests
import pytest

from tacet_radio import radiobrowser
from tacet_radio.radiobrowser import USER_AGENT, RadioBrowserClient, discover_servers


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
    client = RadioBrowserClient(servers=list(servers), session=session, page_pause=0, **kwargs)
    return client, session


def station(uuid):
    return {"stationuuid": uuid, "name": f"Station {uuid}"}


class TestPagination:
    def test_walks_pages_until_short_page(self):
        pages = {
            0: [station("u1"), station("u2")],
            2: [station("u3")],
        }
        client, session = make_client(lambda url, p: FakeResponse(pages.get(p["offset"], [])))
        result = list(client.iter_stations(page_size=2))
        assert [s["stationuuid"] for s in result] == ["u1", "u2", "u3"]
        assert all(p["order"] == "stationuuid" for _, p in session.calls)
        assert all(p["hidebroken"] == "true" for _, p in session.calls)

    def test_empty_page_stops(self):
        client, _ = make_client(lambda url, p: FakeResponse([]))
        assert list(client.iter_stations()) == []

    def test_max_stations_cap(self):
        pages = {0: [station("u1"), station("u2")], 2: [station("u3"), station("u4")]}
        client, _ = make_client(lambda url, p: FakeResponse(pages.get(p["offset"], [])))
        result = list(client.iter_stations(page_size=2, max_stations=3))
        assert len(result) == 3

    def test_overlapping_uuids_skipped(self):
        pages = {0: [station("u1"), station("u2")], 2: [station("u2"), station("u3")]}
        client, _ = make_client(lambda url, p: FakeResponse(pages.get(p["offset"], [])))
        result = list(client.iter_stations(page_size=2))
        assert [s["stationuuid"] for s in result] == ["u1", "u2", "u3"]

    def test_stalled_pagination_stops(self):
        # A server that ignores offset must not loop forever.
        client, _ = make_client(lambda url, p: FakeResponse([station("u1"), station("u2")]))
        result = list(client.iter_stations(page_size=2))
        assert len(result) == 2

    def test_mirror_clamping_limit_does_not_truncate(self):
        # A mirror that caps responses below the requested limit must still
        # be walked to the end, not mistaken for a final short page.
        rows = [station(f"u{i}") for i in range(5)]

        def handler(url, p):
            offset = p["offset"]
            return FakeResponse(rows[offset : offset + 2])  # caps at 2, limit asked 5

        client, _ = make_client(handler)
        result = list(client.iter_stations(page_size=5))
        assert [s["stationuuid"] for s in result] == ["u0", "u1", "u2", "u3", "u4"]

    def test_failover_mid_pagination_resumes_at_offset(self):
        def handler(url, p):
            if url.startswith("https://a.example"):
                if p["offset"] == 0:
                    return FakeResponse([station("u1"), station("u2")])
                return requests.ConnectionError("a died mid-run")
            return FakeResponse([station("u3")] if p["offset"] == 2 else [])

        client, session = make_client(handler)
        result = list(client.iter_stations(page_size=2))
        assert [s["stationuuid"] for s in result] == ["u1", "u2", "u3"]
        b_calls = [(u, p) for u, p in session.calls if u.startswith("https://b.example")]
        assert b_calls[0][1]["offset"] == 2


class TestFailover:
    def test_rotates_to_next_mirror_on_error(self):
        def handler(url, p):
            if url.startswith("https://a.example"):
                return requests.ConnectionError("down")
            return FakeResponse([station("u1")])

        client, _ = make_client(handler)
        assert client.get_json("/json/stations/search") == [station("u1")]
        assert client.current_server == "b.example"

    def test_raises_when_all_mirrors_fail(self):
        client, _ = make_client(lambda url, p: requests.ConnectionError("down"))
        with pytest.raises(ConnectionError, match="all radio-browser mirrors failed"):
            client.get_json("/json/stations/search")

    def test_user_agent_set(self):
        _, session = make_client(lambda url, p: FakeResponse([]))
        assert session.headers["User-Agent"] == USER_AGENT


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
