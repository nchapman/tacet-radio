import json
from uuid import UUID

import pytest

from tacet_radio.registry import candidates
from tacet_radio.triage import triage


def listing(n, name='Radio One', **extra):
    return {'stationuuid': str(UUID(int=n)), 'name': name, 'countrycode': 'CA',
            'homepage': 'https://example.org/station', 'url': f'https://audio.example.org/{n}',
            'lastcheckok': 1, **extra}


def report(*rows):
    return triage(candidates(list(rows), {})[0])


def test_alternatives_share_one_assessment_without_dropping_low_quality_options():
    rows = [listing(1, 'Music (128k MP3)'), listing(2, 'MUSIC (HLS FLAC)'),
            listing(3, 'Music 16 kbps', codec='AAC', bitrate=16)]
    result = report(*rows)
    assert result == report(*reversed(rows))
    assert result['counts'] == {'assess_together': 3}
    assert result['first_pass_units'] == 1
    assert list(result['cohorts'][0]) == result['queues']['assess_together']


@pytest.mark.parametrize('changes', [
    {'name': 'Radio One Classic'}, {'name': 'Radio One 2'}, {'name': 'Radio One Toronto'},
    {'countrycode': 'US'}, {'countrycode': ''}, {'homepage': 'https://example.org/other'},
])
def test_channel_and_location_signals_are_preserved(changes):
    assert report(listing(1), listing(2, **changes))['counts'] == {'ready': 2}


def test_conflicting_regions_are_not_assessed_together():
    assert report(listing(1, state='Ontario'), listing(2, state='Alberta'))['counts'] == {'identity_review': 2}


def test_overlapping_stream_and_name_matches_do_not_chain_or_leak_stream_tokens():
    result = report(listing(1, 'Other', url='https://edge.example.org/foo?token=secret'),
                    listing(2, url_resolved='http://edge.example.org/foo?token=secret'), listing(3))
    assert result['counts'] == {'identity_review': 3}
    assert result['cohorts'] == []
    assert len(result['identity_evidence']) == 2
    assert 'secret' not in json.dumps(result)


def test_held_sources_cannot_link_stations_or_displace_editorial_identity():
    a, b, c = listing(1), listing(2, 'Other'), listing(3, 'Local')
    a['url'] = b['url']
    decisions = {'stations': {'local': {'name': 'Local', 'uuids': [a['stationuuid'], c['stationuuid']]}},
                 'holds': {a['stationuuid']: 'wrong service'}}
    assert triage(candidates([a, b, c], decisions)[0])['counts'] == {'ready': 2}
    decisions.pop('holds')
    result = triage(candidates([a, b, c], decisions)[0])
    assert result['queues']['ready'] == ['local']
    assert result['counts']['identity_review'] == 1


def test_quality_concerns_partition_candidates_and_leave_unknown_rates_alone():
    result = report(listing(1, 'Unknown', bitrate=0), listing(2, 'Speech', bitrate=48, codec='AAC'),
                    listing(3, 'Stream Demo'), listing(4, 'Sparse', homepage='null'),
                    listing(5, 'Low', bitrate=32, codec='MP3'), listing(6, 'A long keyword, ' * 14))
    assert result['counts'] == {'ready': 2, 'possible_demo': 1, 'sparse_metadata': 1,
                                'very_low_rate': 1, 'long_list_name': 1}
    assert len({key for ids in result['queues'].values() for key in ids}) == 6


def test_large_branded_series_is_reviewable_but_not_a_blocklist():
    rows = [listing(n, f'Public Radio City {n}') for n in range(1, 26)]
    result = report(*rows)
    assert result['counts'] == {'ready': 25}
    assert result['bulk_review'][0]['distinct_names'] == 25
    assert report(*rows[:-1])['bulk_review'] == []


def test_empty_registry():
    assert triage({})['first_pass_units'] == 0
