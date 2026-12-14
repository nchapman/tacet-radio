from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from tacet_radio import release

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


def check(url, codec='mp3', verified=True):
    return {'url': url, 'codec': codec, 'verified': verified, 'format': 'audio', 'checked_at': NOW.isoformat()}


@pytest.fixture
def sample():
    def station(key):
        return {'id': key, 'source_ids': [key], 'urls': [f'https://{key}.example/live'], 'artwork': None}
    rows = [station(k) for k in 'ab']
    preview = {'complete': False, 'stations': rows, 'genre_model': 'musicbrainz', 'featured': [],
               'collections': [{'id': 'mix', 'station_ids': ['a']}]}
    checks = {s['id']: {'checks': [check(s['urls'][0], verified=s['id'] == 'a')]} for s in rows}
    registry = {'a': {'listings': {'uid': {'countrycode': 'US', 'language': 'english', 'state': '',
                                           'geo_lat': 0, 'geo_long': None, 'hold': None}, 'held': {'hold': 'wrong'}}}}
    return preview, checks, registry


def test_verified_listener_bound_url_cannot_be_distributed_or_claimed(sample):
    preview, checks, registry = sample
    blocked = 'https://a.example/live?listenerId=' + 'a' * 32
    preview['stations'][0]['urls'].append(blocked)
    checks['a']['checks'].append(check(blocked, 'flac'))
    registry['a']['listings']['uid']['url'] = blocked
    catalog, collections, _ = release.build(*sample, NOW)
    row = catalog['stations'][0]
    assert row['urls'] == ['https://a.example/live']
    assert row['radiobrowser'][0]['url'] is None
    row['urls'][0] = row['streams'][0]['url'] = blocked
    with pytest.raises(ValueError, match='Invalid stream URLs'):
        release.validate(catalog, collections)


def test_wrong_logo_is_scoped_to_source_and_image(sample):
    key, artwork = next(iter(release.WRONG_ART.items()))
    station = sample[0]['stations'][0]
    station.update(artwork=artwork, artwork_colors=['#ffffff'])
    assert release.build(*sample, NOW)[0]['stations'][0]['artwork'] == artwork
    station['source_ids'].append(key)
    sample[2][key] = {'listings': {}}
    row = release.build(*sample, NOW)[0]['stations'][0]
    assert row['artwork'] is None and row['artwork_colors'] == []
    station['artwork'] = 'artwork/replacement.png'
    assert release.build(*sample, NOW)[0]['stations'][0]['artwork'] == station['artwork']


def test_known_placeholder_drops_palette_not_station(sample):
    station = sample[0]['stations'][0]
    station.update(artwork='artwork/fceaf7d441eaa7f491e3d8a8aa054e2f2306ec7ccdbf8a96074640e951332fe0.png',
                   artwork_colors=['#ffffff'])
    catalog, _, _ = release.build(*sample, NOW)
    row = catalog['stations'][0]
    assert row['artwork'] is None and row['artwork_colors'] == []
    assert station['artwork'] is not None


def test_recheck_promotes_working_alternatives_and_refreshes_stream_facts(sample):
    preview, checks, registry = sample
    preview['stations'][0]['urls'] += ['https://a.example/bad', 'https://a.example/new']
    checks['a']['checks'] += [check('https://a.example/bad', verified=False), check('https://a.example/new', 'flac')]
    catalog, collections, skipped = release.build(preview, checks, registry, NOW)
    assert catalog['preview'] and catalog['station_count'] == 1 and skipped == ['b']
    station = catalog['stations'][0]
    assert station['urls'] == ['https://a.example/new', 'https://a.example/live']
    assert [s['codec'] for s in station['streams']] == ['flac', 'mp3']
    assert not station['featured'] and collections['collections'] == preview['collections']
    assert [s['stationuuid'] for s in station['radiobrowser']] == ['uid']
    assert station['radiobrowser'][0]['geo_lat'] == 0


@pytest.mark.parametrize('offset', [timedelta(hours=24, seconds=1), timedelta(seconds=-1)])
def test_expired_and_future_checks_fail_closed(sample, offset):
    with pytest.raises(ValueError, match='playback evidence'):
        release.build(*sample, NOW + offset)


def test_hls_variant_session_is_not_distributed(sample):
    master = sample[1]['a']['checks'][0]
    master.update(format='hls', codec='aac', renditions=[{'url': 'https://cdn.example/one?session=private',
                                                          'codecs': 'mp4a.40.2', 'bandwidth_kbps': 256}])
    catalog, _, _ = release.build(*sample, NOW)
    stream = catalog['stations'][0]['streams'][0]
    assert stream['url'] == master['url']
    assert stream['renditions'] == [{'codecs': 'mp4a.40.2', 'bandwidth_kbps': 256}]
    assert 'private' not in json.dumps(catalog)


