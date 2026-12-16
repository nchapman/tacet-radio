from hashlib import sha256
import json
from pathlib import Path
import stat
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from tacet_radio import audio, automation, harvest, verify


def test_workflow_installs_locked_wheels_before_fetching_private_state():
    workflow = Path('.github/workflows/playback.yml').read_text()
    setup, private = workflow.split('bash .github/checkpoint.sh restore')
    assert '--require-hashes' in setup and '--only-binary=:all:' in setup
    assert ' install ' not in private
    reserve = private.index('bash .github/checkpoint.sh reserve')
    intake = private.index('tacet_radio.sync run --live')
    save = private.index('bash .github/checkpoint.sh save')
    assert reserve < intake < save < private.index('tacet_radio.publish')
    assert "cron: '23 6 * * 2'" in workflow and 'workflow_dispatch:' in workflow
    assert 'pull_request' not in workflow and 'cancel-in-progress: false' in workflow


@pytest.fixture
def inputs(tmp_path):
    image = b'artwork'
    art = f'artwork/{sha256(image).hexdigest()}.png'
    (tmp_path / 'artwork').mkdir()
    (tmp_path / art).write_bytes(image)
    ids = [f'rb-{i:02}' for i in range(20)]
    stations = [{'id': key, 'name': key, 'country': 'AU', 'description': 'Music', 'genres': ['jazz'],
                 'content_type': 'music', 'network_id': None, 'homepage': None, 'source_ids': [key],
                 'urls': [f'https://radio.example/{key}'], 'artwork': art, 'artwork_colors': [],
                 'streams': [{'private': 'secret'}]} for key in ids]
    stations[0]['urls'].extend(['https://radio.example/backup', 'https://radio.example/?token=secret'])
    brief = {'id': 'one', 'name': 'One', 'description': 'A collection'}
    preview = {'complete': True, 'station_count': len(ids), 'stations': stations, 'genre_model': 'test',
               'featured': [ids[0]], 'collections': [{**brief, 'station_ids': ids[:16]}]}
    fits = {key: {'score': 4, 'facet': 'jazz', 'quote': 'secret'} for key in ids}
    audit = {'briefs': [brief], 'families': {}, 'fits': {'one': fits}}
    registry = {key: {'listings': {}} for key in ids}
    registry[ids[0]]['listings']['uid'] = {'hold': False, 'url': stations[0]['urls'][1],
        'url_resolved': stations[0]['urls'][2], 'countrycode': 'AU', 'state': '', 'language': '',
        'geo_lat': None, 'geo_long': None, 'private': 'secret'}
    return preview, audit, registry


@pytest.fixture
def frozen(tmp_path, inputs):
    path = tmp_path / 'state.zip'
    digest = automation.freeze(path, automation.snapshot(*inputs), tmp_path)
    return path, digest


@pytest.fixture
def playback(monkeypatch):
    calls = []
    failures = {'rb-00', 'rb-01'}

    def fetch(url, limit):
        calls.append(url)
        if url.split('/')[-1] not in failures:
            return b'audio', {'Content-Type': 'audio/mpeg'}, url

    monkeypatch.setattr(harvest, 'fetch', fetch)
    monkeypatch.setattr(verify.shutil, 'which', lambda cmd: 'ffprobe')
    monkeypatch.setattr(audio, 'scan_audio', lambda *a, **kw: audio.AudioSample({'codec': 'mp3', 'sample_rate': 44100}))
    return calls, failures


def test_refresh_reprobes_reselects_and_preserves_attribution(tmp_path, frozen, playback, capsys):
    path, digest = frozen
    assert b'secret' not in path.read_bytes()
    out = tmp_path / 'stage'
    automation.refresh(path, digest, out)
    assert {p.name for p in out.iterdir()} == {'candidate.v1.zip', 'report.json'}
    report = json.loads((out / 'report.json').read_text())
    assert report['state_sha256'] == digest
    assert report['sha256'] == sha256((out / 'candidate.v1.zip').read_bytes()).hexdigest()
    assert not report['blocked'] and report['reselected'] == ['one']
    assert report['fallbacks'] == [{'id': 'tacet-00', 'name': 'rb-00'}]
    assert report['summary']['failed_streams'] == 2
    with ZipFile(out / 'candidate.v1.zip') as bundle:
        first = json.loads(bundle.read('catalog.json'))['stations'][0]
        assert first['streams'][0]['stationuuids'] == ['uid']
        assert first['urls'] == ['https://radio.example/backup']
        assert first['radiobrowser'][0]['url_resolved'] is None
        picks = json.loads(bundle.read('collections.json'))['collections'][0]['station_ids']
        assert 'tacet-01' not in picks and picks[-1] == 'tacet-16'
    assert json.loads(capsys.readouterr().out) == {**report['summary'], 'blocked': False}
    calls, failures = playback
    failures.clear()
    automation.refresh(path, digest, tmp_path / 'again')
    assert len(calls) == 42 and not any('secret' in url for url in calls)
    with pytest.raises(FileExistsError):
        automation.refresh(path, digest, out)


