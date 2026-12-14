import json

import pytest

from tacet_radio import genre_check, staged


STATION = {'name': 'Edited title', 'description': 'Generated copy',
           'genres': ['jazz', 'soul', 'funk'], 'content_type': 'music'}
RUN = {'name': 'Original Montréal feed', 'sources': [{'text': 'Other channels'},
                                                    {'text': 'Bebop, funk and daily news programs.'}],
       'indices': [1], 'facts': [{'fact': 'Generated interpretation'}], 'card': STATION}
JAZZ = {'genre': 'jazz', 'outcome': 'supported', 'reason': 'Bebop in excerpt 1.'}
SOUL = {'genre': 'soul', 'outcome': 'unsupported', 'reason': 'Funk alone does not establish soul.'}
FUNK = {'genre': 'funk', 'outcome': 'supported', 'reason': 'Explicit in excerpt 1.'}
OUTPUT = {'decisions': [FUNK, SOUL, JAZZ], 'content_type': 'mixed',
          'content_reason': 'Daily news programs alongside music in excerpt 1.'}


def test_request_uses_original_context_not_generated_copy():
    payload = genre_check.request(STATION, RUN)
    assert payload['model'] == staged.MODEL and payload['temperature'] == 0
    system, user = payload['messages']
    assert system['content'].startswith(staged.RULES)
    assert json.loads(user['content']) == {
        'feed': RUN['name'], 'genres': STATION['genres'], 'content_type': 'music',
        'excerpts': {'0': RUN['sources'][0]['text'], '1': RUN['sources'][1]['text']}}
    fmt = payload['response_format']
    assert fmt['type'] == 'json_schema' and fmt['json_schema']['strict'] is True
    schema = fmt['json_schema']['schema']
    decision = schema['properties']['decisions']['items']
    for obj in (schema, decision):
        assert obj['additionalProperties'] is False and set(obj['required']) == obj['properties'].keys()
    assert decision['properties']['genre']['enum'] == STATION['genres']
    assert set(decision['properties']['outcome']['enum']) == {
        'supported', 'unsupported', 'uncertain', 'redundant'}


@pytest.mark.parametrize('outcome', ['unsupported', 'uncertain', 'redundant'])
def test_only_supported_labels_survive_in_original_order(outcome):
    removed = {**SOUL, 'outcome': outcome}
    output = {**OUTPUT, 'decisions': [FUNK, removed, JAZZ]}
    assert genre_check.assess(STATION, output) == {
        **OUTPUT, 'valid': True, 'genres': ['jazz', 'funk'], 'decisions': [JAZZ, removed, FUNK]}
    assert output['decisions'] == [FUNK, removed, JAZZ]


def test_content_type_checked_even_without_genres():
    station = {**STATION, 'genres': []}
    output = {**OUTPUT, 'decisions': []}
    assert genre_check.assess(station, output) == {**output, 'valid': True, 'genres': []}
    assert not genre_check.assess(station, OUTPUT)['valid']


@pytest.mark.parametrize('output', [None, [], {}, {**OUTPUT, 'content_type': 'talk'},
                                    {**OUTPUT, 'content_reason': ' '}, {**OUTPUT, 'genres': ['pop']},
                                    {**OUTPUT, 'decisions': None}, {**OUTPUT, 'decisions': [JAZZ, FUNK]}])
def test_invalid_output_abstains_without_changing_type(output):
    result = genre_check.assess(STATION, output)
    assert result == genre_check.assess(STATION, None)
    assert not result['valid'] and result['genres'] == result['decisions'] == []
    assert result['content_type'] == 'music' and result['content_reason']


@pytest.mark.parametrize('item', [None, {}, JAZZ, {**SOUL, 'genre': 'pop'}, {**SOUL, 'genre': []},
                                  {**SOUL, 'outcome': 'keep'}, {**SOUL, 'reason': '\t'},
                                  {**SOUL, 'reason': True}, {**SOUL, 'extra': 1}])
def test_one_bad_decision_invalidates_entire_assessment(item):
    output = {**OUTPUT, 'decisions': [JAZZ, item, FUNK]}
    assert genre_check.assess(STATION, output) == genre_check.assess(STATION, None)


def test_valid_empty_result_is_distinct_from_abstaining_on_mixed_station():
    station = {**STATION, 'genres': ['soul'], 'content_type': 'mixed'}
    result = genre_check.assess(station, {**OUTPUT, 'decisions': [SOUL]})
    assert result['valid'] and result['genres'] == [] and result['decisions'] == [SOUL]
    assert genre_check.assess(station, None)['content_type'] == 'mixed'
