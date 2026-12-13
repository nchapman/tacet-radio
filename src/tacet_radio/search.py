"""Try Parallel Fast on held description cards, keeping the staged baseline intact."""
from __future__ import annotations

import argparse
import json
import math
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic

import requests

from .editorial import digest
from .enrich import sources
from .harvest import destination
from .intake import Row
from .staged import MODEL, run
from .util import write_json_atomic

CACHE = Path('.cache/parallel-fast-v1')
OBJECTIVE = ('Find official channel-specific programming evidence for this exact music radio feed. '
             'Prefer the broadcaster’s own channel page, schedule, presenters, playlists or interviews '
             'in its native language. Distinguish sister streams and regions. Avoid generic radio directories.')


def query(card: Row) -> Row:
    name = ' '.join(card['name'].split())[:180]
    queries = [f"{name} {card['country']} radio playlist shows"]
    if card['domain']:
        queries.append(f"site:{card['domain']} {name}")
    return {'mode': 'fast', 'objective': OBJECTIVE, 'search_queries': queries}


def search(payload: Row, token: str | None) -> Row:
    path = CACHE / f'{digest(payload)}.json'
    if path.exists():
        try:
            record = json.loads(path.read_text())
        except ValueError as exc:
            raise ValueError(f'Corrupt Parallel cache: {path}') from exc
    else:
        if not token:
            raise ValueError(f'Missing {path}; use --live')
        CACHE.mkdir(parents=True, exist_ok=True)
        start = monotonic()
        response = requests.post('https://api.parallel.ai/v1/search', json=payload,
                                 headers={'x-api-key': token}, timeout=(5, 30), allow_redirects=False)
        response.raise_for_status()
        try:
            result = response.json()
        except ValueError:
            result = None
        record = {'response': result, 'seconds': round(monotonic() - start, 3)}
        write_json_atomic(path, record)
    answer = record.get('response') if isinstance(record, dict) else None
    if (not isinstance(answer, dict) or not isinstance(answer.get('results'), list)
            or not answer.get('search_id') or not all(valid_hit(hit) for hit in answer['results'])):
        raise ValueError(f'Check billing and invalid Parallel response at {path}')
    return record


def valid_hit(hit: Row) -> bool:
    if not isinstance(hit, dict) or not isinstance(hit.get('url'), str) or not hit['url']:
        return False
    parts = hit.get('excerpts')
    return parts is None or (isinstance(parts, list) and all(isinstance(s, str) for s in parts))


def excerpts(results: list[Row], domain: str) -> list[Row]:
    # Prefer same-site results without assuming that an off-site source is official.
    pages = []
    seen = set()
    for hit in results:
        url = hit['url']
        target = destination(url, page=True)
        if not target or url in seen:
            continue
        text = '\n'.join(s.strip() for s in hit.get('excerpts') or [] if s.strip())[:1600]
        if not text:
            continue
        seen.add(url)
        host = target.hostname.removeprefix('www.')
        local = bool(domain) and (host == domain or host.endswith('.' + domain))
        pages.append({'final': url, 'text': text, 'same_site': local})
    return sorted(pages, key=lambda p: not p['same_site'])[:4]


def held_inputs(view: Row) -> tuple[Row, Row]:
    inputs, baseline = {}, {}
    for suffix in ('', '-holdout'):
        research = json.loads(Path(f'data/research{suffix}.json').read_text())
        staged = json.loads(Path(f'data/staged{suffix}.json').read_text())
        rows = staged['rows']
        if staged['model'] != MODEL or rows.keys() != research.keys() or baseline.keys() & rows.keys():
            raise ValueError('Rebuild staged benchmarks on disjoint samples')
        for key, row in rows.items():
            if (key not in view or view[key]['name'] != research[key]['name'] or row['name'] != view[key]['name']
                    or row['sources'] != sources(research[key], True)):
                raise ValueError(f'Stale benchmark: {key}')
            baseline[key] = row['status']
            if row['status'] != 'draft':
                inputs[key] = research[key]
    return inputs, baseline


