import json
from pathlib import Path

import pytest
import requests

from tacet_radio import reconsider, selection, search
from tacet_radio.editorial import digest


@pytest.fixture
def station(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path('data').mkdir()
    Path('data/homepages.json').write_text('{}')
    text = 'Local DJs pair archival soul with emerging artists.'
    site = 'https://north.example/'
    shortlist = {'north': {'state': {'homepage_description': text}, 'provenance': {'source': site}}}
    Path('data/shortlist.json').write_text(json.dumps(shortlist))
    view = {'north': {'name': 'North', 'country': 'CA', 'domain': 'north.example'}}
    sources = [{'text': text, 'url': site}]
    old = selection.request_for('North', sources, selection.CALIBRATED)
    rows = {'north': {'status': 'routine', 'selection': {'verdict': 'routine', 'request': digest(old)}}}
    return rows, view, shortlist


def test_cached_review_never_searches_or_sends_old_verdict(station, monkeypatch):
    rows, view, _ = station
    calls = []

    def post(url, **kwargs):
        assert url == 'https://openrouter.ai/api/v1/chat/completions'
        payload = kwargs['json']
        calls.append(payload)
        assert payload['response_format']['json_schema']['schema'] == selection.CALIBRATED_SCHEMA
        assert set(json.loads(payload['messages'][1]['content'])) == {'feed', 'excerpts'}
        output = {'basis': 'programming', 'reason': 'Hosted mix',
                  'citations': [{'index': 0, 'quote': 'Local DJs pair archival soul with emerging artists.'}]}
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({'usage': {'cost': .001}, 'choices': [
            {'finish_reason': 'stop', 'message': {'content': json.dumps(output)}}]}).encode()
        return response

    monkeypatch.setattr(requests, 'post', post)
    rows['north']['search'] = {'status': 'failed'}
    inputs, decisions, positives, budget = reconsider.assess(rows, view, 'token', .01, 1)
    assert decisions['north']['verdict'] == 'case' and positives == inputs
    assert inputs['north']['domain'] == 'north.example' and budget == pytest.approx(.009)
    assert reconsider.assess(rows, view, None, 0, 1)[:3] == (inputs, decisions, positives)
    assert len(calls) == 1 and not search.CACHE.exists()


def test_changed_evidence_blocks_review_before_spend(station):
    rows, view, shortlist = station
    shortlist['north']['state']['homepage_description'] = 'New text'
    with pytest.raises(ValueError, match='Stale selection'):
        reconsider.evidence(rows, view, shortlist)


def test_previously_positive_feed_goes_directly_to_attribution(station):
    rows, view, _ = station
    rows['north']['selection']['verdict'] = 'case'
    rows['north']['status'] = 'uncertain_feed'
    inputs, decisions, positives, _ = reconsider.assess(rows, view, None, 0, 1)
    assert positives == inputs and decisions['north'] == rows['north']['selection']


def test_missing_cached_search_cannot_be_repurchased(station):
    rows, view, shortlist = station
    rows['north']['search'] = {'search_id': 'previous'}
    with pytest.raises(ValueError, match='Missing search'):
        reconsider.evidence(rows, view, shortlist)
    assert not search.CACHE.exists()
