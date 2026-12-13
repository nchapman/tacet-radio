"""Offline stream verification using fixture bytes and a fake HTTP boundary."""

import json
import shutil
import sys
from pathlib import Path
from uuid import UUID

import pytest

from tacet_radio import harvest, verify
from tacet_radio.catalog import _stream_entry
from tacet_radio.registry import candidates
from tacet_radio.triage import triage

FIXTURES = Path(__file__).parent / 'fixtures'
FFPROBE = shutil.which('ffprobe')
requires_ffprobe = pytest.mark.skipif(not FFPROBE, reason='requires ffprobe')
BASE = 'https://radio.example/'


def listing(n, **changes):
    return {'stationuuid': str(UUID(int=n)), 'name': 'Radio One', 'countrycode': 'CA',
            'homepage': BASE, 'url': BASE + str(n), 'lastcheckok': 1, **changes}


def test_only_included_cohort_members_supply_alternates_and_keep_own_sources_first():
    groups, _ = candidates([listing(n) for n in range(5)], {})
    a, b, c, d, _ = groups
    decisions = {a: {'choice': 'include'}, b: {'choice': 'include'},
                 c: {'choice': 'exclude'}, d: {'choice': 'defer'}}
    hints = triage(groups)
    options = verify.sources(groups, decisions, hints)
    assert set(options) == {a, b}
    assert list(options[a].items()) == [(BASE + '0', a), (BASE + '1', b)]
    assert list(options[b].items()) == [(BASE + '1', b), (BASE + '0', a)]
    hints['cohorts'] = []
    assert verify.sources(groups, decisions, hints)[a] == {BASE + '0': a}


def test_disputed_new_collision_cannot_use_stale_cohort():
    groups, _ = candidates([listing(1), listing(2)], {})
    hints = triage(groups)
    a, b = groups
    groups[b]['listings'][str(UUID(int=2))]['state'] = 'Ontario'
    groups[a]['listings'][str(UUID(int=1))]['state'] = 'Quebec'
    decisions = {a: {'choice': 'include'}, b: {'choice': 'include'}}
    assert verify.sources(groups, decisions, hints) == {a: {BASE + '1': a}, b: {BASE + '2': b}}


def test_held_and_invalid_resolved_urls_are_not_used():
    rows = [listing(1, url_resolved=BASE + 'live'), listing(2, url_resolved=BASE + 'wrong'),
            listing(3, url_resolved='file:///tmp/something')]
    ids = [r['stationuuid'] for r in rows]
    groups, _ = candidates(rows, {'stations': {'one': {'name': 'One', 'uuids': ids, 'urls': [BASE]}},
                                  'holds': {ids[1]: 'incorrect service'}})
    options = verify.sources(groups, {'one': {'choice': 'include'}}, triage(groups))
    assert list(options['one']) == [BASE, BASE + '1', BASE + 'live', BASE + '3']


