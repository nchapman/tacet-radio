from datetime import datetime, timezone
from hashlib import sha256
from zipfile import ZipFile

import pytest

from tacet_radio import release, release_review


@pytest.fixture
def candidate(tmp_path):
    now = datetime.now(timezone.utc)
    first = 'https://radio.example/first'
    backup = 'https://radio.example/backup'
    stations = [{'id': key, 'name': key, 'country': 'AU', 'source_ids': [key], 'artwork': None, 'urls': urls}
                for key, urls in [('rb-a', [first, backup]), ('b', ['https://radio.example/b']),
                                  ('c', ['https://radio.example/c?listenerid=private'])]]
    preview = {'complete': True, 'stations': stations, 'genre_model': 'test', 'featured': ['rb-a'],
               'collections': [{'id': 'one', 'name': 'One', 'station_ids': ['rb-a']}]}
    checks = {s['id']: {'checks': [{'url': u, 'checked_at': now.isoformat(), 'format': 'audio', 'codec': 'mp3',
                                    'verified': u != first and s['id'] != 'b'} for u in s['urls']]}
              for s in stations}
    catalog, lineup, _ = release.build(preview, checks, {'rb-a': {'listings': {}}}, now)
    root = tmp_path / 'candidate'
    release.stage(root, catalog, lineup)
    return preview, root


def test_review_uses_promoted_stream_and_separates_policy_from_failures(candidate):
    preview, root = candidate
    catalog, lineup, checksum = release_review.inspect_bundle(root)
    assert checksum == sha256(release.archive_path(root).read_bytes()).hexdigest()
    report, queue = release_review.review(preview, catalog, lineup, ['rb-a'])
    assert report['held_streams'] == {'captured-session': 1}
    assert report['failed_streams'] == 2
    assert report['held_stations'] == [{'id': 'c', 'name': 'c'}]
    assert report['unavailable'] == [{'id': 'b', 'name': 'b'}]
    assert report['fallbacks'] == [{'id': 'tacet-a', 'name': 'rb-a'}]
    assert report['listening'] == [{'id': 'tacet-a', 'name': 'rb-a', 'opens': ['One']}]
    assert queue.splitlines() == ['#EXTM3U', '#EXTINF:-1,AU · rb-a', 'https://radio.example/backup']
    with pytest.raises(ValueError, match='unavailable'):
        release_review.review(preview, catalog, lineup, ['b'])


def test_review_requires_complete_matching_preview(candidate):
    preview, root = candidate
    catalog, lineup, _ = release_review.inspect_bundle(root)
    with pytest.raises(ValueError, match='matching full preview'):
        release_review.review({**preview, 'complete': False}, catalog, lineup)
    preview['stations'][0]['urls'].pop()
    with pytest.raises(ValueError, match='Preview mismatch'):
        release_review.review(preview, catalog, lineup)


@pytest.mark.parametrize('fault', ['directory', 'archive', 'missing', 'modified'])
def test_review_rejects_bundle_drift(candidate, fault):
    _, root = candidate
    if fault == 'directory':
        (root / 'private').write_text('audit')
    elif fault == 'missing':
        with ZipFile(release.archive_path(root), 'w') as archive:
            archive.write(root / 'catalog.json', 'catalog.json')
    elif fault == 'archive':
        with ZipFile(release.archive_path(root), 'a') as archive:
            archive.writestr('private', 'audit')
    else:
        with (root / 'catalog.json').open('a') as out:
            out.write(' ')
    with pytest.raises(ValueError, match='Unexpected bundle contents|Bundle mismatch'):
        release_review.inspect_bundle(root)
