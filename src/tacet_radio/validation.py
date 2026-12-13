"""Replay the frozen selection rubric on fresh cards, searching only empty evidence sets."""
import argparse
import json
import math
import os
from collections import Counter
from pathlib import Path

from .enrich import sources
from .research import STRATA
from .search import augment
from .selection import experiment
from .util import write_json_atomic


def prepare(sample, view, previous, token, limit):
    if Counter(r['stratum'] for r in sample.values()) != {s: 20 for s in STRATA}:
        raise ValueError('Expected 20 fresh stations per stratum')
    excluded = {member for k in previous for member in view[k]['members']}
    rows = {}
    for k, r in sample.items():
        if excluded.intersection(view[k]['members']) or view[k]['name'] != r['name']:
            raise ValueError(f'Stale or overlapping station: {k}')
        rows[k] = {'name': r['name'], 'stratum': r['stratum'], 'sources': sources(r, True)}
    empty = {k: sample[k] for k, r in rows.items() if not r['sources']}
    expanded, audit = augment(empty, view, token, limit)
    for k, r in expanded.items():
        rows[k]['extra'] = {'sources': sources(r, True), 'search': audit[k]}
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--limit', type=int, default=20, help='maximum new Fast searches')
    parser.add_argument('--budget', type=float, default=.06, help='OpenRouter USD stop threshold')
    args = parser.parse_args()
    token = os.getenv('PARALLEL_API_KEY') if args.live else None
    router = os.getenv('OPENROUTER_API_KEY') if args.live else None
    if args.live and (not token or not router or not math.isfinite(args.budget) or args.budget <= 0):
        parser.error('Live runs require both API keys and a positive finite budget')
    sample = json.loads(Path('data/research-fresh.json').read_text())
    view = json.loads(Path('data/listening.json').read_text())
    previous = json.loads(Path('data/selection-calibrated.json').read_text())['rows']
    rows = prepare(sample, view, previous, token, args.limit)
    print(sum('extra' in r for r in rows.values()), 'cards needing search', flush=True)
    report = experiment(rows, router, args.budget, calibrate=True)
    report['evidence'] = rows
    write_json_atomic(Path('data/selection-fresh.json'), report)
    print(Counter(r['outcome'] for r in report['rows'].values()))


if __name__ == '__main__':
    main()
