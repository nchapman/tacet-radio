from hashlib import sha256

import pytest

from tacet_radio.assemble import assemble, comparisons, curate
from tacet_radio.editorial import digest
from tacet_radio.pipeline import preview


@pytest.fixture
def batches():
    view = {key: {'name': key, 'members': [key], 'review': [], 'country': 'CA', 'domain': key,
                  'best': {'url': f'https://{key}.example/live', 'verified': True, 'format': 'audio'},
                  'include': 1, 'alternates': []} for key in 'abc'}
    result = []
    for offset, keys in [(0, 'ab'), (2, 'c')]:
        rows, inputs = {}, {}
        for k in keys:
            if k == 'b':
                rows[k] = {'status': 'routine'}
                continue
            card = {'title': k.upper(), 'description': 'Jazz concerts.', 'genres': ['jazz'], 'content_type': 'music'}
            rows[k] = {'status': 'draft', 'selection': {'verdict': 'case'}, 'homepage': None,
                       'description_run': {'status': 'draft', 'card': card, 'name': k},
                       'artwork': {'selected': None, 'sources': {}}}
            inputs[k] = {'metadata_url': None}
        catalog = preview(rows, view, inputs)
        for station in catalog['stations']:
            station.update(artwork=None, artwork_colors=[])
        result.append({'offset': offset, 'rows': rows, 'snapshot': digest(view), 'catalog': catalog})
    return result, view


def test_combine_batches_keeps_station_and_curator_order_separate(batches):
    parts, view = batches
    concerts = {'name': 'Concerts', 'description': 'Live jazz.', 'station_ids': ['c', 'a']}
    decisions = {'featured': ['c'], 'collections': {'concerts': concerts}}
    catalog, audit = assemble(parts, view, decisions, {'a': {'network_id': 'public'}}, {})
    assert [s['id'] for s in catalog['stations']] == ['a', 'c']
    assert catalog['complete'] and catalog['station_count'] == 2
    assert catalog['featured'] == ['c'] and catalog['collections'] == [{'id': 'concerts', **concerts}]
    assert catalog['stations'][0]['network_id'] == 'public'
    assert audit['status'] == {'routine': 1, 'draft': 2}
    assert audit['comparisons'] == [{'kind': 'primary', 'value': 'jazz', 'stations': ['a', 'c']}]


def test_partial_must_be_explicit_and_always_contiguous(batches):
    parts, view = batches
    with pytest.raises(ValueError, match='Incomplete coverage'):
        assemble(parts[:1], view, {}, {}, {})
    catalog, audit = assemble(parts[:1], view, {}, {}, {}, partial=True)
    assert not catalog['complete'] and audit['processed'] == 2
    for invalid in (parts[1:], [parts[0], parts[0]], []):
        with pytest.raises(ValueError):
            assemble(invalid, view, {}, {}, {}, partial=True)


def test_stale_catalog_or_inconsistent_draft_is_not_assembled(batches):
    parts, view = batches
    parts[0]['catalog']['stations'][0]['genres'] = ['folk']
    with pytest.raises(ValueError, match='Inconsistent preview'):
        assemble(parts, view, {}, {}, {})
    view['c']['best']['url'] += '/new'
    with pytest.raises(ValueError, match='Stale'):
        assemble(parts, view, {}, {}, {})


@pytest.mark.parametrize('body, error', [(b'expected', None), (b'damaged', 'Damaged artwork')])
def test_verify_artwork_before_assembly(batches, tmp_path, body, error):
    parts, view = batches
    key = sha256(b'expected').hexdigest()
    path = f'artwork/{key}.png'
    (tmp_path / 'artwork').mkdir()
    (tmp_path / path).write_bytes(body)
    source = {'sha256': key, 'colors': ['#0088FF']}
    parts[0]['rows']['a']['artwork'] = {'selected': 'favicon', 'sources': {'favicon': source}}
    parts[0]['catalog']['stations'][0].update(artwork=path, artwork_colors=['#0088FF'])
    if error:
        with pytest.raises(ValueError, match=error):
            assemble(parts, view, {}, {}, {}, root=tmp_path)
        return
    catalog, _ = assemble(parts, view, {}, {}, {}, root=tmp_path)
    assert catalog['stations'][0]['artwork'] == path
    assert catalog['stations'][0]['artwork_colors'] == ['#0088FF']


@pytest.mark.parametrize('key', ['abc', 'z' * 64, '../other'])
def test_reject_malformed_artwork_digest_before_reading(batches, tmp_path, key):
    parts, view = batches
    parts[0]['rows']['a']['artwork'] = {'selected': 'favicon', 'sources': {'favicon': {'sha256': key}}}
    with pytest.raises(ValueError, match='Invalid artwork hash'):
        assemble(parts, view, {}, {}, {}, root=tmp_path)


@pytest.mark.parametrize('bad', [{'featured': ['a', 'a']}, {'collections': {'x': {'name': 'X', 'description': 'X', 'station_ids': ['b']}}},
                                 {'holds': {'a': 'check feed'}, 'featured': ['a']},
                                 {'holds': {'a': ''}}, {'holds': {'missing': 'test'}}, {'picks': []}])
def test_reject_invalid_editorial_references(batches, bad):
    parts, view = batches
    with pytest.raises(ValueError):
        assemble(parts, view, bad, {}, {})