@requires_ffprobe
def test_cli_checks_each_url_once_and_replays_failures_and_measurements(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    groups, _ = candidates([listing(1), listing(2, url_resolved=BASE + 'broken')], {})
    a, b = groups
    monkeypatch.setattr(harvest, 'candidates', lambda: groups)
    Path('data').mkdir()
    Path('.cache').mkdir()
    Path('data/admission.json').write_text(json.dumps({k: {'choice': 'include'} for k in groups}))
    Path('.cache/triage.json').write_text(json.dumps(triage(groups)))
    calls = []

    def fetch(url, limit):
        calls.append(url)
        if url == BASE + 'broken':
            return None
        filename = 'mp3-44100.mp3' if url == BASE + '1' else 'flac-44100.flac'
        return (FIXTURES / filename).read_bytes()[:limit], {'icy-br': '999'}, url

    monkeypatch.setattr(harvest, 'fetch', fetch)
    monkeypatch.setattr(sys, 'argv', ['verify', '--live', '--workers', '2'])
    verify.main()
    assert sorted(calls) == [BASE + '1', BASE + '2', BASE + 'broken']
    path = Path('data/verified.json')
    original = path.read_bytes()
    output = json.loads(original)
    assert output[a]['best'] == output[b]['best']
    assert output[a]['best']['source_id'] == b
    assert output[a]['best']['codec'] == 'flac'
    mp3, _, broken = output[a]['checks']
    assert mp3['bitrate_source'] == 'measured' and mp3['bitrate'] == 64
    assert mp3['sample_rate'] == 44100 and not broken['verified']
    monkeypatch.setattr(harvest, 'fetch', lambda *_: pytest.fail('unexpected network'))
    verify.main()
    monkeypatch.setattr(sys, 'argv', ['verify'])
    monkeypatch.setattr(shutil, 'which', lambda _: None)
    verify.main()
    assert original == path.read_bytes()


@requires_ffprobe
def test_fragmented_hls_requires_both_init_and_audio_packets():
    import subprocess

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('requires ffmpeg to synthesize a sample')
    sample = subprocess.check_output([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'sine=duration=0.3',
                                      '-c:a', 'aac', '-movflags', 'empty_moov+default_base_moof+frag_keyframe',
                                      '-f', 'mp4', 'pipe:1'])
    cut = sample.index(b'moof') - 4
    files = {BASE: b'#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:0.3,\na.m4s\n',
             BASE + 'init.mp4': sample[:cut], BASE + 'a.m4s': sample[cut:]}

    def fetch(url, limit):
        return files[url][:limit], {}, url

    result = verify.check_stream(BASE, fetch, FFPROBE)
    assert result['verified'] and result['codec'] == 'aac' and result['bitrate'] > 0
    files[BASE + 'a.m4s'] = b'garbage'
    assert not verify.check_stream(BASE, fetch, FFPROBE)['verified']


def test_retry_does_not_repeat_successful_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(verify, 'CACHE', tmp_path)
    monkeypatch.setattr(shutil, 'which', lambda _: 'ffprobe')
    urls = {BASE: 'a', BASE + 'down': 'a'}
    for url in urls:
        path = tmp_path / (verify.hashlib.sha256(url.encode()).hexdigest() + '.json')
        path.write_text(json.dumps({'url': url, 'verified': url == BASE, 'codec': 'mp3'}))
    calls = []
    verify.verify({'a': urls}, fetch=lambda url, limit: calls.append(url), retry_failed=True)
    assert calls == [BASE + 'down']


def test_offline_cache_miss_fails_closed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match='--live'):
        verify.verify({'one': {BASE: 'one'}})


@requires_ffprobe
@pytest.mark.parametrize('wrapper', [b'[playlist]\nFile1=https://radio.example/master',
                                    b'#EXTM3U\nmaster'])
