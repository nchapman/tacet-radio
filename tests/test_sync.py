from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import UUID
from zipfile import ZipFile

import pytest

from tacet_radio import reconcile, registry, release, sync, sync_snapshot

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


def listing(i):
    return dict(stationuuid=str(UUID(int=i)), name=f'Channel {i}', url=f'https://stream.example/{i}',
                url_resolved='', homepage='', favicon='', tags='', countrycode='US', state='',
                language='', languagecodes='', codec='MP3', lastchecktime_iso8601='', bitrate=128,
                lastcheckok=int(i != 0))


def check(row, verified=True):
    path = release.CACHE / (sha256(row['url'].encode()).hexdigest() + '.json')
    path.write_text(json.dumps(dict(url=row['url'], verified=verified, format='audio', codec='mp3',
                                    checked_at=NOW.isoformat())))


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(sync_snapshot, '_MIN_ROWS', 10)
    monkeypatch.setattr(sync_snapshot, '_MIN_COUNTRIES', 1)
    monkeypatch.setattr(release, 'CACHE', tmp_path / 'probes')
    release.CACHE.mkdir()
    root = tmp_path / 'state'
    root.mkdir()
    rows = [listing(i) for i in range(31)]
    groups = registry.candidates(rows, {})[0]
    cards = []
    for row in rows[1:]:
        key = 'rb-' + row['stationuuid']
        check(row)
        cards.append(dict(id=key, source_ids=[key], name=row['name'], urls=[row['url']],
                          country='US', genres=['jazz'], description='Music.', artwork=None))
    fits = {r['id']: {'score': 3, 'facet': 'jazz'} for r in cards}
    frozen = {'preview': {'stations': cards, 'genre_model': 'test', 'featured': [cards[0]['id']]},
              'automatic': {'briefs': [{'id': 'mix', 'name': 'Mix', 'description': 'Music.'}],
                            'fits': {'mix': fits}, 'families': {}}}
    state = reconcile.bootstrap(groups, frozen)
    state['editorial'] = sync.policy()
    (root / 'state.json').write_text(json.dumps(state))
    return root, rows


def test_noop_is_reproducible_and_plan_cannot_commit(workspace):
    root, rows = workspace
    first = sync.advance(root, rows, now=NOW)
    second = sync.advance(root, rows[::-1], now=NOW)
    assert not second['changed'] and first['sha256'] == second['sha256']
    before = (root / 'state.json').read_bytes()
    plan = sync.advance(root, [*rows, listing(101)], plan=True)
    assert plan['added_listings'] == plan['pending'] == 1 and plan['calls'] == 0
    assert (root / 'state.json').read_bytes() == before


def test_deletion_and_outage_prune_then_recover_without_regeneration(workspace):
    root, rows = workspace
    check(rows[2], False)
    changed = sync.advance(root, [rows[0], *rows[2:]], now=NOW)
    assert changed['deleted_listings'] == 1 and changed['stations'] == 28
    with ZipFile(root / (changed['sha256'] + '.v1.zip')) as archive:
        catalog = json.loads(archive.read('catalog.json'))
        lineup = json.loads(archive.read('collections.json'))['collections'][0]
        assert not catalog['featured'] and len(lineup['station_ids']) == 16
        assert not {f"tacet-{r['stationuuid']}" for r in rows[1:3]} & set(lineup['station_ids'])
    check(rows[2])
    recovered = sync.advance(root, rows, now=NOW)
    assert recovered['stations'] == 30 and recovered['attempted'] == 0


def test_bad_snapshot_expired_probes_or_widespread_outage_preserve_last_good_state(workspace):
    root, rows = workspace
    sync.advance(root, rows, now=NOW)
    before = (root / 'state.json').read_bytes()
    with pytest.raises(ValueError, match='missing'):
        sync.advance(root, rows[:-3], now=NOW)
    with pytest.raises(ValueError, match='Expired'):
        sync.advance(root, rows, now=NOW + timedelta(days=2))
    for row in rows[1:6]:
        check(row, False)
    with pytest.raises(ValueError, match='loss'):
        sync.advance(root, rows, now=NOW)
    assert (root / 'state.json').read_bytes() == before
    assert len(list(root.glob('*.zip'))) == 1


