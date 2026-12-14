from copy import deepcopy

import pytest

from tacet_radio.intake import normalize_listing
from tacet_radio.review_queue import resolve
from tacet_radio.urls import normalize_url


SHARED = 'https://stream.example/live'


def station(groups, key, name='Radio North', urls=(SHARED,), **metadata):
    row = normalize_listing(dict(countrycode='CA', homepage='https://network.example/',
                                 url=urls[0]) | metadata)
    groups[key] = {'name': name, 'urls': list(urls[1:]), 'listings': {key: dict(row, hold=None)}}
    checks = [dict(source_id=key, url=u, verified=True, format='audio', codec='mp3', bitrate=128)
              for u in urls]
    return {'name': name, 'country': row['countrycode'], 'domain': 'network.example',
            'include': 0.6, 'members': [key], 'basis': 'individual', 'review': ['identity_review'],
            'best': checks[0], 'alternates': checks[1:]}


def endpoints(card):
    return [normalize_url(c['url']) for c in [card['best'], *card['alternates']]]


def test_independent_regional_cards_do_not_inherit_review_or_change_inputs():
    groups = {}
    flagged = {k: station(groups, k, state=k, urls=(SHARED + '?region=' + k,)) for k in ('AB', 'BC')}
    flagged['AB']['review'].append('similar_name')
    before = deepcopy((flagged, groups))
    extra, audit = resolve({}, flagged, groups)
    assert extra == {k: dict(v, review=[]) for k, v in flagged.items()}
    assert {k: (v['action'], v['target']) for k, v in audit.items()} == {
        'AB': ('process', 'AB'), 'BC': ('process', 'BC')}
    extra['AB']['best']['url'] = ''
    assert (flagged, groups) == before


def test_fold_direct_program_with_all_members_unique_options_and_matching_primary():
    groups = {}
    a = station(groups, 'a', urls=('http://STREAM.example:80/live/', SHARED + '/low'))
    b = station(groups, 'b', name='Radio-North', urls=(SHARED + '/lossless', SHARED))
    c = station(groups, 'c', urls=(SHARED + '/other',))
    a['members'].append('c')
    a['alternates'].append(c['best'])
    b['best']['codec'] = 'flac'
    b['include'] = 0.2
    extra, audit = resolve({}, {'a': a, 'b': b}, groups)
    assert list(extra) == ['b']
    assert extra['b']['best'] == b['best'] and extra['b']['include'] == 0.2
    assert extra['b']['members'] == ['a', 'b', 'c'] and not extra['b']['review']
    assert len(endpoints(extra['b'])) == 4
    assert set(endpoints(extra['b'])) == set(endpoints(a) + endpoints(b))
    assert audit['a']['action'] == 'consolidate' and audit['a']['target'] == 'b'
    assert audit['b']['action'] == 'process' and audit['b']['target'] == 'b'
    assert (extra, audit) == resolve({}, {'b': b, 'a': a}, groups)


def test_existing_alternate_reserves_endpoint_even_when_new_card_has_higher_quality():
    groups = {}
    ready = {'r': dict(station(groups, 'r', urls=(SHARED + '/own', SHARED)), review=[])}
    a = station(groups, 'a', urls=('http://stream.example/live/', SHARED + '/clean'))
    a['best']['codec'] = 'flac'
    before = deepcopy(ready)
    extra, audit = resolve(ready, {'a': a}, groups)
    assert ready == before
    assert extra['a']['best'] == a['alternates'][0] and extra['a']['alternates'] == []
    assert audit['a']['removed'] == {'stream.example/live': 'reserved_by_ready'}


@pytest.mark.parametrize('left,right', [({'state': 'AB'}, {'state': 'BC'}),
                                        ({'language': 'french'}, {'language': 'english'}),
                                        ({'countrycode': 'US'}, {}),
                                        ({'geo_lat': 51.5}, {'geo_lat': 52.5}),
                                        ({'homepage': 'https://network.example/west'},
                                         {'homepage': 'https://network.example/east'})])
def test_sparse_listing_cannot_bridge_incompatible_editions(left, right):
    groups = {}
    a = station(groups, 'a', urls=(SHARED, SHARED + '/left'), **left)
    b = station(groups, 'b')
    c = station(groups, 'c', urls=(SHARED, SHARED + '/right'), **right)
    extra, audit = resolve({}, {'a': a, 'b': b, 'c': c}, groups)
    assert set(extra) == {'a', 'c'}
    assert all(endpoints(extra[k]) == endpoints(card)[1:] for k, card in [('a', a), ('c', c)])
    assert audit['b']['action'] == 'hold' and audit['b']['target'] is None


def test_registry_only_sibling_vetoes_direct_and_playlist_but_not_independent_feed():
    groups = {}
    playlist = 'https://radio.example/other.pls'
    a = station(groups, 'a', name='Network Jazz', urls=(playlist, SHARED), url_resolved=SHARED)
    a['best']['format'] = 'playlist'
    station(groups, 'outside', name='Network Blues', urls=(SHARED + '/redirect',), url_resolved=SHARED)
    b = station(groups, 'b', name='Network Jazz', urls=(SHARED, SHARED + '/jazz'))
    extra, audit = resolve({}, {'a': a, 'b': b}, groups)
    assert list(extra) == ['b'] and endpoints(extra['b']) == ['stream.example/live/jazz']
    assert audit['a']['action'] == 'hold'
    assert set(audit['a']['removed'].values()) == {'different_programs', 'disputed_playlist_target'}


