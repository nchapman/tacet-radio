import json
from pathlib import Path

import pytest
import requests

from tacet_radio import checkpoints, pipeline


@pytest.fixture
def production(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = Path('data')
    data.mkdir()
    for name in checkpoints.INPUTS:
        (data / name).write_text('{}')
    view = {k: {'name': k, 'members': [k], 'review': [], 'domain': f'{k}.example', 'country': 'US',
                'include': 1} for k in 'abc'}
    shortlist = {k: {'state': {'homepage_description': 'Network home'}, 'provenance': {}} for k in view}
    (data / 'listening.json').write_text(json.dumps(view))
    (data / 'shortlist.json').write_text(json.dumps(shortlist))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'test')
    monkeypatch.setenv('PARALLEL_API_KEY', 'test')
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        if 'parallel.ai' in url:
            answer = {'search_id': 'search', 'results': []}
        else:
            output = {'basis': 'unclear', 'reason': 'No schedule', 'citations': []}
            answer = {'usage': {'cost': .001}, 'choices': [
                {'finish_reason': 'stop', 'message': {'content': json.dumps(output)}}]}
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps(answer).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)

    def run(*args):
        monkeypatch.setattr('sys.argv', ['pipeline', '--through', '3', '--batch-size', '2', *args])
        pipeline.main()

    return run, calls


def ledger():
    return [json.loads(line) for line in (checkpoints.ROOT / 'usage.jsonl').read_text().splitlines()]


def test_single_batch_and_default_count_replay(production, monkeypatch):
    _, calls = production
    monkeypatch.setattr('sys.argv', ['pipeline', '--offset', '1', '--count', '2', '--live', '--limit', '2'])
    pipeline.main()
    path = checkpoints.ROOT / '1-3.json'
    batch = json.loads(path.read_text())
    assert batch['offset'] == 1 and batch['inputs'] == checkpoints.fingerprint()
    assert len(batch['rows']) == 2 and len(calls) == 4
    first, = ledger()
    assert first['router_usd'] == .002 and first['search_attempts'] == 2
    monkeypatch.setattr('sys.argv', ['pipeline', '--offset', '1'])
    pipeline.main()
    assert json.loads(path.read_text()) == batch and len(calls) == 4
    assert ledger()[-1]['router_new'] == 0
    monkeypatch.setattr('sys.argv', ['pipeline', '--offset', '3'])
    with pytest.raises(ValueError, match='No stations'):
        pipeline.main()


@pytest.mark.parametrize('args', [['--through', '1', '--count', '2'], ['--retry-artwork'], ['--batch-size', '0'],
                                  ['--router-workers', '0'], ['--router-workers', '33']])
def test_invalid_pipeline_options(production, monkeypatch, args):
    monkeypatch.setattr('sys.argv', ['pipeline', *args])
    with pytest.raises(SystemExit) as exc:
        pipeline.main()
    assert exc.value.code == 2


@pytest.mark.parametrize('body', ['{', '{}', 'null'])
def test_damaged_checkpoint_names_file(production, body):
    run, _ = production
    checkpoints.ROOT.mkdir()
    (checkpoints.ROOT / '0-2.json').write_text(body)
    with pytest.raises(ValueError, match='0-2.json'):
        run()


def test_global_search_limit_and_cache_replay_after_interruption(production):
    run, calls = production
    with pytest.raises(ValueError, match='limit'):
        run('--live', '--limit', '2')
    first, interrupted = ledger()
    assert first['router_usd'] == .002 and first['search_attempts'] == 2
    assert interrupted['router_usd'] == .001 and not interrupted['complete']
    assert (checkpoints.ROOT / '0-2.json').exists() and not (checkpoints.ROOT / '2-3.json').exists()
    run('--live', '--limit', '1')
    resumed = ledger()[-1]
    assert resumed['start'] == 2 and resumed['router_cached'] == 1 and resumed['router_new'] == 0
    assert resumed['complete'] and resumed['search_attempts'] == 1
    run()
    assert len(calls) == 6 and len(ledger()) == 3


def test_router_checks_budget_between_worker_groups(production):
    run, calls = production
    with pytest.raises(ValueError, match='budget'):
        run('--live', '--router-workers', '1', '--budget', '.001')
    assert len(calls) == 1
    run('--live', '--router-workers', '32')
    assert len(calls) == 6


def test_router_stop_threshold_applies_to_whole_invocation(production):
    run, calls = production
    with pytest.raises(ValueError, match='budget exhausted before search'):
        run('--live', '--budget', '.0025')
    assert len(calls) == 5
    assert [r['complete'] for r in ledger()] == [True, False]


def test_resume_refuses_changed_frozen_inputs_and_concurrent_writer(production):
    run, calls = production
    with checkpoints.exclusive(), pytest.raises(ValueError, match='writer'):
        run('--live')
    run('--live')
    Path('data/homepages.json').write_text('{"a": []}')
    with pytest.raises(ValueError, match='Stale'):
        run('--live')
    assert len(calls) == 6


def test_missing_review_partition_blocks_production(production):
    run, calls = production
    Path('data/listening-review.json').unlink(missing_ok=True)
    with pytest.raises(FileNotFoundError, match='listening-review'):
        run('--live')
    assert not calls


def test_unknown_billing_is_not_mistaken_for_zero_cost(production, monkeypatch):
    run, _ = production
    def timeout(*args, **kwargs):
        raise requests.Timeout()
    monkeypatch.setattr(requests, 'post', timeout)
    with pytest.raises(ValueError, match='billing'):
        run('--live')
    entry, = ledger()
    assert not entry['complete'] and len(entry['unknown_billing']) == 2
