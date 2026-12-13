from copy import deepcopy

import pytest

from tacet_radio.consolidate import consolidate


def station(key, bitrate=128):
    url = f'https://example.org/{key}'
    return {'id': key, 'name': 'Radio', 'country': 'DE', 'network_id': None,
            'source_ids': [key], 'artwork': None, 'artwork_colors': [], 'urls': [url],
            'streams': [{'url': url, 'codec': 'mp3', 'bitrate': bitrate}]}


def bank(primary='a', members='ab', family='radio-bob', basis='mount_and_station_name'):
    return {'channels': {primary: {'members': list(members), 'bank': family, 'basis': basis}},
            'possible_fallback': []}


def test_keeps_bank_identity_and_copy_but_ranks_all_options_and_inherits_art():
    a, b, sibling = station('a'), station('b', 320), station('c')
    a.update(country='', name='Original', source_ids=['a', 'old'])
    b.update(network_id='bob', artwork='art.png', artwork_colors=['red'], source_ids=['b', 'old'])
    b['streams'].extend([a['streams'][0], {'url': 'http://lossless', 'codec': 'flac'}])
    b['urls'] = [s['url'] for s in b['streams']]
    inputs = [b, sibling, a], bank(), set()
    before = deepcopy(inputs)
    result, report = consolidate(*inputs)
    assert inputs == before
    assert report == [{'id': 'a', 'aliases': ['b'], 'basis': 'mount_and_station_name'}]
    other, merged = result
    assert other == sibling
    assert merged == {**a, 'source_ids': ['a', 'old', 'b'], 'artwork': 'art.png',
                      'artwork_colors': ['red'], 'network_id': 'bob', 'country': 'DE',
                      'streams': [b['streams'][2], b['streams'][0], a['streams'][0]],
                      'urls': ['http://lossless', b['urls'][0], a['urls'][0]]}
    assert consolidate(result, inputs[1], set()) == (result, [])


def test_protected_identity_wins_and_two_protected_identities_block_merge():
    a, b = station('a'), station('b')
    a['artwork'], b['artwork'] = 'first.png', 'second.png'
    result, _ = consolidate([a, b], bank(), {'b'})
    assert result[0]['id'] == 'b' and result[0]['artwork'] == 'second.png'
    assert consolidate([a, b], bank(), {'a', 'b'}) == ([a, b], [])


@pytest.mark.parametrize('family,basis', [('somafm', 'somafm_slug'), ('caprice', 'mount_and_track')])
def test_missing_bank_primary_falls_back_deterministically_without_restoring_holds(family, basis):
    banks = bank('a', 'abc', family, basis)
    b, c = station('b'), station('c', 256)
    result, report = consolidate([b, c], banks, {'a'})
    assert report == [{'id': 'c', 'aliases': ['b'], 'basis': basis}]
    assert result[0]['source_ids'] == ['c', 'b']
    assert consolidate([c, b], banks, {'a'}) == (result, report)
    assert consolidate([c], banks, set()) == ([c], [])


@pytest.mark.parametrize('field', ['country', 'state', 'network_id'])
def test_sparse_member_cannot_bridge_conflicts(field):
    rows = [station(k) for k in 'abc']
    rows[0][field], rows[1][field], rows[2][field] = 'one', '', 'two'
    assert consolidate(rows, bank(members='abc'), set()) == (rows, [])


def test_no_inference_from_shared_urls_names_or_unresolved_or_ambiguous_groups():
    rows = [station(k) for k in 'abc']
    for row in rows:
        row.update(urls=rows[0]['urls'], streams=rows[0]['streams'])
    for banks in ({'channels': {}, 'unresolved': {'radio-bob': [['a', 'b']]}},
                  bank(basis='individual'), bank(basis='future'), bank(basis='somafm_slug'),
                  {**bank(), 'possible_fallback': ['b']}):
        assert consolidate(rows, banks, set()) == (rows, [])
    overlap = bank()
    overlap['channels'].update(bank('c', 'bc')['channels'])
    assert consolidate(rows, overlap, set()) == (rows, [])


def test_missing_primary_tie_break_does_not_depend_on_input_order_or_codec_detection():
    b, c = station('b'), station('c')
    for row in (b, c):
        del row['streams'][0]['codec']
    banks = bank('a', 'abc')
    result, report = consolidate([b, c], banks, set())
    assert result[0]['id'] == 'c'
    assert consolidate([c, b], banks, set()) == (result, report)
