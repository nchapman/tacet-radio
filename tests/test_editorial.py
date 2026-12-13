import json

import pytest
import requests

from tacet_radio.editorial import (
    QUOTAS, REVISED, classify, main, request_for, same_inputs, select, transitions, validate,
)


def distribution():
    return {'model': 'liquid/d1.3-ultra', 'answers': {'quality': {'type': 'choice', 'choice': 'unknown',
            'probabilities': {'exceptional': 0.01, 'high': 0.05, 'medium': 0.25,
                              'low': 0.09, 'unknown': 0.60}, 'confidence': 0.42}},
            'usage': {'cost': 0.00001, 'input_tokens': 260}}


def test_stratified_selection_is_order_independent_and_samples_one_per_cohort():
    waves = {label: [[f'{label}-{i}-a', f'{label}-{i}-b'] for i in range(300)]
             for label in ('sample', 'priority', 'later')}
    queues = {label: [f'{label}-{i}' for i in range(30)] for label in QUOTAS if label not in waves}
    picks = select(waves, queues)
    assert len(picks) == 500
    assert len({key.rsplit('-', 1)[0] for label, key in picks if label in waves}) == 450
    assert picks == select({k: [pair[::-1] for pair in v[::-1]] for k, v in waves.items()}, queues)


def test_omitted_empty_queues_contribute_no_items():
    assert select({'sample': [['a']]}, {}) == [('sample', 'a')]


def test_invalid_paid_result_is_not_purchased_twice(tmp_path, monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{}'
        return response

    monkeypatch.setattr(requests, 'post', post)
    for _ in range(2):
        with pytest.raises(ValueError, match='Invalid decision'):
            classify({}, tmp_path, 'token')
    assert len(calls) == 1


def test_missing_key_is_a_cli_error(tmp_path, monkeypatch, capsys):
    import sqlite3
    from contextlib import closing

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    (tmp_path / 'w').write_text('{"waves":{"sample":[["a"]]}}')
    (tmp_path / 't').write_text(json.dumps({'queues': {k: [] for k in QUOTAS}}))
    with closing(sqlite3.connect('db')) as db:
        db.execute('CREATE TABLE candidates (id, present, eligible, payload)')
        db.execute('INSERT INTO candidates VALUES (?,?,?,?)', ('a', 1, 1, '{"name":"A","listings":{}}'))
        db.commit()
    monkeypatch.setattr('sys.argv', ['editorial', '--live', '--waves', 'w', '--triage', 't', '--db', 'db'])
    with pytest.raises(SystemExit):
        main()
    assert 'OPENROUTER_API_KEY' in capsys.readouterr().err


def test_prompt_only_includes_editorial_evidence():
    row = {'countrycode': 'BR', 'state': '', 'language': 'portuguese', 'tags': 'jazz',
           'homepage': 'https://example.org/play?token=secret', 'url': 'https://private/stream',
           'votes': 3000, 'bitrate': 32, 'hold': None}
    group = {'name': 'Local', 'listings': {'a': row, 'b': {'hold': 'wrong station'}}}
    payload = request_for(group)
    assert payload['state'] == {'name': 'Local', 'metadata': [
        {'countrycode': 'BR', 'language': 'portuguese', 'tags': 'jazz', 'domain': 'example.org'}]}
    row.update(votes=0, bitrate=256)
    assert request_for(group) == payload


def test_paired_run_requires_identical_evidence_not_identical_models_or_rubrics():
    group = {'name': 'Local', 'listings': {}}
    baseline = [{'stratum': 'sample', 'id': 'a', 'state': request_for(group)['state']}]
    selected = [('sample', 'a')]
    payloads = {'a': request_for(group, 'google/gemini-decision-1', REVISED)}
    assert same_inputs(baseline, selected, payloads)
    assert not same_inputs(baseline, [('later', 'a')], payloads)
    assert not same_inputs([], selected, payloads)
    payloads['a']['state']['name'] = 'Different'
    assert not same_inputs(baseline, selected, payloads)


def test_previous_unknowns_are_separate_from_new_abstentions():
    old = [{'choice': c} for c in ('unknown', 'high', 'unknown')]
    new = [{'choice': c} for c in ('medium', 'unknown', 'unknown')]
    table = transitions(old, new)
    assert table['unknown'] == {'medium': 1, 'unknown': 1}
    assert table['high'] == {'unknown': 1}


def test_missing_or_invalid_probabilities_are_not_unknown_decisions():
    data = distribution()
    probs = data['answers']['quality']['probabilities']
    probs['unknown'] = 0.9
    with pytest.raises(ValueError):
        validate(data)
    probs.pop('unknown')
    with pytest.raises(ValueError):
        validate(data)


def test_unknown_is_cached_with_all_scores_but_not_credentials(tmp_path, monkeypatch):
    payload = request_for({'name': 'Local', 'listings': {}})
    with pytest.raises(ValueError, match='Uncached'):
        classify(payload, tmp_path, None)

    def post(url, **kwargs):
        assert url == 'https://openrouter.ai/api/alpha/decisions'
        assert kwargs['json'] == payload
        assert not kwargs['allow_redirects']
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(distribution()).encode()
        return response

    monkeypatch.setattr(requests, 'post', post)
    result = classify(payload, tmp_path, 'secret-token')
    assert result['response'] == distribution()
    assert 'secret-token' not in next(tmp_path.iterdir()).read_text()
    assert classify(payload, tmp_path, None) == result
    with pytest.raises(ValueError, match='Uncached'):
        classify({**payload, 'model': 'other'}, tmp_path, None)
    with pytest.raises(ValueError, match='Uncached'):
        classify({**payload, 'questions': {'quality': REVISED}}, tmp_path, None)
