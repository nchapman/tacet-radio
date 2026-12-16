from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from zipfile import ZipFile

import pytest

from tacet_radio import publish, release


NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)
SHA = 'a' * 40


def test_daily_tags_start_at_zero_and_increment_numerically_in_utc():
    now = datetime.fromisoformat('2026-12-15T20:00:00-08:00')
    assert publish.next_tag(now, ['v0.5.0', '20261215.3', '20261216x4']) == '20261216.0'
    assert publish.next_tag(now, ['20261216.10', '20261216.9', '20261216.0']) == '20261216.11'


@pytest.fixture
def candidate(tmp_path):
    url = 'https://radio.example/jazz'
    row = {'id': 'one', 'source_ids': ['one'], 'urls': [url], 'artwork': None, 'country': 'CA'}
    preview = {'complete': True, 'stations': [row], 'genre_model': 'test', 'featured': [],
               'collections': [{'id': 'mix', 'station_ids': ['one']}]}
    check = {'url': url, 'codec': 'mp3', 'verified': True, 'format': 'audio', 'checked_at': NOW.isoformat()}
    catalog, lineup, _ = release.build(preview, {'one': {'checks': [check]}}, {'one': {'listings': {}}}, NOW)
    archive = release.stage(tmp_path / 'original', catalog, lineup, tmp_path)
    install(tmp_path, archive)
    return tmp_path


def install(root, archive):
    digest = sha256(archive.read_bytes()).hexdigest()
    archive.rename(root / f'{digest}.v1.zip')
    (root / 'state.json').write_text(json.dumps({'candidate': digest, 'summary': {'sha256': digest}}))


def test_unexpected_private_member_blocks_release(candidate):
    archive = next(candidate.glob('*.zip'))
    with ZipFile(archive, 'a') as bundle:
        bundle.writestr('state.json', 'private')
    install(candidate, archive)
    with pytest.raises(ValueError, match='noncanonical'):
        publish.prepare(candidate, candidate / 'tacet-radio')


@pytest.mark.parametrize('fault', [None, 'superseded', 'mismatch', 'extra', 'incomplete'])
def test_only_publish_matching_draft_with_exactly_three_assets(candidate, monkeypatch, fault):
    tag = datetime.now(timezone.utc).strftime('%Y%m%d')
    assets, published = [], []

    def command(argv, *, text):
        assert argv[0] == 'gh' and text
        if argv[1:3] == ['release', 'create']:
            assert argv[3] == tag + '.2' and '--draft' in argv and SHA in argv
            assert [Path(p).name for p in argv[-3:]] == ['catalog.json', 'collections.json', 'tacet-radio.zip']
            assert '**tacet-radio.zip**' in argv[argv.index('--notes') + 1]
            for path in map(Path, argv[-3:]):
                assets.append({'name': path.name, 'state': 'uploaded',
                               'digest': 'sha256:' + sha256(path.read_bytes()).hexdigest()})
            assert 'state.json' not in ' '.join(argv)
            with ZipFile(argv[-1]) as archive:
                for path in map(Path, argv[-3:-1]):
                    assert path.read_bytes() == archive.read(path.name)
            return ''
        if argv[1:3] == ['release', 'view']:
            return json.dumps(dict(databaseId=42, tagName=argv[3], isDraft=True, targetCommitish=SHA))
        if '--paginate' in argv:
            return tag + ('.0' if '/tags?' in argv[3] else '.1')
        if argv[2].endswith('/commits/main'):
            return 'b' * 40 if fault == 'superseded' else SHA
        if argv[2].endswith('/42/assets'):
            if fault == 'mismatch':
                assets[0]['digest'] = 'wrong'
            if fault == 'extra':
                assets.append({'name': 'secret', 'digest': '', 'state': 'uploaded'})
            if fault == 'incomplete':
                assets[0]['state'] = 'open'
            return json.dumps(assets)
        if 'PATCH' in argv:
            assert argv[4].endswith('/42') and 'draft=false' in argv and 'make_latest=true' in argv
            published.append(tag + '.2')
            return ''
        assert argv[2].endswith('/releases/latest')
        return published[0]

    monkeypatch.setattr(subprocess, 'check_output', command)
    if fault:
        with pytest.raises(ValueError):
            publish.publish(candidate, SHA)
        assert not published
        if fault == 'superseded':
            assert not assets
    else:
        assert publish.publish(candidate, SHA) == tag + '.2'
        assert published == [tag + '.2']