def test_wrapper_redirect_hls_uses_bounded_local_segment_not_advertised_rate(wrapper):
    responses = {
        BASE: (wrapper, BASE),
        BASE + 'master': (b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=555000,CODECS="https://bad.example/"\nhi.m3u8', BASE + 'cdn/master'),
        BASE + 'cdn/hi.m3u8': (b'#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:2,\nseg.ts', BASE + 'cdn/hi.m3u8'),
        BASE + 'cdn/seg.ts': ((FIXTURES / 'aac-lc-44100.ts').read_bytes(), BASE + 'cdn/seg.ts'),
    }

    def fetch(url, limit):
        body, final = responses.pop(url)
        assert limit == (verify.SEGMENT_BYTES if url.endswith('.ts') else verify.SAMPLE_BYTES)
        types = {BASE: 'not a type', BASE + 'master': 'application/vnd.apple.mpegurl'}
        return body[:limit], {'Content-Type': types.get(url, 'application/octet-stream')}, final

    check = verify.check_stream(BASE, fetch, FFPROBE)
    assert not responses
    assert check['format'] == 'playlist' and check['target_format'] == 'hls'
    assert check['codec'] == 'aac' and check['bitrate_source'] == 'measured'
    assert 0 < check['bitrate'] < 555
    entry = _stream_entry(check)
    assert entry['content_type'] is None and entry['target_content_type'] == 'application/vnd.apple.mpegurl'
    assert entry['target_format'] == 'hls' and entry['renditions'][0]['codecs'] is None


@pytest.mark.parametrize('body', [
    b'[playlist]\nFile1=file:///tmp/sample\nFile2=https://radio.example/',
    b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128\n#EXTINF:2,\nseg.ts',
    b'#EXTM3U\n#EXT-X-MAP:URI="init"\n#EXTINF:2,\nseg.ts',
    b'#EXTM3U\n#EXT-X-MAP:URI="init.mp4",BYTERANGE="10@1"\n#EXTINF:2,\na.m4s',
    b'#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXT-X-KEY:METHOD=AES-128\n#EXTINF:2,\na.m4s',
    b'#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXT-X-MAP:URI="second.mp4"\n#EXTINF:2,\na.m4s',
    b'#EXTM3U\n#EXT-X-MAP:URI="file:///tmp/init.mp4"\n#EXTINF:2,\na.m4s',
    b'#EXTM3U\n#EXT-X-BYTERANGE:50@2\n#EXTINF:2,\nseg.ts',
    b'#EXTM3U\nhttps://radio.example/' + b'x' * verify.SAMPLE_BYTES,
])
def test_unsupported_or_cyclic_playlist_never_fetches_targets(body):
    calls = []

    def fetch(url, limit):
        calls.append(url)
        return body[:limit], {}, url

    assert not verify.check_stream(BASE, fetch, 'unused')['verified']
    assert calls == [BASE]


@requires_ffprobe
def test_header_alone_cannot_verify_audio():
    def fetch(url, limit):
        return b'<html>not audio</html>', {'Content-Type': 'audio/mpeg', 'icy-br': '320'}, url

    assert not verify.check_stream(BASE, fetch, FFPROBE)['verified']


def test_failed_hls_variants_share_one_request_budget():
    calls = []

    def fetch(url, limit):
        calls.append(url)
        if url == BASE:
            return b'#EXTM3U\nmaster', {}, url
        if url.endswith('master'):
            body = (b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100000\nlo.m3u8\n'
                    b'#EXT-X-STREAM-INF:BANDWIDTH=300000\nhi.m3u8')
            return body, {}, url
        if url.endswith('m3u8'):
            return b'#EXTM3U\n#EXTINF:5,\na.ts\n#EXTINF:5,\nb.ts', {}, url + '/list.m3u8'
        return None

    assert not verify.check_stream(BASE, fetch, 'unused')['verified']
    assert calls[2] == BASE + 'hi.m3u8'
    assert len(calls) == verify.MAX_FETCHES


@requires_ffprobe
def test_direct_and_wrapped_audio_keep_their_own_http_types():
    def fetch(url, limit):
        if url == BASE:
            return b'#EXTM3U\nlive', {'Content-Type': 'audio/x-mpegurl'}, url
        assert url == BASE + 'live'
        return ((FIXTURES / 'mp3-44100.mp3').read_bytes()[:limit],
                {'Content-Type': 'Audio/MPEG; charset=binary'}, url)

    direct = _stream_entry(verify.check_stream(BASE + 'live', fetch, FFPROBE))
    assert direct['content_type'] == 'audio/mpeg'
    assert 'target_format' not in direct
    wrapped = _stream_entry(verify.check_stream(BASE, fetch, FFPROBE))
    assert wrapped['format'] == 'playlist' and wrapped['content_type'] == 'audio/x-mpegurl'
    assert wrapped['target_format'] == 'audio' and wrapped['target_content_type'] == 'audio/mpeg'
    assert wrapped['codec'] == 'mp3' and wrapped['url'] == BASE


@requires_ffprobe
def test_only_verified_hls_variant_is_published_with_its_own_metadata():
    master = (b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=512000,CODECS="flac"\ndown\n'
              b'#EXT-X-STREAM-INF:BANDWIDTH=320000,CODECS="mp4a.40.2,avc1.42001e"\nlive\n'
              b'#EXT-X-STREAM-INF:BANDWIDTH=96000,CODECS="mp4a.40.5"\nuntested')

    def fetch(url, limit):
        if url == BASE:
            return master, {'Content-Type': 'application/vnd.apple.mpegurl'}, BASE + 'cdn/master'
        if url.endswith('/down'):
            return None
        if url == BASE + 'cdn/live':
            return b'#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:2,\nseg.ts', {'Content-Type': 'application/x-mpegurl'}, url
        assert url == BASE + 'cdn/seg.ts'
        return (FIXTURES / 'aac-lc-44100.ts').read_bytes()[:limit], {'Content-Type': 'video/mp2t'}, url

    entry = _stream_entry(verify.check_stream(BASE, fetch, FFPROBE))
    assert entry['content_type'] == 'application/vnd.apple.mpegurl'
    assert entry['codec'] == 'aac' and entry['bitrate'] != 320
    rendition, = entry['renditions']
    assert rendition['url'] == BASE + 'cdn/live'
    assert rendition['bandwidth_kbps'] == 320 and rendition['codecs'] == 'mp4a.40.2,avc1.42001e'
    assert rendition['content_type'] == 'application/x-mpegurl'
    assert rendition['bitrate'] == entry['bitrate'] and rendition['bitrate_source'] == 'measured'
    media = _stream_entry(verify.check_stream(BASE + 'cdn/live', fetch, FFPROBE))
    assert media['content_type'] == 'application/x-mpegurl' and 'renditions' not in media
