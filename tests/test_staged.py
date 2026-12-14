import json
from pathlib import Path
from uuid import UUID

import pytest
import requests

from tacet_radio import enrich, staged
from tacet_radio.research import STRATA, holdout, select


ITEM = {'name': 'Example Jazz', 'metadata': 'Parent network slogan', 'metadata_url': 'https://a.example/',
        'stratum': 'reused', 'pages': [{'final': 'https://a.example/jazz',
                                       'text': 'Example Jazz plays local jazz from Montréal.'}]}
FACT = {'fact': 'Jazz from Montréal', 'quote': 'local jazz from Montréal'}


CARD = {'title': 'Example Jazz', 'description': 'Local jazz from Montréal.',
        'genres': ['jazz'], 'content_type': 'music'}


def test_radio_genres_follow_musicbrainz_ranking_without_recommender_filter():
    package = Path(staged.__file__).parent
    ranked = json.loads((package / 'radio-genres.json').read_text())
    assert len(ranked) == len(set(staged.GENRES)) == len({UUID(r['mbid']) for r in ranked}) == 200
    assert ranked == sorted(ranked, key=lambda r: (-r['count'], r['genre']))
    assert staged.GENRES == [r['genre'] for r in ranked]
    assert staged.GENRES[99] == 'baroque'
    assert staged.GENRES[-1] == 'lounge'
    assert staged.GENRES[:5] == ['rock', 'electronic', 'pop', 'jazz', 'hip hop']
    assert 'contemporary jazz' in staged.GENRES
    assert staged.valid_card({**CARD, 'genres': ['jazz', 'soul']})


@pytest.mark.parametrize('bad', [{'genres': ['jazz', 'jazz']}, {'genres': ['Jazz']}, {'genres': [None]},
                                 {'genres': ['enka']}, {'genres': staged.GENRES[:4]}, {'title': ' '}, {'title': 'Jazz\nFM'},
                                 {'content_type': 'audio/mp3'}, {'featured': True}])
def test_bad_card_field_holds_entire_draft(bad):
    row = {}
    assert staged.advance('write', row, {**CARD, **bad}, cards=True) == 'invalid'
    assert 'candidate' not in row


@pytest.mark.parametrize('genres', [[], ['lounge'], ['jazz', 'soul', 'funk']])
def test_writer_and_verifier_share_the_whole_card(genres):
    row = {'name': ITEM['name'], 'facts': [FACT], 'sources': enrich.sources(ITEM, True)}
    card = {**CARD, 'genres': genres}
    for stage in ('write', 'shorten'):
        request = staged.request_for(stage, row, cards=True)
        data = json.loads(request['messages'][1]['content'])
        assert data['facts'] == [FACT] and data['genre_ids'] == staged.GENRES
        fields = request['response_format']['json_schema']['schema']['properties']
        assert fields['genres']['items']['enum'] == staged.GENRES
        assert set(request['response_format']['json_schema']['schema']['required']) == set(card)
    assert staged.advance('write', row, card, cards=True) == 'verify'
    check = staged.request_for('verify', row, cards=True)
    data = json.loads(check['messages'][1]['content'])
    assert data['proposed'] == card and len(data['excerpts']) == 2
    verdict = {'approved': False, 'reason': 'Unsupported title'}
    assert staged.advance('verify', row, verdict, cards=True) == 'rejected'
    assert 'card' not in row
    assert staged.advance('verify', row, {'approved': True, 'reason': 'Supported'}, cards=True) == 'draft'
    assert row['card'] == card


def test_holdout_is_disjoint_and_requires_the_same_original_sample():
    view, shortlist = {}, {}
    for n, group in enumerate(STRATA):
        for i in range(40):
            key = f'{group}-{i}'
            view[key] = {'members': [key]}
            shortlist[key] = {'state': {'homepage_description': 'jazz' if n else ''},
                              'description_uses': 2 if group == 'reused' else 1}
    original = select(view, shortlist, set())
    extra = holdout(view, shortlist, set(), original)
    assert len(extra) == 30 and not extra.keys() & original.keys()
    original.popitem()
    with pytest.raises(ValueError, match='original'):
        holdout(view, shortlist, set(), original)


@pytest.mark.parametrize('ids, expected', [([], 'uncertain_feed'), ([-1], 'invalid'), ([True], 'invalid'),
                                          ([2], 'invalid'), (['1'], 'invalid'), ([1], 'extract')])
def test_require_valid_feed_evidence(ids, expected):
    row = {'sources': enrich.sources(ITEM, True)}
    assert staged.advance('identify', row, {'indices': ids, 'reason': 'example'}) == expected


def test_one_citation_outside_selected_sources_holds_entire_draft():
    row = {'sources': enrich.sources(ITEM, True), 'indices': [1]}
    for quote in ('Parent network slogan', 'local jazz from Montreal'):
        assert staged.advance('extract', row, {'facts': [FACT, {**FACT, 'quote': quote}]}) == 'unmatched'
        assert 'facts' not in row


def test_overlong_copy_gets_one_fresh_attempt_then_still_requires_verification():
    row = {'name': 'Jazz', 'facts': [FACT]}
    long = {'description': 'x' * 201}
    assert staged.advance('write', row, long) == 'shorten'
    assert staged.advance('shorten', row, long) == 'invalid'
    assert staged.advance('shorten', row, {'description': 'Local jazz.'}) == 'verify'
    assert 'description' not in row
    assert 'x' * 201 not in json.dumps(staged.request_for('shorten', row))


def test_rejection_or_malformed_verdict_never_surfaces_copy():
    row = {'candidate': 'Music from a different channel.'}
    for approval in (False, 'true', 1, None):
        assert staged.advance('verify', row, {'approved': approval, 'reason': 'Unsupported'}) != 'draft'
        assert 'description' not in row
    assert staged.decode({'choices': [{'finish_reason': 'length', 'message': {'content': '{}'}}]}) is None


