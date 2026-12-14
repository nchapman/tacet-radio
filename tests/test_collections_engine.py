from copy import deepcopy
import json

import pytest

from tacet_radio.collections_engine import sequence


def brief(key):
    return {'id': key, 'name': key.title(), 'description': 'Unusual recordings.',
            'criteria': 'Rare records', 'sequence': 'Contrast', 'pattern': 'archives'}


def cards(keys):
    return [{'id': k, 'name': f'Station {k}', 'urls': [f'https://cdn.example/{k}'],
             'homepage': None, 'network_id': None, 'genres': ['jazz']} for k in keys]


def fits(keys):
    return {k: {'score': 3, 'reason': f'Archive {k}', 'facet': 'tapes'} for k in keys}


def test_release_shape_threshold_and_suppressed_briefs_do_not_spend_openers():
    stations = cards('abcdefgh')
    scores = fits('abcdefghx')
    scores['g']['score'] = 2
    scores['h']['score'] = 0
    thin = deepcopy(scores)
    thin['f']['score'] = 1
    rows, audit = sequence(stations, [brief('thin'), brief('full'), brief('empty')],
                           {'thin': thin, 'full': scores}, {})
    assert rows == [{'id': 'full', 'name': 'Full', 'description': 'Unusual recordings.',
                     'station_ids': list('abcdef')}]
    assert audit['empty']['suppressed'] and audit['thin']['suppressed']
    assert not audit['full']['suppressed']
    assert json.loads(json.dumps(audit))['full']['picks'][0] == {'id': 'a', **scores['a']}


def test_defining_opener_then_range_stable_under_irrelevant_changes():
    stations = cards('abcdefg')
    scores = fits('abcdefg')
    scores['g']['score'] = scores['a']['score'] = 4
    scores['b']['facet'] = ' TAPES! '
    scores['d']['facet'] = 'acetates'
    original = deepcopy((stations, scores))
    result = sequence(stations, [brief('one')], {'one': scores}, {})
    assert result[0][0]['station_ids'][:3] == ['a', 'd', 'g']
    assert (stations, scores) == original
    stations[3].update(country='JP', featured=True)
    assert sequence(stations[::-1], [brief('one')], {'one': scores}, {}) == result


def test_primary_genre_breaks_ties_between_equal_facets():
    stations = cards('abcdef')
    stations[-1]['genres'] = ['folk']
    rows, _ = sequence(stations, [brief('one')], {'one': fits('abcdef')}, {})
    assert rows[0]['station_ids'][:2] == ['a', 'f']


def test_alternates_and_obvious_aliases_do_not_create_depth():
    stations = cards('abcdefghi')
    stations[0]['name'] = 'Rádio Sun'
    stations[1]['name'] = 'Radio-Sun (AAC)'
    stations[2]['streams'] = [{'url': 'http://CDN.example/a/'}]
    stations[3]['source_ids'] = stations[4]['source_ids'] = ['same']
    stations[5]['name'] = 'SomaFM: Groove Salad'
    stations[6]['name'] = 'Groove Salad'
    stations[7]['name'] = 'Groove Salad Classic'
    scores = fits('abcdefghi')
    scores['a']['score'] = 4
    rows, audit = sequence(stations, [brief('one')], {'one': scores}, dict.fromkeys('fgh', 'somafm'))
    assert not rows
    assert audit['one']['duplicates'] == {'b': 'a', 'c': 'a', 'e': 'd', 'g': 'f'}
    assert {p['id'] for p in audit['one']['picks']} == set('adfhi')


def test_bank_explicit_network_and_homepage_space_but_do_not_merge_siblings():
    stations = cards('abcdefg')
    stations[0].update(network_id='music', homepage='https://www.music.example/a')
    stations[2]['network_id'] = 'music'
    stations[3]['homepage'] = 'http://music.example/d'
    rows, _ = sequence(stations, [brief('one')], {'one': fits('abcdefg')}, {'a': 'bank', 'b': 'bank'})
    assert rows[0]['station_ids'] == list('aefgbcd')


def test_rotation_between_briefs_with_a_bounded_set_and_no_forced_weak_opener():
    keys = 'abcdefghijklmnopqrst'
    stations = cards(keys)
    scores = fits(keys)
    strong = deepcopy(scores)
    strong['a']['score'] = 4
    rows, audit = sequence(stations, [brief(k) for k in ('one', 'two', 'three')],
                           {'one': scores, 'two': scores, 'three': strong}, {'a': 'bank', 'b': 'bank'})
    first, second, third = [row['station_ids'] for row in rows]
    assert all(len(row['station_ids']) == 16 for row in rows)
    assert [first[0], second[0], third[0]] == ['a', 'r', 'a']
    assert set(first) | set(second) == set(keys)
    assert 'b' in second and 'a' not in second
    assert set(audit['one']['overflow']) == set(keys) - set(first)


