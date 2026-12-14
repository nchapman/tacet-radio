from copy import deepcopy

import pytest

from tacet_radio.aliases import resolve


def card(key, *urls, name='Dance Wave Retro!', page='https://dancewave.online/'):
    return {'id': key, 'name': name, 'homepage': page, 'country': '', 'network_id': None,
            'artwork': None, 'artwork_colors': [], 'source_ids': [key], 'urls': list(urls),
            'streams': [{'url': url, 'bitrate': 128} for url in urls]}


def test_dance_wave_composite_extensions_preserve_copy_provenance_and_audio():
    rows = [card(ext, f'https://dancewave.online/retrodance.{ext}')
            for ext in ('opus', 'ogg', 'mp3', 'flac.ogg', 'aac')]
    primary, _, _, lossless, _ = rows
    primary.update(homepage='http://WWW.DanceWave.online', description='Original', source_ids=['opus', 'old'])
    lossless['streams'][0].update(codec='flac', sample_rate=44100)
    lossless.update(artwork='cover', artwork_colors=['red'], source_ids=['flac.ogg', 'old'])
    before = deepcopy(rows)
    result, report = resolve(rows, {'opus'})
    assert rows == before
    assert report == [{'id': 'opus', 'aliases': ['aac', 'flac.ogg', 'mp3', 'ogg'],
                       'basis': 'homepage_and_audio_mount'}]
    merged, = result
    assert merged['description'] == 'Original' and merged['artwork_colors'] == ['red']
    assert merged['source_ids'] == ['opus', 'old', 'aac', 'flac.ogg', 'mp3', 'ogg']
    assert merged['streams'][0] == lossless['streams'][0]
    assert merged['urls'] == [s['url'] for s in merged['streams']]
    assert set(merged['urls']) == {r['urls'][0] for r in rows}
    assert resolve(rows[::-1], {'opus'}) == (result, report)
    assert resolve(result, set()) == (result, [])
    assert resolve(rows, set())[0][0]['id'] == 'flac.ogg'
    assert resolve(rows, {'opus', 'aac'}) == (rows, [])


@pytest.mark.parametrize('conflict', [{'iso_3166_2': 'CA-BC'}, {'language': 'french'}, {'countrycode': 'US'}])
def test_registry_edition_conflicts_veto_even_matching_provider_mounts(conflict):
    rows = [card('a', 'https://stream.laut.fm/north'), card('b', 'https://stream.laut.fm/north.pls')]
    listing = dict(countrycode='CA', iso_3166_2='CA-AB', language='english', hold=None)
    registry = {k: {'listings': {k: dict(listing)}} for k in 'ab'}
    assert len(resolve(rows, set(), registry=registry)[0]) == 1
    registry['b']['listings']['b'].update(conflict)
    assert resolve(rows, set(), registry=registry) == (rows, [])


def test_translated_bossa_channel_with_radio_garden_attribution():
    page = 'https://montecarlo.ru/online/monte-carlo-bossa'
    url = 'https://mc-mcbossa.hostingradio.ru/mcbossa96.aacp'
    a = card('a', url, name='Радио Монте Карло — Bossa Nova', page=page)
    b = card('b', url + '?listening-from-radio-garden=1645969315', name='Radio Monte Carlo - Bossa Nova', page=page)
    merged, = resolve([a, b], set())[0]
    assert set(merged['urls']) == set(a['urls'] + b['urls'])


def test_france_musique_la_baroque_only_known_provider_attribution():
    page = 'https://www.radiofrance.fr/francemusique/radio-baroque'
    path = 'icecast.radiofrance.fr/francemusiquebaroque-hifi.aac'
    a = card('a', 'http://' + path, name='France Musique : La Baroque', page=page)
    for query in ['id=radiofrance', 'id=other', 'id=radiofrance&channel=1']:
        b = card('b', f'https://{path}?{query}', name='France Musique – La Baroque', page=page)
        assert bool(resolve([a, b], set())[1]) == (query == 'id=radiofrance')


def test_bigfm_qualified_bitrate_suffix_and_distinct_siblings():
    a, b, c = rows = [card(key, f'http://streams.bigfm.de/bigfm-sunsetlounge-{key}',
                           name='bigFM Sunset Lounge', page='https://www.bigfm.de/webradio/sunset-lounge')
                      for key in ('64-aac', '128-aac', '128-mp3?usid=0-0-H-M-D-12')]
    c['country'] = 'DE'
    merged, = resolve(rows, {a['id']})[0]
    assert merged['country'] == 'DE' and len(merged['urls']) == 3
    sibling = card('world', 'http://streams.bigfm.de/bigfm-worldbeats-128-aac',
                   page=a['homepage'], name=a['name'])
    assert resolve([b, sibling], set()) == ([b, sibling], [])


