from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from tacet_radio import release

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


def check(url, codec='mp3', verified=True):
    return {'url': url, 'codec': codec, 'verified': verified, 'format': 'audio', 'checked_at': NOW.isoformat()}


@pytest.fixture
def sample():
    def station(key):
        return {'id': key, 'source_ids': [key], 'urls': [f'https://{key}.example/live'], 'artwork': None}
    rows = [station(k) for k in 'ab']
    preview = {'complete': False, 'stations': rows, 'genre_model': 'musicbrainz', 'featured': [],
               'collections': [{'id': 'mix', 'station_ids': ['a']}]}
    checks = {s['id']: {'checks': [check(s['urls'][0], verified=s['id'] == 'a')]} for s in rows}
    registry = {'a': {'listings': {'uid': {'countrycode': 'US', 'language': 'english', 'state': '',
                                           'geo_lat': 0, 'geo_long': None, 'hold': None}, 'held': {'hold': 'wrong'}}}}
    return preview, checks, registry


def test_recheck_promotes_working_alternatives_and_refreshes_stream_facts(sample):
    preview, checks, registry = sample
    preview['stations'][0]['urls'] += ['https://a.example/bad', 'https://a.example/new']
    checks['a']['checks'] += [check('https://a.example/bad', verified=False), check('https://a.example/new', 'flac')]
    catalog, collections, skipped = release.build(preview, checks, registry, NOW)
    assert catalog['preview'] and catalog['station_count'] == 1 and skipped == ['b']
    station = catalog['stations'][0]
    assert station['urls'] == ['https://a.example/new', 'https://a.example/live']
    assert [s['codec'] for s in station['streams']] == ['flac', 'mp3']
    assert not station['featured'] and collections['collections'] == preview['collections']
    assert [s['stationuuid'] for s in station['radiobrowser']] == ['uid']
    assert station['radiobrowser'][0]['geo_lat'] == 0


@pytest.mark.parametrize('offset', [timedelta(hours=24, seconds=1), timedelta(seconds=-1)])
def test_expired_and_future_checks_fail_closed(sample, offset):
    with pytest.raises(ValueError, match='playback evidence'):
        release.build(*sample, NOW + offset)


def test_mismatched_check_does_not_substitute_unlisted_audio(sample):
    sample[1]['a']['checks'][0]['url'] = 'https://elsewhere.example'
    with pytest.raises(ValueError, match='mismatch'):
        release.build(*sample, NOW)


@pytest.mark.parametrize('group', ['featured', 'mix'])
def test_unplayable_handpicked_station_requires_editorial_repair(sample, group):
    if group == 'featured':
        sample[0]['featured'] = ['b']
    else:
        sample[0]['collections'][0]['station_ids'].append('b')
    with pytest.raises(ValueError, match=group):
        release.build(*sample, NOW)


def test_local_bundle_is_complete_or_absent_and_never_overwritten(sample, tmp_path):
    catalog, collections, _ = release.build(*sample, NOW)
    target = tmp_path / 'release'
    path = f'artwork/{sha256(b"logo").hexdigest()}.png'
    catalog['stations'][0]['artwork'] = path
    (tmp_path / 'artwork').mkdir()
    (tmp_path / path).write_bytes(b'wrong')
    with pytest.raises(ValueError, match='Damaged'):
        release.stage(target, catalog, collections, tmp_path)
    assert not target.exists()
    (tmp_path / path).write_bytes(b'logo')
    release.stage(target, catalog, collections, tmp_path)
    assert (target / path).read_bytes() == b'logo'
    assert json.loads((target / 'catalog.json').read_text()) == catalog
    assert json.loads((target / 'collections.json').read_text()) == collections
    with pytest.raises(ValueError, match='new output'):
        release.stage(target, catalog, collections, tmp_path)
