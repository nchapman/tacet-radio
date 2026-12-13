import json

import pytest
import requests

from tacet_radio import enrich, selection


SOURCES = [{'url': 'https://radio.example/', 'text': 'Jazz and soul.'},
           {'url': 'https://guide.example/', 'text': 'Weekly township jazz sessions.'}]


def judgment(index=1, quote='township jazz sessions', verdict='case'):
    return {'verdict': verdict, 'reason': 'Local sessions', 'citations': [{'index': index, 'quote': quote}]}


def test_citations_are_bound_to_source_and_preserve_external_origin():
    sites = {SOURCES[1]['url']: False}
    decision = selection.assess(judgment(), SOURCES, 1, sites)
    assert decision['citations'][0]['origin'] == 'off_site'
    assert selection.assess(judgment(0), SOURCES, 1, sites)['verdict'] == 'unmatched'
    assert selection.assess(judgment(0, 'Jazz and soul', 'routine'), SOURCES, 1, sites)['verdict'] == 'routine'


@pytest.mark.parametrize('index', [-1, True, 2, '0'])
def test_invalid_citation_never_promotes_a_case(index):
    assert selection.assess(judgment(index), SOURCES, 1, {})['verdict'] == 'invalid'


def test_missing_origin_is_detected_before_purchasing_any_calls(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / 'data'
    data.mkdir()
    row = {'name': 'Radio', 'status': 'unknown', 'sources': SOURCES[:1]}
    for suffix, rows in [('', {'a': row}), ('-holdout', {})]:
        (data / f'staged{suffix}.json').write_text(json.dumps({'rows': rows}))
    extra = {**row, 'previous': 'unknown', 'original_sources': 1, 'sources': SOURCES}
    (data / 'search-enrichment.json').write_text(json.dumps({'rows': {'a': extra}}))
    with pytest.raises(ValueError, match='Stale search'):
        selection.inputs()


def test_unknown_is_not_a_negative_assessment():
    output = {'reason': 'Uncertain identity', 'citations': [], 'verdict': 'unknown'}
    assert selection.assess(output, SOURCES, 2, {}) == output
    for vote in ['case', 'routine']:
        assert selection.assess({**output, 'verdict': vote}, SOURCES, 2, {})['verdict'] == 'invalid'


@pytest.mark.parametrize('basis, verdict', [('programming', 'case'), ('repertoire', 'case'), ('rotation', 'routine')])
def test_reversing_excerpts_preserves_original_source_attribution(basis, verdict):
    output = {'basis': basis, 'reason': 'Local sessions', 'citations': judgment(0)['citations']}
    sites = {SOURCES[1]['url']: False}
    result = selection.calibrated_decision(output, SOURCES, 1, sites, True)
    assert result['verdict'] == verdict
    assert result['citations'][0]['index'] == 1
    assert result['citations'][0]['origin'] == 'off_site'
    assert selection.calibrated_decision(output, SOURCES, 1, sites, False)['verdict'] == 'unmatched'


def test_calibration_changes_only_source_order_between_requests():
    forward = selection.request_for('Radio', SOURCES, selection.CALIBRATED)
    reverse = selection.request_for('Radio', SOURCES[::-1], selection.CALIBRATED)
    assert forward['messages'][0] == reverse['messages'][0]
    assert forward['response_format'] == reverse['response_format']
    assert 'basis' in forward['response_format']['json_schema']['schema']['required']
    excerpts = [json.loads(req['messages'][1]['content'])['excerpts'] for req in (forward, reverse)]
    assert excerpts[0]['0'] == excerpts[1]['1'] == SOURCES[0]['text']
    assert excerpts[0]['1'] == excerpts[1]['0'] == SOURCES[1]['text']


def test_reused_input_is_not_a_second_order_test():
    decision = {'verdict': 'case', 'request': 'identical', 'citations': [{'origin': 'off_site'}]}
    result = selection.compare_orders(decision, decision)
    assert result == {'outcome': 'positive', 'order_tested': False, 'external_citation': True}
    assert selection.compare_orders(decision, {'verdict': 'unknown', 'request': 'other'})['outcome'] == 'disputed'
    assert selection.compare_orders({'verdict': 'routine'}, {'verdict': 'invalid'})['outcome'] == 'unresolved'


def test_blind_comparison_replays_without_repaying_or_leaking_prior_decisions(monkeypatch, tmp_path):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    sent = []

    def post(url, **kwargs):
        sent.append(json.loads(kwargs['json']['messages'][1]['content']))
        reply = requests.Response()
        reply.status_code = 200
        choice = {'finish_reason': 'stop', 'message': {'content': json.dumps(judgment())}}
        reply._content = json.dumps({'usage': {'cost': .002}, 'choices': [choice]}).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)
    row = {'name': 'Radio', 'stratum': 'unique', 'sources': SOURCES, 'status': 'draft', 'description': 'old'}
    items = {'a': row, 'b': {**row, 'sources': [], 'extra': {**row, 'status': 'rejected',
             'search': {'sites': {s['url']: True for s in SOURCES}}}}}
    report = selection.experiment(items, 'key', 1)
    assert report == selection.experiment(items, None, 0)
    assert sent == [{'feed': 'Radio', 'excerpts': {'0': SOURCES[0]['text'], '1': SOURCES[1]['text']}}] * 2
    assert report['rows']['a']['expanded']['request'] != report['rows']['a']['listener']['request']
    assert report['rows']['b']['base']['verdict'] == 'no_evidence'
    assert not report['rows']['b']['draft']
    assert report['rows']['b']['expanded']['citations'][0]['origin'] == 'same_site'
    assert report['rows']['a']['expanded']['citations'][0]['origin'] == 'original'


