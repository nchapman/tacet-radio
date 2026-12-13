import json
from pathlib import Path

import pytest

from tacet_radio import shortlist
from tacet_radio.shortlist import build


def test_report_keeps_shared_endpoints_separate_and_counts_uncertain_identities():
    row = {'choice': 'include', 'model': 'gemini', 'state': {'homepage_description': 'Network intro', 'metadata': [
        {'countrycode': 'BR', 'language': 'Portuguese', 'tags': 'Jazz, fusion'},
        {'countrycode': 'BR', 'language': 'portuguese', 'tags': 'jazz'}]}}
    decisions = {'a': row, 'b': row, 'c': row, 'd': {**row, 'choice': 'defer'}}
    best = {'url': 'https://example.test/live', 'source_id': 'a', 'verified': True,
            'sample_rate': 44100, 'codec': 'aac', 'bitrate': 192}
    checks = {'best': best, 'checks': [best]}
    shortlist, report = build(decisions, {'a': checks, 'b': checks, 'c': {'best': None, 'checks': []}},
                              {'queues': {'identity_review': ['c', 'a']}, 'cohorts': [['b', 'd']]})
    assert report['split_cohorts'] == [['b', 'd']]
    assert list(shortlist) == ['a', 'b']
    assert shortlist['a']['identity_review']
    assert report['identity_review'] == 1
    assert report['shared_best'] == [['a', 'b']]
    assert report['verified']['countries'] == {'BR': 2}
    assert report['eligible']['languages'] == {'portuguese': 4}
    assert report['included']['tags'] == {'jazz': 3, 'fusion': 3}
    assert report['median_kbps'] == 192
    assert report['verified_with_shared_description'] == 2
    assert shortlist['a']['description_uses'] == 4


def test_export_indexes_deferred_pages_and_rejects_changed_evidence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path('data').mkdir()
    group = {'name': 'Test service', 'urls': ['https://example.test/live'], 'listings': {}}
    key = 'station'
    pages = [{'status': 'html', 'description': 'Hosted DJ shows', 'og_image': 'https://example.test/art'}]
    monkeypatch.setattr(shortlist.harvest, 'candidates', lambda: {key: group})
    monkeypatch.setattr(shortlist.harvest, 'evidence', lambda group: pages)
    payload, _ = shortlist.admission.request_for(group, pages)
    decision = {'state': payload['state'], 'choice': 'defer', 'model': 'gemini',
                'provenance': {'digest': shortlist.digest(payload)}}
    shortlist.admission.OUTPUT.write_text(json.dumps({key: decision}))
    Path('data/verified.json').write_text('{}')
    shortlist.main()
    assert json.loads(Path('data/homepages.json').read_text()) == {key: pages}
    assert json.loads(Path('data/shortlist.json').read_text()) == {}
    assert json.loads(Path('data/intake-audit.json').read_text())['image_references'] == 1
    pages[0]['description'] = 'Different format'
    with pytest.raises(ValueError, match='Stale evidence'):
        shortlist.main()


def test_missing_verification_is_not_an_empty_shortlist():
    with pytest.raises(ValueError, match='rerun verify'):
        build({'a': {'choice': 'include'}}, {}, {})
