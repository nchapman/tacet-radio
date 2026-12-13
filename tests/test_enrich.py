import json

import pytest
import requests

from tacet_radio import enrich


PAGE = {'text': 'Jazz de Montréal, chaque soir.', 'final': 'https://station.example/shows'}
ROW = {'name': 'Radio', 'metadata': '', 'metadata_url': None, 'pages': [PAGE], 'stratum': 'absent'}


def answer(text='Nightly jazz.', quotes=('Jazz de Montréal',)):
    content = json.dumps({'description': text, 'quotes': quotes})
    return {'choices': [{'message': {'content': content}}], 'usage': {'cost': .001}}


def test_quote_must_match_supplied_page_not_name_or_translation():
    evidence = enrich.sources(ROW, True)
    result = enrich.assess(answer(), evidence)
    assert result['citations'] == [{'quote': 'Jazz de Montréal', 'url': PAGE['final']}]
    for quote in ['Radio', 'Jazz from Montreal', 'Jazz de Montréal chaque soir']:
        assert enrich.assess(answer(quotes=[quote]), evidence)['status'] == 'unmatched'


def test_abstention_is_distinct_from_malformed_or_uncited_output():
    assert enrich.assess(answer('', []), []) == {'status': 'abstained'}
    for value in ({}, answer('a' * 201), answer(quotes=[]), answer(quotes=[None]), answer(None)):
        assert enrich.assess(value, []) == {'status': 'invalid'}


def response(data):
    reply = requests.Response()
    reply.status_code = 200
    reply._content = json.dumps(data).encode()
    return reply


def test_paired_benchmark_reuses_identical_inputs_and_replays_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    sent = []

    def post(url, **kwargs):
        sent.append(kwargs['json'])
        return response(answer())

    monkeypatch.setattr(requests, 'post', post)
    rows = {'a': ROW, 'b': {**ROW, 'name': 'Two', 'metadata': PAGE['text'],
                             'metadata_url': PAGE['final'], 'pages': []}}
    report = enrich.benchmark(rows, 'key', 1)
    assert report['rows']['a']['metadata']['status'] == 'no_evidence'
    assert report['rows']['a']['expanded']['status'] == 'draft'
    assert report['requests'] == 2 and report['cost'] == .002
    assert report == enrich.benchmark(rows, None, 0)
    assert len(sent) == 2 and 'station.example' not in json.dumps(sent)


def test_stop_after_threshold_and_reuse_first_charge(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    charges = []

    def post(url, **kwargs):
        charges.append(url)
        return response(answer())

    monkeypatch.setattr(requests, 'post', post)
    rows = {'a': ROW, 'b': {**ROW, 'name': 'Other'}}
    with pytest.raises(ValueError, match='budget'):
        enrich.benchmark(rows, 'key', .001)
    assert len(charges) == 1
    assert enrich.benchmark(rows, 'key', .001)['requests'] == 2
    assert len(charges) == 2


@pytest.mark.parametrize('usage', [{}, None, 'invalid'])
def test_missing_cost_stops_and_quarantines_the_paid_response(tmp_path, monkeypatch, usage):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    monkeypatch.setattr(requests, 'post', lambda *args, **kwargs: response({'usage': usage}))
    for token in ('key', None):
        with pytest.raises(ValueError, match='billing'):
            enrich.benchmark({'a': ROW}, token, 1)