def test_new_fit_hold_removes_pick_but_not_station_or_prior_score(workspace, monkeypatch):
    root, rows = workspace
    state = json.loads((root / 'state.json').read_text())
    key = 'rb-' + rows[1]['stationuuid']
    state['cards'][key]['fits']['mix']['request'] = 'held-request'
    (root / 'state.json').write_text(json.dumps(state))
    original = sync.editorial
    review = {'stations': {}, 'fits': {'held-request': 'Incorrect match'}}
    monkeypatch.setattr(sync, 'editorial', lambda name: review if name == 'review-holds' else original(name))
    result = sync.advance(root, rows, now=NOW)
    with ZipFile(root / (result['sha256'] + '.v1.zip')) as archive:
        picks = json.loads(archive.read('collections.json'))['collections'][0]['station_ids']
        assert release.public_id(key) not in picks and result['stations'] == 30
    assert json.loads((root / 'state.json').read_text())['cards'][key]['fits']['mix']['score'] == 3


def test_queue_survives_missing_intake_caches_and_removal(workspace):
    root, rows = workspace
    summary = sync.advance(root, rows + [listing(50)], now=NOW)
    assert summary['pending'] == summary['deferred'] == 1
    assert sync.advance(root, rows, now=NOW)['pending'] == 0


@pytest.mark.parametrize('bad', ['{', '{}', '{"checked_at":"yesterday"}', 'null'])
def test_live_refresh_repairs_only_damaged_probe(workspace, monkeypatch, bad):
    root, rows = workspace
    url = rows[1]['url']
    (release.CACHE / (sha256(url.encode()).hexdigest() + '.json')).write_text(bad)
    fetched = []
    monkeypatch.setattr(sync.verify.shutil, 'which', lambda _: 'ffprobe')
    monkeypatch.setattr(sync.harvest, 'fetch', lambda target, limit: fetched.append(target))
    monkeypatch.setattr(sync, 'datetime', type('Clock', (datetime,), {'now': staticmethod(lambda tz: NOW)}))
    monkeypatch.setattr(sync.verify, 'datetime', sync.datetime)
    result = sync.advance(root, rows, live=True, now=NOW)
    assert fetched == [url] and result['stations'] == 29


def test_our_playback_success_keeps_attribution_when_upstream_probe_failed(workspace):
    root, rows = workspace
    rows[1]['lastcheckok'] = 0
    result = sync.advance(root, rows, now=NOW)
    with ZipFile(root / (result['sha256'] + '.v1.zip')) as archive:
        station = json.loads(archive.read('catalog.json'))['stations'][0]
        assert station['streams'][0]['stationuuids'] == [rows[1]['stationuuid']]


def test_an_unchanged_run_reuses_existing_bundle(workspace, monkeypatch):
    root, rows = workspace
    sync.advance(root, rows, now=NOW)
    monkeypatch.setattr(release, 'stage', lambda *args: pytest.fail('Rebuilt unchanged bundle'))
    assert not sync.advance(root, rows, now=NOW)['changed']


def test_schedule_rotates_only_owned_archives_and_retains_rollback(workspace):
    root, rows = workspace
    unrelated = root / 'other.v1.zip'
    unrelated.touch()
    versions = []
    for n in range(3):
        rows[1]['state'] = str(n)
        result = sync.advance(root, rows, now=NOW)
        versions.append(root / (result['sha256'] + '.v1.zip'))
    assert not versions[0].exists() and all(p.exists() for p in versions[1:])
    assert unrelated.exists()


def test_mirror_order_does_not_change_explicit_claim_order(workspace):
    root, rows = workspace
    state = json.loads((root / 'state.json').read_text())
    source = next(iter(state['cards']))
    ids = [r['stationuuid'] for r in rows[1:3]]
    del state['cards']['rb-' + ids[1]]
    state['cards']['station'] = state['cards'].pop(source)
    state['cards']['station']['station'].update(id='station', source_ids=['station'])
    state['featured'] = []
    state['seen']['station'] = 'present'
    (root / 'state.json').write_text(json.dumps(state))
    from unittest.mock import patch
    settings = {'stations': {'station': {'name': 'Station', 'uuids': ids}}}
    original = sync.editorial
    with patch.object(sync, 'editorial', lambda name: settings if name == 'stations' else original(name)):
        first = sync.advance(root, rows, now=NOW)
        assert sync.advance(root, rows[::-1], now=NOW)['sha256'] == first['sha256']