def test_regression_retains_report_not_bundle(tmp_path, frozen, playback):
    playback[1].add('rb-02')
    out = tmp_path / 'stage'
    with pytest.raises(ValueError, match='regression'):
        automation.refresh(*frozen, out)
    assert json.loads((out / 'report.json').read_text())['blocked'] is True
    assert not (out / 'candidate.v1.zip').exists()


def test_suppression_blocks_even_above_station_floor(tmp_path, inputs, playback):
    preview, audit, _ = inputs
    preview['collections'][0]['station_ids'] = preview['collections'][0]['station_ids'][:6]
    audit['fits']['one'] = dict(list(audit['fits']['one'].items())[:6])
    path = tmp_path / 'state.zip'
    digest = automation.freeze(path, automation.snapshot(*inputs), tmp_path)
    with pytest.raises(ValueError, match='regression'):
        automation.refresh(path, digest, tmp_path / 'stage')
    assert json.loads((tmp_path / 'stage/report.json').read_text())['suppressed'] == ['one']


def test_mismatched_or_partial_inputs_rejected(inputs):
    preview, audit, registry = inputs
    with pytest.raises(ValueError, match='Incomplete'):
        automation.snapshot({**preview, 'complete': False}, audit, registry)
    preview['collections'][0]['station_ids'].reverse()
    with pytest.raises(ValueError, match='order'):
        automation.snapshot(preview, audit, registry)


@pytest.mark.parametrize('fault', ['digest', 'traversal', 'symlink', 'duplicate', 'compressed', 'damage', 'size'])
def test_invalid_state_never_probed(tmp_path, frozen, playback, fault, monkeypatch):
    path, digest = frozen
    with ZipFile(path) as archive:
        name = archive.namelist()[1]
    if fault == 'size':
        monkeypatch.setattr(automation.release, 'MAX_ARTWORK_BYTES', 2)
    elif fault == 'digest':
        digest = '0' * 64
    else:
        with ZipFile(path) as archive:
            state = archive.read(automation.STATE)
        with ZipFile(path, 'w') as archive:
            archive.writestr(automation.STATE, state)
            item = ZipInfo('../escape' if fault == 'traversal' else name)
            if fault == 'symlink':
                item.external_attr = stat.S_IFLNK << 16
            if fault == 'compressed':
                item.compress_type = ZIP_DEFLATED
            archive.writestr(item, b'damaged' if fault == 'damage' else b'artwork')
            if fault == 'duplicate':
                with pytest.warns(UserWarning):
                    archive.writestr(name, b'artwork')
        digest = sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        automation.refresh(path, digest, tmp_path / 'stage')
    assert playback[0] == [] and not (tmp_path / 'escape').exists()


def test_cli_failure_does_not_log_url(tmp_path, frozen, monkeypatch, playback, capsys):
    def fail(url, limit):
        raise RuntimeError(url)

    monkeypatch.setattr(harvest, 'fetch', fail)
    path, digest = frozen
    monkeypatch.setattr(sys, 'argv', ['automation', 'refresh', str(path), '--sha256', digest,
                                      '--output', str(tmp_path / 'stage')])
    with pytest.raises(SystemExit) as exc:
        automation.main()
    assert exc.value.code == 1
    assert 'radio.example' not in capsys.readouterr().err


def test_featured_outage_reports_counts_only(tmp_path, frozen, playback, capsys):
    playback[1].add('backup')
    out = tmp_path / 'stage'
    with pytest.raises(ValueError, match='regression'):
        automation.refresh(*frozen, out)
    assert json.loads(capsys.readouterr().out) == {'playable_stations': 18, 'missing_featured': 1, 'blocked': True}
    assert not list(out.iterdir())
