"""Check a staged bundle offline and prepare private listening and playback notes."""
import argparse
from collections import Counter
from hashlib import file_digest, sha256
import json
from pathlib import Path
from zipfile import ZipFile

from . import assemble, listening, release
from .util import write_json_atomic


def inspect_bundle(root):
    catalog = json.loads((root / 'catalog.json').read_text())
    collections = json.loads((root / 'collections.json').read_text())
    release.validate(catalog, collections)
    if catalog['preview'] is not False:
        raise ValueError('Expected a full release candidate')
    archive = release.archive_path(root)
    if archive.stat().st_size > release.MAX_BUNDLE_BYTES:
        raise ValueError('Oversized archive')
    with ZipFile(archive) as bundle:
        members = set(bundle.namelist())
        expected = set()
        for name, data in release.files(catalog, collections, root):
            expected.add(name)
            if (name not in members or bundle.getinfo(name).file_size != len(data) or bundle.read(name) != data
                    or (root / name).read_bytes() != data):
                raise ValueError(f'Bundle mismatch: {name}')
        actual = {p.relative_to(root).as_posix() for p in root.rglob('*') if not p.is_dir()}
        if actual != expected or sorted(bundle.namelist()) != sorted(expected):
            raise ValueError('Unexpected bundle contents')
    with archive.open('rb') as stream:
        checksum = file_digest(stream, sha256).hexdigest()
    return catalog, collections['collections'], checksum


def review(preview, catalog, lineup, extras=()):
    original = {release.public_id(s['id']): s for s in preview['stations']}
    final = {s['id']: s for s in catalog['stations']}
    if not preview['complete'] or final.keys() - original.keys():
        raise ValueError('Expected matching full preview')
    removed, promoted, held = [], [], []
    reasons = Counter()
    failed = 0
    for key, before in original.items():
        after = final.get(key)
        label = {'id': key, 'name': before['name']}
        holds = [release.hold_reason(before, url) for url in before['urls']]
        reasons.update(reason for reason in holds if reason)
        failed += holds.count(None) - (len(after['urls']) if after else 0)
        if not after:
            (held if all(holds) else removed).append(label)
            continue
        if not set(after['urls']) <= set(before['urls']) or before['source_ids'] != after['source_ids']:
            raise ValueError(f'Preview mismatch: {key}')
        if before['urls'][0] not in after['urls']:
            promoted.append(label)

    previous = {c['id']: [release.public_id(k) for k in c['station_ids']] for c in preview['collections']}
    memberships = {c['id']: c['station_ids'] for c in lineup}
    appearances = Counter(key for ids in memberships.values() for key in ids)
    # The release order and primary URL can both differ from the preview.
    queue = dict.fromkeys([*catalog['featured'], *(ids[0] for ids in memberships.values()),
                           *(release.public_id(key) for key in extras)])
    if missing := queue.keys() - final.keys():
        raise ValueError(f'Unknown or unavailable listening picks: {sorted(missing)}')
    view = {key: {**final[key], 'best': final[key]['streams'][0]} for key in queue}
    report = {
        'generated_at': catalog['generated_at'], 'stations': len(final),
        'streams': sum(len(s['urls']) for s in final.values()),
        'artwork_stations': sum(bool(s['artwork']) for s in final.values()),
        'countries': len({s['country'] for s in final.values() if s['country']}),
        'featured': catalog['featured'], 'unavailable': removed, 'fallbacks': promoted,
        'held_stations': held, 'held_streams': reasons, 'failed_streams': failed,
        'collection_sizes': {k: len(v) for k, v in memberships.items()},
        'distinct_picks': len(appearances), 'placements': appearances.total(),
        'suppressed': sorted(previous.keys() - memberships.keys()),
        'reselected': [k for k, ids in memberships.items() if ids != previous.get(k)],
        'listening': [{'id': key, 'name': final[key]['name'],
                       'opens': [c['name'] for c in lineup if c['station_ids'][0] == key]}
                      for key in queue],
    }
    return report, listening.playlist(view, list(queue))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--preview', type=Path, default=assemble.ROOT / 'catalog-curated.json')
    parser.add_argument('--listen', action='append', default=[], help='extra preview or release ID; repeatable')
    args = parser.parse_args()
    catalog, lineup, checksum = inspect_bundle(args.candidate)
    report, queue = review(json.loads(args.preview.read_text()), catalog, lineup, args.listen)
    report['sha256'] = checksum
    notes = args.candidate.with_name(args.candidate.name + '.review.json')
    playlist = args.candidate.with_name(args.candidate.name + '.m3u8')
    write_json_atomic(notes, report)
    playlist.write_text(queue, encoding='utf-8')
    print(notes, playlist, checksum)


if __name__ == '__main__':
    main()