def test_display_text_matches_without_rewriting_citation_or_request():
    source = {'url': SOURCES[1]['url'],
              'text': 'Tonight: “Montréal’s\n [jazz sessions](https://guide.example/shows) – live”.'}
    quote = '"Montréal\'s jazz sessions - live"'
    sources = [SOURCES[0], source]
    decision = selection.assess(judgment(1, quote), sources, 1, {source['url']: False})
    assert decision['citations'] == [{'index': 1, 'origin': 'off_site', 'url': source['url'], 'quote': quote}]
    assert selection.assess(judgment(0, quote), sources, 1, {})['verdict'] == 'unmatched'
    request = selection.request_for('Radio', sources, selection.CALIBRATED)
    assert json.loads(request['messages'][1]['content'])['excerpts']['1'] == source['text']


@pytest.mark.parametrize('quote', ['Montreal jazz sessions', 'Montréal sessions', 'Montréal jazz session',
                                   'Montréal jazz sessions tonight', 'Montréal JAZZ sessions',
                                   'jazz [sessions](https://invented.example/)', 'a     b'])
def test_normalization_still_requires_the_entire_quote(quote):
    source = {'url': SOURCES[0]['url'], 'text': 'Montréal jazz sessions a     b'}
    assert selection.assess(judgment(0, quote), [source], 1, {})['verdict'] == 'unmatched'


def test_quote_in_continuous_japanese_text_does_not_require_spaces():
    source = {'url': SOURCES[0]['url'], 'text': '毎日日本の民謡を紹介します。'}
    assert selection.assess(judgment(0, '日本の民謡'), [source], 1, {})['verdict'] == 'case'


def test_link_destination_and_unaccented_prefix_are_not_visible_evidence():
    source = {'url': SOURCES[0]['url'], 'text': 'Live [music](https://guide.example/jazz) at the cafe\u0301'}
    for quote in ('guide.example', 'at the cafe'):
        assert selection.assess(judgment(0, quote), [source], 1, {})['verdict'] == 'unmatched'
