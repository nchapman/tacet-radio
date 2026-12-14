import json
import sqlite3
from pathlib import Path

import pytest

from tacet_radio import assemble, checkpoints, listening, renditions
from tacet_radio.editorial import digest
from tacet_radio.staged import GENRE_VERSION


def inputs(*stations):
    groups, shortlist, verified = {}, {}, {}
    for i, station in enumerate(stations):
        key = station.get('id', f'rb-{i}')
        name = station.get('name', 'Jazz FM')
        row = {'countrycode': station.get('country', 'CA'), 'language': station.get('language', ''),
               'state': station.get('state', ''), 'iso_3166_2': '', 'geo_lat': None, 'geo_long': None,
               'homepage': station.get('page', 'https://jazz.example/'), 'hold': None}
        groups[key] = {'listings': {key: row}, 'name': name}
        best = {'url': station.get('url', f'https://stream.example/{key}'),
                'source_id': station.get('source', key), 'verified': True, 'codec': station.get('codec', 'mp3'),
                'bitrate': station.get('rate', 192), 'channels': 2}
        verified[key] = {'checks': [best], 'best': best}
        shortlist[key] = {'state': {'name': name, 'metadata': [dict(row, domain=station.get('domain', 'jazz.example'))]},
                          'probabilities': {'include': station.get('score', 0.8)}, 'best': best,
                          'identity_review': station.get('review', False)}
    return groups, shortlist, verified


def test_provider_renditions_keep_channel_and_edition_parameters_distinct():
    jazz = 'https://stream.radiofrance.fr/fipjazz/fipjazz_hifi.m3u8'
    assert renditions.mount(jazz) == ('radiofrance', 'fipjazz')
    assert renditions.mount(jazz + '?id=radiofrance') == renditions.mount(jazz)
    assert renditions.mount(jazz + '?region=south') is None
    assert renditions.mount(jazz.replace('fipjazz', 'fiprock', 1)) is None
    assert renditions.mount(jazz.replace('stream.radiofrance.fr', 'stream.example')) is None


