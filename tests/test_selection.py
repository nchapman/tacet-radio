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
