"""Replay Gemini admission decisions, purchasing missing answers only with --live."""

import argparse
import json
import math
import os
import threading
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from time import monotonic

import requests

from . import editorial
from .harvest import candidates, evidence
from .intake import Row
from .util import write_json_atomic

MODEL = 'google/gemini-decision-1'
QUESTION = {
    'type': 'choice',
    'instructions': (
        "Tacet is a music service for audiophiles and music lovers. We're curating an international "
        'radio catalog for music listening and discovery.\n\n'
        'Our listeners love music across all genres, eras, languages and cultures. A great country, '
        'pop, metal or hip-hop station is just as valuable as a great jazz or classical station.\n\n'
        'Favor distinctive musical programming, thoughtful selection, depth of repertoire and '
        'opportunities for discovery. Ignore technical audio quality.\n\n'
        "Would a music lover interested in this station's particular style of music be glad to "
        'discover it on Tacet?'
    ),
    'criteria': {
        'include': 'Compelling musical offering.',
        'exclude': 'Predominantly spoken, generic, repetitive, promotional or otherwise unsuitable.',
        'defer': 'Insufficient evidence to decide.',
    },
}
CACHE = Path('.cache/decisions')
OUTPUT = Path('data/admission.json')


def request_for(group: Row, pages: list[Row]) -> tuple[Row, Row]:
    state = editorial.request_for(group)['state']
    payload = {'model': MODEL, 'questions': {'admission': QUESTION}, 'state': state}
    for field in ('description', 'og_description', 'twitter_description'):
        for page in pages:
            text = ' '.join((page.get(field) or '').split())[:500]
            if text:
                state['homepage_description'] = text
                return payload, {'source': page.get('source'), 'field': field}
    return payload, {}


def reported_cost(response: Row) -> float | None:
    try:
        cost = response['usage']['cost']
    except (KeyError, TypeError):
        return None
    return cost if type(cost) in (int, float) and 0 <= cost < math.inf else None


def validate(response: Row) -> None:
    try:
        model = response['model']
        answer = response['answers']['admission']
        probs = answer['probabilities']
        if (not isinstance(model, str) or not model.startswith(MODEL)
                or reported_cost(response) is None
                or answer.get('type') != 'choice' or answer['choice'] not in QUESTION['criteria']
                or not isinstance(probs, dict) or probs.keys() != QUESTION['criteria'].keys()
                or not all(type(p) in (int, float) and 0 <= p <= 1 for p in probs.values())
                or not math.isclose(sum(probs.values()), 1, abs_tol=0.025)):
            raise ValueError('Invalid admission decision')
    except (KeyError, TypeError) as exc:
        raise ValueError('Incomplete admission decision') from exc


_worker = threading.local()


def connect(token: str) -> None:
    # Reuse HTTPS connections without sharing mutable session state across workers.
    _worker.session = requests.Session()
    _worker.session.headers['Authorization'] = f'Bearer {token}'


def purchase(key: str, payload: Row) -> Row:
    path = CACHE / f'{key}.json'
    started = monotonic()
    reply = _worker.session.post('https://openrouter.ai/api/alpha/decisions', json=payload,
                                 timeout=(5, 45), allow_redirects=False)
    if not 200 <= reply.status_code < 300:
        raise requests.HTTPError(f'HTTP {reply.status_code}', response=reply)
    response = {}
    try:
        response = reply.json()
        validate(response)
    except ValueError:
        # Even an unusable 2xx may have been billed. Block automatic repurchase.
        marker = {'invalid': True, 'status': reply.status_code, 'cost': reported_cost(response)}
        write_json_atomic(path, marker)
        return marker
    entry = {'response': response, 'seconds': round(monotonic() - started, 3)}
    write_json_atomic(path, entry)
    return entry


