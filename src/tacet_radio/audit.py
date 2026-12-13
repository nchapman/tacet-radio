"""Offline Radio Browser intake experiment. Never fetch listing URLs or publish."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


from .intake import Row, hold_reason, normalize_listing
from .radiobrowser import RadioBrowserClient
from .urls import normalize_url
from .util import write_json_atomic

CBC_ONE = re.compile(r"\bcbc\s+radio\s+(?:one|1)\b", re.I)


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
        if reason := hold_reason(row, defer_low_mp3=True):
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
    parser.add_argument('--catalog', type=Path, help='optional comparison baseline')
    args = parser.parse_args()
    stations = json.loads(args.catalog.read_text())['stations'] if args.catalog else []
    if args.fetch:
        protected = [Path('data/catalog.json')]
        if args.catalog:
            protected.append(args.catalog)
        if args.snapshot.resolve() in {path.resolve() for path in protected}:
            parser.error('snapshot must not overwrite the baseline catalog')
        limit = 100_000
        rows = RadioBrowserClient().get_json('/json/stations', params={'limit': limit, 'hidebroken': 'false'})
        if not isinstance(rows, list) or not rows or len(rows) >= limit:
            parser.error('invalid or possibly truncated snapshot')
    else:
        rows = json.loads(args.snapshot.read_text())
    report = audit(rows, stations)
    report['baseline_size'] = len(stations) if args.catalog else None
    if args.fetch:
        args.snapshot.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(args.snapshot, rows)
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))


if __name__ == '__main__':
    main()
