"""Reassess missed cards using only their original evidence, never another search."""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path

from . import assemble, checkpoints, enrich, refine, research, search, selection, staged
from .editorial import digest
from .util import write_json_atomic


def evidence(rows, view, shortlist):
    inputs = research.gather(dict.fromkeys(rows, 'catalog'), view, shortlist, False)
    searched = {k: inputs[k] for k, r in rows.items() if 'search_id' in r.get('search', {})}
    expanded, audit = search.augment(searched, view, None, 0, once=True)
    judgments = {}
    for k, row in rows.items():
        item = inputs[k]
        base = enrich.sources(item, True)
        judgment = {'name': item['name'], 'stratum': item['stratum'], 'sources': base}
        if k in searched:
            if audit[k] != row['search']:
                raise ValueError(f'Stale search evidence: {k}')
            item = expanded[k]
            judgment['extra'] = {'sources': enrich.sources(item, True), 'search': audit[k]}
        sources = enrich.sources(item, True)
        prior = row['selection']
        if not sources or digest(selection.request_for(item['name'], sources, selection.CALIBRATED)) != prior.get('request'):
            raise ValueError(f'Stale selection evidence: {k}')
        if prior['verdict'] != 'case':
            judgments[k] = judgment
        inputs[k] = {**item, 'domain': view[k]['domain']}
    return inputs, judgments


def missed(report):
    # Never re-open a verified card, an overlap hold, or a completed corrective rewrite.
    return {k: row for path in assemble.batch_paths() for k, row in json.loads(path.read_text())['rows'].items()
            if row['status'] not in {'draft', 'rejected', 'abstained', 'no_evidence'} and k not in report['repairs']}


def assess(rows, view, token, budget, workers):
    shortlist = json.loads(Path('data/shortlist.json').read_text())
    inputs, judgments = evidence(rows, view, shortlist)
    results = selection.experiment(judgments, token, budget, calibrate=True, single_pass=True,
                                   workers=workers, editorial=True)
    decisions = {k: results['rows'][k]['forward'] if k in judgments else r['selection'] for k, r in rows.items()}
    positives = {k: inputs[k] for k, d in decisions.items() if d['verdict'] == 'case'}
    print('Reassessment', Counter(d['verdict'] for d in decisions.values()), flush=True)
    return inputs, decisions, positives, budget - results['spent']


def build(report, view, token=None, budget=0, workers=4):
    rows = missed(report)
    inputs, decisions, positives, remaining = assess(rows, view, token, budget, workers)
    if token and remaining <= 0:
        raise ValueError('Budget exhausted before contextual attribution')
    runs = staged.run(positives, token, remaining, workers=workers, cards=True, contextual=True)['rows']
    candidates = {k: {'selection': decisions[k], 'homepage': inputs[k]['metadata_url']} for k in runs}
    stations, approved = refine.additions(candidates, runs, view, bool(token))
    if checkpoints.fingerprint() != report['inputs']:
        raise ValueError('Inputs changed during reassessment')
    audit = {'inputs': report['inputs'], 'snapshot': report['snapshot'], 'decisions': decisions, 'runs': runs}
    return stations, approved, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='purchase missing model judgments and fetch artwork, never search')
    parser.add_argument('--budget', type=float, default=0)
    parser.add_argument('--router-workers', type=int, default=4)
    parser.add_argument('--selection-only', action='store_true')
    args = parser.parse_args()
    token = os.getenv('OPENROUTER_API_KEY') if args.live else None
    if not 1 <= args.router_workers <= 32 or (args.live and not (token and math.isfinite(args.budget) and args.budget > 0)):
        parser.error('Use 1–32 workers and a positive finite live budget with OpenRouter key')
    with checkpoints.exclusive():
        _, report, view = refine.build()
        before = checkpoints.cached_keys()
        try:
            if args.selection_only:
                _, decisions, _, _ = assess(missed(report), view, token, args.budget, args.router_workers)
                write_json_atomic(assemble.ROOT / 'reconsider-selection.json', decisions)
                return
            stations, _, audit = build(report, view, token, args.budget, args.router_workers)
            write_json_atomic(assemble.ROOT / 'reconsideration.json', audit)
            print(len(stations), 'additional verified drafts')
        finally:
            usage, _ = checkpoints.usage_since(before)
            if token:
                with (assemble.ROOT / 'reconsider-usage.jsonl').open('a') as ledger:
                    ledger.write(json.dumps(usage) + '\n')
            print(usage)


if __name__ == '__main__':
    main()