def test_mismatched_check_does_not_substitute_unlisted_audio(sample):
    sample[1]['a']['checks'][0]['url'] = 'https://elsewhere.example'
    with pytest.raises(ValueError, match='mismatch'):
        release.build(*sample, NOW)


@pytest.mark.parametrize('group', ['featured', 'mix'])
def test_unplayable_handpicked_station_requires_editorial_repair(sample, group):
    if group == 'featured':
        sample[0]['featured'] = ['b']
    else:
        sample[0]['collections'][0]['station_ids'].append('b')
    with pytest.raises(ValueError, match=group):
        release.build(*sample, NOW)


def test_local_bundle_is_complete_or_absent_and_never_overwritten(sample, tmp_path):
    catalog, collections, _ = release.build(*sample, NOW)
    target = tmp_path / 'release'
    path = f'artwork/{sha256(b"logo").hexdigest()}.png'
    catalog['stations'][0]['artwork'] = path
    (tmp_path / 'artwork').mkdir()
    (tmp_path / path).write_bytes(b'wrong')
    with pytest.raises(ValueError, match='Damaged'):
        release.stage(target, catalog, collections, tmp_path)
    assert not target.exists()
    (tmp_path / path).write_bytes(b'logo')
    release.stage(target, catalog, collections, tmp_path)
    assert (target / path).read_bytes() == b'logo'
    assert json.loads((target / 'catalog.json').read_text()) == catalog
    assert json.loads((target / 'collections.json').read_text()) == collections
    with pytest.raises(ValueError, match='new output'):
        release.stage(target, catalog, collections, tmp_path)


def test_public_ids_remap_ordered_picks_without_rewriting_sources(sample):
    preview, checks, registry = sample
    key = 'rb-12345678-1111-2222-3333-aabbccddeeff'
    public = 'tacet-' + key[3:]
    preview['stations'][1].update(id=key, source_ids=[key])
    checks[key] = checks.pop('b')
    checks[key]['checks'][0]['verified'] = True
    registry[key] = {'listings': {}}
    preview['featured'] = [key, 'a']
    preview['collections'][0]['station_ids'].append(key)
    catalog, collections, _ = release.build(*sample, NOW)
    assert catalog['featured'] == [public, 'a']
    assert collections['collections'][0]['station_ids'] == ['a', public]
    station = catalog['stations'][1]
    assert station['featured'] and station['id'] == public and station['source_ids'] == [key]
    assert preview['collections'][0]['station_ids'] == ['a', key]


def test_each_stream_gets_only_its_exact_nonheld_claims(sample):
    preview, checks, registry = sample
    station = preview['stations'][0]
    original = station['urls'][0]
    resolved, bad = original + '?hi', original + '?bad'
    station['urls'] += [resolved, bad]
    checks['a']['checks'] += [check(resolved, 'flac'), check(bad, verified=False)]
    listings = registry['a']['listings']
    listings['uid'].update(url=original, url_resolved=resolved, codec='AAC')
    listings['held'].update(url=resolved)
    station['source_ids'].append('alt')
    registry['alt'] = {'listings': {
        'other': {**listings['uid'], 'url': bad},
        'unmatched': {**listings['uid'], 'url': original + '/', 'url_resolved': bad}}}
    catalog, _, _ = release.build(*sample, NOW)
    row = catalog['stations'][0]
    assert [s['stationuuids'] for s in row['streams']] == [['uid', 'other'], ['uid']]
    assert row['streams'][0]['codec'] == 'flac'
    first, second, third = row['radiobrowser']
    assert (first['url'], first['url_resolved'], first['codec']) == (original, resolved, 'AAC')
    assert second['source_id'] == 'alt' and second['url'] is None and second['url_resolved'] == resolved
    assert third['stationuuid'] == 'unmatched' and third['url'] is third['url_resolved'] is None
    assert bad not in json.dumps(catalog)


