"""Freeze approved curation offline or refresh only playback into a new local stage."""
import argparse
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from . import assemble, collections_engine, harvest, release, release_review, verify
from .registry import _slug
from .util import write_json_atomic


CARD_FIELDS = ('id', 'name', 'country', 'description', 'genres', 'content_type', 'homepage',
               'source_ids', 'artwork', 'artwork_colors', 'network_id')
STATE = 'curation-v1.json'


def validate_state(state):
    preview, automatic = state['preview'], state['automatic']
    rows = preview['stations']
    ids = {row['id'] for row in rows}
    if (preview['complete'] is not True or not rows or len(ids) != preview['station_count']
            or len({release.public_id(k) for k in ids}) != len(rows) or not preview['collections']
            or set(automatic['fits']) != {b['id'] for b in automatic['briefs']}
            or any(not fits.keys() <= ids for fits in automatic['fits'].values())):
        raise ValueError('Incomplete or inconsistent curation')
    assemble.ordered(preview['featured'], ids, 'featured')
    for row in rows:
        urls = row['urls']
        if (row.keys() != {*CARD_FIELDS, 'urls'} or not _slug(row['id']) or row['id'] not in row['source_ids']
                or len(set(urls)) != len(urls) or not all(map(harvest.destination, urls))):
            raise ValueError('Invalid frozen card')
        release.attribution(row, state['registry'], urls)
    lineup, _ = collections_engine.sequence(rows, automatic['briefs'], automatic['fits'], automatic['families'])
    if lineup != preview['collections']:
        raise ValueError('Cannot reproduce approved collection order')


def snapshot(preview, audit, registry):
    # Never copy old stream metadata, evidence, model responses or held URL parameters.
    rows, sources = [], {}
    for station in preview['stations']:
        urls = [u for u in station['urls'] if not release.hold_reason(station, u)]
        rows.append({**{k: station[k] for k in CARD_FIELDS}, 'urls': urls})
        for key in station['source_ids']:
            if key in sources:
                raise ValueError('Duplicate frozen source')
            sources[key] = {'listings': {}}
        for claim in release.attribution(station, registry, urls):
            listings = sources[claim.pop('source_id')]['listings']
            uid = claim.pop('stationuuid')
            listings[uid] = {**claim, 'hold': False}
    frozen = {k: preview[k] for k in ('complete', 'station_count', 'genre_model', 'featured', 'collections')}
    briefs = [{k: b[k] for k in ('id', 'name', 'description')} for b in audit['briefs']]
    fits = {label: {key: {'score': fit['score'], 'facet': fit['facet']} for key, fit in items.items()
                    if fit['score'] in (3, 4)} for label, items in audit['fits'].items()}
    state = {'preview': {**frozen, 'stations': rows}, 'registry': sources,
             'automatic': {'briefs': briefs, 'fits': fits, 'families': audit['families']}}
    validate_state(state)
    return state


def freeze(path, state, root):
    with TemporaryDirectory(dir=path.parent) as work:
        packed = Path(work) / 'frozen.zip'
        with ZipFile(packed, 'x', allowZip64=False) as archive:
            data = json.dumps(state, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
            if len(data) > release.MAX_JSON_BYTES:
                raise ValueError('Oversized frozen curation')
            archive.writestr(ZipInfo(STATE), data)
            for name, data in release.files(state['preview'], {}, root):
                if name.startswith('artwork/'):
                    archive.writestr(ZipInfo(name), data)
        if packed.stat().st_size > release.MAX_BUNDLE_BYTES:
            raise ValueError('Oversized frozen archive')
        with packed.open('rb') as stream:
            digest = file_digest(stream, sha256).hexdigest()
        packed.chmod(0o600)
        path.hardlink_to(packed)
    return digest


def restore(path, digest, root):
    # The digest is pinned separately, not supplied by the archive. Only materialize
    # referenced PNGs, under a newly created private directory, never ZIP paths.
    with path.open('rb') as stream:
        if (path.stat().st_size > release.MAX_BUNDLE_BYTES
                or not re.fullmatch('[0-9a-f]{64}', digest) or file_digest(stream, sha256).hexdigest() != digest):
            raise ValueError('Invalid frozen archive size or SHA-256')
        with ZipFile(stream) as archive:
            names = set(archive.namelist())
            if STATE not in names or len(names) != len(archive.infolist()):
                raise ValueError('Missing or duplicate frozen member')
            for entry in archive.infolist():
                limit = release.MAX_JSON_BYTES if entry.filename == STATE else release.MAX_ARTWORK_BYTES
                if (entry.orig_filename != entry.filename or entry.compress_type != ZIP_STORED
                        or entry.compress_size != entry.file_size or not 0 < entry.file_size <= limit
                        or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)):
                    raise ValueError('Unsafe frozen member')
            state = json.loads(archive.read(STATE))
            validate_state(state)
            paths = {s['artwork'] for s in state['preview']['stations'] if s['artwork'] is not None}
            if names != {STATE, *paths} or not all(re.fullmatch(r'artwork/[0-9a-f]{64}\.png', p) for p in paths):
                raise ValueError('Unexpected frozen artwork')
            (root / 'artwork').mkdir()
            for name in paths:
                data = archive.read(name)
                if name != f'artwork/{sha256(data).hexdigest()}.png':
                    raise ValueError('Damaged frozen artwork')
                (root / name).write_bytes(data)
    return state


