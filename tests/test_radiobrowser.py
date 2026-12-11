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
    kwargs.setdefault("retry_backoff", 0)
    client = RadioBrowserClient(servers=list(servers), session=session, **kwargs)
    return client, session


def station(uuid):
    return {"stationuuid": uuid, "name": f"Station {uuid}"}


class TestRetryAndFailover:
    def test_transient_error_retried_in_place(self):
        attempts = {"n": 0}

        def handler(url, p):
            attempts["n"] += 1
            if attempts["n"] == 1:
                return requests.ConnectionError("transient 502")
            return FakeResponse([station("u1")])

        client, _ = make_client(handler)
        assert client.get_json("/json/stations/search") == [station("u1")]
        assert client.current_server == "a.example"  # no rotation needed
        assert attempts["n"] == 2

    def test_rotates_to_next_mirror_after_retries_exhausted(self):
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


class Fake404Session:
    """Session whose GET always raises a 404 HTTPError."""

    headers: dict = {}

    def get(self, *args, **kwargs):
        resp = requests.Response()
        resp.status_code = 404
        raise requests.HTTPError(response=resp)


class TestNotFoundIsNotTransient:
    def test_404_raises_immediately_without_retry(self):
        client = RadioBrowserClient(
            servers=["de1.api.radio-browser.info"], session=Fake404Session()
        )
        with pytest.raises(requests.HTTPError):
            client.get_json("/json/stations/byurl/whatever")
