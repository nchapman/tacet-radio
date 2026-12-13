"""Build an unpublished radio catalog preview from a slice of the listening view."""
import argparse
import json
import math
import os
from collections import Counter
from pathlib import Path

from .catalog import _stream_entry
from .editorial import digest
from .enrich import sources
from .listening import listening_order
from .logos import attach
from .research import gather
from .search import augment
from .selection import experiment
from .staged import GENRE_VERSION, run
from .util import write_json_atomic


def select_and_describe(inputs, view, router, parallel, budget, limit):
    rows = {k: {'name': r['name'], 'stratum': r['stratum'], 'sources': sources(r, True)}
            for k, r in inputs.items()}
    first = experiment(rows, router, budget, calibrate=True, single_pass=True)
    budget -= first['spent']
    decisions = {k: r['forward'] for k, r in first['rows'].items()}
    holds = {k: inputs[k] for k, d in decisions.items() if d['verdict'] in ('unknown', 'no_evidence')}
    if router and budget <= 0 and holds:
        raise ValueError('OpenRouter budget exhausted before search; resume from cache with a new budget')
    print(len(holds), 'stations for one Fast search', flush=True)
    expanded, audit = augment(holds, view, parallel, limit, once=True)
    retry = {}
    for k, item in expanded.items():
        evidence = sources(item, True)
        if len(evidence) > len(rows[k]['sources']):
            retry[k] = {**rows[k], 'extra': {'sources': evidence, 'search': audit[k]}}
    if retry:
        second = experiment(retry, router, budget, calibrate=True, single_pass=True)
        budget -= second['spent']
        decisions.update({k: r['forward'] for k, r in second['rows'].items()})
    positives = {k: expanded.get(k, inputs[k]) for k, d in decisions.items() if d['verdict'] == 'case'}
    if router and budget <= 0 and positives:
        raise ValueError('OpenRouter budget exhausted before drafting; resume from cache with a new budget')
    drafts = run(positives, router, budget, cards=True)['rows'] if positives else {}
    results = {}
    for k, decision in decisions.items():
        result = {'selection': decision, 'status': decision['verdict']}
        if k in audit:
            result.update(search=audit[k], initial=first['rows'][k]['forward'])
        if k in drafts:
            result.update(description_run=drafts[k], status=drafts[k]['status'],
                          homepage=inputs[k]['metadata_url'])
        results[k] = result
    return results


def preview(results, view, inputs):
    stations = []
    for k, result in results.items():
        if result['status'] != 'draft':
            continue
        card = view[k]
        streams = [s for s in [card['best'], *card['alternates']] if s and s.get('verified')]
        if card['review'] or not streams:
            raise ValueError(f'Not ready for preview: {k}')
        copy = result['description_run']['card']
        stations.append({'id': k, 'name': copy['title'], 'country': card['country'],
                         'description': copy['description'], 'genres': copy['genres'],
                         'content_type': copy['content_type'],
                         'homepage': inputs[k]['metadata_url'], 'source_ids': card['members'],
                         'urls': [s['url'] for s in streams], 'streams': [_stream_entry(s) for s in streams]})
    return {'preview': True, 'genre_model': GENRE_VERSION,
            'station_count': len(stations), 'stations': stations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='fetch pages and purchase uncached calls')
    parser.add_argument('--fetch-artwork', action='store_true', help='allow artwork downloads without paid calls')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--count', type=int, default=32)
    parser.add_argument('--limit', type=int, default=32, help='maximum new Fast searches')
    parser.add_argument('--budget', type=float, default=.10, help='OpenRouter USD stop threshold')
    args = parser.parse_args()
    router = os.getenv('OPENROUTER_API_KEY') if args.live else None
    parallel = os.getenv('PARALLEL_API_KEY') if args.live else None
    if args.offset < 0 or args.count < 1 or args.limit < 0:
        parser.error('Use a positive count and nonnegative offset and search limit')
    if args.live and (not router or not parallel or not math.isfinite(args.budget) or args.budget <= 0):
        parser.error('Live runs require both API keys and a positive finite budget')
    view = json.loads(Path('data/listening.json').read_text())
    shortlist = json.loads(Path('data/shortlist.json').read_text())
    keys = listening_order(view)[args.offset:args.offset + args.count]
    if not keys:
        parser.error('No stations at this offset')
    inputs = gather(dict.fromkeys(keys, 'catalog'), view, shortlist, args.live)
    results = select_and_describe(inputs, view, router, parallel, args.budget, args.limit)
    catalog = preview(results, view, inputs)
    attach(catalog, results, args.live or args.fetch_artwork)
    print(sum(bool(s['artwork']) for s in catalog['stations']), 'stations with artwork')
    path = Path('data/pipeline') / f'{args.offset}-{args.offset + len(keys)}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, {'offset': args.offset, 'snapshot': digest(view),
                             'rows': results, 'catalog': catalog})
    print(path, Counter(r['status'] for r in results.values()))


if __name__ == '__main__':
    main()
