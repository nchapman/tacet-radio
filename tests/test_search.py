import json

import pytest
import requests

from tacet_radio import search


CARD = {'domain': 'station.example', 'name': 'Jazz One', 'country': 'BR'}


def test_fast_search_is_scoped_but_can_find_a_new_site():
    query = search.query(CARD)
    assert query['mode'] == 'fast'
    assert query['search_queries'] == ['Jazz One BR radio playlist shows', 'site:station.example Jazz One']
    assert len(search.query({**CARD, 'domain': ''})['search_queries']) == 1


def test_excerpts_prefer_same_site_not_suffix_lookalikes_and_bound_payload():
    hits = [{'url': 'https://' + host, 'excerpts': ['text' * 500]} for host in
            ('notstation.example', 'a.example', 'b.example', 'c.example', 'shows.station.example')]
    hits += [hits[-1], {'url': 'https://station.example', 'excerpts': []},
             {'url': 'file:///private', 'excerpts': ['ignored']}]
    pages = search.excerpts(hits, CARD['domain'])
    assert len(pages) == 4 and pages[0]['final'] == 'https://shows.station.example'
    assert [p['same_site'] for p in pages] == [True, False, False, False]
    assert all(len(p['text']) == 1600 for p in pages)


def test_search_credit_requires_new_text_and_flags_external_sources():
    row = {'original_sources': 1, 'sources': [{'text': 'Old text'}, {'url': 'home'}, {'url': 'other'}],
           'search': {'sites': {'home': True, 'other': False}},
           'facts': [{'source': 2, 'quote': 'Old text'}]}
    assert search.citation_origin(row) == 'already_present'
    row['facts'].append({'source': 1, 'quote': 'A new fact'})
    assert search.citation_origin(row) == 'same_site'
    row['facts'].append({'source': 2, 'quote': 'A third fact'})
    assert search.citation_origin(row) == 'off_site_review'


def test_preflight_deduplication_and_offline_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(search, 'CACHE', tmp_path)
    calls = []

    def post(url, **kwargs):
        assert url == 'https://api.parallel.ai/v1/search'
        assert kwargs['headers'] == {'x-api-key': 'secret'} and not kwargs['allow_redirects']
        calls.append(kwargs['json'])
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps({'search_id': 'test', 'results': [
            {'url': 'https://station.example/shows', 'excerpts': ['Jazz from Brazil.']}]}).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)
    inputs = {k: {'pages': [{'text': 'original'}]} for k in 'ab'}
    view = dict.fromkeys(inputs, CARD)
    with pytest.raises(ValueError, match='limit'):
        search.augment(inputs, view, 'secret', 0)
    with pytest.raises(ValueError, match='--live'):
        search.augment(inputs, view, None, 1)
    assert not calls
    rows, audit = search.augment(inputs, view, 'secret', 1)
    assert (rows, audit) == search.augment(inputs, view, None, 0)
    assert len(calls) == 1 and audit['a']['request'] == audit['b']['request']
    assert rows['a']['pages'][1]['text'] == 'Jazz from Brazil.'
    assert len(inputs['a']['pages']) == 1
    assert 'secret' not in next(tmp_path.iterdir()).read_text()


@pytest.mark.parametrize('body', [{}, {'search_id': 's', 'results': [{'excerpts': ['text']}]},
                                  {'search_id': 's', 'results': [{'url': 'https://x.org', 'excerpts': [1]}]}])
def test_invalid_paid_result_stays_quarantined(tmp_path, monkeypatch, body):
    monkeypatch.setattr(search, 'CACHE', tmp_path)
    reply = requests.Response()
    reply.status_code = 200
    reply._content = json.dumps(body).encode()
    monkeypatch.setattr(requests, 'post', lambda *args, **kwargs: reply)
    for token in ('key', None):
        with pytest.raises(ValueError, match='billing'):
            search.search(search.query(CARD), token)
