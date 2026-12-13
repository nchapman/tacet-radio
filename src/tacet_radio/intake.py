"""Shared, offline Radio Browser listing checks. Not a network safety check."""

from typing import Any
from urllib.parse import urlsplit

from .urls import normalize_url

Row = dict[str, Any]


def normalize_listing(row: Row) -> Row:
    fields = ('stationuuid', 'name', 'url', 'url_resolved', 'codec', 'countrycode',
              'language', 'state', 'iso_3166_2', 'languagecodes', 'lastchecktime_iso8601', 'homepage', 'tags', 'favicon')
    return {
        **{field: row.get(field) or '' for field in fields},
        'bitrate': row.get('bitrate') or 0,
        'lastcheckok': row.get('lastcheckok'),
        'geo_lat': row.get('geo_lat'),
        'geo_long': row.get('geo_long'),
    }


def hold_reason(row: Row, *, defer_low_mp3: bool = False) -> str | None:
    """First matching reason to defer a listing, not a station-level ban."""
    if not row['stationuuid']:
        return 'missing_uuid'
    name = row['name'].strip().casefold()
    if not name or name in {'test', 'test station', 'test-station', 'test stream', 'untitled'}:
        return 'placeholder'
    if reason := stream_hold(row['url'].strip()):
        return reason
    if row['lastcheckok'] != 1:
        return 'failed_check'
    if 'H.264' in row['codec'] or row['codec'] == 'FLV':
        return 'possible_video'
    if defer_low_mp3 and row['codec'] == 'MP3' and 0 < row['bitrate'] < 96:
        return 'low_mp3'
    return None


def stream_hold(url: str) -> str | None:
    if not normalize_url(url) or any(c.isspace() for c in url):
        return 'invalid_url'
    parts = urlsplit(url)
    if parts.scheme not in {'http', 'https'} or parts.username is not None or parts.port == 0:
        return 'invalid_url'
    # Existing AH.FM exclusion: upstream display names have changed.
    host = parts.hostname.rstrip('.')
    if host == 'ah.fm' or host.endswith('.ah.fm'):
        return 'excluded_host'
    return None
