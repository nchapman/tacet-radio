from copy import deepcopy
import json

import pytest
import requests

from tacet_radio import enrich, staged
from tacet_radio.editorial import digest
from tacet_radio.rewrite import rewrite


CARD = {'title': 'Jazz North', 'description': 'Weekly studio concerts by Montréal jazz musicians.',
        'genres': ['jazz'], 'content_type': 'music'}


@pytest.fixture
def rejection():
    return {'name': 'Jazz North', 'stratum': 'reused', 'status': 'rejected',
            'sources': [{'url': 'https://radio.example/', 'text': 'Jazz South plays soul.'},
                        {'url': 'https://radio.example/north',
                         'text': 'Jazz North: weekly studio concerts by Montréal jazz musicians.'}],
            'indices': [1], 'attribution': 'North channel page',
            'facts': [{'source': 1, 'fact': CARD['description'],
                       'quote': 'weekly studio concerts by Montréal jazz musicians.'}],
            'candidate': {**CARD, 'genres': ['jazz', 'soul']}, 'verdict': 'Soul belongs to Jazz South.',
            'calls': {'identify': 'id', 'extract': 'facts', 'write': 'original', 'verify': 'rejection'}}


@pytest.fixture
def router(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path / 'calls')
    calls = []
    outputs = {'rewrite': CARD, 'verify': {'approved': True, 'reason': 'Supported for North.'}}

    def post(url, **kwargs):
        payload = kwargs['json']
        calls.append(payload)
        stage = payload['response_format']['json_schema']['name']
        choice = {'message': {'content': json.dumps(outputs[stage])}, 'finish_reason': 'stop'}
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps({'choices': [choice], 'usage': {'cost': .001}}).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)
    return calls, outputs


def test_rewrite_and_blind_full_verification_deduplicate_and_replay(router, rejection):
    calls, _ = router
    original = deepcopy(rejection)
    runs = {'a': rejection, 'b': rejection}
    rows = rewrite(runs, 'key', .01)
    assert rows == rewrite(runs, None, 0)
    assert rejection == original
    writer, verifier = calls
    assert writer['model'] == staged.MODEL
    assert writer['response_format']['json_schema']['schema'] == staged.CARD_SCHEMA
    system, user = writer['messages']
    assert 'Abstain' in system['content'] and 'identity is uncertain' in system['content']
    data = json.loads(user['content'])
    assert data == {'feed': original['name'], 'genre_ids': staged.GENRES, 'facts': original['facts'],
                    'excerpts': {'0': original['sources'][0]['text'], '1': original['sources'][1]['text']},
                    'rejected': original['candidate'], 'critique': original['verdict']}
    assert verifier == staged.request_for('verify', {**original, 'candidate': CARD}, cards=True)
    expected = {**original, 'candidate': CARD, 'card': CARD, 'status': 'draft', 'verdict': 'Supported for North.',
                'calls': {**original['calls'], 'rewrite': digest(writer), 'reverify': digest(verifier)}}
    assert rows == {'a': expected, 'b': expected}


@pytest.mark.parametrize('change, status', [({'description': ''}, 'abstained'),
                                            ({'description': 'x' * 201}, 'invalid'),
                                            ({'genres': ['Jazz']}, 'invalid')])
def test_no_shorten_retry_or_verification_without_valid_card(router, rejection, change, status):
    calls, outputs = router
    outputs['rewrite'] = {**CARD, **change}
    row = rewrite({'a': rejection}, 'key', .01)['a']
    assert len(calls) == 1 and row['status'] == status
    assert not {'candidate', 'verdict', 'card'} & row.keys()
    assert row['calls'] == {**rejection['calls'], 'rewrite': digest(calls[0])}


@pytest.mark.parametrize('approval, status', [(False, 'rejected'), ('true', 'invalid')])
def test_verifier_failure_never_returns_card(router, rejection, approval, status):
    calls, outputs = router
    outputs['verify'] = {'approved': approval, 'reason': 'Still unsupported.'}
    row = rewrite({'a': rejection}, 'key', .01)['a']
    assert len(calls) == 2 and row['status'] == status and 'card' not in row
    assert row['candidate'] == CARD
    assert row.get('verdict') == ('Still unsupported.' if approval is False else None)


def test_budget_between_groups_and_stages_only_charges_new_calls(router, rejection):
    calls, _ = router
    runs = {k: {**rejection, 'verdict': f'Unsupported claim {k}'} for k in 'abc'}
    with pytest.raises(ValueError, match='Missing completion'):
        rewrite(runs, None, 1)
    assert not calls
    with pytest.raises(ValueError, match='Missing completion'):
        rewrite(runs, 'key', .001, workers=2)
    assert len(calls) == 2
    with pytest.raises(ValueError, match='Missing completion'):
        rewrite(runs, 'key', .001, workers=2)
    assert len(calls) == 3
    rows = rewrite(runs, 'key', .001, workers=2)
    assert len(calls) == 4  # Different critiques, but the same corrected card and blind verifier.
    assert all(row['status'] == 'draft' for row in rows.values())
