import json
from http.client import HTTPMessage

import pytest

from tacet_radio import research


def test_sampling_balances_evidence_not_homepage_availability_and_excludes_pilot():
    view = {k: {'members': [k]} for k in 'abcdef'}
    view['a']['members'].append('pilot')
    shortlist = {k: {'state': {'homepage_description': '' if k in 'ab' else 'music'},
                     'description_uses': 2 if k in 'cd' else 1} for k in view}
    sample = research.select(view, shortlist, {'pilot'}, 1)
    assert sample['b'] == 'absent'
    assert set(sample.values()) == set(research.STRATA)
    assert sample == research.select(dict(reversed(view.items())), shortlist, {'pilot'}, 1)
    with pytest.raises(ValueError, match='Insufficient'):
        research.select(view, shortlist, {'pilot'}, 2)


def test_page_excerpt_ignores_script_content_and_only_follows_same_host_paths():
    html = '''<script>fake</script><style>secret</style><p>Ópera &amp; jazz</p>
    <a href="//unrelated.org/about">About</a><a href="/playlist?key=x">playlist</a>
    <a href="/shows#now">Shows</a><a href="/schedule">Next</a>'''
    page = research.parse(html, 'https://station.example/')
    assert page['text'] == 'Ópera & jazz About playlist Shows Next'
    assert page['follow'] == 'https://station.example/shows'
    assert len(research.parse('x' * 5000, 'https://station.example/')['text']) == 4000


def test_cached_source_preserves_final_url_and_identifies_corruption(tmp_path, monkeypatch):
    monkeypatch.setattr(research, 'CACHE', tmp_path)
    headers = HTTPMessage()
    headers['Content-Type'] = 'text/html; charset=utf-8'
    final = 'https://station.example/live'
    monkeypatch.setattr(research, 'fetch', lambda *args, **kwargs: (b'<p>Jazz</p>', headers, final))
    url = 'https://station.example/'
    page = research.collect(url, True)
    assert page['final'] == final and page['text'] == 'Jazz'
    assert research.collect(url, False) == page
    path = next(tmp_path.glob('*.json'))
    path.write_text('{')
    with pytest.raises(ValueError, match=path.name):
        research.collect(url, False)


def test_missing_page_is_not_a_network_request_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(research, 'CACHE', tmp_path)
    monkeypatch.setattr(research, 'fetch', lambda *args, **kwargs: pytest.fail('network'))
    with pytest.raises(ValueError, match='--live'):
        research.collect('https://station.example/', False)


def test_gather_uses_harvested_home_only_when_no_description_needs_attribution(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    home = 'https://station.example/'
    other = 'https://station.example/other'
    (tmp_path / 'data').mkdir()
    pages = {'a': [{'source': 'file:///bad'}, {'source': home}],
             'b': [{'source': home}, {'source': other}], 'c': [{'source': home}]}
    (tmp_path / 'data/homepages.json').write_text(json.dumps(pages))
    monkeypatch.setattr(research, 'collect', lambda url, live: {'url': url, 'status': 'unavailable'})
    view = {key: {'name': key} for key in 'abcd'}
    shortlist = {key: {'state': {}, 'provenance': {}} for key in view}
    for key in 'bc':
        shortlist[key]['state']['homepage_description'] = 'Jazz'
    shortlist['b']['provenance']['source'] = other
    rows = research.gather(dict.fromkeys(view, 'catalog'), view, shortlist, False)
    assert rows['a']['metadata_url'] == home and not rows['a']['metadata']
    assert rows['b']['metadata_url'] == other and rows['b']['metadata'] == 'Jazz'
    assert rows['c']['metadata_url'] is None
    assert rows['d']['metadata_url'] is None
