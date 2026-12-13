import json

import pytest
import requests

from tacet_radio import pipeline, search, selection


CARD = {'domain': 'station.example', 'name': 'Jazz One', 'country': 'BR'}
INPUT = {'name': 'Jazz One', 'stratum': 'catalog', 'metadata': '', 'pages': []}


def test_timeout_does_not_repeat_search_or_block_other_cards(tmp_path, monkeypatch):
    monkeypatch.setattr(search, 'CACHE', tmp_path)
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs['json'])
        if kwargs['json'] == search.query(CARD):
            raise requests.Timeout()
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps({'search_id': 's', 'results': []}).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)
    inputs = dict.fromkeys('abc', INPUT)
    view = {'a': CARD, 'b': CARD, 'c': {**CARD, 'name': 'Jazz Two'}}
    result = pipeline.select_and_describe(inputs, view, None, 'key', .1, 2)
    assert result['a']['search']['status'] == 'failed'
    assert result['c']['search']['search_id'] == 's'
    assert all(r['status'] == 'no_evidence' for r in result.values())
    for token in ('key', None):
        assert pipeline.select_and_describe(inputs, view, None, token, .1, 0) == result
    assert len(calls) == 2


def test_unknown_gets_one_search_and_routine_does_not(tmp_path, monkeypatch):
    monkeypatch.setattr(search, 'CACHE', tmp_path)
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs['json'])
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps({'search_id': 's', 'results': [
            {'url': 'https://station.example', 'excerpts': ['Network homepage']}]}).encode()
        return reply

    def completion(payload, token):
        feed = json.loads(payload['messages'][1]['content'])['feed']
        output = {'basis': 'unclear', 'reason': 'Not feed-specific', 'citations': []}
        if feed == 'Hits':
            output.update(basis='rotation', citations=[{'index': 0, 'quote': 'Popular hits'}])
        return {'model': selection.MODEL, 'usage': {'cost': .001}, 'choices': [
            {'finish_reason': 'stop', 'message': {'content': json.dumps(output)}}]}, True

    monkeypatch.setattr(requests, 'post', post)
    monkeypatch.setattr(selection, 'completion', completion)
    item = {**INPUT, 'metadata': 'Popular hits', 'metadata_url': 'https://station.example'}
    result = pipeline.select_and_describe({'a': item, 'b': {**item, 'name': 'Hits'}},
                                          {'a': CARD, 'b': {**CARD, 'name': 'Hits'}}, 'r', 'p', .1, 1)
    assert result['a']['status'] == 'unknown'
    assert result['b']['status'] == 'routine'
    assert calls == [search.query(CARD)]


def test_exhausted_router_budget_stops_before_buying_search(tmp_path, monkeypatch):
    monkeypatch.setattr(search, 'CACHE', tmp_path)
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: pytest.fail('unexpected purchase'))
    def completion(payload, token):
        output = {'basis': 'unclear', 'reason': 'Ambiguous', 'citations': []}
        return {'model': selection.MODEL, 'usage': {'cost': .002}, 'choices': [
            {'finish_reason': 'stop', 'message': {'content': json.dumps(output)}}]}, True
    monkeypatch.setattr(selection, 'completion', completion)
    item = {**INPUT, 'metadata': 'Network', 'metadata_url': 'https://station.example'}
    with pytest.raises(ValueError, match='budget exhausted'):
        pipeline.select_and_describe({'a': item}, {'a': CARD}, 'r', 'p', .001, 1)


def test_preview_keeps_verified_alternates_and_drops_holds():
    stream = {'verified': True, 'url': 'https://station.example/main', 'format': 'audio', 'codec': 'aac'}
    card = {**CARD, 'members': ['a', 'b'], 'review': [], 'best': stream,
            'alternates': [{**stream, 'url': 'https://station.example/alt'}, {'verified': False}]}
    copy = {'title': 'Jazz One FM', 'description': 'Local jazz sessions.', 'genres': ['jazz'],
            'content_type': 'music'}
    rows = {'a': {'status': 'draft', 'description_run': {'card': copy}},
            'b': {'status': 'unknown'}}
    catalog = pipeline.preview(rows, {'a': card}, {'a': {'metadata_url': None}})
    assert catalog['station_count'] == 1
    assert catalog['genre_model'] == 'musicbrainz-top-100-2026-12-13'
    assert catalog['stations'][0]['name'] == 'Jazz One FM'
    assert catalog['stations'][0]['genres'] == ['jazz']
    assert catalog['stations'][0]['content_type'] == 'music'
    assert catalog['stations'][0]['urls'] == [stream['url'], card['alternates'][0]['url']]
    assert catalog['stations'][0]['source_ids'] == ['a', 'b']
    with pytest.raises(ValueError, match='Not ready'):
        pipeline.preview(rows, {'a': {**card, 'review': ['identity']}}, {})