@pytest.mark.parametrize('page,name,url,alias,alternate', [
    ('imer.mx/tropicalisima', 'Tropicalísima 660', 'https://s2.mexside.net/8030/stream',
     'Tropicalísima 660', 'https://securestreams7.autopo.st/?uri=https://s2.mexside.net/8030/stream'),
    ('gnisios.gr', 'Γνήσιος', 'https://streamyourdream.org:8138/stream',
     'Gnisios.gr — Γνήσια Ελληνική μουσική από τα παλιά', 'https://streamyourdream.org:8138/stream?.mp3'),
    ('wxyc.org', 'WXYC 89.3', 'http://audio-mp3.ibiblio.org:8000/wxyc.mp3',
     'WXYC 89.3FM', 'https://audio-mp3.ibiblio.org/wxyc.mp3'),
])
def test_named_service_exceptions_do_not_generalize(page, name, url, alias, alternate):
    a = card('a', url, name=name, page=f'http://www.{page}/')
    b = card('b', alternate, name=alias, page=f'https://{page}')
    a['genres'] = ['folk']
    assert resolve([a, b], set())[1] == [{'id': 'a', 'aliases': ['b'], 'basis': 'homepage_and_service_feeds'}]
    for other in [dict(b, name=alias + ' 2'), card('b', alternate + '&ch=2', name=alias, page=b['homepage']),
                  card('b', alternate.replace('://', '://other.'), name=alias, page=b['homepage'])]:
        assert resolve([a, other], set()) == ([a, other], [])
    a['homepage'] = b['homepage'] = 'https://other.org/'
    assert resolve([a, b], set()) == ([a, b], [])


@pytest.mark.parametrize('left,right', [
    ('/retrodance.mp3?id=1', '/retrodance.aac?id=2'), ('/retrodance.mp3', '/retrodance.aac?id=radiofrance'),
    ('/RetroDance.mp3', '/retrodance.aac'), ('/retrodance.mp3', '/retrodance2.aac'),
    (':8001/retrodance.mp3', ':8002/retrodance.aac'), (':8000/retrodance.mp3', '/retrodance.aac'),
    ('/stream.mp3', '/stream.aac'), ('/live.mp3', '/live.aac'), ('/123_128.mp3', '/123_128.aac'),
    ('/retrodance-64.mp3', '/retrodance-128.aac'), ('/retrodance.mp3', '/retrodance.aac#two'),
])
def test_same_title_and_homepage_are_not_enough(left, right):
    rows = [card('a', 'https://cdn.org' + left), card('b', 'https://cdn.org' + right)]
    assert resolve(rows, set()) == (rows, [])


@pytest.mark.parametrize('field', ['country', 'state', 'iso_3166_2', 'geo_lat', 'geo_long', 'network_id',
                                   'language', 'content_type', 'name'])
def test_no_sparse_bridge_across_conflicts(field):
    rows = [card(k, f'https://cdn.org/retrodance.{k}') for k in ['aac', 'mp3', 'ogg']]
    rows[0][field], rows[2][field] = 'one', 'two'
    assert resolve(rows, set()) == (rows, [])


def test_no_transitive_merges_or_shared_network_page():
    a = card('a', 'https://cdn.org/retrodance.mp3')
    b = card('b', 'https://cdn.org/retrodance.aac', 'https://cdn.org/retro2.aac')
    c = card('c', 'https://cdn.org/retro2.mp3')
    assert resolve([a, b, c], set()) == ([a, b, c], [])
    assert resolve([a, b], set()) == ([a, b], [])
    b = card('b', 'https://cdn.org/retrodance.aac')
    assert resolve([a, b], set())[1]
    for title in ('Dance Wave Retro! +', 'Dance Wave Retro! Español', 'Dance Wave Retro! Ελληνικά'):
        other = dict(a, id='other', name=title)
        assert resolve([a, b, other], set()) == ([a, b, other], [])
    for home in (None, 'http://[bad', 'https://dancewave.online:bad/', 'https://dancewave.online/#other',
                 'https://dancewave.online/Other', 'https://dancewave.online/?service=other'):
        b['homepage'] = home
        assert resolve([a, b], set()) == ([a, b], [])


