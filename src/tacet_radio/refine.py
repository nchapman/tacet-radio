"""Build an unpublished second edition from frozen batches and one cached repair per eligible card."""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import tomllib

from . import assemble, checkpoints, identity_review, logos, pipeline, repair
from .consolidate import consolidate
from .listening import playlist
from .logo_recovery import recover
from .rewrite import rewrite
from .util import write_json_atomic


def repair_rows(paths, plan):
    eligible = {item['id'] for item in plan['items'] if item['action'] == 'review_identity'}
    rows = {}
    for path in paths:
        for key, row in json.loads(path.read_text())['rows'].items():
            if key in eligible or row['status'] == 'draft':
                rows[key] = row
    return rows, {k: row['description_run'] for k, row in rows.items() if k in eligible}


def additions(rows, outcomes, view, fetch):
    approved = {key: {**rows[key], 'status': 'draft', 'description_run': run}
                for key, run in outcomes.items() if run['status'] == 'draft'}
    cards = pipeline.preview(approved, view, {k: {'metadata_url': r['homepage']} for k, r in approved.items()})
    logos.attach(cards, approved, fetch)
    for card in cards['stations']:
        assemble.validate_station(card, approved[card['id']], view, assemble.ROOT)
    return cards['stations'], approved


def finish(stations, rows, decisions, identities, banks):
    catalog = assemble.curate(stations, decisions, identities)
    protected = set(catalog['featured'])
    for collection in catalog['collections']:
        protected.update(collection['station_ids'])
    recovered, improved = [], []
    for station in catalog['stations']:
        key = station['id']
        if any(k in identities or not k.startswith('rb-') for k in station['source_ids']):
            protected.add(key)
        updated = recover(station, rows[key], assemble.ROOT)
        if not station['artwork'] and updated['artwork']:
            recovered.append(key)
        improved.append(updated)
    final, merges = consolidate(improved, banks, protected)
    # A merge may change the preferred stream but must not discard an original listing or URL.
    for field in ('source_ids', 'urls'):
        if {v for s in final for v in s[field]} != {v for s in improved for v in s[field]}:
            raise ValueError(f'Consolidation changed the set of {field}')
    if not protected <= {s['id'] for s in final}:
        raise ValueError('Consolidation dropped protected identities')
    catalog.update(stations=final, station_count=len(final), complete=True)
    return catalog, {'merges': merges, 'rectangular_logos': recovered}


def build(token=None, budget=0, workers=4, *, evidence=None, reconsidered=False):
    frozen = checkpoints.fingerprint()
    paths = assemble.batch_paths()
    # Do not let changing featured picks or holds change which repairs cost money.
    original, audit, view = assemble.load(paths, False, decisions={})
    decisions = tomllib.loads(Path('editorial/catalog.toml').read_text())
    identities = tomllib.loads(Path('editorial/stations.toml').read_text())['stations']
    banks = json.loads(Path('data/banks.json').read_text())
    channels = {k: key for key, group in banks['channels'].items() for k in group['members']}
    plan = repair.plan(paths, original['stations'], view, channels)
    rows, runs = repair_rows(paths, plan)
    print(f'{len(runs)} eligible repairs; {len(plan["items"]) - len(runs)} overlap holds', flush=True)
    before = checkpoints.cached_keys()
    outcomes = None
    try:
        outcomes = rewrite(runs, token, budget, workers=workers)
    finally:
        usage, _ = checkpoints.usage_since(before)
        usage.update(inputs=frozen, rewrites_complete=outcomes is not None)
        if token:
            with (assemble.ROOT / 'repair-usage.jsonl').open('a', encoding='utf-8') as ledger:
                ledger.write(json.dumps(usage) + '\n')
        print(f"{usage['router_new']} new completions; new USD {usage['router_usd']:.6f}", flush=True)
    if outcomes.keys() != runs.keys():
        raise ValueError('Incomplete repair outcomes')
    new, approved = additions(rows, outcomes, view, bool(token))
    rows.update(approved)
    if reconsidered:
        from . import reconsider
        extra, verified, _ = reconsider.build({'inputs': frozen, 'snapshot': audit['snapshot'],
                                               'repairs': outcomes}, view, workers=workers)
        new.extend(extra)
        rows.update(verified)
    catalog, report = finish(original['stations'] + new, rows, decisions, identities, banks)
    if checkpoints.fingerprint() != frozen:
        raise ValueError('Inputs changed during refinement')
    flags = [flag for s in catalog['stations']
             if (flag := assemble.genre_review(s, rows[s['id']]['description_run']))]
    report.update(snapshot=audit['snapshot'], inputs=frozen, status=Counter(r['status'] for r in outcomes.values()),
                  repairs=outcomes, skipped=[i['id'] for i in plan['items'] if i['action'] != 'review_identity'],
                  incomplete=plan['incomplete'], genre_review=flags,
                  identity_review=identity_review.review(catalog['stations'], banks))
    if evidence is not None:
        for station in catalog['stations']:
            key = station['id']
            evidence[key] = rows[key]['description_run']
    return catalog, report, view


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='purchase missing repairs and fetch new artwork')
    parser.add_argument('--budget', type=float, default=0, help='OpenRouter USD threshold checked between groups')
    parser.add_argument('--router-workers', type=int, default=4)
    args = parser.parse_args()
    token = os.getenv('OPENROUTER_API_KEY') if args.live else None
    if args.live and (not token or not math.isfinite(args.budget) or args.budget <= 0):
        parser.error('Live refinement needs a positive finite budget and OpenRouter key')
    if not 1 <= args.router_workers <= 32:
        parser.error('--router-workers must be between 1 and 32')
    with checkpoints.exclusive():
        catalog, report, view = build(token, args.budget, args.router_workers)
        root = assemble.ROOT
        repaired = [s['id'] for s in catalog['stations'] if s['id'] in report['repairs']]
        queue = playlist(view, repaired)
        leads = playlist(view, [k for group in report['identity_review'] for k in group['members']])
        write_json_atomic(root / 'refinement.json', report)
        (root / 'repaired.m3u8').write_text(queue, encoding='utf-8')
        (root / 'refined-identity.m3u8').write_text(leads, encoding='utf-8')
        write_json_atomic(root / 'catalog-refined.json', catalog)
        print(report['status'], len(report['merges']), 'merge groups;', len(report['rectangular_logos']),
              'rectangular logos;', catalog['station_count'], 'stations;',
              sum(bool(s['artwork']) for s in catalog['stations']), 'with artwork')


if __name__ == '__main__':
    main()