def test_same_brand_and_mount_do_not_identify_different_programs():
    groups = {}
    url = 'https://drive.uber.radio/uber/crbach/icecast.audio'
    a = station(groups, 'a', 'Classical Radio - Bach', (url,))
    b = station(groups, 'b', 'C.R. - Bach', (url,))
    assert len(resolve({}, {'a': a, 'b': b}, groups)[0]) == 1
    c = station(groups, 'c', 'C.R. - Bach Plus', (url,))
    extra, audit = resolve({}, {'a': a, 'b': b, 'c': c}, groups)
    assert not extra and len(audit) == 3 and all(d['action'] == 'hold' for d in audit.values())


def test_no_chain_merge_or_cross_group_endpoint():
    groups = {}
    a = station(groups, 'a')
    b = station(groups, 'b', urls=(SHARED, SHARED + '/bridge'))
    c = station(groups, 'c', urls=(SHARED + '/bridge', SHARED + '/third'))
    extra, audit = resolve({}, {'c': c, 'b': b, 'a': a}, groups)
    assert sorted(v['members'] for v in extra.values()) == [['a', 'b'], ['c']]
    assert sorted(u for card in extra.values() for u in endpoints(card)) == [
        'stream.example/live', 'stream.example/live/third']
    assert audit['a']['target'] == audit['b']['target'] != audit['c']['target']


def test_cannot_promote_non_card_member_or_borrow_audio():
    groups = {}
    a = station(groups, 'a')
    b = station(groups, 'b', urls=(SHARED + '/b',))
    a['members'].append('b')
    a['alternates'].append(b['best'])
    station(groups, 'outside', name='Network Two')
    c = dict(station(groups, 'c', urls=(SHARED + '/c',)), best=None, review=['borrowed_only'])
    extra, audit = resolve({}, {'a': a, 'c': c}, groups)
    assert not extra and all(d['action'] == 'hold' for d in audit.values())
    assert audit['a']['reason'] == 'no_clean_primary' and audit['c']['reason'] == 'borrowed_only'


@pytest.mark.parametrize('change', [{'verified': False}, {'source_id': 'unknown'},
                                    {'url': 'https://elsewhere.example'}, {'url': 'invalid'}])
def test_reject_impossible_verification(change):
    groups = {}
    card = station(groups, 'a')
    card['best'].update(change)
    with pytest.raises(ValueError):
        resolve({}, {'a': card}, groups)


def test_reject_overlapping_sources_and_stale_views():
    groups = {}
    a = station(groups, 'a')
    b = station(groups, 'b')
    with pytest.raises(ValueError):
        resolve({'a': dict(a, review=[])}, {'a': a}, groups)
    with pytest.raises(ValueError):
        resolve({}, {'a': dict(a, members=['a', 'b']), 'b': b}, groups)
    with pytest.raises(ValueError):
        resolve({}, {'a': a}, {})


def test_reused_provider_mount_is_not_independent_or_a_merge_signal():
    groups = {}
    bank = 'https://streams.fluxfm.de/event01/'
    page = 'https://www.fluxfm.de/'
    a = station(groups, 'a', 'FluxFM B-Funk', (bank + 'mp3-128/audio',), homepage=page)
    station(groups, 'outside', 'FluxFM Vegan Radio', (bank + 'aac-64/audio',), homepage=page)
    b = station(groups, 'b', 'FluxFM B-Funk', ('https://streams.fluxfm.de/bfunk/mp3-128/audio',),
                homepage=page)
    extra, audit = resolve({}, {'a': a, 'b': b}, groups)
    assert list(extra) == ['b']
    assert audit['a']['action'] == 'hold'
    assert list(audit['a']['removed'].values()) == ['disputed_bank_mount']


def test_hold_unknown_review_signals_out_of_processing():
    groups = {}
    card = station(groups, 'a')
    card['review'].append('future_flag')
    with pytest.raises(ValueError):
        resolve({}, {'a': card}, groups)


def test_reject_incompatible_members_already_in_one_card():
    groups = {}
    a = station(groups, 'a', state='AB')
    b = station(groups, 'b', state='BC', urls=(SHARED + '/b',))
    a['members'].append('b')
    a['alternates'].append(b['best'])
    with pytest.raises(ValueError, match='members'):
        resolve({}, {'a': a}, groups)


def test_quality_labels_not_channel_numbers_are_discarded():
    groups = {}
    a = station(groups, 'a', 'Eclectic 24')
    b = station(groups, 'b', 'Eclectic 24 - High')
    assert len(resolve({}, {'a': a, 'b': b}, groups)[0]) == 1
    station(groups, 'other', 'Eclectic 25')
    assert not resolve({}, {'a': a, 'b': b}, groups)[0]