def test_assembly_requires_resolved_suffix_without_invalidating_legacy_prefix(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    checkpoints.ROOT.mkdir(parents=True)
    Path('editorial').mkdir()
    Path('editorial/stations.toml').write_text('[stations]')
    groups, shortlist, verified = inputs(
        {'name': 'Quiet', 'score': 0.3},
        {'name': 'FIP Jazz', 'page': 'https://fip.fr/jazz', 'url': 'https://icecast.radiofrance.fr/fipjazz-hifi.aac'},
        {'name': 'FIP Jazz', 'page': 'https://radiofrance.fr/fip/radio-jazz', 'domain': 'radiofrance.fr',
         'url': 'https://stream.radiofrance.fr/fipjazz/fipjazz_hifi.m3u8'},
        {'name': 'FIP Jazz', 'page': 'https://radiofrance.fr/fip/other',
         'url': 'https://stream.radiofrance.fr/fiprock/fiprock.m3u8'})
    with sqlite3.connect('data/registry.sqlite') as db:
        db.execute('CREATE TABLE candidates (id TEXT, present INTEGER, eligible INTEGER, payload TEXT)')
        for key, group in groups.items():
            group['urls'] = []
            verified[key]['best']['format'] = 'audio'
            group['listings'][key].update(url=verified[key]['best']['url'], url_resolved='')
            db.execute('INSERT INTO candidates VALUES (?,1,1,?)', (key, json.dumps(group)))
    cards, _ = listening.build(groups, shortlist, verified)
    ready = {'rb-0': cards.pop('rb-0')}
    for name, value in [('listening', ready), ('listening-review', cards), ('verified', verified),
                        ('shortlist', shortlist), ('homepages', {}), ('banks', {'channels': {}})]:
        Path('data', name + '.json').write_text(json.dumps(value))
    view, order, audit = checkpoints.production_view()
    assert order[0] == 'rb-0' and set(order[1:]) == {'rb-2', 'rb-3'}
    assert audit['rb-1']['target'] == 'rb-2' and len(view['rb-2']['alternates']) == 1
    assert audit['rb-3']['target'] == 'rb-3'
    def batch(offset, keys, frozen, snapshot):
        return {'rows': {k: {'status': 'unknown'} for k in keys}, 'inputs': frozen, 'snapshot': snapshot,
                'offset': offset, 'catalog': {'genre_model': GENRE_VERSION, 'station_count': 0, 'stations': []}}
    prefix = batch(0, order[:1], checkpoints.fingerprint(checkpoints.BASE), digest(ready))
    (checkpoints.ROOT / '0-1.json').write_text(json.dumps(prefix))
    with pytest.raises(ValueError, match='Incomplete coverage'):
        assemble.load([], False, decisions={})
    suffix = batch(1, order[1:], checkpoints.fingerprint(), digest(view))
    path = checkpoints.ROOT / '1-3.json'
    path.write_text(json.dumps(suffix))
    catalog, report, _ = assemble.load([], False, decisions={})
    assert catalog['complete'] and report['review_queue'] == audit and report['processed'] == 3
    path.write_text(json.dumps(dict(suffix, inputs=prefix['inputs'], snapshot=prefix['snapshot'])))
    with pytest.raises(ValueError, match='Stale input snapshot'):
        assemble.load([], False, decisions={})


def test_collect_all_verified_options_once_and_choose_lossless():
    data = inputs({'name': 'Jazz FM 320k AAC', 'rate': 320}, {'name': 'Jazz FM (HLS FLAC)', 'codec': 'flac'})
    _, _, verified = data
    verified['rb-0']['checks'].extend([verified['rb-1']['best'], {'source_id': 'rb-0', 'verified': False}])
    view, _ = listening.build(*data)
    assert list(view) == ['rb-1']
    row = view['rb-1']
    assert row['name'] == 'Jazz FM' and row['members'] == ['rb-0', 'rb-1']
    assert row['best']['codec'] == 'flac'
    assert row['alternates'] == [verified['rb-0']['best']]


@pytest.mark.parametrize('left,right', [({'state': 'AB'}, {'state': 'BC'}),
                                       ({'language': 'french'}, {'language': 'english'}),
                                       ({}, {'country': 'US'}), ({}, {'name': 'Jazz FM Classic'}),
                                       ({}, {'id': 'curated'}), ({}, {'page': 'https://other.example'})])
def test_no_guessing_identity_from_name_or_network(left, right):
    view, _ = listening.build(*inputs(left, right))
    assert len(view) == 2


def test_shared_url_with_conflicting_names_goes_to_review_not_merged():
    url = 'https://stream.example/live'
    view, report = listening.build(*inputs({'url': url}, {'name': 'Another FM', 'url': url}))
    assert len(view) == 2 and report['review'] == 2
    assert report['conflicts']['shared_stream'] == [['rb-0', 'rb-1']]
    assert not report['listening_order'] and not report['browse_order']


def test_sparse_listing_cannot_bridge_conflicting_regional_services():
    view, _ = listening.build(*inputs({'state': 'AB'}, {}, {'state': 'BC'}))
    assert len(view) == 3


def test_homepage_match_cannot_carry_a_transitive_stream_match():
    view, report = listening.build(*inputs({}, {'url': 'https://x.example/live'},
                                           {'url': 'https://x.example/live', 'page': 'https://other.example'}))
    assert len(view) == 2 and report['review'] == 2
    assert sorted(k for r in view.values() for k in r['members']) == ['rb-0', 'rb-1', 'rb-2']


def test_only_borrowed_audio_and_previous_identity_flags_stay_in_review():
    view, report = listening.build(*inputs({'source': 'rb-1'}, {'name': 'Jazz 2', 'review': True}))
    assert report['review'] == 2 and not report['browse_order']
    assert view['rb-0']['best'] is None


def test_diverse_listening_order_does_not_exclude_siblings_or_low_rates():
    view, report = listening.build(*inputs({'name': 'A', 'score': 0.95}, {'name': 'B', 'score': 0.91},
                                           {'name': 'C', 'country': 'FR', 'domain': 'a.example'},
                                           {'name': 'D', 'country': 'MX', 'domain': 'b.example', 'rate': 24}))
    assert report['browse_order'] == ['rb-0', 'rb-2', 'rb-3', 'rb-1']
    assert report['listening_order'] == ['rb-0', 'rb-2']
    assert listening.playlist(view, report['listening_order']).splitlines() == [
        '#EXTM3U', '#EXTINF:-1,CA · A', 'https://stream.example/rb-0',
        '#EXTINF:-1,FR · C', 'https://stream.example/rb-2']


def test_playlist_rejects_line_injection():
    view, _ = listening.build(*inputs({'url': 'https://radio.example/\n#EXTINF:0'}))
    with pytest.raises(ValueError, match='playlist URL'):
        listening.playlist(view, ['rb-0'])


def test_refuse_stale_checks():
    groups, shortlist, verified = inputs({})
    verified['rb-0']['best'] = None
    with pytest.raises(ValueError, match='shortlist'):
        listening.build(groups, shortlist, verified)