def test_repeatable_archive_matches_directory_and_does_not_replace_existing_file(sample, tmp_path):
    from zipfile import ZipFile

    logo = f'artwork/{sha256(b"image").hexdigest()}.png'
    (tmp_path / 'artwork').mkdir()
    (tmp_path / logo).write_bytes(b'image')
    sample[0]['stations'][0]['artwork'] = logo
    for i in range(2):
        catalog, collections, _ = release.build(*sample, NOW + timedelta(hours=i))
        out = tmp_path / str(i)
        archive = release.stage(out, catalog, collections, tmp_path)
        assert archive == tmp_path / f'{i}.v1.zip'
        with ZipFile(archive) as z:
            assert sorted(z.namelist()) == ['LICENSE-CATALOG.md', 'THIRD_PARTY.md', logo,
                                            'catalog.json', 'collections.json']
            assert b'https://creativecommons.org/licenses/by/4.0/' in z.read('LICENSE-CATALOG.md')
            assert b'Radio Browser' in z.read('THIRD_PARTY.md')
            for name in z.namelist():
                assert z.read(name) == (out / name).read_bytes()
    assert archive.read_bytes() == (tmp_path / '0.v1.zip').read_bytes()
    (tmp_path / '2.v1.zip').write_bytes(b'existing')
    with pytest.raises(ValueError, match='new output'):
        release.stage(tmp_path / '2', catalog, collections, tmp_path)
    assert (tmp_path / '2.v1.zip').read_bytes() == b'existing' and not (tmp_path / '2').exists()


@pytest.mark.parametrize('fault', ['size', 'path', 'collection', 'featured', 'uuid', 'url', 'duplicate'])
def test_invalid_bundle_leaves_neither_output(fault, sample, tmp_path, monkeypatch):
    catalog, collections, _ = release.build(*sample, NOW)
    row = catalog['stations'][0]
    if fault == 'size':
        monkeypatch.setattr(release, 'MAX_BUNDLE_BYTES', 100)
    elif fault == 'path':
        row['artwork'] = '../outside.png'
    elif fault == 'collection':
        collections['collections'][0]['station_ids'] = ['missing']
    elif fault == 'featured':
        row['featured'] = True
    elif fault == 'uuid':
        row['streams'][0]['stationuuids'] = ['unknown']
    elif fault == 'url':
        row['radiobrowser'][0]['url'] = 'https://unverified.example/'
    else:
        catalog['stations'].append(row)
        catalog['station_count'] += 1
    with pytest.raises(ValueError):
        release.stage(tmp_path / 'out', catalog, collections, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('fault, message', [('json', 'Oversized document'), ('link', 'regular artwork'),
                                            ('empty', 'oversized artwork'), ('large', 'oversized artwork')])
def test_bundle_rejects_invalid_files(sample, tmp_path, monkeypatch, fault, message):
    catalog, collections, _ = release.build(*sample, NOW)
    body = b'' if fault == 'empty' else b'image'
    logo = f'artwork/{sha256(body).hexdigest()}.png'
    catalog['stations'][0]['artwork'] = logo
    path = tmp_path / logo
    path.parent.mkdir()
    if fault == 'link':
        target = tmp_path / 'other.png'
        target.write_bytes(body)
        path.symlink_to(target)
    else:
        path.write_bytes(body)
    if fault == 'json':
        monkeypatch.setattr(release, 'MAX_JSON_BYTES', 1)
    if fault == 'large':
        monkeypatch.setattr(release, 'MAX_ARTWORK_BYTES', 1)
    with pytest.raises(ValueError, match=message):
        release.stage(tmp_path / 'out', catalog, collections, tmp_path)
    assert not list(tmp_path.glob('out*'))


def test_verified_wrapper_keeps_mime_and_measured_hls_variant(sample):
    evidence = sample[1]['a']['checks'][0]
    evidence.update(format='playlist', content_type='audio/x-scpls', target_format='hls',
                    target_content_type='application/vnd.apple.mpegurl',
                    renditions=[{'url': 'https://a.example/audio.m3u8', 'bandwidth_kbps': 256}])
    catalog, _, _ = release.build(*sample, NOW)
    stream, = catalog['stations'][0]['streams']
    assert stream['stationuuids'] == []
    assert stream['renditions'] == [{'bandwidth_kbps': 256}]
    for field in ('content_type', 'target_format', 'target_content_type'):
        assert stream[field] == evidence[field]


def test_explicit_id_cannot_alias_a_remapped_source(sample):
    preview, checks, registry = sample
    for row, key in zip(preview['stations'], ['rb-abc', 'tacet-abc']):
        checks[key] = checks.pop(row['id'])
        checks[key]['checks'][0]['verified'] = True
        registry[key] = {'listings': {}}
        row.update(id=key, source_ids=[key])
    preview['collections'] = []
    with pytest.raises(ValueError, match='duplicate station ID'):
        release.build(*sample, NOW)


def test_archive_limit_includes_zip_overhead(sample, tmp_path, monkeypatch):
    catalog, collections, _ = release.build(*sample, NOW)
    size = sum(len(content) for _, content in release.files(catalog, collections, tmp_path))
    monkeypatch.setattr(release, 'MAX_BUNDLE_BYTES', size)
    with pytest.raises(ValueError, match='Oversized bundle archive'):
        release.stage(tmp_path / 'out', catalog, collections, tmp_path)
    assert not list(tmp_path.iterdir())
