"""Reconcile a private catalog with Radio Browser. Never publish or purchase by default."""
import argparse
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import math
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import tomllib

from . import (assemble, automation, checkpoints, curate, harvest, reconcile, registry, release,
               release_review, sync_intake, sync_snapshot, verify)
from .editorial import digest
from .util import write_json_atomic


def editorial(name):
    return tomllib.loads(Path('editorial', name + '.toml').read_text())


def start(root, baseline):
    """Seed once from the reviewed local edition, without touching its registry."""
    if root.exists():
        raise ValueError('Use a new sync directory')
    rows = json.loads(baseline.read_text())
    sync_snapshot.validate(rows, set())
    groups, _ = registry.candidates(rows, editorial('stations'))
    active = {k: g for k, g in groups.items() if reconcile.eligible(g)}
    if active != harvest.candidates():
        raise ValueError('Baseline does not match the curated registry')
    preview = json.loads((assemble.ROOT / 'catalog-curated.json').read_text())
    audit = json.loads((assemble.ROOT / 'collection-audit.json').read_text())
    if (audit['inputs'] != checkpoints.fingerprint() or audit['briefs'] != curate.briefs()
            or audit['review_holds'] != editorial('review-holds') or audit['pending_captions']):
        raise ValueError('Replay the curated edition before initializing sync')
    frozen = automation.snapshot(preview, audit, groups)
    state = reconcile.bootstrap(groups, frozen)
    for key, entry in state['cards'].items():
        for label, fit in entry['fits'].items():
            fit['request'] = audit['fits'][label][key]['request']
    state['editorial'] = policy()
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root.parent) as work:
        private = Path(work) / 'sync'
        private.mkdir(mode=0o700)
        (private / 'artwork').mkdir()
        for name, data in release.files(frozen['preview'], {}, assemble.ROOT):
            if name.startswith('artwork/'):
                (private / name).write_bytes(data)
        write_json_atomic(private / 'state.json', state)
        private.rename(root)
    return {'baseline_listings': len(state['previous']), 'cards': len(state['cards'])}


def policy():
    # These inputs define the existing scored pools, reviewed text and source ownership.
    # Don't silently mix them with new versions. Station holds are read on every run.
    return {name: sha256(Path('editorial', name + '.toml').read_bytes()).hexdigest()
            for name in ('collections', 'corrections', 'captions', 'stations', 'catalog')}


def fresh_probe(url, now):
    path = release.CACHE / (sha256(url.encode()).hexdigest() + '.json')
    try:
        check = json.loads(path.read_text())
        stamp = datetime.fromisoformat(check['checked_at'])
        return (check['url'] == url and type(check['verified']) is bool
                and 0 <= (now - stamp).total_seconds() < 23 * 3600)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        # Playback is safe to repeat. Never apply this rule to paid caches.
        return False


def playback(preview, groups, automatic, live, now):
    options = {row['id']: dict.fromkeys(row['urls'], row['id']) for row in preview['stations']}
    if live:
        # Reuse fresh positive and negative probes, including on interrupted runs.
        due = {url: 'sync' for urls in options.values() for url in urls if not fresh_probe(url, now)}
        if due:
            verify.verify({'sync': due}, fetch=harvest.fetch, refresh=True, cache=release.CACHE)
    checks = verify.verify(options, cache=release.CACHE)
    preview = {**preview, 'featured': [k for k in preview['featured'] if checks[k]['best']]}
    return release.build(preview, checks, groups, datetime.now(timezone.utc) if live else now,
                         automatic=automatic)


def stage(root, state, catalog, collections):
    # Artwork is content addressed. Include the notices as well as both documents.
    content = digest([catalog, collections, *[Path(release.__file__).with_name(name).read_text()
                                             for name in release.NOTICES]])
    if state.get('content') == content:
        checksum = state['candidate']
        path = root / (checksum + '.v1.zip')
        if path.exists():
            with path.open('rb') as stream:
                if file_digest(stream, 'sha256').hexdigest() != checksum:
                    raise ValueError('Damaged existing sync candidate')
            return checksum
    with TemporaryDirectory(dir=root) as work:
        target = Path(work) / 'candidate'
        archive = release.stage(target, catalog, collections, root)
        _, _, checksum = release_review.inspect_bundle(target)
        destination = root / (checksum + '.v1.zip')
        if destination.exists():
            with destination.open('rb') as stream:
                if file_digest(stream, 'sha256').hexdigest() != checksum:
                    raise ValueError('Damaged existing sync candidate')
        else:
            destination.hardlink_to(archive)
    state['content'] = content
    return checksum


