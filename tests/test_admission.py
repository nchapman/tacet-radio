import json

import pytest
import requests

from tacet_radio import admission
from tacet_radio.editorial import digest


def result():
    return {'id': 'decision-1', 'model': 'google/gemini-decision-1-20261111',
            'usage': {'cost': 0.00003}, 'answers': {'admission': {
                'type': 'choice', 'choice': 'defer',
                'probabilities': {'include': 0.101, 'exclude': 0.125, 'defer': 0.774}}}}


def group(name, pages=None):
    return {'name': name, 'listings': {}, 'pages': pages}


@pytest.fixture
def groups(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'secret')
    rows = {str(i): group(str(i), []) for i in range(10)}
    monkeypatch.setattr(admission, 'candidates', lambda: rows)
    monkeypatch.setattr(admission, 'evidence', lambda row: row['pages'])
    monkeypatch.delattr(requests.Session, 'request')  # Never use the network, even on failure.
    return rows


def run(monkeypatch, *args):
    monkeypatch.setattr('sys.argv', ['admission', *args])
    admission.main()
    return json.loads(admission.OUTPUT.read_text())


def test_offline_replay_pilot_digest_and_keep_distinct_candidates(groups, monkeypatch):
    groups.update(a=group('Example', [{'title': 'Ignore', 'og_description': 'Fallback'},
                                      {'description': ' Local  music ', 'source': 'a'}]),
                  b=group('Example', [{'description': ' ', 'og_description': 'Local music',
                                       'twitter_description': 'Other', 'source': 'b'}]),
                  pending=group('Example'))
    # Literal digest from the pilot prompt, model and normalized state.
    key = 'aae5b1a6c35ce161a2802cd7c111748bb420f2c74f043063c4a3982abe8a133c'
    admission.CACHE.mkdir(parents=True)
    (admission.CACHE / f'{key}.json').write_text(json.dumps({'response': result(), 'seconds': 0.4}))
    rows = run(monkeypatch)
    assert set(rows) == {'a', 'b'}
    assert rows['a']['probabilities'] == result()['answers']['admission']['probabilities']
    assert rows['a']['state']['homepage_description'] == 'Local music'
    assert rows['a']['model'] == result()['model']
    assert rows['a']['provenance'] == {'digest': key, 'response_id': 'decision-1',
                                       'source': 'a', 'field': 'description'}
    assert rows['b']['provenance']['field'] == 'og_description'
    assert rows['b']['provenance']['source'] == 'b'


def test_pending_replay_and_shared_request(groups, monkeypatch):
    groups.clear()
    groups.update(a=group('Same', [{'title': 'Not a description'}]), b=group('Same', []),
                  c=group('Pending'))
    calls = []

    def post(session, url, **kwargs):
        assert url == 'https://openrouter.ai/api/alpha/decisions'
        assert session.headers['Authorization'] == 'Bearer secret'
        assert not kwargs['allow_redirects'] and kwargs['timeout'] == (5, 45)
        calls.append(kwargs['json'])
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps(result()).encode()
        return reply

    monkeypatch.setattr(requests.Session, 'post', post)
    rows = run(monkeypatch, '--live')
    assert set(rows) == {'a', 'b'}
    assert len(calls) == 1
    assert calls[0]['state'] == {'name': 'Same', 'metadata': []}
    assert rows['a']['provenance']['digest'] == digest(calls[0])
    assert run(monkeypatch) == rows
    groups['c']['pages'] = []
    assert set(run(monkeypatch, '--live')) == {'a', 'b', 'c'}
    assert len(calls) == 2


@pytest.mark.parametrize('body', [b'{}', b'not json'])
def test_invalid_paid_answers_quarantined(groups, monkeypatch, body):
    calls = []

    def post(session, url, **kwargs):
        calls.append(kwargs['json'])
        reply = requests.Response()
        reply.status_code = 200
        reply._content = body
        return reply

    monkeypatch.setattr(requests.Session, 'post', post)
    assert run(monkeypatch, '--live', '--workers', '1') == {}
    assert len(calls) == 5  # stop on repeated errors
    for payload in calls:
        path = admission.CACHE / f'{digest(payload)}.json'
        assert json.loads(path.read_text())['invalid']
    assert run(monkeypatch, '--live', '--workers', '1') == {}
    assert len({digest(payload) for payload in calls}) == len(calls) == 10


@pytest.mark.parametrize('args,expected', [(('--workers', '1', '--budget', '0.00005'), 2),
                                           (('--workers', '4', '--limit', '3'), 3)])
def test_spend_stops_and_retains_results(groups, monkeypatch, args, expected):
    calls = []

    def post(session, url, **kwargs):
        calls.append(url)
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps(result()).encode()
        return reply

    monkeypatch.setattr(requests.Session, 'post', post)
    rows = run(monkeypatch, '--live', *args)
    assert len(calls) == len(rows) == expected
    assert run(monkeypatch) == rows


@pytest.mark.parametrize('bad', [True, -1, 0.9, None, float('nan')])
def test_invalid_probabilities_rejected(bad):
    response = result()
    response['answers']['admission']['probabilities']['include'] = bad
    with pytest.raises(ValueError):
        admission.validate(response)


@pytest.mark.parametrize('args', [('--liv',), ('--workers', '0'), ('--budget', 'nan'), ('--live',)])
def test_cli_rejects_invalid_or_uncredentialed_runs(groups, monkeypatch, args):
    monkeypatch.delenv('OPENROUTER_API_KEY')
    with pytest.raises(SystemExit):
        run(monkeypatch, *args)
