"""Offline Radio Browser intake experiment. Never fetch listing URLs or publish."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .radiobrowser import RadioBrowserClient
from .urls import normalize_url
from .util import write_json_atomic

Row = dict[str, Any]
CBC_ONE = re.compile(r"\bcbc\s+radio\s+(?:one|1)\b", re.I)


def normalize_listing(row: Row) -> Row:
    fields = ('stationuuid', 'name', 'url', 'url_resolved', 'codec', 'countrycode',
              'languagecodes', 'lastchecktime_iso8601', 'homepage', 'tags', 'favicon')
    return {
        **{field: row.get(field) or '' for field in fields},
        'bitrate': row.get('bitrate') or 0,
        'lastcheckok': row.get('lastcheckok'),
        'geo_lat': row.get('geo_lat'),
        'geo_long': row.get('geo_long'),
    }


def hold_reason(row: Row) -> str | None:
    """First matching reason to defer a listing, not a station-level ban."""
    if not row['stationuuid']:
        return 'missing_uuid'
    name = row['name'].strip().casefold()
    if not name or name in {'test', 'test station', 'test-station', 'test stream', 'untitled'}:
        return 'placeholder'
    url = row['url'].strip()
    if not normalize_url(url) or any(c.isspace() for c in url):
        return 'invalid_url'
    parts = urlsplit(url)
    if parts.scheme not in {'http', 'https'} or parts.username is not None or parts.port == 0:
        return 'invalid_url'
    # Existing AH.FM exclusion: upstream display names have changed.
    host = parts.hostname.rstrip('.')
    if host == 'ah.fm' or host.endswith('.ah.fm'):
        return 'excluded_host'
    if row['lastcheckok'] != 1:
        return 'failed_check'
    if 'H.264' in row['codec'] or row['codec'] == 'FLV':
        return 'possible_video'
    if row['codec'] == 'MP3' and 0 < row['bitrate'] < 96:
        return 'low_mp3'
    return None


def cbc_names(rows: list[Row]) -> list[str]:
    return sorted(r['name'].strip() for r in rows
                  if r.get('countrycode') == 'CA' and CBC_ONE.search(r['name']))


def rate_band(rate: int) -> str:
    if rate <= 0:
        return 'unknown'
    if rate < 96:
        return '<96'
    return '96-191' if rate < 192 else '192+'


def profile(rows: list[Row]) -> Row:
    rates = Counter()
    languages = Counter()
    for row in rows:
        rates[rate_band(row['bitrate'])] += 1
        languages.update(set(filter(None, row.get('languagecodes', '').split(','))))
    return {
        'listings': len(rows),
        'distinct_urls': len({r['url'] for r in rows}),
        'countries': dict(Counter(r.get('countrycode', '') for r in rows)),
        'languages': dict(languages),
        'missing': {k: sum(not r.get(k) for r in rows)
                    for k in ('homepage', 'favicon', 'languagecodes', 'countrycode')},
        'with_coordinates': sum(r.get('geo_lat') is not None and r.get('geo_long') is not None for r in rows),
        'codecs': dict(Counter(r['codec'] for r in rows)),
        'kbps': dict(rates),
        'checks_by_date': dict(Counter((r.get('lastchecktime_iso8601') or '')[:10] for r in rows)),
        'cbc_one_ca': cbc_names(rows),
    }


def overlap(rows: list[Row], stations: list[Row]) -> Row:
    """Report evidence, not automatic identity decisions. Include resolved URL hints."""
    ids = {r['stationuuid'] for r in rows if r['stationuuid']}
    urls = {key for r in rows for url in (r['url'], r.get('url_resolved'))
            if url and (key := normalize_url(url))}
    matches: dict[str, list[str]] = {'both': [], 'url_only': [], 'uuid_only': [], 'neither': []}
    for station in stations:
        uuid = (station.get('radiobrowser') or {}).get('stationuuid')
        by_url = any(normalize_url(url) in urls for url in station['urls'])
        if uuid in ids:
            kind = 'both' if by_url else 'uuid_only'
        else:
            kind = 'url_only' if by_url else 'neither'
        matches[kind].append(station['id'])
    return {kind: sorted(values) for kind, values in matches.items()}


def audit(rows: list[Row], stations: list[Row]) -> Row:
    rows = [normalize_listing(row) for row in rows]
    kept = []
    held = defaultdict(list)
    streams = defaultdict(list)
    names = Counter()
    for row in rows:
        if reason := hold_reason(row):
            held[reason].append(row['stationuuid'])
            continue
        kept.append(row)
        streams[normalize_url(row['url'])].append(row['stationuuid'])
        names[row.get('countrycode'), row['name'].strip().casefold()] += 1

    low_ids = set(held.get('low_mp3', []))
    before = overlap(rows, stations)
    after = overlap(kept, stations)

    def scenario(subset: list[Row]) -> Row:
        missing = overlap(subset, stations)['neither']
        return {
            'listings': len(subset),
            'cbc_one_ca': cbc_names(subset),
            'lost_baseline_ids': sorted(set(missing) - set(before['neither'])),
        }

    return {
        'input': profile(rows),
        'candidates': profile(kept),
        'held_counts': {reason: len(ids) for reason, ids in held.items()},
        'held_uuids': dict(held),
        'shared_normalized_streams': [ids for ids in streams.values() if len(ids) > 1],
        'repeated_name_country_groups': sum(n > 1 for n in names.values()),
        'baseline_before': before,
        'baseline_after': after,
        'lost_baseline_ids': sorted(set(after['neither']) - set(before['neither'])),
        'scenarios': {
            'allow_low_mp3': scenario(kept + [r for r in rows if r['stationuuid'] in low_ids]),
            'minimum_96': scenario([r for r in kept if r['bitrate'] >= 96]),
            'homepage_and_tags_or_icon': scenario([
                r for r in kept if r.get('homepage') and (r.get('tags') or r.get('favicon'))
            ]),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--fetch', action='store_true', help='refresh snapshot before auditing')
    parser.add_argument('--catalog', type=Path, default=Path('data/catalog.json'))
    args = parser.parse_args()
    stations = json.loads(args.catalog.read_text())['stations']
    if args.fetch:
        if args.snapshot.resolve() == args.catalog.resolve():
            parser.error('snapshot must not overwrite the baseline catalog')
        limit = 100_000
        rows = RadioBrowserClient().get_json('/json/stations', params={'limit': limit, 'hidebroken': 'false'})
        if not isinstance(rows, list) or not rows or len(rows) >= limit:
            parser.error('invalid or possibly truncated snapshot')
    else:
        rows = json.loads(args.snapshot.read_text())
    report = audit(rows, stations)
    if args.fetch:
        args.snapshot.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(args.snapshot, rows)
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))


if __name__ == '__main__':
    main()