def advance(root, rows, *, live=False, plan=False, budget=0, searches=0, limit=100,
            force=(), revision=None, now=None):
    state = json.loads((root / 'state.json').read_text())
    if state['version'] != 1 or policy() != state['editorial']:
        raise ValueError('Changed sync policy or state version; rebase before continuing')
    sync_snapshot.validate(rows, set(state['previous']))
    groups, _ = registry.candidates(sorted(rows, key=lambda r: r['stationuuid']), editorial('stations'))
    review = editorial('review-holds')
    holds = set(review['stations']) | set(editorial('catalog').get('holds', {}))
    token = os.getenv('OPENROUTER_API_KEY') if live and budget else None
    parallel = os.getenv('PARALLEL_API_KEY') if token and searches else None
    if not plan and ((budget and not token) or (searches and not parallel)):
        raise ValueError('Live paid intake requires explicit allowances and matching API keys')
    usage = {'calls': 0, 'usd': 0, 'searches': 0, 'attempted': 0}

    def process(key, group, forced):
        if usage['attempted'] >= limit or (live and usage['usd'] >= budget):
            raise reconcile.AllowanceReached
        usage['attempted'] += 1
        return sync_intake.process(key, group, token=token, parallel=parallel,
                                   budget=budget - usage['usd'], search_limit=searches - usage['searches'],
                                   workers=4, root=root, live=live, usage=usage, revision=forced,
                                   fit_holds=review['fits'])

    try:
        changes = reconcile.reconcile(state, groups, holds=holds, force=force, revision=revision,
                                      process=None if plan else process)
    finally:
        if token and not plan:
            with (root / 'usage.jsonl').open('a') as ledger:
                ledger.write(json.dumps({'at': datetime.now(timezone.utc).isoformat(), **usage}) + '\n')
    preview, automatic = reconcile.edition(state, groups, holds, review['fits'])
    summary = {**changes, **usage, 'active_cards': len(preview['stations'])}
    if plan:
        return summary
    catalog, collections, unavailable = playback(preview, groups, automatic, live, now or datetime.now(timezone.utc))
    stations = sum(bool(s['urls']) for s in preview['stations'])
    streams = sum(len(s['urls']) for s in preview['stations'])
    surviving = sum(len(s['urls']) for s in catalog['stations'])
    previous = state.get('last_count', stations)
    if (catalog['station_count'] * 100 < max(stations, previous) * 95 or surviving * 100 < streams * 90):
        raise ValueError('Excessive playback or catalog loss; retaining previous edition')
    # Install the immutable bundle before switching the pointer in state.json.
    lineup = collections['collections']
    report, _ = release_review.review(preview, catalog, lineup)
    checksum = stage(root, state, catalog, collections)
    summary.update(stations=catalog['station_count'], streams=surviving, collections=len(lineup),
                   unavailable=len(unavailable), sha256=checksum, changed=state.get('candidate') != checksum)
    if policy() != state['editorial'] or review != editorial('review-holds'):
        raise ValueError('Editorial decisions changed while syncing')
    obsolete = None
    if summary['changed']:
        obsolete = state.get('rollback')
        state['rollback'] = state.get('candidate')
    state.update(candidate=checksum, last_count=catalog['station_count'], summary=summary,
                 unavailable=[row['id'] for row in report['unavailable']])
    write_json_atomic(root / 'state.json', state)
    if obsolete and obsolete != checksum and re.fullmatch('[a-f0-9]{64}', obsolete):
        (root / (obsolete + '.v1.zip')).unlink(missing_ok=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('data/sync'))
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', help='adopt the complete local curated edition once')
    init.add_argument('--baseline', type=Path, default=Path('.cache/radio-browser.json'))
    for name in ('plan', 'run'):
        cmd = commands.add_parser(name)
        source = cmd.add_mutually_exclusive_group(required=True)
        source.add_argument('--snapshot', type=Path, help='offline full Radio Browser JSON array')
        source.add_argument('--live', action='store_true', help='fetch a snapshot; run also probes expired streams')
        cmd.add_argument('--force', action='append', default=[], metavar='SOURCE_ID')
        cmd.add_argument('--revision', help='unique regeneration label; reuse to resume')
    cmd.add_argument('--budget', type=float, default=0, help='OpenRouter USD stop threshold; disabled by default')
    cmd.add_argument('--searches', type=int, default=0, help='maximum new Fast searches')
    cmd.add_argument('--limit', type=int, default=100, help='maximum intake attempts per run')
    args = parser.parse_args()
    if args.command != 'init':
        if bool(args.force) != bool(args.revision) or (args.revision and not re.fullmatch('[a-zA-Z0-9_-]{1,64}', args.revision)):
            parser.error('Use --force with a short alphanumeric --revision label')
    if args.command == 'run' and (not math.isfinite(args.budget) or args.budget < 0 or args.limit < 0
                                  or args.searches < 0 or (args.budget and not args.live)
                                  or (args.searches and not args.budget)):
        parser.error('Use nonnegative limits; paid calls require --live and a positive --budget')
    with checkpoints.exclusive():
        if args.command == 'init':
            result = start(args.root, args.baseline)
        else:
            rows = sync_snapshot.fetch() if args.live else json.loads(args.snapshot.read_text())
            options = {} if args.command == 'plan' else dict(budget=args.budget, searches=args.searches, limit=args.limit)
            result = advance(args.root, rows, live=args.live, plan=args.command == 'plan',
                             force=args.force, revision=args.revision, **options)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
