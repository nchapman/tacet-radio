from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

from PIL import Image
import pytest
import requests

from tacet_radio import (automation, curate, enrich, harvest, logos, registry, research, search,
                         staged, sync_intake, verify)
from tacet_radio.editorial import digest

UID = '11111111-2222-3333-4444-555555555555'
HOME = 'https://radio.example/'
STREAM = HOME + 'stream'
QUOTE = 'Live jazz sessions from local clubs'
CARD = {'title': 'Club Radio', 'description': QUOTE + '.', 'genres': ['jazz', 'rock'], 'content_type': 'music'}


def cache(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def check(url, verified=True, bitrate=128):
    cache(verify.CACHE / (sha256(url.encode()).hexdigest() + '.json'),
          {'url': url, 'verified': verified, 'format': 'audio', 'codec': 'aac', 'bitrate': bitrate})


@pytest.fixture
def feed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delattr(requests.Session, 'request')
    monkeypatch.setattr(harvest, 'fetch', lambda *a, **kw: pytest.fail('Unexpected fetch'))
    monkeypatch.setattr(research, 'fetch', harvest.fetch)
    monkeypatch.setattr(logos, 'fetch', harvest.fetch)
    row = {'name': 'Club Radio AAC', 'stationuuid': UID, 'url': STREAM, 'countrycode': 'AR', 'lastcheckok': 1}
    groups, _ = registry.candidates([row], {})
    check(STREAM)
    items = [{'id': 'clubs', 'pattern': 'jazz', 'name': 'Clubs', 'description': 'Clubs', 'criteria': 'Live'},
             {'id': 'guitars', 'pattern': 'rock', 'name': 'Guitars', 'description': 'Guitars', 'criteria': 'Rock'}]
    monkeypatch.setattr(curate, 'briefs', lambda: items)
    return groups['rb-' + UID]


def run(feed, **kwargs):
    options = dict(token='mock', parallel='mock', budget=1, search_limit=1, workers=4,
                   root=Path('sync'), live=False)
    return sync_intake.process('rb-' + UID, feed, **{**options, **kwargs})


def evidence(feed):
    feed['listings'][UID]['homepage'] = HOME
    cache(harvest.path_for(HOME), {'source': HOME, 'description': QUOTE})
    cache(research.CACHE / f'{digest(HOME)}.json', {'url': HOME, 'final': HOME, 'text': 'About'})


@pytest.fixture
def api(monkeypatch):
    calls = []
    outputs = {
        'listening_case': {'basis': 'programming', 'citations': [{'index': 0, 'quote': QUOTE}], 'reason': 'Live'},
        'identify': {'indices': [0], 'reason': 'Club Radio'},
        'extract': {'facts': [{'quote': QUOTE, 'fact': QUOTE}]},
        'write': CARD,
        'shorten': CARD,
        'verify': {'approved': True, 'reason': 'Supported'},
        'genre_check': {'decisions': [{'genre': 'jazz', 'outcome': 'supported', 'reason': 'Jazz sessions'},
                                      {'genre': 'rock', 'outcome': 'unsupported', 'reason': 'No rock'}],
                        'content_type': 'music', 'content_reason': 'Sessions'},
        'collection_fit': {'score': 4, 'facet': 'Clubs', 'reason': 'Live', 'index': 0, 'quote': QUOTE},
        'fast': {'search_id': 's', 'results': [{'url': HOME, 'excerpts': [QUOTE]}]},
    }

    def post(url, **kwargs):
        payload = kwargs['json']
        if payload.get('mode') == 'fast':
            calls.append('fast')
            body = outputs['fast']
        else:
            stage = payload['response_format']['json_schema']['name']
            calls.append(stage)
            data = json.loads(payload['messages'][1]['content'])
            assert data['feed'] == 'Club Radio'
            if stage == 'verify':
                assert data['proposed'] == CARD
            output = outputs[stage]
            if stage == 'collection_fit' and data['objective'] == 'Rock':
                output = {**output, 'score': 2, 'index': -1, 'quote': ''}
            body = {'usage': {'cost': .01}, 'choices': [{'finish_reason': 'stop',
                                                        'message': {'content': json.dumps(output)}}]}
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(body).encode()
        return response

    monkeypatch.setattr(requests, 'post', post)
    return calls, outputs


def test_fast_to_verified_card_and_cache_only_replay(feed, api):
    calls, _ = api
    feed['urls'] = [HOME + 'high', HOME + 'held?token=secret', STREAM]
    check(HOME + 'high', bitrate=320)
    original = deepcopy(feed)
    result = run(feed, live=True)
    assert calls == ['fast', 'listening_case', 'identify', 'extract', 'write', 'verify', 'genre_check',
                     'collection_fit', 'collection_fit']
    expected_request = digest(curate.fit_request(curate.briefs()[0], {
        'name': 'Club Radio', 'facts': [{'source': 0, 'fact': QUOTE, 'quote': QUOTE}],
        'indices': [0], 'sources': [{'url': HOME, 'text': QUOTE}]}))
    assert result == {'station': {'id': 'rb-' + UID, 'source_ids': ['rb-' + UID], 'country': 'AR',
                                  'name': 'Club Radio', 'description': QUOTE + '.', 'genres': ['jazz'],
                                  'content_type': 'music', 'network_id': None, 'homepage': None,
                                  'urls': [HOME + 'high', STREAM], 'artwork': None, 'artwork_colors': []},
                      'fits': {'clubs': {'score': 4, 'facet': 'Clubs', 'request': expected_request}}}
    assert set(result['station']) == {*automation.CARD_FIELDS, 'urls'}
    calls.clear()
    assert run(feed, budget=0, search_limit=0) == result
    assert feed == original and not calls and not Path('data').exists()


def test_old_long_draft_is_shortened_then_verified_and_cached_art_copied(feed, api):
    calls, _ = api
    evidence(feed)
    feed['listings'][UID]['favicon'] = HOME + 'logo'
    body = BytesIO()
    Image.new('RGB', (128, 128), 'red').save(body, 'PNG')
    png = logos.normalize(body.getvalue())[1]
    key = sha256(png).hexdigest()
    logos.OUTPUT.mkdir(parents=True)
    (logos.OUTPUT / f'{key}.png').write_bytes(png)
    cache(logos.CACHE / (sha256((HOME + 'logo').encode()).hexdigest() + '.json'),
          {'status': 'ok', 'sha256': key, 'url': HOME + 'logo'})
    payload = staged.request_for('write', {'name': 'Club Radio', 'facts': [
        {'source': 0, 'fact': QUOTE, 'quote': QUOTE}]}, cards=True)
    cache(enrich.CACHE / f'{digest(payload)}.json', {'usage': {'cost': 999}, 'choices': [
        {'finish_reason': 'stop', 'message': {'content': json.dumps({**CARD, 'description': 'X' * 91})}}]})
    station = run(feed, live=True)['station']
    assert station['homepage'] == HOME
    assert 'write' not in calls and 'fast' not in calls and calls.index('shorten') < calls.index('verify')
    assert station['artwork'] == f'artwork/{key}.png' and station['artwork_colors'] == ['#FF0000']
    assert (Path('sync') / station['artwork']).read_bytes() == png


@pytest.mark.parametrize('budget,last', [(.01, 'listening_case'), (.04, 'write'), (.05, 'verify'),
                                         (.06, 'genre_check'), (.07, 'collection_fit')])
def test_budget_stops_between_individual_calls_then_resumes(feed, api, budget, last):
    calls, _ = api
    evidence(feed)
    with pytest.raises(ValueError, match='budget'):
        run(feed, live=True, budget=budget)
    assert calls[-1] == last and len(calls) == round(budget * 100)
    assert run(feed, live=True)['station']['name'] == 'Club Radio'
    assert len(calls) == 8


def test_unclear_selection_gets_at_most_one_search_and_never_after_budget(feed, api):
    calls, outputs = api
    evidence(feed)
    outputs['listening_case'] = {'basis': 'unclear', 'reason': 'Ambiguous', 'citations': []}
    with pytest.raises(ValueError, match='budget'):
        run(feed, live=True, budget=.01)
    assert calls == ['listening_case']
    with pytest.raises(ValueError, match='Uncertain selection'):
        run(feed, live=True)
    assert calls == ['listening_case', 'fast', 'listening_case']


def test_playback_failure_and_missing_cache_defer_before_purchases(feed, api):
    calls, _ = api
    check(STREAM, False)
    with pytest.raises(ValueError, match='playback'):
        run(feed)
    check(STREAM)
    with pytest.raises(ValueError, match='Missing search'):
        run(feed)
    with pytest.raises(ValueError, match='limit'):
        run(feed, live=True, search_limit=0)
    feed['listings'][UID]['homepage'] = HOME
    with pytest.raises(ValueError, match='Missing homepage'):
        run(feed)
    assert not calls


def test_reserved_search_or_completion_never_repurchased(feed, api):
    calls, _ = api
    payload = search.query({'name': 'Club Radio', 'country': 'AR', 'domain': ''})
    cache(search.CACHE / f'{digest(payload)}.attempt', {})
    with pytest.raises(ValueError, match='Uncertain Fast'):
        run(feed, live=True)
    assert not calls
    evidence(feed)
    run(feed, live=True)
    path = next(enrich.CACHE.glob('*.json'))
    cache(path, {'pending': True})
    calls.clear()
    with pytest.raises(ValueError, match='pending'):
        run(feed, live=True)
    assert not calls


@pytest.mark.parametrize('stage', ['fast', 'listening_case', 'verify'])
def test_definite_rejection_or_no_evidence_stops_early(feed, api, stage):
    calls, outputs = api
    outputs[stage] = {**outputs[stage], **{'fast': {'results': []}, 'listening_case': {'basis': 'rotation'},
                                           'verify': {'approved': False}}[stage]}
    assert run(feed, live=True) is None
    assert calls[-1] == stage


@pytest.mark.parametrize('stage,invalid', [('identify', {'indices': []}), ('genre_check', {}),
                                           ('collection_fit', {'quote': 'Not in evidence'})])
def test_invalid_or_uncertain_judgments_defer(feed, api, stage, invalid):
    _, outputs = api
    outputs[stage] = {**outputs[stage], **invalid} if invalid else {}
    with pytest.raises(ValueError, match='Uncertain'):
        run(feed, live=True)


@pytest.mark.parametrize('description', ['x' * 91, '<b>Live jazz</b>', '**Jazz**'])
def test_no_truncation_or_unverified_long_or_formatted_copy(feed, api, description):
    calls, outputs = api
    outputs['write'] = outputs['shorten'] = {**CARD, 'description': description}
    with pytest.raises(ValueError, match='Uncertain description'):
        run(feed, live=True)
    assert calls[-2:] == ['write', 'shorten']


def test_pending_original_write_is_not_bypassed_by_new_caption_prompt(feed, api):
    calls, _ = api
    evidence(feed)
    payload = staged.request_for('write', {'name': 'Club Radio', 'facts': [
        {'source': 0, 'fact': QUOTE, 'quote': QUOTE}]}, cards=True)
    cache(enrich.CACHE / f'{digest(payload)}.json', {'pending': True})
    with pytest.raises(ValueError, match='pending'):
        run(feed, live=True)
    assert calls == ['listening_case', 'identify', 'extract']