def test_full_stages_deduplicate_and_verify_using_original_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path / 'calls')
    calls = {}
    outputs = {'identify': {'indices': [1], 'reason': 'feed page'}, 'extract': {'facts': [FACT]},
               'write': {'description': 'Jazz from Montréal.'},
               'verify': {'approved': True, 'reason': 'explicit local format'}}

    def post(url, **kwargs):
        payload = kwargs['json']
        assert payload['model'] == 'deepseek/deepseek-v4.1-flash-1017'
        stage = payload['response_format']['json_schema']['name']
        assert stage not in calls
        calls[stage] = json.loads(payload['messages'][1]['content'])
        reply = requests.Response()
        reply.status_code = 200
        choice = {'message': {'content': json.dumps(outputs[stage])}, 'finish_reason': 'stop'}
        reply._content = json.dumps({'choices': [choice], 'usage': {'cost': .001}}).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)
    inputs = {'a': ITEM, 'b': ITEM, 'c': {**ITEM, 'pages': [], 'metadata': ''}}
    with pytest.raises(ValueError, match='budget'):
        staged.run(inputs, 'key', .001)
    assert list(calls) == ['identify']
    result = staged.run(inputs, 'key', .01)
    assert result == staged.run(inputs, None, 0)
    assert result['cost'] == .004
    assert result['rows']['b']['description'] == 'Jazz from Montréal.'
    assert result['rows']['c']['status'] == 'no_evidence'
    assert calls['extract']['excerpts'] == {'1': ITEM['pages'][0]['text']}
    assert calls['write'] == {'feed': ITEM['name'], 'facts': [FACT['fact']]}
    assert calls['verify']['excerpts'] == calls['identify']['excerpts']
    assert 'facts' not in calls['verify']


def test_extract_normalizes_only_for_comparison_and_prefers_exact_selected_source():
    fact = {'fact': 'Local jazz', 'quote': "Montréal's jazz - live"}
    sources = [{'text': 'Montréal’s [jazz](/music)\u00a0—  live'}, {'text': fact['quote']}]
    for indices, expected in [([0], 0), ([0, 1], 1)]:
        row = {'sources': sources, 'indices': indices}
        assert staged.advance('extract', row, {'facts': [fact]}) == 'write'
        assert row['facts'] == [{'source': expected, **fact}]


def test_default_card_requests_keep_original_cache_keys():
    row = {**ITEM, 'domain': 'a.example', 'sources': enrich.sources(ITEM, True), 'indices': [1],
           'facts': [FACT], 'candidate': CARD}
    payloads = [staged.request_for(s, row, cards=True) for s in staged.PROMPTS]
    assert staged.digest(payloads) == '60238aa1f577daf3bf61f50b818e3dff606856f558e2ab44ee3a395e8839dd42'


def test_contextual_card_uses_cached_provenance_and_independent_verification(monkeypatch):
    item = {**ITEM, 'name': 'Example Jazz 90.7 FM', 'domain': 'a.example', 'metadata': '',
            'pages': [{'final': 'https://a.example/', 'text': 'Example Jazz and Example Pop'},
                      {'final': 'https://shows.a.example/schedule',
                       'text': 'Example Jazz weekly: local jazz from Montréal'}]}
    calls = {}
    outputs = {'identify': {'indices': [1], 'reason': 'Station schedule'}, 'extract': {'facts': [FACT]},
               'write': CARD, 'verify': {'approved': False, 'reason': 'Title mismatch'}}

    def complete(payload, token):
        stage = payload['response_format']['json_schema']['name']
        calls[stage] = json.loads(payload['messages'][1]['content'])
        choice = {'message': {'content': json.dumps(outputs[stage])}, 'finish_reason': 'stop'}
        return {'choices': [choice], 'usage': {'cost': .001}}, False

    monkeypatch.setattr(staged, 'completion', complete)
    row = staged.run({'a': item}, None, 0, cards=True, contextual=True)['rows']['a']
    assert row['status'] == 'rejected' and 'card' not in row
    assert calls['identify']['domain'] == item['domain']
    assert calls['identify']['metadata_url'] == item['metadata_url']
    assert calls['identify']['source_urls'] == {'0': item['pages'][0]['final'], '1': item['pages'][1]['final']}
    assert calls['extract']['source_urls'] == {'1': item['pages'][1]['final']}
    assert calls['extract']['excerpts'] == {'1': item['pages'][1]['text']}
    assert calls['write']['facts'] == [{'source': 1, **FACT}]
    assert calls['verify'] == {**calls['identify'], 'proposed': CARD}

    outputs['extract'] = {'facts': [{**FACT, 'quote': 'Example Jazz and Example Pop'}]}
    del item['domain']
    row = staged.run({'a': item}, None, 0, cards=True, contextual=True)['rows']['a']
    assert row['status'] == 'unmatched' and 'candidate' not in row


def test_contextual_guidance_preserves_card_rules_and_writer_requests():
    row = {**ITEM, 'sources': enrich.sources(ITEM, True), 'indices': [1], 'facts': [FACT], 'candidate': CARD}
    for stage in staged.PROMPTS:
        original = staged.request_for(stage, row, cards=True)
        contextual = staged.request_for(stage, row, cards=True, contextual=True)
        if stage in ('write', 'shorten'):
            assert contextual == original
            continue
        prompt = contextual['messages'][0]['content']
        assert staged.ATTRIBUTION in prompt and staged.RULES in prompt
        assert contextual['response_format'] == original['response_format']
        if stage == 'verify':
            assert staged.CARD_CHECK in prompt
        else:
            assert staged.CONTEXT_TASKS[stage] in prompt