def search_once(payload: Row, token: str | None) -> Row | None:
    # A timeout can still be billed. Keep the reservation even after a crash.
    key = digest(payload)
    if not (CACHE / f'{key}.json').exists():
        marker = CACHE / f'{key}.attempt'
        if marker.exists():
            return None
        if not token:
            raise ValueError(f'Missing search {key}; use --live')
        CACHE.mkdir(parents=True, exist_ok=True)
        try:
            marker.touch(exist_ok=False)
        except FileExistsError:
            return None
    try:
        return search(payload, token)
    except (requests.RequestException, ValueError):
        return None


def augment(inputs: Row, view: Row, token: str | None, limit: int, *, once: bool = False) -> tuple[Row, Row]:
    payloads = {key: query(view[key]) for key in inputs}
    unique = {digest(p): p for p in payloads.values()}
    missing = sum(not (CACHE / f'{k}.json').exists() and not (once and (CACHE / f'{k}.attempt').exists())
                  for k in unique)
    if token and missing > limit:
        raise ValueError(f'{missing} uncached searches exceed --limit {limit}')
    records = {}
    keys = list(unique)
    with ThreadPoolExecutor(4) as pool:
        for start in range(0, len(keys), 4):
            batch = keys[start:start + 4]
            futures = {k: pool.submit(search_once if once else search, unique[k], token) for k in batch}
            records.update((k, future.result()) for k, future in futures.items())
    augmented, audit = {}, {}
    for key, payload in payloads.items():
        fingerprint = digest(payload)
        record = records[fingerprint]
        if record is None:
            augmented[key] = inputs[key]
            audit[key] = {'request': fingerprint, 'status': 'failed', 'sites': {}}
            continue
        answer = record['response']
        extra = excerpts(answer['results'], view[key]['domain'])
        augmented[key] = {**inputs[key], 'pages': [*inputs[key]['pages'], *extra]}
        audit[key] = {'request': fingerprint, 'search_id': answer['search_id'], 'seconds': record['seconds'],
                      'usage': answer.get('usage'), 'warnings': answer.get('warnings'),
                      'sites': {p['final']: p['same_site'] for p in extra}}
    return augmented, audit


def citation_origin(row: Row) -> str:
    # Quote matching is not a test of source authority. Distinguish evidence
    # already present in the baseline from material surfaced by search.
    original = row['sources'][:row['original_sources']]
    new_sites = []
    for fact in row['facts']:
        if any(fact['quote'] in source['text'] for source in original):
            continue
        url = row['sources'][fact['source']]['url']
        new_sites.append(row['search']['sites'][url])
    if not new_sites:
        return 'already_present'
    return 'same_site' if all(new_sites) else 'off_site_review'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='purchase missing searches and completions')
    parser.add_argument('--limit', type=int, default=75, help='maximum new Parallel requests')
    parser.add_argument('--budget', type=float, default=.10, help='OpenRouter USD stop threshold only')
    args = parser.parse_args()
    token = os.environ.get('PARALLEL_API_KEY') if args.live else None
    router = os.environ.get('OPENROUTER_API_KEY') if args.live else None
    if args.live and (not token or not router or not math.isfinite(args.budget) or args.budget <= 0):
        parser.error('Live runs require both API keys and a positive finite budget')
    view = json.loads(Path('data/listening.json').read_text())
    inputs, baseline = held_inputs(view)
    augmented, audit = augment(inputs, view, token, args.limit)
    print(len({a['request'] for a in audit.values()}), 'distinct Fast searches', flush=True)
    report = run(augmented, router, args.budget)
    for key, row in report['rows'].items():
        row.update(previous=baseline[key], search=audit[key], original_sources=len(sources(inputs[key], True)))
        if row['status'] == 'draft':
            row['citation_origin'] = citation_origin(row)
    print(Counter(r['citation_origin'] for r in report['rows'].values() if r['status'] == 'draft'))
    write_json_atomic(Path('data/search-enrichment.json'), report)
    print('DeepSeek USD', report['cost'], Counter(r['status'] for r in report['rows'].values()))


if __name__ == '__main__':
    main()
