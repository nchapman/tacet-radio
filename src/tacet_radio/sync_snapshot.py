"""Fetch raw Radio Browser listings in memory. Validate against the last good IDs
before reconciling; never log the rows (stream URLs can contain credentials).
"""

import json
import math
import random
import re
import time
from contextlib import closing
from http.client import HTTPException, HTTPSConnection

from .radiobrowser import FALLBACK_SERVERS, USER_AGENT, discover_servers

_LIMIT = 100_000
_MAX_BYTES = 128 * 1024 * 1024
# The initial unfiltered snapshot had 68,250 stations across 234 country codes.
_MIN_ROWS = 55_000
_MIN_COUNTRIES = 150
_UUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')
_MIRROR = re.compile(r'[a-z0-9][a-z0-9-]{0,61}[a-z0-9]\.api\.radio-browser\.info')
_TEXT = ('name', 'url', 'url_resolved', 'homepage', 'favicon', 'tags', 'countrycode',
         'state', 'language', 'languagecodes', 'codec', 'lastchecktime_iso8601')


def validate(rows: list[dict], previous_ids: set[str]) -> None:
    """Raise ValueError on unsafe input. Use an empty set only for bootstrap."""
    if not isinstance(rows, list) or not _MIN_ROWS <= len(rows) < _LIMIT:
        raise ValueError('Empty or possibly truncated Radio Browser snapshot')
    ids = set()
    countries = set()
    checks = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f'Expected an object at snapshot row {index}')
        uid = row.get('stationuuid')
        if not isinstance(uid, str) or not _UUID.fullmatch(uid) or uid in ids:
            raise ValueError(f'Invalid or duplicate stationuuid at snapshot row {index}')
        ids.add(uid)
        # Validate intake types, not editorial eligibility: even blank names and
        # failed checks are evidence that a listing is still present.
        if any(not isinstance(row.get(key), str) for key in _TEXT):
            raise ValueError(f'Invalid or missing text at snapshot row {index}')
        if not row['url'].strip():
            raise ValueError(f'Empty URL at snapshot row {index}')
        if row.get('iso_3166_2') is not None and not isinstance(row['iso_3166_2'], str):
            raise ValueError(f'Invalid subdivision at snapshot row {index}')
        for key in ('geo_lat', 'geo_long'):
            value = row.get(key)
            if value is not None and (type(value) not in (int, float) or not -math.inf < value < math.inf):
                raise ValueError(f'Invalid coordinate at snapshot row {index}')
        if type(row.get('bitrate')) is not int or row['bitrate'] < 0:
            raise ValueError(f'Invalid bitrate at snapshot row {index}')
        if type(row.get('lastcheckok')) is not int or row['lastcheckok'] not in (0, 1):
            raise ValueError(f'Invalid check status at snapshot row {index}')
        if re.fullmatch('[A-Z]{2}', row['countrycode']):
            countries.add(row['countrycode'])
        checks.add(row['lastcheckok'])

    if len(countries) < _MIN_COUNTRIES or checks != {0, 1}:
        raise ValueError('Possibly filtered Radio Browser snapshot')
    # Count disappearances, not net shrinkage: new IDs can mask mass deletions.
    if len(previous_ids - ids) * 100 > len(previous_ids) * 5:
        raise ValueError('More than 5% of previous Radio Browser stations missing')


def _object(pairs: list[tuple]) -> dict:
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError('Duplicate JSON field')
    return row


def _download(host: str) -> list[dict]:
    # Direct TLS, no redirects, proxy/netrc credentials or cross-mirror cookies.
    deadline = time.monotonic() + 150
    path = f'/json/stations?limit={_LIMIT}&hidebroken=false'
    with closing(HTTPSConnection(host, timeout=30)) as conn:
        conn.request('GET', path, headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'identity'})
        with conn.getresponse() as response:
            headers = response.headers
            if response.status != 200 or 'Content-Range' in headers:
                raise ValueError('Expected a complete snapshot response')
            if headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise ValueError('Unexpected snapshot encoding')
            if 'Transfer-Encoding' in headers and not response.chunked:
                raise ValueError('Unexpected transfer encoding')
            expected = response.length
            lengths = headers.get_all('Content-Length', [])
            if lengths and (len(lengths) != 1 or not lengths[0].isdigit()
                            or expected is None or not 0 < expected <= _MAX_BYTES):
                raise ValueError('Invalid snapshot length')
            body = bytearray()
            while time.monotonic() < deadline:
                chunk = response.read1(min(64 * 1024, _MAX_BYTES + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > _MAX_BYTES:
                    raise ValueError('Oversized snapshot')
            else:
                raise TimeoutError('Snapshot download timed out')
            if expected is not None and len(body) != expected:
                raise ValueError('Incomplete snapshot')
    rows = json.loads(body.decode('utf-8'), object_pairs_hook=_object)
    validate(rows, set())
    return rows


def fetch() -> list[dict]:
    """Return a structurally valid snapshot; the caller must still check turnover."""
    try:
        discovered = discover_servers()
    except OSError:
        discovered = []
    fallback = list(FALLBACK_SERVERS)
    random.shuffle(fallback)
    hosts = list(dict.fromkeys(host for host in discovered + fallback if _MIRROR.fullmatch(host)))
    # Bound work even if DNS supplies many names. Retry a transient failure once
    # after failover, since several names may share one physical server.
    for host in hosts[:4] + hosts[:1]:
        try:
            return _download(host)
        except (OSError, HTTPException, ValueError, RecursionError):
            continue
    # Don't propagate response text, exception chains or untrusted DNS names.
    raise ConnectionError('No Radio Browser mirror supplied a valid full snapshot')
