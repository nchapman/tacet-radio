from tacet_radio.identity_review import review


def card(key, title, description=None, country='US'):
    return {'id': key, 'name': title, 'description': description or key, 'country': country,
            'urls': ['https://example.org/' + key], 'homepage': 'https://example.org/'}


def test_channel_evidence_keeps_only_accepted_renditions_not_sibling_or_missing_primary():
    banks = {'channels': {'missing': {'bank': 'somafm', 'basis': 'somafm_slug',
                                      'members': ['missing', 'a', 'b', 'c']}}}
    cards = [card('a', 'SomaFM Groove Salad'), card('b', 'Groove Salad'),
             card('c', 'Groove Salad'), card('d', 'Groove Salad Classic')]
    group, = review(cards, banks)
    assert group['members'] == ['a', 'b', 'c']
    assert group['evidence'][0]['basis'] == 'somafm_slug'
    assert group['warnings'] == []


def test_same_site_reordered_frequency_titles_are_leads_but_not_sibling_feeds():
    cards = [card('a', 'WWOZ 90.7 New Orleans'), card('b', 'WWOZ New Orleans 90.7 FM'),
             card('c', 'WWOZ New Orleans 90.7 FM HD2'), card('d', 'New Orleans WWOZ 90.7')]
    cards[0]['homepage'] = 'http://example.org/'
    cards[-1]['homepage'] = 'https://different.example.org/'
    group, = review(cards, {'channels': {}})
    assert group['members'] == ['a', 'b']
    assert group['evidence'][0]['kind'] == 'frequency_title'


def test_matches_are_not_transitive_and_conflicting_provenance_is_visible():
    cards = [card('a', 'Whisperings: Solo Piano Radio'), card('b', 'Whisperings Solo Piano', 'shared'),
             card('c', 'Another program', 'shared', country='GB')]
    groups = review(cards, {'channels': {}, 'possible_fallback': ['c']})
    assert [g['members'] for g in groups] == [['b', 'c'], ['a', 'b']]
    assert groups[0]['warnings'] == ['country', 'possible_fallback']
    assert groups[1]['evidence'][0]['kind'] == 'title'


def test_shared_metadata_and_stream_produce_one_audition_with_multiple_reasons():
    a = card('a', 'CAMP Radio')
    b = {**a, 'id': 'b', 'network_id': 'second'}
    a['network_id'] = 'first'
    group, = review([a, b], {'channels': {}})
    assert {r['kind'] for r in group['evidence']} == {'stream', 'description', 'title'}
    assert group['warnings'] == ['network_id']