@pytest.mark.parametrize('left,right', [
    ('live.radioart.com/fSolo_harp.mp3', 'air-tunein.radioart.com/fSolo_harp.mp3'),
    ('carbonsound.stream.publicradio.org/carbonsound.mp3', 'carbonsound.stream.publicradio.org/carbonsound.aac'),
    ('icecast.vrtcdn.be/stubru-mid.mp3', 'icecast.vrtcdn.be/stubru-high.mp3'),
    ('icecast.vrtcdn.be/stubru_dejarennul.aac', 'icecast.vrtcdn.be/stubru_dejarennul-high.mp3'),
    ('stream.radioparadise.com/beyond-flacm', 'stream.radioparadise.com/beyond-192'),
    ('stream.radiofrance.fr/fip/fip_hifi.m3u8?id=radiofrance', 'icecast.radiofrance.fr/fip-hifi.aac'),
    ('stream.radiofrance.fr/fip/fip.m3u8', 'stream.radiofrance.fr/fip/fip_hifi.m3u8'),
    ('streaming.live365.com/a73754', 'ais-edge37-live365-dal02.cdnstream.com/a73754'),
    ('stream-163.zeno.fm/mrutsyhkc3quv', 'stream.zeno.fm/mrutsyhkc3quv'),
    ('stream.rockantenne.de/heavy-metal/stream/aacp', 'mp3channels.webradio.rockantenne.de/heavy-metal.aac'),
    ('stream.laut.fm/flyflew', 'flyflew.stream.laut.fm/flyflew?ref=web-app&start_time=1732694806477'),
    ('25453.live.streamtheworld.com/RADIO_NOVAAAC_H.aac', '25453.live.streamtheworld.com/RADIO_NOVAAAC_L.aac'),
    ('stream.laut.fm/southern-rock_radio.pls', 'southern-rockradio.stream.laut.fm/southern-rock_radio'),
    ('streams.radiobob.de/bob-grunge/mp3-192', 'streams.radiobob.de/bob-grunge/mp3-192/streams.radiobob.de/'),
    ('playerservices.streamtheworld.com/api/livestream-redirect/WXXIFMAAC.aac',
     'playerservices.streamtheworld.com/api/livestream-redirect/WXXIFM.mp3'),
])
def test_provider_channel_across_homepages(left, right):
    a = card('a', 'http://' + left, page=None, name='Station - One')
    b = card('b', 'https://' + right, name='Station One')
    b['streams'][0]['bitrate'] = 320
    result, report = resolve([a, b], {'a'})
    merged, = result
    assert merged['id'] == 'a' and merged['source_ids'] == ['a', 'b']
    assert merged['urls'] == b['urls'] + a['urls']
    assert report == [{'id': 'a', 'aliases': ['b'], 'basis': 'provider_channel_and_title'}]
    assert resolve([b, a], {'a'}) == (result, report)
    assert resolve(result, set()) == (result, [])
    assert resolve([a, b], {'a', 'b'}) == ([a, b], [])


@pytest.mark.parametrize('left,right', [
    ('live.radioart.com/fSolo_harp.mp3', 'air-tunein.radioart.com/fSolo_instruments.mp3'),
    ('carbonsound.stream.publicradio.org/carbonsound.mp3', 'other.stream.publicradio.org/carbonsound.aac'),
    ('icecast.vrtcdn.be/stubru-mid.mp3', 'icecast.vrtcdn.be/stubru_dejarennul-high.mp3'),
    ('direct.fipradio.fr/live/fip-hifi.aac', 'icecast.radiofrance.fr/fipjazz-midfi.mp3'),
    ('direct.fipradio.fr/live/fipjazz-hifi.aac?region=1', 'icecast.radiofrance.fr/fipjazz-midfi.mp3'),
    ('direct.fipradio.fr/live/fipjazz-hifi.aac', 'icecast.radiofrance.fr/fipjazz-midfi.mp3?lang=de'),
    ('stream.radioparadise.com/beyond-192', 'stream.radioparadise.com/beyond-fr-192'),
    ('stream.radiofrance.fr/fip/fip.m3u8', 'stream.radiofrance.fr/fip/fipmetal.m3u8'),
    ('stream.radiofrance.fr/fip/fip.m3u8', 'icecast.radiofrance.fr/fip-hifi.aac?id=radiofrance&lang=de'),
    ('streaming.live365.com/a73754', 'streaming.live365.com/a73754_2'),
    ('stream.zeno.fm/mrutsyhkc3quv', 'stream.zeno.fm.other.org/mrutsyhkc3quv'),
    ('stream.laut.fm/dance', 'retro.stream.laut.fm/dance'),
    ('streams.radiobob.de/bob-grunge/mp3-192', 'streams.radiobob.de/bob-grunge/mp3-192/regional/'),
    ('stream.srg-ssr.ch/m/rsc_fr/mp3_128', 'stream.srg-ssr.ch/m/rsc_de/aacp_96'),
    ('uk2.streamingpulse.com/ssl/vcr2', 'uk2.streamingpulse.com/ssl/vcr1'),
    ('kathy.torontocast.com:2695/stream', 'kathy.torontocast.com:2145/stream'),
])
def test_not_a_shared_provider_channel(left, right):
    rows = [card('a', 'https://' + left), card('b', 'https://' + right)]
    assert resolve(rows, set()) == (rows, [])


