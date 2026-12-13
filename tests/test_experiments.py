from uuid import UUID

from tacet_radio.experiments import compare


def station(n, **extra):
    return {'stationuuid': str(UUID(int=n)), 'name': f'Local {n}', 'lastcheckok': 1,
            'url': f'https://example.org/{n}', 'homepage': f'https://radio.example.org/{n}',
            'countrycode': 'CA', 'languagecodes': 'en', 'codec': 'MP3', 'bitrate': 128, **extra}


def test_benchmark_and_snapshot_order_do_not_affect_selection():
    rows = [station(i) for i in range(1, 21)]
    control = [{'id': 'legacy', 'radiobrowser': {'stationuuid': rows[-1]['stationuuid']}}]
    result = compare(rows, {}, control)
    assert result['waves'] == compare(rows[::-1], {}, [])['waves']
    assert result['policies']['coverage_boost']['deferred_benchmark_ids'] == ['legacy']
    assert result['policies']['baseline']['benchmark_ids'] == 1
    assert [len(result['waves'][k]) for k in ('sample', 'priority', 'later')] == [10, 10, 0]


def test_half_budget_preserves_small_countries_languages_and_explicit_services():
    rows = [station(i) for i in range(1, 21)]
    rows.extend([station(21, languagecodes='fr'), station(22, countrycode='NZ'), station(23)])
    decisions = {'stations': {'local': {'name': 'Local', 'uuids': [rows[-1]['stationuuid']]}}}
    result = compare(rows, decisions, [])
    policy = result['policies']['coverage_boost']
    assert policy['language_codes'] == policy['country_codes'] == 2
    assert ('local',) in result['waves']['sample']
    assert policy['units'] < 23
    assert len({unit for wave in result['waves'].values() for unit in wave}) == 23


def test_soft_vote_bonus_changes_order_without_requiring_votes():
    rows = [station(i) for i in range(1, 12)] + [station(12, votes=10)]
    result = compare(rows, {}, [])
    assert result['policies']['ten_votes']['units'] == 1
    assert len(result['waves']['sample']) == 6
    assert ('rb-' + rows[-1]['stationuuid'],) in result['waves']['sample']


def test_cohort_stays_whole_and_held_source_cannot_supply_quality():
    rows = [station(1, name='Local (MP3)', bitrate=0), station(2, name='Local (AAC)', homepage='https://radio.example.org/1'),
            station(3, lastcheckok=0, votes=500)]
    result = compare(rows, {}, [])
    assert result['policies']['baseline']['units'] == 1
    assert result['policies']['ten_votes']['units'] == 0
    assert result['policies']['audio_floor']['units'] == 1
    assert len(result['waves']['sample'][0]) == 2
