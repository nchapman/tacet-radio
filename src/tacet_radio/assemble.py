"""Assemble offline pipeline batches into a curated, unpublished catalog and listening queue."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import tomllib

from .editorial import digest
from .listening import listening_order, playlist
from .pipeline import preview
from .staged import GENRE_VERSION, nonempty, valid_card
from .util import write_json_atomic

ROOT = Path('data/pipeline')


def ordered(ids, available, label):
    if (not isinstance(ids, list) or not all(isinstance(k, str) and k in available for k in ids)
            or len(ids) != len(set(ids))):
        raise ValueError(f'Duplicate or unavailable station in {label}: {ids}')
    return ids


def curate(stations, decisions, identities):
    if decisions.keys() - {'featured', 'collections', 'holds'}:
        raise ValueError('Unknown catalog decision')
    holds = decisions.get('holds', {})
    collections = decisions.get('collections', {})
    if not isinstance(holds, dict) or not isinstance(collections, dict):
        raise ValueError('Expected holds and collections tables')
    ids = {s['id'] for s in stations}
    if not holds.keys() <= ids or not all(nonempty(reason) for reason in holds.values()):
        raise ValueError('Stale hold or missing hold reason')
    available = ids - holds.keys()
    featured = ordered(decisions.get('featured', []), available, 'featured')
    collection_list = []
    for name, item in collections.items():
        if (not re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*', name) or not isinstance(item, dict)
                or item.keys() != {'name', 'description', 'station_ids'}
                or not nonempty(item['name']) or not nonempty(item['description'])
                or not ordered(item['station_ids'], available, name)):
            raise ValueError(f'Invalid collection: {name}')
        collection_list.append({'id': name, **item})
    kept = []
    for s in stations:
        if s['id'] not in available:
            continue
        networks = {identities[k]['network_id'] for k in s['source_ids']
                    if identities.get(k, {}).get('network_id')}
        if len(networks) > 1:
            raise ValueError(f'Conflicting explicit networks for {s["id"]}')
        kept.append({**s, 'network_id': next(iter(networks), None)})
    return {'preview': True, 'genre_model': GENRE_VERSION, 'station_count': len(kept),
            'stations': kept, 'featured': featured, 'collections': collection_list}


def comparisons(stations, banks):
    # Evidence of overlap is an invitation to listen, not a reason to discard a station.
    groups = defaultdict(list)
    for s in stations:
        key = s['id']
        if key in banks:
            groups['channel', banks[key]].append(key)
        for url in set(s['urls']):
            groups['stream', url].append(key)
        if s['genres']:
            groups['primary', s['genres'][0]].append(key)
            for genre in s['genres'][1:]:
                pair = ' + '.join(sorted([s['genres'][0], genre]))
                groups['pair', pair].append(key)
    matches = []
    for (kind, value), members in sorted(groups.items()):
        if len(members) > 1:
            matches.append({'kind': kind, 'value': value, 'stations': members})
    return matches


def validate_station(station, row, view, root):
    key = station['id']
    draft = row['description_run']
    if (row['selection']['verdict'] != 'case' or draft['status'] != 'draft'
            or not valid_card(draft['card']) or draft['name'] != view[key]['name']):
        raise ValueError(f'Invalid approved card: {key}')
    expected = preview({key: row}, view, {key: {'metadata_url': row['homepage']}})['stations'][0]
    art = row['artwork']
    source = art['sources'][art['selected']] if art['selected'] else None
    path, colors = None, []
    if source is not None:
        checksum = source['sha256']
        if not re.fullmatch('[0-9a-f]{64}', checksum):
            raise ValueError(f'Invalid artwork hash: {key}')
        path = f'artwork/{checksum}.png'
        if sha256((root / path).read_bytes()).hexdigest() != checksum:
            raise ValueError(f'Damaged artwork: {key}')
        colors = source['colors']
    if station != {**expected, 'artwork': path, 'artwork_colors': colors}:
        raise ValueError(f'Inconsistent preview: {key}')


def assemble(batches, view, decisions, identities, banks, *, partial=False, root=ROOT):
    order = listening_order(view)
    snapshot = digest(view)
    stations, status = [], Counter()
    offset = 0
    for batch in batches:
        rows, catalog = batch['rows'], batch['catalog']
        keys = order[offset:offset + len(rows)]
        if batch['offset'] != offset or not rows or set(keys) != rows.keys():
            raise ValueError(f'Gap, overlap or unexpected station at offset {offset}')
        if batch['snapshot'] != snapshot or catalog['genre_model'] != GENRE_VERSION:
            raise ValueError(f'Stale pipeline batch at offset {offset}')
        expected = [k for k in keys if rows[k]['status'] == 'draft']
        if (catalog['station_count'] != len(expected)
                or [s['id'] for s in catalog['stations']] != expected):
            raise ValueError(f'Draft list mismatch at offset {offset}')
        for station in catalog['stations']:
            validate_station(station, rows[station['id']], view, root)
            stations.append(station)
        status.update(r['status'] for r in rows.values())
        offset += len(rows)
    if not offset or (offset != len(order) and not partial):
        raise ValueError(f'Incomplete coverage: {offset}/{len(order)}. Use --partial for a preview.')
    catalog = curate(stations, decisions, identities)
    catalog['complete'] = offset == len(order)
    matches = comparisons(catalog['stations'], banks)
    audit = {'snapshot': snapshot, 'processed': offset, 'total': len(order), 'status': status,
             'holds': decisions.get('holds', {}), 'comparisons': matches}
    return catalog, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--partial', action='store_true', help='allow a contiguous prefix of the listening view')
    parser.add_argument('batches', nargs='*', type=Path, help='ordered batches; defaults to all numbered batches')
    args = parser.parse_args()
    catalog, audit, view = load(args.batches, args.partial)
    picks = list(dict.fromkeys(k for group in audit['comparisons'] for k in group['stations']))
    listening = playlist(view, picks)
    write_json_atomic(ROOT / 'catalog-preview.json', catalog)
    write_json_atomic(ROOT / 'curation.json', audit)
    (ROOT / 'comparisons.m3u8').write_text(listening, encoding='utf-8')
    print(f"{audit['processed']}/{audit['total']} processed; {catalog['station_count']} stations; "
          f"{len(audit['comparisons'])} comparison groups; {len(picks)} auditions")


def load(batches, partial):
    paths = batches or sorted((p for p in ROOT.glob('*.json') if re.fullmatch(r'\d+-\d+', p.stem)),
                                   key=lambda p: int(p.stem.split('-')[0]))
    view = json.loads(Path('data/listening.json').read_text())
    decisions = tomllib.loads(Path('editorial/catalog.toml').read_text())
    identities = tomllib.loads(Path('editorial/stations.toml').read_text())['stations']
    channels = json.loads(Path('data/banks.json').read_text())['channels']
    banks = {member: key for key, channel in channels.items() for member in channel['members']}
    catalog, audit = assemble((json.loads(p.read_text()) for p in paths), view, decisions, identities,
                              banks, partial=partial)
    return catalog, audit, view


if __name__ == '__main__':
    main()
