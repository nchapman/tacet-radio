import pytest

from tacet_radio.banks import corroboration, discovery, mount
from tacet_radio.onair import bank


def card(key, url, bitrate=128, domain='radiobob.de'):
    return {'members': [key], 'domain': domain, 'include': .8,
            'best': {'url': url, 'codec': 'mp3', 'bitrate': bitrate}}


def test_same_mount_needs_corroboration_and_preserves_every_member():
    view = {'a': card('a', 'https://streams.radiobob.de/rock/mp3-128/app'),
            'b': card('b', 'https://streams.radiobob.de/rock/mp3-192/home', 192),
            'c': card('c', 'https://streams.radiobob.de/live-nrw/mp3-128/app')}
    view = {'rb-' + k: row for k, row in view.items()}
    obs = {k: [{'name': 'Rock'}] for k in view}
    obs['rb-a'] = [{}]
    result = discovery(view, obs, {})
    assert result['unresolved'] == {'radio-bob': [['rb-a', 'rb-b']]}
    assert len(result['channels']) == 3
    obs['rb-a'] = [{'name': 'Rock'}]
    result = discovery(view, obs, {'radio-bob': {'a': 'test'}})
    assert result['channels']['rb-b']['members'] == ['rb-a', 'rb-b']
    assert result['channels']['rb-c']['members'] == ['rb-c']
    assert result['auditions'] == ['rb-b']
    view['rb-a']['country'] = 'DE'
    view['rb-b']['country'] = 'AT'
    assert len(discovery(view, obs, {})['channels']) == 3
    view['rb-b']['country'] = 'DE'
    with pytest.raises(ValueError, match='duplicate'):
        discovery(view, obs, {'radio-bob': {'a': 'test', 'b': 'again'}})


def test_platforms_and_numbered_containers_are_not_channels():
    assert not bank(card('a', 'https://example.com/a', domain='laut.fm'))
    assert not bank(card('a', 'https://example.com/pr/a', domain='play.you.radio'))
    assert not mount('australian-digital', 'https://abm21.com.au:8000/CONTAINER85')
    assert not mount('radio-bob', 'https://streams.radiobob.de/rock/mp3-128/app?region=nrw')


def test_matching_track_requires_same_snapshot_and_channel_hint():
    track = {'title': 'Band - Song'}
    assert not corroboration('caprice', [[track, {}], [{}, track]])
    assert corroboration('caprice', [[track], [track]]) == 'mount_and_track'
    assert mount('caprice', 'http://radio.example:8000/folk.m3u') == mount(
        'caprice', 'http://radio.example:8002/folk')
    assert mount('caprice', 'http://radio.example:8000/folk') != mount(
        'caprice', 'http://other.example:8000/folk')


def test_conflicting_or_generic_station_names_are_not_evidence():
    assert not corroboration('fluxfm', [[{'name': 'FluxFM - Livestream'}]] * 2)
    assert not corroboration('radio-art', [[{'name': 'A'}], [{'name': 'A'}, {'name': 'B'}]])


def test_somafm_keeps_sequels_and_surround_separate():
    def channel(path):
        return mount('somafm', 'https://somafm.com/' + path)
    assert channel('groovesalad-128-mp3') == channel('hls/groovesalad/FLAC/program.m3u8')
    assert channel('m3u/groovesalad2130.m3u') == 'groovesalad2'
    assert not channel('hls//gs-surround/program.m3u8')
    assert channel('sf1033130.pls') == channel('sf1033.pls') == 'sf1033'


def test_auditions_rotate_banks_and_resolve_original_member_ids():
    view = {'a': card('a', 'https://example.com/a'), 'b': card('b', 'https://example.com/b'),
            'c': card('c', 'https://example.com/c', domain='radioart.com')}
    view['a']['members'].append('old')
    suggestions = {'radio-bob': {'old': 'first', 'b': 'second'}, 'radio-art': {'c': 'third'}}
    assert discovery(view, {}, suggestions)['auditions'] == ['a', 'c', 'b']
    with pytest.raises(ValueError, match='misplaced'):
        discovery(view, {}, {'radio-art': {'a': 'wrong bank'}})
