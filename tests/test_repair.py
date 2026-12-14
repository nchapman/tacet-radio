import json
from pathlib import Path

import pytest

from tacet_radio import checkpoints, repair
from tacet_radio.editorial import digest
from tacet_radio.staged import GENRE_VERSION


@pytest.fixture
def rejection():
    run = {'status': 'rejected', 'name': 'Jazz North', 'indices': [0], 'attribution': 'North schedule',
           'sources': [{'url': 'https://radio/north', 'text': 'Weekly jazz concerts in the studio.'}],
           'facts': [{'source': 0, 'fact': 'Weekly concerts', 'quote': 'Weekly jazz concerts'}],
           'candidate': {'title': 'Jazz', 'description': 'Daily jazz concerts.', 'genres': ['jazz'],
                         'content_type': 'music'}, 'verdict': 'Daily is unsupported; check channel identity.'}
    return {'status': 'rejected', 'selection': {'verdict': 'case'}, 'description_run': run,
            'homepage': 'https://radio/'}


@pytest.mark.parametrize('field, value', [
    ('indices', []), ('indices', [1]), ('attribution', ''), ('name', 'Jazz South'), ('facts', []),
    ('facts', [{'source': 0, 'fact': 'Daily concerts', 'quote': 'Daily jazz concerts'}]),
    ('facts', [{'source': 1, 'fact': 'Concerts', 'quote': 'Weekly jazz concerts'}]),
    ('candidate', {}), ('verdict', '  '),
])
def test_requires_original_feed_citations_card_and_critique(rejection, field, value):
    run = rejection['description_run']
    run[field] = value
    assert not repair.supported(run, 'Jazz North')


def test_channel_not_network_and_proposed_title_is_only_a_lead(tmp_path, rejection):
    path = tmp_path / '0-1.json'
    path.write_text(json.dumps({'rows': {'a': rejection}}))
    view = {'a': {'name': 'Jazz North'}, 'b': {'name': 'Jazz South'}}
    station = {'id': 'b', 'homepage': 'https://radio/', 'name': 'Jazz'}

    def item(banks):
        return repair.plan([path], [station], view, banks)['items'][0]

    assert item({'a': 'north', 'b': 'south'})['matches'] == []
    assert item({})['action'] == 'hold_title_lead'
    station['name'] = 'Jazz South'
    assert item({})['matches'] == []
    view['b']['name'] = 'JAZZ NORTH'
    assert item({})['matches'][0]['basis'] == 'homepage_and_feed_name'
    station['homepage'] += 'other'
    assert item({})['matches'] == []
    match = item({'a': 'north', 'b': 'north'})
    assert match['action'] == 'hold_overlap'
    assert match['matches'][0]['basis'] == 'bank_channel'


def test_cli_validates_frozen_batches_and_only_writes_review_plan(tmp_path, monkeypatch, rejection):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('sys.argv', ['repair'])
    root = checkpoints.ROOT
    root.mkdir(parents=True)
    Path('editorial').mkdir()
    Path('editorial/catalog.toml').write_text('')
    Path('editorial/stations.toml').write_text('[stations]')
    for name in checkpoints.INPUTS:
        Path('data', name).write_text('{}')
    Path('data/banks.json').write_text('{"channels": {}}')
    view = {k: {'name': 'Jazz North', 'members': [k], 'review': [], 'include': 1, 'domain': 'radio'} for k in 'abcd'}
    Path('data/listening.json').write_text(json.dumps(view))
    Path('data/shortlist.json').write_text(json.dumps(view))
    rows = {'a': rejection, 'b': {**rejection, 'status': 'uncertain_feed'},
            'c': {**rejection, 'selection': {'verdict': 'routine'}},
            'd': {**rejection, 'description_run': {'status': 'rejected'}}}
    batch = {'offset': 0, 'snapshot': digest(view), 'inputs': checkpoints.fingerprint(), 'rows': rows,
             'catalog': {'genre_model': GENRE_VERSION, 'station_count': 0, 'stations': []}}
    path = root / '0-4.json'
    path.write_text(json.dumps(batch))
    repair.main()
    output = root / 'repair-plan.json'
    original = output.read_bytes()
    report = json.loads(original)
    assert report['counts'] == {'review_identity': 1} and report['incomplete'] == ['d']
    item, = report['items']
    assert item['id'] == 'a' and item['facts'][0]['url'] == 'https://radio/north'
    assert item['critique'] == rejection['description_run']['verdict']
    assert item['candidate'] == rejection['description_run']['candidate']
    repair.main()
    assert set(root.iterdir()) == {path, output} and path.read_text() == json.dumps(batch)
    Path('data/shortlist.json').write_text('{"changed":true}')
    with pytest.raises(ValueError, match='Stale input snapshot'):
        repair.main()
    assert output.read_bytes() == original
