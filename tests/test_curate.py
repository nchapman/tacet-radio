from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tomllib

import pytest
import requests

from tacet_radio import curate, enrich, release


BRIEF = {'id': 'archives', 'name': 'Archives', 'description': 'Early recordings.',
         'pattern': '78 rpm', 'criteria': 'Historical preservation', 'sequence': 'Contrast eras.'}
STATION = {'id': 'rb-a', 'name': 'Archive', 'description': 'Historic recordings.',
           'genres': ['folk'], 'content_type': 'music'}
RUN = {'name': 'Archive', 'indices': [1], 'sources': [{'text': 'A sibling station.'},
       {'text': 'Rare 78 rpm discs.', 'url': 'https://example.org/archive'}],
       'facts': [{'quote': 'Rare 78 rpm discs.', 'fact': 'Rare records.'}]}
FIT = {'score': 4, 'reason': 'Archive of 78s', 'facet': 'shellac', 'index': 1, 'quote': 'Rare 78 rpm discs.'}


@pytest.mark.parametrize('update', [{'score': True}, {'index': 0, 'quote': 'A sibling station.'},
                                     {'quote': 'Invented example.'}, {'index': False}, {'score': 5},
                                     {'facet': ''}, {'quote': None}])
def test_collection_admission_requires_an_exact_feed_citation(update):
    result = curate.assessment({**FIT, **update}, RUN)
    assert result['invalid'] and result['score'] == 0


def test_editorial_captions_have_draft_fingerprints_and_fit_station_cards():
    captions = tomllib.loads(Path('editorial/captions.toml').read_text())
    assert captions
    for key, (fingerprint, text) in captions.items():
        assert re.fullmatch('[0-9a-f]{64}', fingerprint), key
        assert text.isprintable() and text.strip() == text and 0 < len(text) <= 90, key


def test_caption_only_replaces_the_matching_corrected_description():
    card = STATION.copy()
    other = {**card, 'id': 'rb-b'}
    captions = {'rb-a': [curate.digest(card['description']), 'Old recordings.']}
    assert curate.apply_captions([card, other], captions) == ['rb-b']
    assert card == {**STATION, 'description': 'Old recordings.'}
    assert other['description'] == STATION['description']
    card['description'] = 'A different program.'
    assert curate.apply_captions([card], captions) == ['rb-a']
    assert card['description'] == 'A different program.'


@pytest.mark.parametrize('text', ['', ' leading', 'trailing ', 'Line\nbreak.', 'x' * 91, None])
def test_invalid_caption_is_not_silently_truncated(text):
    with pytest.raises(ValueError, match='Invalid caption'):
        curate.apply_captions([STATION.copy()], {'rb-a': [curate.digest(STATION['description']), text]})


