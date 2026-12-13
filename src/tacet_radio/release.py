"""Stage a local radio catalog, ordered collections and artwork. Never upload."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from . import assemble, harvest, verify
from .catalog import _stream_entry
from .listening import option_rank
from .util import write_json_atomic

CACHE = Path('.cache/release-checks-v1')
MAX_AGE = timedelta(hours=24)


def playable(station, checks, now):
    if [c['url'] for c in checks] != station['urls']:
        raise ValueError(f"Playback evidence mismatch: {station['id']}")
    accepted = []
    for check in checks:
        stamp = datetime.fromisoformat(check['checked_at'])
        if stamp.tzinfo is None or not timedelta(0) <= now - stamp <= MAX_AGE:
            raise ValueError(f"Expired or invalid playback evidence for {station['id']}; rerun with --live")
        if check['verified'] is True:
            accepted.append(check)
    return [{**_stream_entry(c), 'checked_at': c['checked_at']}
            for c in sorted(accepted, key=option_rank, reverse=True)]


def attribution(station, registry):
    # Preserve distinct upstream claims, including conflicting locations, rather than averaging them.
    records = []
    for key in station['source_ids']:
        if key not in registry:
            raise ValueError(f'Missing active radio source: {key}')
        for uid, listing in registry[key]['listings'].items():
            if listing['hold']:
                continue
            records.append({'stationuuid': uid, 'countrycode': listing['countrycode'] or None,
                            'state': listing['state'] or None, 'language': listing['language'] or None,
                            'geo_lat': listing['geo_lat'], 'geo_long': listing['geo_long']})
    return records


def build(preview, checks, registry, now):
    stations, unavailable = [], []
    for station in preview['stations']:
        key = station['id']
        streams = playable(station, checks[key]['checks'], now)
        if not streams:
            unavailable.append(key)
            continue
        stations.append({**station, 'streams': streams, 'urls': [s['url'] for s in streams],
                         'featured': key in preview['featured'], 'radiobrowser': attribution(station, registry)})
    available = {s['id'] for s in stations}
    assemble.ordered(preview['featured'], available, 'featured')
    for item in preview['collections']:
        assemble.ordered(item['station_ids'], available, item['id'])
    if not stations:
        raise ValueError('No playable stations')
    catalog = {'schema_version': 4, 'generated_at': now.isoformat(), 'preview': not preview['complete'],
               'genre_model': preview['genre_model'], 'station_count': len(stations),
               'featured': preview['featured'], 'stations': stations}
    collections = {'schema_version': 1, 'collections': preview['collections']}
    return catalog, collections, unavailable


def stage(destination, catalog, collections, root=assemble.ROOT):
    if destination.exists():
        raise ValueError(f'Choose a new output directory: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as work:
        bundle = Path(work) / 'bundle'
        (bundle / 'artwork').mkdir(parents=True)
        for path in {s['artwork'] for s in catalog['stations'] if s['artwork']}:
            asset = (root / path).read_bytes()
            if path != f'artwork/{sha256(asset).hexdigest()}.png':
                raise ValueError(f'Damaged artwork: {path}')
            (bundle / path).write_bytes(asset)
        write_json_atomic(bundle / 'catalog.json', catalog)
        write_json_atomic(bundle / 'collections.json', collections)
        bundle.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='refresh all final stream checks, no model calls')
    parser.add_argument('--partial', action='store_true', help='allow an incomplete preview only')
    parser.add_argument('--output', required=True, type=Path, help='new local directory')
    parser.add_argument('batches', nargs='*', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output directory must not exist')
    preview, _, _ = assemble.load(args.batches, args.partial)
    options = {s['id']: dict.fromkeys(s['urls'], s['id']) for s in preview['stations']}
    checks = verify.verify(options, fetch=harvest.fetch if args.live else None, refresh=args.live, cache=CACHE)
    catalog, collections, unavailable = build(preview, checks, harvest.candidates(), datetime.now(timezone.utc))
    stage(args.output, catalog, collections)
    print(args.output, catalog['station_count'], 'stations;', sum(len(s['streams']) for s in catalog['stations']),
          'streams;', len(collections['collections']), 'collections; unavailable:', unavailable)


if __name__ == '__main__':
    main()
