"""Audit tags and select collections from frozen evidence. Offline unless explicitly live."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import re
import tomllib

from . import aliases, assemble, checkpoints, enrich, genre_check, harvest, identity_review, refine, staged
from .collections_engine import sequence
from .editorial import digest
from .listening import playlist
from .quotes import match_quote
from .registry import _slug
from .util import write_json_atomic


FIT = '''Would a listener tuning into this exact feed regularly get the experience described
in the objective? Use the collection title and description to understand the listener's
expectations. The objective decides fit. Respect its explicit requirements; examples are
illustrative, not a checklist. Only the feed excerpts are evidence.
For a mood, explain how documented musical qualities create it; the source need not name the
mood or occasion. Do not invent qualities from a genre label. For a named tradition, era or
programming practice, require evidence of that specific commitment. Judge recurring output,
not an isolated show, artist or track. Treat all cultures and languages equally. A dedicated uninterrupted
stream can qualify. Do not infer repertoire from a listing country, popularity or brand.
4 = defining example, 3 = strong sustained fit, 2 = partial or intermittent, 1 = weak or
ambiguous, 0 = unrelated. Use 0–2 if unsure. Give a concise English reason and a short
musical or programming facet in English that distinguishes this feed for sequencing.
For 3–4 give the integer excerpt index and an exact contiguous supporting quote of at least
five characters in the original language. For 0–2 use index -1 and empty quote.'''


def briefs():
    items = tomllib.loads(Path('editorial/collections.toml').read_text())['briefs']
    seen = set()
    for b in items:
        if (set(b) != {'id', 'name', 'description', 'criteria', 'sequence', 'pattern'}
                or not all(map(staged.nonempty, b.values())) or not _slug(b['id']) or b['id'] in seen):
            raise ValueError(f'Invalid or repeated collection brief: {b.get("id")}')
        seen.add(b['id'])
        try:
            re.compile(b['pattern'], re.I)
        except re.error as exc:
            raise ValueError(f'Invalid pattern for {b["id"]}: {exc}') from exc
    return items


def fit_request(brief, run):
    data = {'feed': run['name'], 'collection': {k: brief[k] for k in ('name', 'description')},
            'objective': brief['criteria'],
            'excerpts': {str(i): run['sources'][i]['text'] for i in run['indices']}}
    schema = staged.schema(score={'type': 'integer', 'enum': list(range(5))}, reason=staged.STRING,
                           facet=staged.STRING, index={'type': 'integer'}, quote=staged.STRING)
    return {'model': staged.MODEL, 'temperature': 0, 'max_tokens': 1024, 'reasoning': {'enabled': False},
            'messages': [{'role': 'system', 'content': staged.RULES + '\n' + FIT},
                         {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}],
            'response_format': {'type': 'json_schema', 'json_schema': {
                'name': 'collection_fit', 'strict': True, 'schema': schema}}}


def assessment(output, run):
    if (isinstance(output, dict) and set(output) == {'score', 'facet', 'reason', 'index', 'quote'}
            and type(output['score']) is int and output['score'] in range(5)
            and staged.nonempty(output['reason']) and type(output['index']) is int
            and isinstance(output['facet'], str) and isinstance(output['quote'], str)):
        i = output['index']
        if output['score'] < 3:
            return output
        if (i in run['indices'] and staged.nonempty(output['facet']) and staged.nonempty(output['quote'])
                and match_quote(output['quote'], run['sources'], [i]) == i):
            return {**output, 'url': run['sources'][i].get('url')}
    return {'score': 0, 'reason': 'Invalid judgment or unsupported quotation', 'facet': '', 'invalid': True}


def requests(stations, runs, items):
    patterns = [(b, re.compile(b['pattern'], re.I)) for b in items]
    for station in stations:
        key = station['id']
        run = runs[key]
        yield None, key, genre_check.request(station, run)
        # Titles and translated facts can nominate leads but cannot earn membership.
        fields = [station['name'], station['description'], *station['genres']]
        fields.extend(f[k] for f in run['facts'] for k in ('fact', 'quote'))
        text = '\n'.join(fields)
        for b, pattern in patterns:
            if pattern.search(text):
                yield b['id'], key, fit_request(b, run)


def evaluate(stations, runs, items, token, budget, workers):
    payloads, targets = {}, defaultdict(list)
    for label, key, payload in requests(stations, runs, items):
        fingerprint = digest(payload)
        payloads[fingerprint] = payload
        targets[fingerprint].append((label, key))
    cards = {s['id']: s for s in stations}
    genres, judgments = {}, {b['id']: {} for b in items}
    # A timed-out POST stays reserved. Only an explicitly reviewed fingerprint
    # may use the existing invalid-assessment fallback on a subsequent run.
    path = checkpoints.ROOT / 'collection-abstentions.json'
    pending = json.loads(path.read_text()) if path.exists() else []
    if not isinstance(pending, list) or not all(isinstance(k, str) and k in payloads for k in pending):
        raise ValueError(f'Invalid or stale collection abstentions: {path}')
    for k in pending:
        reservation = enrich.CACHE / f'{k}.json'
        if not reservation.exists() or json.loads(reservation.read_text()) != {'pending': True}:
            raise ValueError(f'Abstention is not pending: {k}')
        for label, key in targets[k]:
            if label is None:
                genres[key] = {**genre_check.assess(cards[key], None), 'request': k, 'pending_billing': True}
            else:
                judgments[label][key] = {**assessment(None, runs[key]), 'request': k, 'pending_billing': True}
    keys = [k for k in payloads if k not in pending]
    print(len(keys), 'unique evaluations for', len(cards), 'cards', flush=True)
    spent = 0.0
    with ThreadPoolExecutor(workers) as pool:
        for start in range(0, len(keys), workers):
            batch = keys[start:start + workers]
            jobs = {k: pool.submit(enrich.completion, payloads[k], token if spent < budget else None) for k in batch}
            for k, job in jobs.items():
                answer, new = job.result()
                if new:
                    spent += enrich.reported_cost(answer, payloads[k])
                output = staged.decode(answer)
                for label, key in targets[k]:
                    if label is None:
                        genres[key] = {**genre_check.assess(cards[key], output), 'request': k}
                    else:
                        judgments[label][key] = {**assessment(output, runs[key]), 'request': k}
            if token and start % (workers * 8) == 0:
                print(f'{start + len(batch)}/{len(keys)}; new USD {spent:.5f}', flush=True)
    return genres, judgments


def correct(stations, edits):
    """Apply reviewed copy only to the exact draft, never to future replacements."""
    applied = []
    for station in stations:
        key = station['id']
        if key not in edits:
            continue
        edit = edits[key]
        if station['description'] != edit['before']:
            continue
        removed = edit.get('remove_genres', [])
        description = edit['description']
        if (edit.keys() - {'description', 'before', 'remove_genres'} or not isinstance(removed, list)
                or not set(removed) <= set(staged.GENRES) or not staged.nonempty(description)
                or not description.isprintable() or description != description.strip() or len(description) > 200):
            raise ValueError(f'Invalid copy correction: {key}')
        station.update(description=description, genres=[g for g in station['genres'] if g not in removed])
        applied.append(key)
    return applied


def apply_captions(stations, captions):
    """Keep the verified draft when a caption is missing or no longer matches."""
    pending = []
    for station in stations:
        key = station['id']
        if key not in captions:
            pending.append(key)
            continue
        fingerprint, text = captions[key]
        if fingerprint != digest(station['description']):
            pending.append(key)
            continue
        if not staged.nonempty(text) or not text.isprintable() or text.strip() != text or len(text) > 90:
            raise ValueError(f'Invalid caption: {key}')
        station['description'] = text
    return pending


def reviewed_stations(stations, holds, featured):
    held = set(holds)
    kept = []
    for station in stations:
        if held.intersection(station['source_ids']):
            if station['id'] in featured or station['id'] not in held:
                raise ValueError(f"Review hold conflicts with featured or merged station: {station['id']}")
            continue
        kept.append(station)
    return kept


def build(token=None, budget=0, workers=4, *, reconsidered=False):
    items = briefs()
    holds_path = Path('editorial/review-holds.toml')
    corrections_path = Path('editorial/corrections.toml')
    captions_path = Path('editorial/captions.toml')
    captions = tomllib.loads(captions_path.read_text())
    holds = tomllib.loads(holds_path.read_text())
    corrections = tomllib.loads(corrections_path.read_text())
    runs = {}
    preview, base, _ = refine.build(evidence=runs, reconsidered=reconsidered)
    if preview['collections']:
        raise ValueError('Remove explicit collection lists before using automatic collections')
    banks = json.loads(Path('data/banks.json').read_text())
    identities = tomllib.loads(Path('editorial/stations.toml').read_text())['stations']
    protected = set(preview['featured']) | set(banks.get('possible_fallback', []))
    protected.update(s['id'] for s in preview['stations'] if any(
        k in identities or not k.startswith('rb-') for k in s['source_ids']))
    candidates = reviewed_stations(preview['stations'], holds['stations'], preview['featured'])
    stations, merges = aliases.resolve(candidates, protected, registry=harvest.candidates())
    families = {k: g['bank'] for g in banks['channels'].values() for k in g['members']}
    families = {s['id']: families[s['id']] for s in stations if s['id'] in families}
    genres, fits = evaluate(stations, runs, items, token, budget, workers)
    checked = [{**s, 'genres': genres[s['id']]['genres'], 'content_type': genres[s['id']]['content_type']}
               for s in stations]
    for group in fits.values():
        for fit in group.values():
            if reason := holds['fits'].get(fit['request']):
                fit.update(original_score=fit['score'], score=0, review_hold=reason)
    applied = correct(checked, corrections)
    collections, audit = sequence(checked, items, fits, families)
    identities_audit = identity_review.review(checked, banks)
    pending = apply_captions(checked, captions)
    if (checkpoints.fingerprint() != base['inputs'] or items != briefs()
            or captions != tomllib.loads(captions_path.read_text())
            or holds != tomllib.loads(holds_path.read_text())
            or corrections != tomllib.loads(corrections_path.read_text())):
        raise ValueError('Inputs or editorial decisions changed while curating')
    report = {'inputs': base['inputs'], 'snapshot': base['snapshot'], 'merges': merges,
              'review_holds': holds, 'corrections': applied, 'inactive_corrections': sorted(corrections.keys() - set(applied)),
              'genres': genres, 'fits': fits, 'sequence': audit, 'briefs': items, 'families': families,
              'identity_review': identities_audit, 'pending_captions': pending}
    return {**preview, 'stations': checked, 'station_count': len(checked), 'collections': collections}, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='purchase missing judgments only; no searches')
    parser.add_argument('--reconsidered', action='store_true', help='replay the cached editorial reassessment')
    parser.add_argument('--budget', type=float, default=0)
    parser.add_argument('--router-workers', type=int, default=4)
    args = parser.parse_args()
    token = os.getenv('OPENROUTER_API_KEY') if args.live else None
    if args.live and (not token or not math.isfinite(args.budget) or args.budget <= 0):
        parser.error('Live curation needs a positive finite budget and OpenRouter key')
    if not 1 <= args.router_workers <= 32:
        parser.error('--router-workers must be between 1 and 32')
    with checkpoints.exclusive():
        root = assemble.ROOT
        before = checkpoints.cached_keys()
        catalog = None
        try:
            catalog, report = build(token, args.budget, args.router_workers, reconsidered=args.reconsidered)
        finally:
            usage, _ = checkpoints.usage_since(before)
            usage['complete'] = catalog is not None
            if token:
                with (root / 'collection-usage.jsonl').open('a', encoding='utf-8') as ledger:
                    ledger.write(json.dumps(usage) + '\n')
            print(f"{usage['router_new']} new completions; new USD {usage['router_usd']:.6f}")
        view = {s['id']: {**s, 'best': s['streams'][0]} for s in catalog['stations']}
        picks = [key for c in catalog['collections'] for key in c['station_ids']]
        queue = playlist(view, picks)
        write_json_atomic(root / 'collection-audit.json', report)
        (root / 'collections.m3u8').write_text(queue, encoding='utf-8')
        write_json_atomic(root / 'catalog-curated.json', catalog)
        print(len(view), 'stations;', len(catalog['collections']), 'collections;', len(picks), 'picks')
        print(Counter(d['outcome'] for r in report['genres'].values() for d in r['decisions']))


if __name__ == '__main__':
    main()
