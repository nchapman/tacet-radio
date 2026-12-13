"""Partition eligible registry candidates before any model calls or network work."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from .intake import Row
from .urls import normalize_url

# Remove only trailing transport labels. In particular, retain channel numbers,
# frequencies, city names and programming qualifiers such as Classic or Extra.
_FORMAT = re.compile(r"(?:[\s(\[/-]+)(?:\d{2,4}\s*k(?:bps)?|mp3|aac\+?|flac|hls)[)\]]*$")


def service_name(name: str) -> str:
    name = ' '.join(name.casefold().split())
    while (clean := _FORMAT.sub('', name)) != name:
        name = clean
    return name


def homepage(row: Row) -> str | None:
    url = row['homepage'].strip()
    key = normalize_url(url)
    if not key or urlsplit(url).scheme not in {'http', 'https'}:
        return None
    return key


def quality_review(name: str, rows: list[Row]) -> str | None:
    if re.search(r'\b(?:streams? demo|demo stream|test stream)\b', name, re.I):
        return 'possible_demo'
    if len(name) > 150 and name.count(',') >= 8:
        return 'long_list_name'
    if not any(homepage(r) or r['tags'].strip() for r in rows):
        return 'sparse_metadata'
    # Unknown rates are not evidence of poor sound. Avoid the 96k experiment's
    # speech losses; only queue extreme claims, and only when every option is low.
    if all(0 < r['bitrate'] <= (48 if r['codec'] == 'MP3' else 24) for r in rows):
        return 'very_low_rate'
    return None


def same_region(rows: list[Row]) -> bool:
    # Even matching names and pages can represent different regional outputs.
    for field in ('state', 'iso_3166_2', 'geo_lat', 'geo_long'):
        if len({r[field] for r in rows if r[field] not in (None, '')}) > 1:
            return False
    return True


def index_candidates(groups: dict[str, Row]):
    streams = defaultdict(set)
    services = defaultdict(set)
    brands = defaultdict(dict)
    concerns = {}
    for key, group in groups.items():
        rows = [r for r in group['listings'].values() if not r['hold']]
        name = service_name(group['name'])
        for url in group['urls']:
            streams[normalize_url(url)].add(key)
        for row in rows:
            for url in (row['url'], row['url_resolved']):
                if url and (endpoint := normalize_url(url)):
                    streams[endpoint].add(key)
            page = homepage(row)
            if not page or not name:
                continue
            if row['countrycode']:
                services[row['countrycode'], page, name].add(key)
            words = re.findall(r'\w+', name)
            if len(words) >= 3:
                host = urlsplit(row['homepage'].strip()).hostname.removeprefix('www.')
                brands[host, ' '.join(words[:2])][key] = name
        if rows and not group['urls']:
            concerns[key] = quality_review(group['name'], rows)

    # Keep each evidence set separate: A sharing a stream with B, and B sharing
    # a title and homepage with C, does not establish A == C.
    collisions = defaultdict(set)
    for reason, index in [('stream', streams), ('name_country_homepage', services)]:
        for ids in index.values():
            if len(ids) > 1:
                collisions[tuple(sorted(ids))].add(reason)
    return collisions, brands, concerns


def assessment_cohorts(groups, collisions, concerns, disputed):
    # Only isolated sets of provisional listings can share an assessment. Carry
    # every source forward, including low-rate alternatives; never choose a winner.
    cohorts = []
    for ids, signals in sorted(collisions.items()):
        if 'name_country_homepage' not in signals:
            continue
        if any(disputed[k] != 1 or not k.startswith('rb-') for k in ids):
            continue
        reasons = {concerns[k] for k in ids}
        if None not in reasons or reasons - {None, 'very_low_rate'}:
            continue
        rows = [r for k in ids for r in groups[k]['listings'].values() if not r['hold']]
        if same_region(rows):
            cohorts.append(ids)
    return cohorts


def triage(groups: dict[str, Row]) -> Row:
    """Produce disjoint work queues and overlapping evidence, never merge identities."""
    collisions, brands, concerns = index_candidates(groups)
    disputed = Counter(key for ids in collisions for key in ids)
    cohorts = assessment_cohorts(groups, collisions, concerns, disputed)
    together = {key for ids in cohorts for key in ids}
    queues = defaultdict(list)
    for key in sorted(groups):
        # A provisional listing cannot displace an explicitly identified service.
        if key in together:
            queues['assess_together'].append(key)
        elif concerns.get(key) in ('possible_demo', 'long_list_name'):
            queues[concerns[key]].append(key)
        elif key in disputed and key.startswith('rb-'):
            queues['identity_review'].append(key)
        else:
            queues[concerns.get(key) or 'ready'].append(key)

    def members(ids):
        return [{'id': key, 'name': groups[key]['name']} for key in sorted(ids)]

    series = []
    for (host, prefix), entries in sorted(brands.items()):
        count = len(set(entries.values()))
        if count >= 25:
            series.append({'host': host, 'prefix': prefix, 'distinct_names': count,
                           'members': members(entries)})
    return {
        'counts': {key: len(ids) for key, ids in queues.items()},
        'queues': dict(queues),
        'cohorts': cohorts,
        'first_pass_units': len(queues.get('ready', [])) + len(cohorts),
        'identity_evidence': [{'signals': sorted(signals), 'members': members(ids)}
                              for ids, signals in sorted(collisions.items())],
        'bulk_review': sorted(series, key=lambda item: -item['distinct_names']),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path('data/registry.sqlite'))
    args = parser.parse_args()
    with closing(sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        groups = {key: json.loads(payload) for key, payload in db.execute(
            'SELECT id, payload FROM candidates WHERE present AND eligible')}
    print(json.dumps(triage(groups), ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
