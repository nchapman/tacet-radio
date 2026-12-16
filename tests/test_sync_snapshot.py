import io
import json
from http.client import HTTPResponse
from uuid import UUID

import pytest

from tacet_radio import sync_snapshot as snapshot


@pytest.fixture
def rows(monkeypatch):
    monkeypatch.setattr(snapshot, '_MIN_ROWS', 3)
    monkeypatch.setattr(snapshot, '_MIN_COUNTRIES', 2)
    return [dict(stationuuid=str(UUID(int=i)), name='  ', url='https://example.org/?secret',
                 url_resolved='', homepage='', favicon='', tags='', countrycode=country,
                 state='', language='', languagecodes='', codec='', lastchecktime_iso8601='',
                 iso_3166_2=None, bitrate=0, lastcheckok=i % 2, geo_lat=None, geo_long=0,
                 extra='preserved')
            for i, country in enumerate(('CA', 'DE', 'DE', 'US'), start=10)]


def test_bootstrap_and_turnover(rows):
    snapshot.validate(rows, set())
    previous = {str(UUID(int=i)) for i in range(10, 30)}
    current = [dict(rows[i % 4], stationuuid=str(UUID(int=i))) for i in range(11, 31)]
    snapshot.validate(current, previous)
    current[0]['stationuuid'] = str(UUID(int=31))
    with pytest.raises(ValueError, match='missing'):
        snapshot.validate(current, previous)
    assert len(previous) == 20


def test_rejects_partial_and_filtered_snapshots(rows, monkeypatch):
    for invalid in (None, {}, [], rows[:2], rows + [None],
                    [dict(r, lastcheckok=1) for r in rows],
                    [dict(r, lastcheckok=0) for r in rows],
                    [dict(r, countrycode='CA') for r in rows]):
        with pytest.raises(ValueError):
            snapshot.validate(invalid, set())
    monkeypatch.setattr(snapshot, '_LIMIT', len(rows))
    with pytest.raises(ValueError, match='truncated'):
        snapshot.validate(rows, set())


@pytest.mark.parametrize('change', [
    {'stationuuid': 'secret'}, {'stationuuid': None}, {'stationuuid': str(UUID(int=11))},
    {'stationuuid': str(UUID(int=10)).upper()}, {'stationuuid': UUID(int=10).hex},
    {'lastcheckok': True}, {'lastcheckok': 2}, {'bitrate': False}, {'bitrate': -1},
    {'name': []}, {'url': None}, {'url': ' '}, {'geo_long': float('inf')}, {'iso_3166_2': {}},
])
def test_bad_row_does_not_disclose_content(rows, change):
    rows[0].update(change)
    with pytest.raises(ValueError) as exc:
        snapshot.validate(rows, set())
    assert 'secret' not in str(exc.value)


def response(body, headers=b'', status=200):
    wire = b'HTTP/1.1 %d test\r\n' % status + headers + b'\r\n' + body

    class Socket:
        def makefile(self, mode):
            return io.BytesIO(wire)

    result = HTTPResponse(Socket())
    result.begin()
    return result


@pytest.fixture
def network(monkeypatch):
    mirrors = ['one.api.radio-browser.info', 'two.api.radio-browser.info']
    monkeypatch.setattr(snapshot, 'discover_servers', lambda: [
        'untrusted.example', 'one.api.radio-browser.info.example',
        'user@one.api.radio-browser.info', 'one.api.radio-browser.info:80', *mirrors])
    monkeypatch.setattr(snapshot, 'FALLBACK_SERVERS', mirrors)
    replies = []
    calls = []

    class Connection:
        def __init__(self, host, timeout):
            assert host in mirrors and 0 < timeout <= 60
            self.host = host
            self.closed = False

        def request(self, method, path, headers):
            assert method == 'GET'
            assert path == '/json/stations?limit=100000&hidebroken=false'
            assert headers == {'User-Agent': snapshot.USER_AGENT, 'Accept-Encoding': 'identity'}
            calls.append(self)

        def getresponse(self):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        def close(self):
            self.closed = True

    monkeypatch.setattr(snapshot, 'HTTPSConnection', Connection)
    yield replies, calls
    assert all(conn.closed for conn in calls)


@pytest.mark.parametrize('failure', [
    lambda: TimeoutError('secret'),
    lambda: response(b'', b'Location: https://untrusted.example\r\n', 302),
    lambda: response(b'secret', status=503),
    lambda: response(b'not json'),
    lambda: response(b'[]'),
    lambda: response(b'{}', b'Content-Length: 200000000\r\n'),
])
def test_failover_returns_raw_rows(network, rows, failure):
    replies, calls = network
    body = json.dumps(rows).encode()
    replies.extend([failure(), response(body, b'Content-Length: %d\r\n' % len(body))])
    assert snapshot.fetch() == rows
    assert [conn.host for conn in calls] == ['one.api.radio-browser.info', 'two.api.radio-browser.info']


def test_even_valid_json_must_be_complete_and_bounded(network, rows, monkeypatch):
    replies, calls = network
    body = json.dumps(rows).encode()
    monkeypatch.setattr(snapshot, '_MAX_BYTES', len(body) + 1)
    replies.extend([response(body, b'Content-Range: bytes 0-1/3\r\n'),
                    response(body, b'Content-Length: %d\r\n' % (len(body) + 1)),
                    response(body + b'  ')])
    with pytest.raises(ConnectionError):
        snapshot.fetch()
    assert len(calls) == 3


def test_retry_after_dns_failure(network, rows, monkeypatch):
    def unavailable():
        raise OSError('secret')

    monkeypatch.setattr(snapshot, 'discover_servers', unavailable)
    replies, calls = network
    replies.extend([TimeoutError(), TimeoutError(), response(json.dumps(rows).encode())])
    assert snapshot.fetch() == rows
    assert calls[0].host == calls[2].host


def test_exhaustion_does_not_leak_errors(network, caplog):
    replies, _ = network
    replies.extend([OSError('secret'), response(b'secret'), TimeoutError('secret')])
    with pytest.raises(ConnectionError) as exc:
        snapshot.fetch()
    assert exc.value.__context__ is None
    assert 'secret' not in str(exc.value) + caplog.text


def test_duplicate_keys_and_slow_response_fail_over(network, rows, monkeypatch):
    replies, calls = network
    body = json.dumps(rows).encode()
    duplicate = body.replace(b'"stationuuid":', b'"stationuuid": null, "stationuuid":', 1)
    replies.extend([response(duplicate), response(body), response(body)])
    # First response completes immediately. Second exceeds its deadline before
    # reading the body. Only the third mirror attempt should succeed.
    ticks = iter([0, 0, 0, 0, 151])
    monkeypatch.setattr(snapshot.time, 'monotonic', lambda: next(ticks, 151))
    assert snapshot.fetch() == rows
    assert len(calls) == 3