def test_one_bank_cannot_fill_a_collection_by_itself():
    keys = 'abcdefgh'
    stations = cards(keys)
    rows, audit = sequence(stations, [brief('one')], {'one': fits(keys)}, dict.fromkeys('abcdef', 'bank'))
    assert not rows and audit['one']['suppressed']
    assert audit['one']['overexposed'] == list('cdef')


def test_shared_site_and_channel_subtitle_do_not_create_depth():
    stations = cards('abcdef')
    stations[0].update(name='France Musique – La Baroque', homepage='https://www.radiofrance.fr/music')
    stations[1].update(name='La Baroque', homepage='http://radiofrance.fr/')
    rows, audit = sequence(stations, [brief('one')], {'one': fits('abcdef')}, {})
    assert not rows and audit['one']['duplicates'] == {'b': 'a'}


def test_cdnstream_bitrate_variants_do_not_create_depth():
    stations = cards('abcdef')
    for station, delivery in zip(stations, ['2447_96.aac', '2447_192.mp3', '2448_192.mp3']):
        station['urls'] = ['https://ais-sa2.cdnstream1.com/' + delivery]
    rows, audit = sequence(stations, [brief('one')], {'one': fits('abcdef')}, {})
    assert not rows and audit['one']['duplicates'] == {'b': 'a'}


def test_branded_mirrors_with_matching_site_stems_share_one_slot():
    stations = cards('abcdef')
    stations[0].update(name='Funky Corner Radio UK', homepage='https://funkycorner.uk/')
    stations[1].update(name='Funky Corner Radio', homepage='https://funkycorner.it/')
    stations[2].update(name='Funky Corner Jazz', homepage='https://funkycorner.it/jazz')
    rows, audit = sequence(stations, [brief('one')], {'one': fits('abcdef')}, {})
    assert not rows and audit['one']['duplicates'] == {'b': 'a'}


def test_duplicate_ids_rejected():
    with pytest.raises(ValueError, match='Duplicate station'):
        sequence(cards('aa'), [], {}, {})
    with pytest.raises(ValueError, match='Duplicate brief'):
        sequence([], [brief('one'), brief('one')], {}, {})


@pytest.mark.parametrize('families', [{}, dict.fromkeys('ab', 'caprice')])
def test_caprice_brand_suffix_spaces_distinct_programs_without_suppressing_them(families):
    stations = cards('abcdef')
    stations[0].update(name='Funk - Radio Caprice', homepage='http://www.radcap.ru/funk.html',
                       urls=['http://79.111.119.111:8004/funk'])
    stations[1].update(name='Soul Blues - Radio Caprice', homepage='http://radcap.ru/soulblues.html',
                       urls=['http://79.111.14.76:8004/soulblues'])
    rows, audit = sequence(stations, [brief('one')], {'one': fits('abcdef')}, families)
    assert audit['one']['duplicates'] == {}
    assert rows[0]['station_ids'] == list('acdefb')


def test_radio_art_missing_bank_entries_count_for_spacing_not_identity():
    stations = cards('abcdefg')
    stations[0].update(name='Radio Art - Jazz Ballads', homepage='https://www.radioart.com/',
                       urls=['https://live.radioart.com/fJazz_ballads.mp3'])
    stations[1].update(name='Yoga Radio Art', urls=['http://air.radioart.online/hYoga.mp3'])
    stations[2].update(name='Radio Art - Solo Harp', streams=[{'url': 'https://live.radioart.com/fSolo_harp.mp3'}])
    stations[3].update(name='Radio Art - Other', urls=['https://notradioart.com/other'])
    stations[4].update(urls=['https://live.radioart.com/unrelated'])
    families = {'a': 'radio-art'}
    original = deepcopy(stations)
    rows, audit = sequence(stations, [brief('one')], {'one': fits('abcdefg')}, families)
    assert rows[0]['station_ids'] == list('adefgb')
    assert audit['one']['duplicates'] == {}
    assert audit['one']['overexposed'] == ['c']
    assert stations == original and families == {'a': 'radio-art'}
