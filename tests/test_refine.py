from datetime import datetime, timezone
import json
import sqlite3

import pytest
import requests

from tacet_radio import assemble, checkpoints, pipeline, refine, release
from tacet_radio.editorial import digest


def test_end_to_end_repair_replays_without_changing_frozen_batch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / 'data'
    assemble.ROOT.mkdir(parents=True)
    for name in checkpoints.INPUTS:
        if name != 'registry.sqlite':
            (data / name).write_text('{}')
    (data / 'banks.json').write_text('{"channels":{}}')
    with sqlite3.connect(data / 'registry.sqlite') as db:
        db.execute('CREATE TABLE candidates (id TEXT, present INTEGER, payload TEXT)')
        db.execute('INSERT INTO candidates VALUES (?, 1, ?)', ('rb-north', '{"listings":{}}'))
    editorial = tmp_path / 'editorial'
    editorial.mkdir()
    (editorial / 'stations.toml').write_text('[stations]\n')
    (editorial / 'catalog.toml').write_text('featured = ["rb-north"]\n')
    name = 'Jazz North'
    text = 'Weekly studio concerts by Montréal jazz musicians.'
    card = {'title': name, 'description': text, 'genres': ['jazz'], 'content_type': 'music'}
    view = {'rb-north': {'name': name, 'members': ['rb-north'], 'country': 'CA', 'domain': 'north.example',
                         'best': {'verified': True, 'url': 'https://north.example/live', 'format': 'audio'},
                         'review': [], 'alternates': [], 'include': 1}}
    (data / 'listening.json').write_text(json.dumps(view))
    (data / 'shortlist.json').write_text(json.dumps(view))
    run = {'name': name, 'sources': [{'url': 'https://north.example/', 'text': text}], 'indices': [0],
           'attribution': 'Channel page', 'facts': [{'source': 0, 'fact': text, 'quote': text}],
           'candidate': {**card, 'genres': ['soul']}, 'verdict': 'No soul evidence', 'status': 'rejected'}
    rows = {'rb-north': {'status': 'rejected', 'selection': {'verdict': 'case'},
                         'homepage': 'https://north.example/', 'description_run': run}}
    batch = json.dumps({'rows': rows, 'catalog': pipeline.preview(rows, view, {}), 'offset': 0,
                        'inputs': checkpoints.fingerprint(), 'snapshot': digest(view)})
    path = assemble.ROOT / '0-1.json'
    path.write_text(batch)
    answers = iter([card, {'approved': True, 'reason': 'Supported'}])

    def post(url, **kwargs):
        choice = {'message': {'content': json.dumps(next(answers))}, 'finish_reason': 'stop'}
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps({'choices': [choice], 'usage': {'cost': .001}}).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)
    catalog, report, _ = refine.build('test', .1)
    assert report['status'] == {'draft': 1}
    assert catalog['stations'][0]['genres'] == ['jazz'] and catalog['featured'] == ['rb-north']
    assert (catalog, report, view) == refine.build()
    assert path.read_text() == batch
    assert json.loads((assemble.ROOT / 'repair-usage.jsonl').read_text())['router_usd'] == .002


def test_consolidated_release_preserves_picks_and_per_url_attribution():
    ids = ['rb-a', 'rb-b', 'rb-c']
    stations = [{'id': k, 'source_ids': [k], 'artwork': None, 'urls': [f'https://audio.example/{k}'],
                 'streams': [{'url': f'https://audio.example/{k}', 'codec': 'mp3'}]} for k in ids]
    banks = {'channels': {'rb-a': {'members': ids, 'basis': 'somafm_slug', 'bank': 'somafm'}}}
    rows = {k: {'artwork': {'sources': {}}} for k in ids}
    decisions = {'featured': ['rb-b'], 'holds': {'rb-c': 'wrong feed'}}
    preview, report = refine.finish(stations, rows, decisions, {}, banks)
    assert report['merges'][0]['aliases'] == ['rb-a']
    assert preview['station_count'] == 1
    now = datetime.now(timezone.utc)
    station, = preview['stations']
    checks = {'rb-b': {'checks': [{**s, 'format': 'audio', 'verified': True, 'checked_at': now.isoformat()}
                                  for s in station['streams']]}}
    registry = {k: {'listings': {k: {'hold': None, 'url': f'https://audio.example/{k}', 'countrycode': 'US',
                                     'state': '', 'language': '', 'geo_lat': None, 'geo_long': None}}} for k in ids}
    catalog, _, _ = release.build(preview, checks, registry, now)
    assert catalog['featured'] == ['tacet-b']
    assert {s['url']: s['stationuuids'] for s in catalog['stations'][0]['streams']} == {
        f'https://audio.example/{k}': [k] for k in ids[:2]}


@pytest.mark.parametrize('args', [['--partial'], ['0-32.json']])
def test_refined_release_requires_full_coverage(args, monkeypatch):
    monkeypatch.setattr('sys.argv', ['release', '--refined', '--output', 'unused', *args])
    with pytest.raises(SystemExit) as error:
        release.main()
    assert error.value.code == 2
