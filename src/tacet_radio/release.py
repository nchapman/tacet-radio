"""Stage a local radio catalog, ordered collections and artwork. Never upload."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from . import assemble, harvest, verify
from .catalog import _stream_entry
from .listening import option_rank
from .registry import _slug
from .release_policy import hold_reason

# Exact rejected images, not station bans. Replacement artwork remains eligible.
REJECTED_ART = {
    'artwork/d91a02dd795d694522ce3cc53efea7785a6925a085fefcd198d73a171b81e660.png',  # file icon
    'artwork/56aeec0282bd889dc8c91432ea3f6b900006637337cba200afe3c7414f7c8097.png',  # page template
    'artwork/8f9ab310ea5a730d6b950c40cf3e5c641c03d15c914d71f695d26fb00490af94.png',  # Wix
    'artwork/e1daf35769990bcbd249a96ece13b138ce6d2a7700bcbe8d31fa938e0a0863e2.png',  # corporate fallback
    'artwork/fad1264572159e084d0ed301556eff38998bc5c0d85628d59176ead1551b59c0.png',  # Google
    'artwork/fceaf7d441eaa7f491e3d8a8aa054e2f2306ec7ccdbf8a96074640e951332fe0.png',  # WordPress
    'artwork/c51257bcf0eb72785092cf2ce442eab66a70e8ccfd0cc5804670ad70f4f6c0f7.png',  # WordPress
    'artwork/38d72a51d7f0fd8c4ecc1898955e9a39432b46846c6a30c1d1e562de683bebff.png',  # clipped logo
    'artwork/cc9087d965c5d1b2acba88d247b1df619ad29f20ae071d52b6ba3c9c03a94357.png',  # merchandise
}

# These are legitimate logos for other services, not global bans.
WRONG_ART = {
    'rb-9f02491d-2bed-4d63-b63e-54032e2cd870': 'artwork/0206b671ed6b7aa6b9ec0c3442ec21c6992ab8b9b7da58e54a78966e0faa7dd2.png',
    'rb-1f6e36cc-de24-4750-b8c4-58a777b61c45': 'artwork/f1059eeccabab5a6ee25808d1fe510c53cd9bb1d74910c26c0d490eccbd80af9.png',
    'rb-a8a86e85-c6df-4b69-bd50-6889b2016675': 'artwork/54aaf40d739105cff974d152dfadfafadf7afb5c2f433bc54cda65bbec2a890c.png',
}

CACHE = Path('.cache/release-checks-v1')
MAX_AGE = timedelta(hours=24)
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_ARTWORK_BYTES = 2 * 1024 * 1024


def playable(station, checks, now):
    if [c['url'] for c in checks] != station['urls']:
        raise ValueError(f"Playback evidence mismatch: {station['id']}")
    accepted = []
    for check in checks:
        stamp = datetime.fromisoformat(check['checked_at'])
        if stamp.tzinfo is None or not timedelta(0) <= now - stamp <= MAX_AGE:
            raise ValueError(f"Expired or invalid playback evidence for {station['id']}; rerun with --live")
        if check['verified'] is True and not hold_reason(station, check['url']):
            accepted.append(check)
    streams = []
    for check in sorted(accepted, key=option_rank, reverse=True):
        stream = {**_stream_entry(check), 'checked_at': check['checked_at']}
        # Playback starts at the master. Its children can contain temporary session tokens.
        if 'renditions' in stream:
            stream['renditions'] = [{k: v for k, v in child.items() if k != 'url'}
                                    for child in stream['renditions']]
        streams.append(stream)
    return streams


def attribution(station, registry, urls):
    def verified_url(value):
        url = (value or '').strip()
        return url if url in urls else None

    # Preserve distinct upstream claims, including conflicting locations, rather than averaging them.
    records = []
    for key in station['source_ids']:
        if key not in registry:
            raise ValueError(f'Missing active radio source: {key}')
        for uid, listing in registry[key]['listings'].items():
            if listing['hold']:
                # An upstream outage doesn't invalidate attribution for a URL we just verified.
                if listing['hold'] != 'failed_check' or not any(
                        verified_url(listing.get(field)) for field in ('url', 'url_resolved')):
                    continue
            records.append({'stationuuid': uid, 'source_id': key, 'codec': listing.get('codec') or None,
                            'url': verified_url(listing.get('url')),
                            'url_resolved': verified_url(listing.get('url_resolved')),
                            'countrycode': listing['countrycode'] or None,
                            'state': listing['state'] or None, 'language': listing['language'] or None,
                            'geo_lat': listing['geo_lat'], 'geo_long': listing['geo_long']})
    return records


def stationuuids(url, claims):
    # Never infer click attribution from rank, codec or a normalized URL.
    return [c['stationuuid'] for c in claims if url in (c['url'], c['url_resolved'])]


def public_id(key):
    # The client reserves rb- for its live directory. Keep explicit editorial IDs.
    return 'tacet-' + key[3:] if key.startswith('rb-') else key


def build(preview, checks, registry, now, *, automatic=None):
    stations, unavailable = [], []
    for station in preview['stations']:
        key = station['id']
        streams = playable(station, checks[key]['checks'], now)
        if not streams:
            unavailable.append(key)
            continue
        urls = [s['url'] for s in streams]
        claims = attribution(station, registry, urls)
        for stream in streams:
            stream['stationuuids'] = stationuuids(stream['url'], claims)
        art = station.get('artwork')
        if art in REJECTED_ART or (art and any(WRONG_ART.get(k) == art for k in station['source_ids'])):
            station = {**station, 'artwork': None, 'artwork_colors': []}
        stations.append({**station, 'id': public_id(key), 'streams': streams, 'urls': urls,
                         'featured': key in preview['featured'], 'radiobrowser': claims})
    if not stations:
        raise ValueError('No playable stations')
    available = {s['id'] for s in preview['stations']} - set(unavailable)

    def picks(ids, label):
        return [public_id(k) for k in assemble.ordered(ids, available, label)]

    # Use the evidence snapshot time so replaying fresh checks is byte-reproducible.
    latest = max(datetime.fromisoformat(c['checked_at']) for s in preview['stations']
                 for c in checks[s['id']]['checks'])
    catalog = {'schema_version': 4, 'generated_at': latest.isoformat(), 'preview': not preview['complete'],
               'genre_model': preview['genre_model'], 'station_count': len(stations),
               'featured': picks(preview['featured'], 'featured'), 'stations': stations}
    lineup = preview['collections']
    if automatic is not None:
        from .collections_engine import sequence
        # Recompute over playable cards only. A thin collection disappears rather
        # than filling a vacancy with a marginal choice or a broken stream.
        survivors = [s for s in preview['stations'] if s['id'] in available]
        lineup, _ = sequence(survivors, automatic['briefs'], automatic['fits'], automatic['families'])
    collections = {'schema_version': 1, 'collections': [
        {**item, 'station_ids': picks(item['station_ids'], item['id'])} for item in lineup]}
    validate(catalog, collections)
    return catalog, collections, unavailable


def validate(catalog, collections):
    rows = catalog['stations']
    ids = {s['id'] for s in rows}
    if (catalog['schema_version'] != 4 or collections['schema_version'] != 1 or not rows
            or len(ids) != len(rows) or catalog['station_count'] != len(rows)):
        raise ValueError('Invalid release schema, count or duplicate station ID')
    featured = set(assemble.ordered(catalog['featured'], ids, 'featured'))
    seen = set()
    for item in collections['collections']:
        key = item['id']
        if not _slug(key) or key in seen or not assemble.ordered(item['station_ids'], ids, key):
            raise ValueError(f'Invalid collection: {key}')
        seen.add(key)
    for row in rows:
        key, sources = row['id'], row['source_ids']
        if (not _slug(key) or key.startswith('rb-') or key not in map(public_id, sources)
                or row['featured'] is not (key in featured)):
            raise ValueError(f'Invalid station identity or feature: {key}')
        urls, claims = row['urls'], row['radiobrowser']
        if (not urls or len(set(urls)) != len(urls) or urls != [s['url'] for s in row['streams']]
                or any(not harvest.destination(url) or hold_reason(row, url) for url in urls)):
            raise ValueError(f'Invalid stream URLs: {key}')
        for claim in claims:
            if (claim['source_id'] not in sources or any(u is not None and u not in urls
                    for u in (claim['url'], claim['url_resolved']))):
                raise ValueError(f'Invalid Radio Browser claim: {key}')
        for stream in row['streams']:
            if stream['stationuuids'] != stationuuids(stream['url'], claims):
                raise ValueError(f'Invalid stream attribution: {key}')


def archive_path(destination):
    return destination.with_name(destination.name + '.v1.zip')


NOTICES = ('LICENSE-CATALOG.md', 'THIRD_PARTY.md')


def files(catalog, collections, root):
    for name, document in [('catalog.json', catalog), ('collections.json', collections)]:
        data = json.dumps(document, ensure_ascii=False, separators=(',', ':'), sort_keys=True,
                          allow_nan=False).encode()
        if len(data) > MAX_JSON_BYTES:
            raise ValueError(f'Oversized document: {name}')
        yield name, data
    for name in NOTICES:
        yield name, Path(__file__).with_name(name).read_bytes()
    for path in sorted({s['artwork'] for s in catalog['stations'] if s['artwork'] is not None}):
        if not re.fullmatch(r'artwork/[0-9a-f]{64}\.png', path):
            raise ValueError(f'Invalid artwork path: {path}')
        source = root / path
        if source.is_symlink() or source.parent.is_symlink() or not source.is_file():
            raise ValueError(f'Expected regular artwork file: {path}')
        with source.open('rb') as fh:
            data = fh.read(MAX_ARTWORK_BYTES + 1)
        if not data or len(data) > MAX_ARTWORK_BYTES or path != f'artwork/{sha256(data).hexdigest()}.png':
            raise ValueError(f'Damaged or oversized artwork: {path}')
        yield path, data


def stage(destination, catalog, collections, root=assemble.ROOT):
    archive = archive_path(destination)
    if any(p.exists() or p.is_symlink() for p in (destination, archive)):
        raise ValueError(f'Choose a new output directory and archive: {destination}, {archive}')
    validate(catalog, collections)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as work:
        bundle = Path(work) / 'bundle'
        (bundle / 'artwork').mkdir(parents=True)
        packed = Path(work) / 'bundle.zip'
        total = 0
        # Stored entries: no decompressor needed, fixed epoch and file mode, no host metadata.
        with ZipFile(packed, 'x', allowZip64=False) as z:
            for name, data in files(catalog, collections, root):
                total += len(data)
                if total > MAX_BUNDLE_BYTES:
                    raise ValueError('Oversized bundle payload')
                entry = ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                z.writestr(entry, data)
                (bundle / name).write_bytes(data)
        if packed.stat().st_size > MAX_BUNDLE_BYTES:
            raise ValueError('Oversized bundle archive')
        archive.hardlink_to(packed)
        try:
            bundle.rename(destination)
        except OSError:
            archive.unlink()
            raise
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='refresh all final stream checks, no model calls')
    parser.add_argument('--partial', action='store_true', help='allow an incomplete preview only')
    edition = parser.add_mutually_exclusive_group()
    edition.add_argument('--refined', action='store_true', help='offline replay of complete repaired and consolidated cards')
    edition.add_argument('--curated', action='store_true', help='also replay genre checks and automated collections')
    parser.add_argument('--reconsidered', action='store_true', help='include cached reassessment with --curated')
    parser.add_argument('--output', required=True, type=Path, help='new local directory; also writes <output>.v1.zip')
    parser.add_argument('batches', nargs='*', type=Path)
    args = parser.parse_args()
    if args.reconsidered and not args.curated:
        parser.error('--reconsidered requires --curated')
    if any(p.exists() or p.is_symlink() for p in (args.output, archive_path(args.output))):
        parser.error('Output directory and archive must not exist')
    automatic = None
    if args.refined or args.curated:
        if args.partial or args.batches:
            parser.error('Refined and curated editions require the full default batch set')
        from . import checkpoints, curate, refine
        # Release --live is playback only. Never authorize paid editorial work here.
        with checkpoints.exclusive():
            if args.curated:
                preview, automatic = curate.build(reconsidered=args.reconsidered)
            else:
                preview, _, _ = refine.build()
    else:
        preview, _, _ = assemble.load(args.batches, args.partial)
    # Never send captured listener data to a provider during a fresh probe.
    preview = {**preview, 'stations': [
        {**s, 'urls': [url for url in s['urls'] if not hold_reason(s, url)]}
        for s in preview['stations']]}
    options = {s['id']: dict.fromkeys(s['urls'], s['id']) for s in preview['stations']}
    checks = verify.verify(options, fetch=harvest.fetch if args.live else None, refresh=args.live, cache=CACHE)
    catalog, collections, unavailable = build(preview, checks, harvest.candidates(), datetime.now(timezone.utc),
                                              automatic=automatic)
    archive = stage(args.output, catalog, collections)
    print(args.output, archive, catalog['station_count'], 'stations;', sum(len(s['streams']) for s in catalog['stations']),
          'streams;', len(collections['collections']), 'collections; unavailable:', unavailable)


if __name__ == '__main__':
    main()
