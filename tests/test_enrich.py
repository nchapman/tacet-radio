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


@pytest.mark.parametrize('failure', [requests.Timeout, requests.ConnectionError, KeyboardInterrupt])
def test_ambiguous_purchase_blocks_replay_until_billing_checked(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    request = {'model': 'example'}
    calls = []

    def post(*args, **kwargs):
        calls.append(kwargs['json'])
        assert len(calls) == 1, 'duplicate purchase'
        raise failure()

    monkeypatch.setattr(requests, 'post', post)
    if failure is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            enrich.completion(request, 'key')
    else:
        with pytest.raises(ValueError, match='billing'):
            enrich.completion(request, 'key')
    for token in ('key', None):
        with pytest.raises(ValueError, match='billing') as error:
            enrich.completion(request, token)
        assert enrich.digest(request) in str(error.value)
    assert calls == [request]


def test_in_flight_completion_excludes_another_buyer(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    request = {'model': 'example'}

    def post(*args, **kwargs):
        monkeypatch.setattr(requests, 'post', lambda *a, **kw: pytest.fail('duplicate purchase'))
        with pytest.raises(ValueError, match='billing'):
            enrich.completion(request, 'other')
        return response(answer())

    monkeypatch.setattr(requests, 'post', post)
    assert enrich.completion(request, 'key') == (answer(), True)
    assert enrich.completion(request, None) == (answer(), False)


@pytest.mark.parametrize('contents', [b'', b'{', b'\xff', b'null', b'{"usage":{"cost":false}}',
                                      json.dumps({'usage': {'cost': 10**400}}).encode()])
def test_corrupt_paid_cache_never_replaced(tmp_path, monkeypatch, contents):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: pytest.fail('unexpected purchase'))
    request = {'model': 'example'}
    path = tmp_path / f'{enrich.digest(request)}.json'
    path.write_bytes(contents)
    for token in (None, 'key'):
        with pytest.raises(ValueError, match='billing') as error:
            enrich.completion(request, token)
        assert enrich.digest(request) in str(error.value)
        assert path.read_bytes() == contents


def test_failed_response_write_leaves_reservation(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    request = {'model': 'example'}
    blocked = tmp_path / f'{enrich.digest(request)}.json.tmp'
    blocked.mkdir()
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: response(answer()))
    with pytest.raises(ValueError, match='billing'):
        enrich.completion(request, 'key')
    blocked.rmdir()
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: pytest.fail('duplicate purchase'))
    with pytest.raises(ValueError, match='billing'):
        enrich.completion(request, 'key')