def test_compare_shared_feeds_without_merging_and_apply_explicit_holds():
    stations = [{'id': k, 'source_ids': [k], 'genres': genres, 'urls': ['shared']} for k, genres in
                [('a', ['jazz', 'soul']), ('b', ['soul', 'jazz'])]]
    groups = comparisons(stations, {'a': 'radio', 'b': 'radio'})
    assert [g['kind'] for g in groups] == ['channel', 'pair', 'stream']
    assert all(g['stations'] == ['a', 'b'] for g in groups)
    kept = curate(stations, {'holds': {'a': 'verify identity'}}, {})
    assert [s['id'] for s in kept['stations']] == ['b']
    assert kept['featured'] == []


def test_near_misses_prioritize_cases_and_bound_routine_across_batches(batches):
    parts, view = batches
    rows = {'b': {'status': 'unmatched', 'selection': {'verdict': 'unmatched'}},
            'd': {'status': 'rejected', 'selection': {'verdict': 'case', 'reason': 'Live sets'},
                  'description_run': {'verdict': 'Only one show.'}},
            'e': {'status': 'uncertain_feed', 'selection': {'verdict': 'case'},
                  'description_run': {'attribution': 'Sibling feed.'}},
            'f': {'status': 'unmatched', 'selection': {'verdict': 'case'}},
            'g': {'status': 'unknown', 'selection': {'verdict': 'unknown'}}}
    rows.update({k: {'status': 'routine'} for k in 'hijklmnop'})
    parts[0]['rows']['b'] = rows.pop('b')
    for key in rows:
        view[key] = {**view['b'], 'name': key, 'domain': key}
    parts[1]['rows'].update(dict(reversed(rows.items())))
    parts.append({'offset': 10, 'catalog': preview({}, view, {}),
                  'rows': {k: parts[1]['rows'].pop(k) for k in 'klmnop'}})
    for batch in parts:
        batch['snapshot'] = digest(view)
    catalog, audit = assemble(iter(parts), view, {'holds': {'a': 'Check identity'}}, {}, {})
    assert [s['id'] for s in catalog['stations']] == ['c']
    queue = audit['near_misses']
    assert [r['id'] for r in queue[:5]] == list('defbg')
    assert queue[0]['selection_reason'] == 'Live sets' and queue[0]['verifier'] == 'Only one show.'
    assert queue[1]['attribution'] == 'Sibling feed.'
    assert queue[2]['selection'] == 'case' and queue[3]['selection'] == 'unmatched'
    assert len(queue) == 8 and all(r['status'] == 'routine' for r in queue[5:])
    assert assemble(parts, view, {}, {}, {})[1]['near_misses'] == queue


def test_genre_review_is_advisory_and_keeps_verifier_context(batches):
    parts, view = batches
    for part, key, genres, verdict in [
        (parts[0], 'a', ['pop', 'folk'], "'folk' is not clearly supported."),
        (parts[1], 'c', ['doom metal', 'metal', 'heavy metal'], 'No unsupported claims.'),
    ]:
        run = part['rows'][key]['description_run']
        run['verdict'] = verdict
        run['card']['genres'] = genres
        part['catalog']['stations'][0]['genres'] = genres
    catalog, audit = assemble(parts, view, {}, {}, {})
    assert [s['genres'] for s in catalog['stations']] == [['pop', 'folk'], ['doom metal', 'metal', 'heavy metal']]
    caveat, overlap = audit['genre_review']
    assert caveat['id'] == 'a' and caveat['verifier'] == "'folk' is not clearly supported."
    assert not caveat['redundancies']
    assert overlap['id'] == 'c' and not overlap['verifier_caveat']
    assert overlap['redundancies'] == [['metal', 'doom metal'], ['metal', 'heavy metal']]


def test_export_separate_listening_queues(batches, monkeypatch, tmp_path):
    from tacet_radio import assemble as command

    parts, view = batches
    catalog, audit = assemble(parts, view, {}, {}, {})
    assert audit['genre_review'] == []
    monkeypatch.setattr(command, 'ROOT', tmp_path)
    monkeypatch.setattr(command, 'load', lambda paths, partial: (catalog, audit, view))
    monkeypatch.setattr('sys.argv', ['assemble'])
    command.main()
    for name, keys in [('comparisons', 'ac'), ('near-misses', 'b')]:
        lines = (tmp_path / f'{name}.m3u8').read_text().splitlines()
        assert lines[2::2] == [view[k]['best']['url'] for k in keys]


@pytest.mark.parametrize('genres, flagged', [
    (['classical', 'baroque'], True), (['orchestral', 'classical'], True),
    (['punk', 'hardcore punk'], True), (['folk', 'rock', 'singer-songwriter'], False),
])
def test_genre_review_checks_pairs_without_changing_tags(batches, genres, flagged):
    parts, view = batches
    run = parts[0]['rows']['a']['description_run']
    run['verdict'] = 'No concerns.'
    run['card']['genres'] = genres.copy()
    parts[0]['catalog']['stations'][0]['genres'] = genres.copy()
    catalog, audit = assemble(parts[:1], view, {}, {}, {}, partial=True)
    assert catalog['stations'][0]['genres'] == genres
    assert bool(audit['genre_review']) == flagged
