"""Publish a validated sync result, never a working directory or a private checkpoint."""
from datetime import datetime, timezone
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import release, release_review


PUBLIC = ('catalog.json', 'collections.json', 'tacet-radio.zip')


def next_tag(now, tags):
    day = now.astimezone(timezone.utc).strftime('%Y%m%d')
    numbers = [int(m[1]) for tag in tags if (m := re.fullmatch(rf'{day}\.([0-9]+)', tag))]
    return f'{day}.{max(numbers, default=-1) + 1}'


def checksum(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def prepare(root, target):
    state = json.loads((root / 'state.json').read_text())
    digest = state['candidate']
    if not re.fullmatch('[a-f0-9]{64}', digest) or digest != state['summary']['sha256']:
        raise ValueError('Invalid candidate pointer')
    source = root / (digest + '.v1.zip')
    if checksum(source) != digest:
        raise ValueError('Damaged sync archive')
    # Reconstruct only the expected files from the checked documents and local
    # content-addressed art. Reject even one extra member before upload.
    with ZipFile(source) as archive:
        documents = []
        for name in PUBLIC[:2]:
            if archive.getinfo(name).file_size > release.MAX_JSON_BYTES:
                raise ValueError('Oversized release document')
            documents.append(json.loads(archive.read(name)))
    release.stage(target, *documents, root)
    catalog, lineup, actual = release_review.inspect_bundle(target)
    if actual != digest or not lineup:
        raise ValueError('Incomplete or noncanonical release')
    countries = len({s['country'] for s in catalog['stations'] if s['country']})
    streams = sum(len(s['urls']) for s in catalog['stations'])
    return (f"{catalog['station_count']:,} stations across {countries} countries, {streams:,} playback-checked "
            f"streams and {len(lineup)} curated collections.\n\n"
            f'Download **{PUBLIC[2]}** for the complete catalog, collections and artwork. '
            'Keep the relative artwork paths intact. Both JSON files are also available separately.\n\n'
            f'Bundle SHA-256: `{digest}`')


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True).strip()


def publish(root, commit):
    if not re.fullmatch('[a-f0-9]{40}', commit):
        raise ValueError('Expected a commit SHA')
    with TemporaryDirectory() as directory:
        target = Path(directory) / 'tacet-radio'
        notes = prepare(root, target)
        archive = release.archive_path(target).rename(target.parent / PUBLIC[2])
        paths = [target / name for name in PUBLIC[:2]] + [archive]
        expected = {p.name: 'sha256:' + checksum(p) for p in paths}
        # gh api expands these placeholders from the checked-out repository.
        api = 'repos/{owner}/{repo}'
        tags = gh('api', '--paginate', f'{api}/tags?per_page=100', '--jq', '.[].name').splitlines()
        tags += gh('api', '--paginate', f'{api}/releases?per_page=100', '--jq', '.[].tag_name').splitlines()
        tag = next_tag(datetime.now(timezone.utc), tags)
        if gh('api', f'{api}/commits/main', '--jq', '.sha') != commit:
            raise ValueError('Refusing to publish a superseded workflow run')
        gh('release', 'create', tag, '--draft', '--target', commit, '--title', tag,
           '--notes', notes, *map(str, paths))
        draft = json.loads(gh('release', 'view', tag, '--json', 'databaseId,tagName,isDraft,targetCommitish'))
        if not draft['isDraft'] or draft['tagName'] != tag or draft['targetCommitish'] != commit:
            raise ValueError('Unexpected release draft')
        endpoint = f"{api}/releases/{int(draft['databaseId'])}"
        assets = json.loads(gh('api', endpoint + '/assets'))
        if len(assets) != len(expected) or {a['name']: a['digest'] for a in assets if a['state'] == 'uploaded'} != expected:
            raise ValueError('Uploaded assets do not match the validated bundle; leaving a draft')
        gh('api', '-X', 'PATCH', endpoint, '-F', 'draft=false', '-f', 'make_latest=true')
        if gh('api', f'{api}/releases/latest', '--jq', '.tag_name') != tag:
            raise ValueError('Published release is not latest; inspect before rerunning')
        return tag


if __name__ == '__main__':
    print(publish(Path('data/sync'), os.environ['GITHUB_SHA']))