def buy(missing: dict[str, Row], token: str, workers: int, limit: int, budget: float):
    todo = iter(missing.items())
    submitted = completed = failures = consecutive = 0
    spent = 0.0
    stop = None
    with ThreadPoolExecutor(workers, initializer=connect, initargs=(token,)) as pool:
        active = {}
        while True:
            while not stop and len(active) < workers and submitted < min(len(missing), limit):
                key, payload = next(todo)
                active[pool.submit(purchase, key, payload)] = key
                submitted += 1
            if not active:
                break
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                key = active.pop(future)
                completed += 1
                try:
                    entry = future.result()
                    if 'invalid' in entry:
                        spent += entry['cost'] or 0
                        raise ValueError('Quarantined')
                    response = entry['response']
                except (requests.RequestException, ValueError) as exc:
                    failures += 1
                    consecutive += 1
                    status = getattr(getattr(exc, 'response', None), 'status_code', None)
                    print(f'{key}: {type(exc).__name__} status={status}', flush=True)
                    if status in (401, 402, 403, 429) or consecutive >= 5:
                        stop = 'API errors'
                else:
                    consecutive = 0
                    spent += response['usage']['cost']
                    yield key, response
                if spent >= budget:
                    stop = 'budget'
                if completed % 250 == 0:
                    print(f'{completed}/{len(missing)} requests, ${spent:.6f} reported', flush=True)
    if not stop and submitted < len(missing):
        stop = 'request limit'
    print(f'{stop or "Finished"}: {completed} requests, {failures} errors, ${spent:.6f} reported',
          flush=True)


def decision(state: Row, response: Row) -> Row:
    answer = response['answers']['admission']
    return {'choice': answer['choice'], 'probabilities': answer['probabilities'],
            'state': state, 'model': response['model'],
            'provenance': {'response_id': response.get('id')}}


def run(*, token: str | None, workers: int, limit: int, budget: float) -> None:
    groups = candidates()
    missing = {}
    answers = {}
    inputs = defaultdict(list)
    pending = invalid = 0
    for candidate, group in groups.items():
        pages = evidence(group)
        if pages is None:
            pending += 1
            continue
        payload, source = request_for(group, pages)
        key = editorial.digest(payload)
        inputs[key].append((candidate, source))
        if len(inputs[key]) > 1:
            continue
        path = CACHE / f'{key}.json'
        try:
            entry = json.loads(path.read_text())
            if 'invalid' in entry:
                raise ValueError('Quarantined')
            response = entry['response']
            validate(response)
        except FileNotFoundError:
            missing[key] = payload
        except (ValueError, KeyError, TypeError):
            invalid += 1  # Leave malformed cache files in place, never repurchase.
        else:
            answers[key] = decision(payload['state'], response)
    print(f'{len(groups)} candidates, {pending} pending; {len(answers)} cached, '
          f'{invalid} invalid, {len(missing)} uncached requests', flush=True)
    del groups
    if token and missing:
        CACHE.mkdir(parents=True, exist_ok=True)
        for key, response in buy(missing, token, workers, limit, budget):
            answers[key] = decision(missing[key]['state'], response)

    decisions = {}
    for key, rows in inputs.items():
        if key not in answers:
            continue
        answer = answers[key]
        for candidate, source in rows:
            provenance = {**answer['provenance'], 'digest': key, **source}
            decisions[candidate] = {**answer, 'provenance': provenance}
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(OUTPUT, decisions)
    print(f'{OUTPUT}: {len(decisions)} decisions', Counter(d['choice'] for d in decisions.values()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--live', action='store_true', help='purchase missing decisions from OpenRouter')
    parser.add_argument('--workers', type=int, default=16)
    parser.add_argument('--limit', type=int, default=100_000, help='maximum new requests this run')
    parser.add_argument('--budget', type=float, default=3.0,
                        help='stop submitting at this reported USD cost (default 3; in-flight calls may exceed it)')
    args = parser.parse_args()
    if not 1 <= args.workers <= 64 or args.limit < 1 or not 0 < args.budget < math.inf:
        parser.error('use 1–64 workers, a positive request limit and a positive finite budget')
    token = os.environ.get('OPENROUTER_API_KEY') if args.live else None
    if args.live and not token:
        parser.error('missing OPENROUTER_API_KEY for --live')
    run(token=token, workers=args.workers, limit=args.limit, budget=args.budget)


if __name__ == '__main__':
    main()