@pytest.mark.parametrize('name', ['corrections', 'review-holds', 'captions'])
def test_reject_editorial_changes_during_evaluation(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    editorial = tmp_path / 'editorial'
    editorial.mkdir()
    (editorial / 'stations.toml').write_text('[stations]')
    (editorial / 'review-holds.toml').write_text('[stations]\n[fits]')
    (editorial / 'corrections.toml').write_text('')
    (editorial / 'captions.toml').write_text('')
    (tmp_path / 'data').mkdir()
    (tmp_path / 'data/banks.json').write_text('{"channels":{}}')
    preview = {'stations': [], 'featured': [], 'collections': []}
    monkeypatch.setattr(curate.refine, 'build', lambda **kw: (preview, {'inputs': {}, 'snapshot': {}}, None))
    monkeypatch.setattr(curate.checkpoints, 'fingerprint', lambda: {})
    monkeypatch.setattr(curate.harvest, 'candidates', lambda: {})
    monkeypatch.setattr(curate, 'briefs', lambda: [])

    def evaluate(*args):
        (editorial / f'{name}.toml').write_text('[stations]\n[fits]\n[changed]')
        return {}, {}

    monkeypatch.setattr(curate, 'evaluate', evaluate)
    with pytest.raises(ValueError, match='changed while curating'):
        curate.build()


def test_review_hold_does_not_silently_remove_a_featured_or_different_primary():
    card = {'id': 'a', 'source_ids': ['a', 'b']}
    assert not curate.reviewed_stations([card], {'a': 'bad evidence'}, [])
    assert curate.reviewed_stations([card], {}, []) == [card]
    for held, featured in [('b', []), ('a', ['a'])]:
        with pytest.raises(ValueError, match='Review hold conflicts'):
            curate.reviewed_stations([card], {held: 'bad evidence'}, featured)


def test_copy_correction_requires_matching_draft_and_can_only_remove_tags():
    edits = {'rb-a': {'before': STATION['description'], 'description': 'Early folk recordings.',
                      'remove_genres': ['folk']}}
    card = STATION.copy()
    assert curate.correct([card], edits) == ['rb-a']
    assert card == {**STATION, 'description': 'Early folk recordings.', 'genres': []}
    assert curate.correct([card], edits) == []
    edits['rb-a']['genres'] = ['pop']
    with pytest.raises(ValueError, match='Invalid copy correction'):
        curate.correct([STATION.copy()], edits)


def test_fit_includes_listener_context_but_not_retrieval_or_ordering_hints():
    revised = {**BRIEF, 'sequence': 'Open with cylinders.', 'pattern': 'rare'}
    request = curate.fit_request(BRIEF, RUN)
    assert request == curate.fit_request(revised, RUN)
    data = json.loads(request['messages'][1]['content'])
    assert data['collection'] == {'name': BRIEF['name'], 'description': BRIEF['description']}
    assert data['objective'] == BRIEF['criteria']
    assert request != curate.fit_request({**BRIEF, 'criteria': 'Only live recordings.'}, RUN)


def test_only_explicitly_quarantined_pending_judgments_can_abstain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    args = ([STATION], {'rb-a': RUN}, [BRIEF], None, 0, 1)
    keys = [curate.digest(p) for _, _, p in curate.requests(*args[:3])]
    for key in keys:
        (tmp_path / f'{key}.json').write_text('{"pending":true}')
    with pytest.raises(ValueError, match='pending completion'):
        curate.evaluate(*args)
    path = tmp_path / 'data/pipeline/collection-abstentions.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(keys))
    genres, fits = curate.evaluate(*args)
    assert genres['rb-a']['pending_billing'] and not genres['rb-a']['genres']
    assert fits['archives']['rb-a']['score'] == 0 and fits['archives']['rb-a']['pending_billing']
    assert json.loads((tmp_path / f'{keys[0]}.json').read_text()) == {'pending': True}
    (tmp_path / f'{keys[0]}.json').unlink()
    with pytest.raises(ValueError, match='not pending'):
        curate.evaluate(*args)


def test_evaluation_deduplicates_and_spends_only_for_changed_briefs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(enrich, 'CACHE', tmp_path)
    sent = []

    def post(url, **kwargs):
        payload = kwargs['json']
        stage = payload['response_format']['json_schema']['name']
        sent.append(stage)
        if stage == 'collection_fit':
            user = json.loads(payload['messages'][1]['content'])
            assert user['excerpts'] == {'1': 'Rare 78 rpm discs.'}
            assert 'description' not in user and 'genres' not in user
            output = FIT
        else:
            output = {'decisions': [{'genre': 'folk', 'outcome': 'uncertain', 'reason': 'No specific style.'}],
                      'content_type': 'music', 'content_reason': 'Records only.'}
        choice = {'message': {'content': json.dumps(output)}, 'finish_reason': 'stop'}
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps({'choices': [choice], 'usage': {'cost': .001}}).encode()
        return reply

    monkeypatch.setattr(requests, 'post', post)
    cards = [STATION, {**STATION, 'id': 'rb-b'}]
    runs = {s['id']: RUN for s in cards}
    with pytest.raises(ValueError, match='Missing completion'):
        curate.evaluate(cards, runs, [BRIEF], 'token', .001, 1)
    assert sent == ['genre_check']
    result = curate.evaluate(cards, runs, [BRIEF], 'token', .1, 2)
    assert sent == ['genre_check', 'collection_fit']
    assert result == curate.evaluate(cards, runs, [BRIEF], None, 0, 1)
    genres, fits = result
    assert not genres['rb-b']['genres']
    assert fits['archives']['rb-a']['url'] == 'https://example.org/archive'
    assert fits['archives']['rb-b']['score'] == 4
    curate.evaluate(cards, runs, [{**BRIEF, 'criteria': 'Only shellac'}], 'token', .1, 2)
    assert sent == ['genre_check', 'collection_fit', 'collection_fit']


@pytest.mark.parametrize('count, expected', [(7, 6), (6, 0)])
def test_curated_release_resequences_or_suppresses_after_playback_failures(count, expected):
    now = datetime.now(timezone.utc)
    stations, checks, registry, scores = [], {}, {}, {}
    for i in range(count):
        key = f'rb-{i}'
        url = f'https://radio.example/{i}'
        stations.append({**STATION, 'id': key, 'name': f'Archive {i}', 'urls': [url], 'source_ids': [key]})
        checks[key] = {'checks': [{'url': url, 'codec': 'mp3', 'format': 'audio',
                                  'checked_at': now.isoformat(), 'verified': i != 0}]}
        registry[key] = {'listings': {}}
        scores[key] = FIT
    preview = {'stations': stations, 'collections': [{**BRIEF, 'station_ids': list(scores)}],
               'featured': [], 'complete': True, 'genre_model': 'test'}
    automatic = {'briefs': [BRIEF], 'fits': {'archives': scores}, 'families': {}}
    _, result, unavailable = release.build(preview, checks, registry, now, automatic=automatic)
    assert unavailable == ['rb-0']
    assert result['collections'] == ([{'id': 'archives', 'name': 'Archives', 'description': 'Early recordings.',
                                        'station_ids': [f'tacet-{i}' for i in range(1, count)]}] if expected else [])


def test_invalid_pattern_names_its_brief(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'editorial/collections.toml'
    path.parent.mkdir()
    bad = {**BRIEF, 'pattern': '('}
    path.write_text('[[briefs]]\n' + ''.join(f'{k} = "{v}"\n' for k, v in bad.items()))
    with pytest.raises(ValueError, match='archives'):
        curate.briefs()


def test_brief_ids_cannot_be_duplicated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'editorial/collections.toml'
    path.parent.mkdir()
    path.write_text(('[[briefs]]\n' + ''.join(f'{k} = "{v}"\n' for k, v in BRIEF.items())) * 2)
    with pytest.raises(ValueError, match='repeated'):
        curate.briefs()
