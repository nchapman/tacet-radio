import json
import sqlite3
import tomllib
from pathlib import Path

import pytest

from tacet_radio.registry import candidates, sync

A = '147a830e-fbc3-4260-9504-6dcc62530923'
B = '4bb85759-d22b-433b-b256-29ad8a6e9ecd'
C = 'dff9392e-26ba-4874-af56-5e4ddbefc270'


def listing(uid, **extra):
    return {'stationuuid': uid, 'name': 'CBC Radio One', 'lastcheckok': 1,
            'url': 'https://example.org/live', **extra}


@pytest.fixture
def db():
    connection = sqlite3.connect(':memory:')
    yield connection
    connection.close()


def current(db):
    return {key: json.loads(payload) for key, payload in db.execute(
        'SELECT id, payload FROM candidates WHERE present AND eligible')}


def test_identical_names_urls_and_network_are_not_identity(db):
    decisions = {'stations': {'toronto': {'name': 'Toronto', 'uuids': [A, B], 'network_id': 'cbc'},
                              'vancouver': {'name': 'Vancouver', 'uuids': [C], 'network_id': 'cbc'}}}
    rows = [listing(A), listing(B), listing(C)]
    sync(db, rows, {})
    assert len(current(db)) == 3
    assert sync(db, rows, decisions)['retired'] == 3
    groups = current(db)
    assert groups.keys() == {'toronto', 'vancouver'}
    assert groups['toronto']['listings'].keys() == {A, B}
    assert groups['vancouver']['listings'].keys() == {C}


def test_replay_ignores_order_and_votes_and_updates_only_changed_station(db):
    sync(db, [listing(A), listing(B)], {})
    ids = current(db).keys()
    assert sync(db, [listing(B, votes=123), listing(A)], {})['written'] == 0
    assert sync(db, [listing(A, name='新しい名前'), listing(B)], {})['written'] == 1
    assert current(db).keys() == ids
    assert sync(db, [listing(B)], {})['retired'] == 1
    assert len(current(db)) == 1
    assert sync(db, [listing(A), listing(B)], {})['written'] == 1
    assert current(db).keys() == ids


def test_held_listing_does_not_remove_alternate_or_admit_broken_only_station(db):
    decisions = {'holds': {A: 'wrong region'}, 'stations': {'service': {'name': 'Service', 'uuids': [A, B]}}}
    sync(db, [listing(A), listing(B, codec='MP3', bitrate=56), listing(C, lastcheckok=0)], decisions)
    assert current(db).keys() == {'service'}
    assert current(db)['service']['listings'][A]['hold'] == 'wrong region'
    assert sync(db, [listing(A)], decisions)['missing_uuids'] == [B]
    assert not current(db)


def test_manual_additions_need_no_upstream_match_and_do_not_invent_health(db):
    decisions = {'stations': {'local': {'name': 'Local', 'urls': ['https://local.example/radio']}}}
    sync(db, [listing(A)], decisions)
    assert current(db)['local'] == {'name': 'Local', 'urls': ['https://local.example/radio'],
                                   'network_id': None, 'listings': {}}


@pytest.mark.parametrize('rows, decisions', [
    ([], {}), ([listing(A), listing(A)], {}), ([listing('invalid')], {}),
    ([listing(A)], {'stations': {'rb-reserved': {'name': 'Station', 'uuids': [A]}}}),
    ([listing(A)], {'stations': {'x': {'name': 'Station', 'urls': ['file:///local']}}}),
    ([listing(A)], {'stations': {'x': {'name': 'X', 'uuids': [B]}, 'y': {'name': 'Y', 'uuids': [B]}}}),
])
def test_invalid_intake_preserves_last_good_registry(db, rows, decisions):
    sync(db, [listing(C)], {})
    before = current(db)
    with pytest.raises(ValueError):
        sync(db, rows, decisions)
    assert current(db) == before


def test_checked_in_cbc_decisions_keep_sister_services_separate():
    path = Path(__file__).parents[1] / 'editorial/stations.toml'
    decisions = tomllib.loads(path.read_text())
    groups, _ = candidates([listing(A), listing(B), listing(C)], decisions)
    toronto = groups['cbc-radio-one-toronto']
    vancouver = groups['cbc-radio-one-vancouver']
    assert toronto['listings'].keys() == {A, B}
    assert vancouver['listings'].keys() == {C}
    assert toronto['network_id'] == vancouver['network_id'] == 'cbc'