def refresh(path, digest, output):
    output.mkdir(mode=0o700)
    with TemporaryDirectory(dir=output) as work:
        root = Path(work)
        state = restore(path, digest, root)
        preview = state['preview']
        # New holds take effect immediately, even for a previously approved pin.
        rows = [{**s, 'urls': [u for u in s['urls'] if not release.hold_reason(s, u)]}
                for s in preview['stations']]
        options = {s['id']: dict.fromkeys(s['urls'], s['id']) for s in rows}
        checks = verify.verify(options, fetch=harvest.fetch, refresh=True, cache=root / 'checks')
        playable = {key for key, result in checks.items() if result['best']}
        if not playable or not set(preview['featured']) <= playable:
            print(json.dumps({'playable_stations': len(playable),
                              'missing_featured': len(set(preview['featured']) - playable), 'blocked': True}))
            raise ValueError('Playback regression')
        catalog, collections, _ = release.build({**preview, 'stations': rows}, checks, state['registry'],
                                                 datetime.now(timezone.utc), automatic=state['automatic'])
        candidate = root / 'candidate'
        archive = release.stage(candidate, catalog, collections, root)
        catalog, lineup, checksum = release_review.inspect_bundle(candidate)
        review, _ = release_review.review(preview, catalog, lineup)
        stations = sum(bool(s['urls']) for s in preview['stations'])
        streams = sum(len(s['urls']) for s in preview['stations'])
        summary = {'baseline_stations': stations, 'baseline_streams': streams, 'stations': review['stations'],
                   'streams': review['streams'], 'failed_streams': review['failed_streams'],
                   'fallbacks': len(review['fallbacks']), 'collections': len(lineup),
                   'suppressed': len(review['suppressed']), 'reselected': len(review['reselected'])}
        blocked = (review['stations'] * 100 < stations * 95 or review['streams'] * 100 < streams * 90
                   or bool(review['suppressed']))
        print(json.dumps({**summary, 'blocked': blocked}), flush=True)
        write_json_atomic(output / 'report.json', {**review, 'summary': summary, 'blocked': blocked,
                                                   'state_sha256': digest, 'sha256': checksum})
        if blocked:
            raise ValueError('Playback or collection regression; candidate withheld')
        archive.rename(output / archive.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    pack = commands.add_parser('freeze')
    pack.add_argument('archive', type=Path)
    stage = commands.add_parser('refresh')
    stage.add_argument('archive', type=Path)
    stage.add_argument('--sha256', required=True)
    stage.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'freeze':
        root = assemble.ROOT
        state = snapshot(json.loads((root / 'catalog-curated.json').read_text()),
                         json.loads((root / 'collection-audit.json').read_text()), harvest.candidates())
        print(freeze(args.archive, state, root))
    else:
        try:
            refresh(args.archive, args.sha256, args.output)
        except Exception as exc:
            # Library exceptions can contain URLs and editorial content. Do not send them to Actions.
            parser.exit(1, f'Refresh failed ({type(exc).__name__}); inspect privately.\n')


if __name__ == '__main__':
    main()
