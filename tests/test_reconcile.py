from copy import deepcopy

import pytest

from tacet_radio import reconcile, registry


def listing(n, **attrs):
    return {'stationuuid': f'11111111-0000-4000-8000-{n:012}', 'name': f'Channel {n}',
            'url': f'https://radio.example/{n}', 'lastcheckok': 1, **attrs}


def key(n):
    return 'rb-' + listing(n)['stationuuid']


def groups(*numbers):
    return registry.candidates([listing(n) for n in numbers], {})[0]


def card(n):
    return {'id': key(n), 'name': f'Channel {n}', 'description': 'Old recordings.',
            'genres': ['jazz'], 'urls': [listing(n)['url']], 'source_ids': [key(n)]}


def state(count=7):
    rows = [card(n) for n in range(count)]
    return reconcile.bootstrap(groups(*range(count + 1)), {
        'preview': {'stations': rows, 'genre_model': 'test', 'featured': []},
        'automatic': {'briefs': [{'id': 'mix', 'name': 'Mix', 'description': 'Jazz.'}],
                      'families': {}, 'fits': {'mix': {r['id']: {'facet': 'Jazz', 'score': 3} for r in rows}}}})


def test_health_quality_and_resolved_url_churn_do_not_trigger_editorial_work():
    saved = state()
    current = groups(*range(8))
    for group in current.values():
        for row in group['listings'].values():
            row.update(bitrate=100, lastchecktime_iso8601='later', url_resolved='https://temporary.example/live')
    current[key(0)]['listings'][listing(0)['stationuuid']]['hold'] = 'failed_check'
    assert not reconcile.reconcile(saved, current)['pending']
    assert reconcile.edition(saved, current)[0]['stations'][0] == card(0)


def test_deleted_sources_disappear_from_catalog_and_lists_and_return_without_a_purchase():
    saved = state()
    current = groups(*range(1, 8))
    assert reconcile.reconcile(saved, current)['deleted_listings'] == 1
    preview, auto = reconcile.edition(saved, current)
    assert len(preview['collections'][0]['station_ids']) == 6
    assert key(0) not in auto['fits']['mix']
    assert not reconcile.edition(saved, groups(*range(2, 8)))[0]['collections']
    current = groups(*range(8))
    assert not reconcile.reconcile(saved, current)['pending']
    assert reconcile.edition(saved, current)[0]['station_count'] == 7


def test_deleted_primary_keeps_other_feed_its_votes_and_only_its_own_urls():
    saved = state()
    station = saved['cards'][key(0)]['station']
    station['source_ids'].append(key(7))
    station['urls'].append(listing(7)['url'])
    current = groups(*range(1, 8))
    assert not reconcile.reconcile(saved, current)['pending']
    preview, auto = reconcile.edition(saved, current)
    row = preview['stations'][0]
    assert row['id'] == key(7) and row['source_ids'] == [key(7)]
    assert row['urls'] == [listing(7)['url']] and key(7) in auto['fits']['mix']


def test_redirect_only_card_tracks_changed_relay_without_rewriting_or_leaking_tokens():
    old = 'https://relay.example/old'
    original = registry.candidates([listing(0, url_resolved=old)], {})[0]
    saved = reconcile.bootstrap(original, {
        'preview': {'stations': [{**card(0), 'urls': [old]}], 'genre_model': 'test', 'featured': []},
        'automatic': {'briefs': [], 'families': {}, 'fits': {}}})
    for relay in ['https://relay.example/new', 'https://relay.example/live?token=secret', '']:
        current = registry.candidates([listing(0, url_resolved=relay)], {})[0]
        assert not reconcile.reconcile(saved, current)['pending']
        urls = reconcile.edition(saved, current)[0]['stations'][0]['urls']
        assert urls == ([relay] if relay.endswith('/new') else card(0)['urls'])


def test_replaced_mount_keeps_copy_and_only_uses_current_route():
    saved = state(1)
    current = registry.candidates([listing(0, url='https://example.com/new')], {})[0]
    assert reconcile.reconcile(saved, current)['new_streams'] == 1
    assert reconcile.edition(saved, current)[0]['stations'] == [{**card(0), 'urls': ['https://example.com/new']}]
    assert not reconcile.reconcile(saved, current).get('new_streams')


def test_new_inputs_only_once_including_rejections_holds_and_new_collection_fits():
    saved = state(5)
    current = groups(*range(9))
    calls = []

    def process(k, group, revision):
        calls.append(k)
        if k == key(6):
            return {'station': card(6), 'fits': {'mix': {'score': 4, 'facet': 'Jazz'}}}

    for _ in range(2):
        reconcile.reconcile(saved, current, holds={key(8)}, process=process)
    assert calls == [key(6), key(7)]
    assert reconcile.edition(saved, current)[0]['collections'][0]['station_ids'][0] == key(6)
    current[key(7)]['listings'][listing(7)['stationuuid']]['homepage'] = 'https://new.example'
    assert reconcile.reconcile(saved, current, holds={key(8)})['pending'] == 1


def test_force_is_targeted_idempotent_and_never_drops_good_copy_on_failure():
    saved = state(1)
    current = groups(0, 1)
    kwargs = dict(force=[key(0)], revision='second')
    result = reconcile.reconcile(saved, current, process=lambda *_: None, **kwargs)
    assert result['rejected'] == 1 and saved['cards'][key(0)]['station'] == card(0)
    assert not reconcile.reconcile(saved, current, **kwargs)['pending']
    with pytest.raises(ValueError):
        reconcile.reconcile(saved, current, holds={key(0)}, **kwargs)
    updated = {**card(0), 'description': 'Early jazz.'}
    reconcile.reconcile(saved, current, force=[key(0)], revision='third',
                        process=lambda *_: {'station': deepcopy(updated), 'fits': {}})
    assert saved['cards'][key(0)] == {'station': updated, 'fits': {}}


def test_manual_regeneration_runs_before_the_ordinary_backlog():
    saved = state(1)
    current = groups(0, 1, 2)
    reconcile.reconcile(saved, current)
    attempted = []

    def process(k, group, revision):
        attempted.append((k, revision))
        raise reconcile.AllowanceReached

    reconcile.reconcile(saved, current, force=[key(0)], revision='new', process=process)
    assert attempted == [(key(0), 'new')]


def test_allowance_and_errors_do_not_lose_or_starve_queued_work():
    saved = state(1)
    current = groups(*range(5))

    def fail(k, *_):
        if k == key(2):
            raise ValueError('network')
        raise reconcile.AllowanceReached

    assert reconcile.reconcile(saved, current, process=fail)['pending'] == 3
    assert list(saved['pending']) == [key(3), key(4), key(2)]
    assert not reconcile.reconcile(saved, groups(0, 1))['pending']


def test_removed_listing_does_not_block_its_replacement_with_new_uuid():
    saved = state(1)
    current = registry.candidates([listing(2, url=listing(0)['url'])], {})[0]
    replacement = {**card(2), 'urls': card(0)['urls']}
    reconcile.reconcile(saved, current, process=lambda *_: {'station': replacement, 'fits': {}})
    assert reconcile.edition(saved, current)[0]['stations'] == [replacement]