def test_provider_channel_cannot_bridge_fallback_or_conflicting_metadata():
    root = 'https://stream.radioparadise.com/'
    a = card('a', root + 'beyond-192', page=None)
    b = card('b', root + 'beyond-flac')
    for extra in (root + 'serenity', 'https://example.com/stream'):
        rows = [a, b, card('c', *b['urls'], extra)]
        assert resolve(rows, set()) == (rows, [])
    for field in ('language', 'country', 'state', 'network_id', 'content_type'):
        rows = [dict(a, **{field: 'one'}), b, dict(a, id='c', **{field: 'two'})]
        assert resolve(rows, set()) == (rows, [])
    for suffix in (' +', ' FR', ' 2'):
        rows = [a, dict(b, name=b['name'] + suffix)]
        assert resolve(rows, set()) == (rows, [])


@pytest.mark.parametrize('suffixes', [('mp3', 'aac'), ('320k-aac', '32k-mp3')])
def test_dash_codec_renditions_require_named_mount_and_common_page(suffixes):
    a, b = [card(ext, f'https://cdn.org/retrodance-{ext}') for ext in suffixes]
    assert len(resolve([a, b], set())[0]) == 1
    b['homepage'] = None
    assert resolve([a, b], set()) == ([a, b], [])


def test_mixed_channel_is_not_retried_as_a_page_match():
    url = 'https://icecast.radiofrance.fr/retrodance-hifi.aac'
    rows = [card('a', url), card('b', url + '?id=radiofrance', 'https://other.org/stream')]
    assert resolve(rows, set()) == (rows, [])


def test_fip_jazz_midfi_matches_only_a_consistent_legacy_and_hls_card():
    mp3 = card('mp3', 'http://icecast.radiofrance.fr/fipjazz-midfi.mp3', name='FIP Jazz',
               page='https://www.fip.fr/jazz/webradio')
    jazz = card('jazz', 'https://stream.radiofrance.fr/fipjazz/fipjazz_hifi.m3u8?id=radiofrance',
                'http://icecast.radiofrance.fr/fipjazz-hifi.aac', 'http://direct.fipradio.fr/live/fipjazz-hifi.aac',
                name='FIP Jazz', page='https://www.radiofrance.fr/fip/radio-jazz')
    jazz.update(country='FR', source_ids=['jazz', 'legacy', 'aac', 'hls'])
    merged, = resolve([mp3, jazz], {'jazz'})[0]
    assert merged['source_ids'] == jazz['source_ids'] + ['mp3']
    assert set(merged['urls']) == set(jazz['urls'] + mp3['urls'])
    for other in ('http://direct.fipradio.fr/live/fiprock-hifi.aac', 'http://radio-metadata.fr:8000/fipjazz'):
        rows = [mp3, card('mixed', *jazz['urls'][:2], other, name='FIP Jazz')]
        assert resolve(rows, set()) == (rows, [])


def test_dance_wave_retro_renditions_do_not_absorb_main_service_on_same_page():
    retro = [card(ext, f'https://dancewave.online/retrodance.{ext}') for ext in ('flac.ogg', 'aac')]
    main = card('main', 'https://dancewave.online/dance.opus', name='Dance Wave!')
    merged, other = resolve([*retro, main], {'aac'})[0]
    assert other == main and merged['source_ids'] == ['aac', 'flac.ogg']
